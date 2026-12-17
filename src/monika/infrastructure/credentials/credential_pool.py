"""
Monika Unified Credential Pool & Multi-Key Health Tracker.
Supports dynamic key rotation, health scoring, exponential cooldowns (60s -> 4h),
cost tracking, model-level cooldowns, and seamless integration with FailoverReason.
"""

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Union

from monika.core.config.settings import is_placeholder_secret
from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.security.log_redactor import mask_credential
from monika.infrastructure.credentials.error_taxonomy import FailoverReason

logger = logging.getLogger(__name__)


class CredentialStatus(str, Enum):
    """Monika 3-tier credential operational status."""

    STATUS_OK = "ok"
    STATUS_EXHAUSTED = "exhausted"
    STATUS_DEAD = "dead"


def _tier_matches(key_tier: str, requested_tier: Optional[str]) -> bool:
    if requested_tier is None:
        return True
    if requested_tier == "free":
        return key_tier in ("free", "default")
    if requested_tier == "paid":
        return key_tier in ("paid", "default")
    return key_tier == requested_tier


def _canonicalize_pool_model(provider: Optional[str], model: Optional[str]) -> Optional[str]:
    if model and provider and provider.lower() == "gemini":
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import canonical_gemini_model_name

        return canonical_gemini_model_name(model)
    return model


@dataclass
class KeyHealth:
    """Tracks health, usage, rate limits, and financial metrics of an individual API key."""

    key: str
    provider: str
    tier: str = "default"
    is_active: bool = True
    cooldown_until: float = 0.0
    consecutive_errors: int = 0
    consecutive_rate_limits: int = 0
    total_requests: int = 0
    total_errors: int = 0
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    last_used: float = 0.0
    disabled_reason: Optional[str] = None
    model_cooldowns: Dict[str, float] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False, compare=False)

    @property
    def status(self) -> CredentialStatus:
        """Monika 3-state tracking: STATUS_OK, STATUS_EXHAUSTED, STATUS_DEAD."""
        if not self.is_active:
            return CredentialStatus.STATUS_DEAD
        if self.is_in_cooldown:
            return CredentialStatus.STATUS_EXHAUSTED
        return CredentialStatus.STATUS_OK

    @property
    def is_in_cooldown(self) -> bool:
        return time.time() < self.cooldown_until

    @property
    def is_available(self) -> bool:
        return self.is_active and not self.is_in_cooldown

    def is_model_available(self, model: Optional[str] = None) -> bool:
        with self._lock:
            if not self.is_available:
                return False
            if model:
                cd = self.model_cooldowns.get(model, 0.0)
                if time.time() < cd:
                    return False
                elif model in self.model_cooldowns:
                    del self.model_cooldowns[model]
            return True

    def calculate_exponential_cooldown(
        self,
        base_seconds: float = 60.0,
        max_seconds: float = 14400.0,  # 4 hours max
    ) -> float:
        """Calculate exponential backoff cooldown based on consecutive rate limit encounters."""
        multiplier = 2 ** max(0, self.consecutive_rate_limits - 1)
        cd = min(max_seconds, base_seconds * multiplier)
        return float(cd)

    def mark_rate_limited(
        self,
        cooldown_seconds: float = 60.0,
        model: Optional[str] = None,
        retry_after: Optional[float] = None,
        reset_at: Optional[float] = None,
        base_seconds: float = 60.0,
        max_seconds: float = 14400.0,
        sole_credential_clamp: bool = False,
    ) -> float:
        """Arm key or model-level rate limit cooldown with exponential backoff & header hint support."""
        self.consecutive_rate_limits += 1
        self.consecutive_errors += 1
        self.total_errors += 1

        if retry_after is not None and retry_after > 0:
            effective_cd = float(retry_after)
        elif reset_at is not None:
            effective_cd = max(1.0, float(reset_at) - time.time())
        else:
            if cooldown_seconds != 60.0:
                effective_cd = float(cooldown_seconds)
            else:
                effective_cd = self.calculate_exponential_cooldown(base_seconds, max_seconds)
            if sole_credential_clamp:
                effective_cd = min(effective_cd, 60.0)

        now = time.time()
        masked = mask_credential(self.key)

        if model:
            self.model_cooldowns[model] = now + effective_cd
            logger.warning(
                f"[CredentialPool] Model '{model}' on key {masked} ({self.provider}) rate limited "
                f"(hit #{self.consecutive_rate_limits}). Cooldown {effective_cd:.1f}s."
            )
        else:
            self.cooldown_until = now + effective_cd
            logger.warning(
                f"[CredentialPool] Key {masked} ({self.provider}) rate limited "
                f"(hit #{self.consecutive_rate_limits}). Cooldown {effective_cd:.1f}s."
            )

        return effective_cd

    def mark_success(self, tokens: int = 0, cost_usd: float = 0.0) -> None:
        """Record successful invocation, resetting consecutive error counters."""
        self.consecutive_errors = 0
        self.consecutive_rate_limits = 0
        self.total_requests += 1
        self.total_tokens += tokens
        self.total_cost_usd += cost_usd

    def update_from_headers(self, headers: Dict[str, Any]) -> None:
        """
        Proactively monitors upstream HTTP rate-limit response headers.
        Extracts remaining requests, remaining tokens, and reset timestamps.
        If limits are exhausted (0 remaining), arms a proactive cooldown BEFORE a 429 occurs.
        """
        if not headers or not isinstance(headers, dict):
            return

        lower_headers = {str(k).lower(): str(v) for k, v in headers.items()}

        rem_req = None
        for key in ("x-ratelimit-remaining-requests", "ratelimit-remaining", "x-ratelimit-remaining"):
            if key in lower_headers:
                try:
                    rem_req = int(lower_headers[key])
                    break
                except ValueError as exc:
                    logger.debug("Ignoring non-int remaining-requests header %r: %s", key, exc)

        rem_tokens = None
        for key in ("x-ratelimit-remaining-tokens", "ratelimit-remaining-tokens"):
            if key in lower_headers:
                try:
                    rem_tokens = int(lower_headers[key])
                    break
                except ValueError as exc:
                    logger.debug("Ignoring non-int remaining-tokens header %r: %s", key, exc)

        reset_sec = None
        for key in ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "ratelimit-reset"):
            if key in lower_headers:
                val = lower_headers[key].strip()
                try:
                    parsed_val = float(val)
                    if parsed_val > 1000000000:
                        reset_sec = max(1.0, parsed_val - time.time())
                    else:
                        reset_sec = parsed_val
                    break
                except ValueError as exc:
                    logger.debug("Ignoring unparseable rate-limit reset header %r: %s", key, exc)

        if (rem_req is not None and rem_req == 0) or (rem_tokens is not None and rem_tokens < 100):
            cd = reset_sec if reset_sec and reset_sec > 0 else 10.0
            self.cooldown_until = max(self.cooldown_until, time.time() + cd)
            logger.info(
                f"[CredentialPool] Proactive rate limit arming on {mask_credential(self.key)} ({self.provider}): "
                f"remaining_req={rem_req}, remaining_tokens={rem_tokens}, cooldown={cd:.1f}s."
            )

    def mark_failure(
        self,
        reason: Union[FailoverReason, str] = FailoverReason.UNKNOWN,
        is_permanent: bool = False,
    ) -> None:
        """Record non-rate-limit error (e.g. auth, billing, transient 5xx)."""
        self.consecutive_errors += 1
        self.total_errors += 1
        masked = mask_credential(self.key)

        reason_str = str(reason.value if isinstance(reason, FailoverReason) else reason).lower()

        # Permanent failure conditions
        if (
            is_permanent
            or reason
            in (
                FailoverReason.AUTH_PERMANENT,
                FailoverReason.AUTH_ERROR,
                FailoverReason.AUTH,
                FailoverReason.BILLING,
                FailoverReason.BILLING_EXHAUSTED,
                FailoverReason.BILLING_EXHAUSTION,
                FailoverReason.BILLING_UNVERIFIED,
                FailoverReason.HARD_QUOTA_EXHAUSTED,
            )
            or any(m in reason_str for m in ("invalid_api_key", "unauthorized", "billing", "insufficient_quota"))
        ):
            self.is_active = False
            self.disabled_reason = reason_str or "Permanent credential rejection"
            logger.error(
                f"[CredentialPool] Permanently disabled key {masked} ({self.provider}): {self.disabled_reason}"
            )
            return

        # 5 consecutive transient errors trigger a safety cooldown
        if self.consecutive_errors >= 5:
            self.cooldown_until = time.time() + 120.0
            logger.warning(
                f"[CredentialPool] Key {masked} ({self.provider}) hit 5 consecutive errors. 120s safety cooldown."
            )


# Backward-compatible alias for per-key dataclass
CredentialState = KeyHealth


class CredentialPool(metaclass=ContainerSingletonMeta):
    """
    Unified multi-provider credential registry with multi-key health tracking,
    exponential cooldown backoff, model-level cooldowns, and usage telemetry.
    """

    _singleton_key = "singleton:credential_pool"

    @classmethod
    def get_instance(cls) -> "CredentialPool":
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)

    def __init__(
        self,
        base_cooldown_seconds: float = 60.0,
        max_cooldown_seconds: float = 14400.0,
        auto_init_env: bool = True,
        rotation_strategy: str = "least_used",
    ):
        self.base_cooldown_seconds = base_cooldown_seconds
        self.max_cooldown_seconds = max_cooldown_seconds
        self.rotation_strategy = rotation_strategy  # "least_used" | "round_robin" | "fill_first" | "random"
        self._pools: Dict[str, List[KeyHealth]] = {}
        self._keyless_model_cooldowns: Dict[tuple[str, str], float] = {}
        self._lock = asyncio.Lock()
        self._sync_lock = threading.Lock()
        self._recently_exhausted: Dict[str, float] = {}  # No-recovery guard: key -> cooldown_time
        self._round_robin_idx: Dict[str, int] = {}
        if auto_init_env:
            self._initialize_from_env()

    def _initialize_from_env(self) -> None:
        """Populate initial keys from UDMC catalog env definitions and CredentialVault."""
        self.sync_from_catalog()

    def sync_from_catalog(self) -> int:
        """Load or refresh API keys from UDMC ProviderSpec env declarations + CredentialVault."""
        from monika.core.security.credential_vault import vault

        provider_env_map: dict[str, list[str]] = {
            "gemini": ["GEMINI_API_KEYS", "GEMINI_PAID_API_KEY", "GEMINI_API_KEY"],
            "anthropic": ["ANTHROPIC_API_KEYS", "ANTHROPIC_API_KEY"],
            "openai": ["OPENAI_API_KEYS", "OPENAI_API_KEY"],
            "deepseek": ["DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY"],
            "groq": ["GROQ_API_KEYS", "GROQ_API_KEY"],
            "zai": ["ZAI_API_KEYS", "ZAI_API_KEY", "GLM_API_KEY"],
            "opencode": ["OPENCODE_API_KEYS", "OPENCODE_API_KEY"],
            "openrouter": ["OPENROUTER_PAID_API_KEY", "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"],
            "typesafe": ["TYPESAFE_API_KEYS", "TYPESAFE_API_KEY"],
        }

        try:
            from monika.core.models.store import ModelCatalogStore

            snap = ModelCatalogStore.get_instance().get_snapshot()
            for pid, pspec in snap.document.providers.items():
                pool_prov = (
                    "opencode" if pid in ("opencode", "opencode_go") else ("9router" if pid == "ninerouter" else pid)
                )
                env_list = provider_env_map.setdefault(pool_prov, [])
                for env_name in (pspec.api_key_env, *pspec.fallback_api_key_envs):
                    cleaned_env = str(env_name or "").strip()
                    if cleaned_env and cleaned_env not in env_list:
                        env_list.append(cleaned_env)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Optional UDMC credential env discovery skipped: %s", exc)

        gemini_tier_map = {
            "GEMINI_API_KEYS": "free",
            "GEMINI_PAID_API_KEY": "paid",
            "GEMINI_API_KEY": "default",
        }
        before_total = self.total_keys()
        for prov, env_vars in provider_env_map.items():
            for var in env_vars:
                val = vault.get_secret(var)
                if val is None or not val.strip():
                    val = os.getenv(var, "").strip()
                else:
                    val = val.strip()
                if val:
                    key_tier = gemini_tier_map.get(var, "default") if prov == "gemini" else "default"
                    for k in [k.strip() for k in val.split(",") if k.strip()]:
                        self.add_key(prov, k, tier=key_tier)
        return max(0, self.total_keys() - before_total)

    def add_key(self, provider: str, key: str, tier: str = "default") -> None:
        """Add a key to the provider's pool if not already present."""
        clean_key = (key or "").strip()
        if is_placeholder_secret(clean_key):
            return
        prov = provider.lower()
        with self._sync_lock:
            if prov not in self._pools:
                self._pools[prov] = []

            for kh in self._pools[prov]:
                if kh.key == clean_key:
                    if kh.tier == "default" and tier != "default":
                        kh.tier = tier
                    return

            # Register secret in CredentialVault for dynamic exact-byte log redaction
            try:
                from monika.core.security.credential_vault import vault

                vault.register_secret(clean_key)
            except Exception as exc:
                logger.debug("Vault secret registration skipped in credential pool: %s", exc)

            self._pools[prov].append(KeyHealth(key=clean_key, provider=prov, tier=tier))
            masked = mask_credential(clean_key)
            logger.debug(f"[CredentialPool] Registered key {masked} for provider '{prov}'")

    def has_provider_keys(self, provider: str, *, tier: Optional[str] = None) -> bool:
        """Return True if at least one active (non-permanently-dead) key is registered for provider."""
        prov = provider.lower()
        with self._sync_lock:
            return any(k.is_active and _tier_matches(k.tier, tier) for k in self._pools.get(prov, []))

    def total_keys(self, provider: Optional[str] = None) -> int:
        """Return total keys count for a provider or across all providers."""
        with self._sync_lock:
            if provider:
                return len(self._pools.get(provider.lower(), []))
            return sum(len(keys) for keys in self._pools.values())

    def is_model_available(self, model: str, provider: Optional[str] = None, *, tier: Optional[str] = None) -> bool:
        """Check if at least one active key is available without active cooldown for the model (fail closed when empty)."""
        now = time.time()
        canon_model = _canonicalize_pool_model(provider, model) or model
        with self._sync_lock:
            if provider:
                prov = provider.lower()
                cd_until = self._keyless_model_cooldowns.get((prov, canon_model), 0.0)
                if cd_until > now:
                    return False
                self._keyless_model_cooldowns.pop((prov, canon_model), None)
                keys = self._pools.get(prov, [])
                return (
                    any(k.is_model_available(canon_model) and _tier_matches(k.tier, tier) for k in keys)
                    if keys
                    else False
                )

            # Untagged provider lookup: check keyless cooldown across any provider for this model
            for (cd_prov, cd_model), cd_until in list(self._keyless_model_cooldowns.items()):
                if cd_model == canon_model and cd_until > now:
                    return False
                if cd_until <= now:
                    self._keyless_model_cooldowns.pop((cd_prov, cd_model), None)

            for keys in self._pools.values():
                if any(k.is_model_available(canon_model) and _tier_matches(k.tier, tier) for k in keys):
                    return True
            return False

    def get_key(
        self,
        provider: str,
        model: Optional[str] = None,
        is_hot_path: bool = False,
        task_role: Optional[str] = None,
        *,
        tier: Optional[str] = None,
    ) -> Optional[str]:
        """
        Get best available API key for provider according to rotation_strategy.
        Strategies supported: 'least_used' (default), 'round_robin', 'fill_first', 'random'.
        If is_hot_path is True and all keys are in cooldown, returns None immediately.
        """
        prov = provider.lower()
        keys = self._pools.get(prov, [])
        if not keys:
            return None

        canon_model = _canonicalize_pool_model(prov, model)

        with self._sync_lock:
            # Clean expired no-recovery guard entries
            now = time.time()
            self._recently_exhausted = {k: exp for k, exp in list(self._recently_exhausted.items()) if exp > now}

            # Filter available keys (active & not in cooldown), prioritizing keys not in no-recovery window
            eligible = [
                k
                for k in keys
                if _tier_matches(k.tier, tier)
                and k.is_model_available(canon_model)
                and k.key not in self._recently_exhausted
            ]
            if not eligible:
                eligible = [k for k in keys if _tier_matches(k.tier, tier) and k.is_model_available(canon_model)]

            if not eligible:
                cooldown_keys = [k for k in keys if k.is_active and _tier_matches(k.tier, tier)]
                if cooldown_keys:
                    earliest = min(cooldown_keys, key=lambda x: x.cooldown_until)
                    rem = max(0.0, earliest.cooldown_until - time.time())
                    logger.warning(
                        f"[CredentialPool] All keys for '{prov}' (model={canon_model}) in cooldown. "
                        f"Earliest ready in {rem:.1f}s. "
                        f"{'Hot-path active: returning None for instant failover.' if is_hot_path else ''}"
                    )
                return None

            # Selection according to rotation_strategy
            if self.rotation_strategy == "fill_first":
                selected = eligible[0]
            elif self.rotation_strategy == "round_robin":
                idx = self._round_robin_idx.get(prov, 0) % len(eligible)
                selected = eligible[idx]
                self._round_robin_idx[prov] = (idx + 1) % len(eligible)
            elif self.rotation_strategy == "random":
                import random

                selected = random.choice(eligible)
            else:  # "least_used"
                selected = min(eligible, key=lambda x: x.last_used)

            selected.last_used = time.time()
            return selected.key

    async def get_active_key(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
    ) -> Optional[str]:
        """Async-safe key retrieval."""
        async with self._lock:
            prov = provider or "gemini"
            return self.get_key(provider=prov, model=model)

    def report_success(
        self,
        provider: str,
        key: str,
        model: Optional[str] = None,
        tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        """Report successful request on key."""
        prov = provider.lower()
        with self._sync_lock:
            for kh in self._pools.get(prov, []):
                if kh.key == key:
                    kh.mark_success(tokens=tokens, cost_usd=cost_usd)
                    return

    def report_rate_limit(
        self,
        provider: str,
        key: str,
        cooldown_seconds: float = 60.0,
        model: Optional[str] = None,
        retry_after: Optional[float] = None,
        reset_at: Optional[float] = None,
    ) -> float:
        """Report rate limit on key, arming exponential cooldown and propagating across sibling pools."""
        prov = provider.lower()
        canon_model = _canonicalize_pool_model(prov, model)
        with self._sync_lock:
            # Arm no-recovery guard window (5 seconds)
            self._recently_exhausted[key] = time.time() + 5.0

            active_keys = [k for k in self._pools.get(prov, []) if k.is_active]
            sole_credential = len(active_keys) <= 1
            effective_cd = 0.0

            # Sibling key propagation: if same physical key is used across providers, mark all instances
            for pool_prov, key_list in self._pools.items():
                for kh in key_list:
                    if kh.key == key:
                        eff = kh.mark_rate_limited(
                            cooldown_seconds=cooldown_seconds,
                            model=canon_model,
                            retry_after=retry_after,
                            reset_at=reset_at,
                            base_seconds=self.base_cooldown_seconds,
                            max_seconds=self.max_cooldown_seconds,
                            sole_credential_clamp=sole_credential,
                        )
                        effective_cd = max(effective_cd, eff)

            if effective_cd == 0.0:
                effective_cd = min(cooldown_seconds, 60.0 if sole_credential else self.max_cooldown_seconds)

            return effective_cd

    def mark_model_rate_limited(
        self,
        provider: str,
        model: str,
        cooldown_seconds: float = 60.0,
        retry_after: Optional[float] = None,
    ) -> float:
        """Mark model-level rate limit across all keys (or keyless provider pool) for a given provider."""
        prov = provider.lower()
        with self._sync_lock:
            eff_cd = float(retry_after) if (retry_after is not None and retry_after > 0) else float(cooldown_seconds)
            self._keyless_model_cooldowns[(prov, model)] = max(
                self._keyless_model_cooldowns.get((prov, model), 0.0),
                time.time() + eff_cd,
            )
            keys = self._pools.get(prov, [])
            if not keys:
                return eff_cd

            effective_cd = eff_cd
            for kh in keys:
                eff = kh.mark_rate_limited(
                    cooldown_seconds=cooldown_seconds,
                    model=model,
                    retry_after=retry_after,
                    base_seconds=self.base_cooldown_seconds,
                    max_seconds=self.max_cooldown_seconds,
                )
                effective_cd = max(effective_cd, eff)
            return effective_cd

    def validate_entitlement(
        self,
        key: str,
        max_age_days: int = 365,
    ) -> bool:
        """
        Validate whether a credential/license key has valid active entitlement.
        Checks registration (fail-closed if unknown), active status, error rates, and longevity.
        """
        if not key or not isinstance(key, str):
            return False
        now = time.time()
        max_age_seconds = max(0, int(max_age_days)) * 86400.0
        with self._sync_lock:
            for key_list in self._pools.values():
                for kh in key_list:
                    if kh.key == key:
                        if not kh.is_active:
                            return False
                        if kh.consecutive_errors >= 10:
                            return False
                        if max_age_seconds > 0 and kh.created_at > 0 and (now - kh.created_at) > max_age_seconds:
                            return False
                        return True
            return False

    def report_failure(
        self,
        provider: str,
        key: str,
        reason: Union[FailoverReason, str] = FailoverReason.UNKNOWN,
        is_permanent: bool = False,
        model: Optional[str] = None,
    ) -> None:
        """Report failure on key, propagating permanent disabled status or model-scoped blocks."""
        with self._sync_lock:
            prov = provider.lower()
            if model and reason in (FailoverReason.MODEL_ENTITLEMENT, FailoverReason.MODEL_NOT_FOUND):
                cd = 3600.0
                self._keyless_model_cooldowns[(prov, model)] = max(
                    self._keyless_model_cooldowns.get((prov, model), 0.0),
                    time.time() + cd,
                )
                for kh in self._pools.get(prov, []):
                    if not key or kh.key == key:
                        kh.model_cooldowns[model] = max(kh.model_cooldowns.get(model, 0.0), time.time() + cd)
                return

            if is_permanent:
                for pool_prov, key_list in self._pools.items():
                    for kh in key_list:
                        if kh.key == key:
                            kh.mark_failure(reason=reason, is_permanent=True)
                return

            for kh in self._pools.get(prov, []):
                if kh.key == key:
                    kh.mark_failure(reason=reason, is_permanent=is_permanent)
                    return

    def all_exhausted(self, provider: str, model: Optional[str] = None, *, tier: Optional[str] = None) -> bool:
        """Check if all keys for a provider are in cooldown or disabled."""
        prov = provider.lower()
        canon_model = _canonicalize_pool_model(prov, model)
        with self._sync_lock:
            keys = self._pools.get(prov, [])
            if not keys:
                return True
            return not any(k.is_model_available(canon_model) and _tier_matches(k.tier, tier) for k in keys)

    def get_cumulative_cost(self, provider: Optional[str] = None) -> float:
        """Get total cost in USD tracked across keys."""
        with self._sync_lock:
            if provider:
                return sum(k.total_cost_usd for k in self._pools.get(provider.lower(), []))
            return sum(sum(k.total_cost_usd for k in keys) for keys in self._pools.values())

    def record_response_headers(
        self,
        provider: str,
        key: str,
        headers: Dict[str, Any],
    ) -> None:
        """
        Record upstream HTTP response headers to proactively trigger rate-limit cooldown
        before a 429 error occurs.
        """
        prov = provider.lower()
        with self._sync_lock:
            for kh in self._pools.get(prov, []):
                if kh.key == key:
                    kh.update_from_headers(headers)
                    return

    def get_pool_status(self, provider: Optional[str] = None) -> Dict[str, Any]:
        """Return diagnostic metrics of all keys in pool."""
        now = time.time()
        result = {}
        with self._sync_lock:
            provs = [provider.lower()] if provider else list(self._pools.keys())
            for p in provs:
                entries = []
                for kh in self._pools.get(p, []):
                    entries.append(
                        {
                            "masked_key": mask_credential(kh.key),
                            "is_active": kh.is_active,
                            "is_available": kh.is_available,
                            "cooldown_remaining_sec": max(0.0, kh.cooldown_until - now),
                            "consecutive_rate_limits": kh.consecutive_rate_limits,
                            "consecutive_errors": kh.consecutive_errors,
                            "total_requests": kh.total_requests,
                            "total_errors": kh.total_errors,
                            "total_tokens": kh.total_tokens,
                            "total_cost_usd": kh.total_cost_usd,
                            "disabled_reason": kh.disabled_reason,
                        }
                    )
                result[p] = entries
        return result


class LLMCredentialPool:
    """
    Per-provider async credential pool wrapper, maintaining full backward
    compatibility with Phase 8 tests and utils/llm/credential_pool.py.
    """

    def __init__(self, provider: str, keys: Optional[List[str]] = None):
        self.provider = provider.lower()
        self._states: List[CredentialState] = [
            CredentialState(key=k.strip(), provider=self.provider) for k in (keys or []) if k and k.strip()
        ]
        self._current_index: int = 0
        self._lock = asyncio.Lock()

    @classmethod
    def from_env(cls, provider: str, env_vars: List[str]) -> "LLMCredentialPool":
        collected: List[str] = []
        for var in env_vars:
            val = os.getenv(var, "").strip()
            if val:
                for k in val.split(","):
                    k = k.strip()
                    if not is_placeholder_secret(k) and k not in collected:
                        collected.append(k)
        return cls(provider=provider, keys=collected)

    def total_keys(self) -> int:
        return len(self._states)

    async def get_active_key(self) -> Optional[str]:
        if not self._states:
            return None

        async with self._lock:
            n = len(self._states)
            for _ in range(n):
                idx = self._current_index % n
                state = self._states[idx]
                self._current_index += 1
                if state.is_available:
                    state.last_used = time.time()
                    return state.key

            earliest = min(self._states, key=lambda s: s.cooldown_until)
            rem = max(0.0, earliest.cooldown_until - time.time())
            logger.warning(
                f"[{self.provider}] All {n} credentials in cooldown. "
                f"Earliest ready in {rem:.1f}s. Fail-closed: returning None."
            )
            return None

    async def report_rate_limited(self, key: str, cooldown_seconds: float = 60.0) -> None:
        async with self._lock:
            for state in self._states:
                if state.key == key:
                    state.mark_rate_limited(cooldown_seconds)
                    break

    async def report_success(self, key: str) -> None:
        async with self._lock:
            for state in self._states:
                if state.key == key:
                    state.mark_success()
                    break


# Compatibility Aliases
APICredentialPool = CredentialPool


def get_credential_pool() -> CredentialPool:
    """Get singleton CredentialPool instance."""
    return CredentialPool.get_instance()
