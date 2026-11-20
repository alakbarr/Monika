# ==============================================================================
# File: analysis/providers/backend_identity.py
# ==============================================================================

"""
Backend Identity & Failure Scope Routing for Fast-Skip Failover Chains.
Institutional-grade LLM provider orchestration architecture.

Classifies failure blast radiuses into MODEL, CREDENTIAL, and ENDPOINT scopes.
When a credential or endpoint fails definitively (e.g. 401 Unauthorized or 402 Insufficient Quota),
subsequent candidate models sharing that credential/endpoint are immediately skipped,
preventing wasted latency and redundant failures while sparing `:free` models from
paid-credit blackouts.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)


def sanitize_endpoint_url(endpoint_url: Optional[str]) -> str:
    """Normalize an endpoint URL while stripping credentials, query params, and fragments."""
    raw = (endpoint_url or "").strip()
    if not raw:
        return ""
    try:
        parsed = httpx.URL(raw)
        if not parsed.scheme or not parsed.host:
            return raw.split("?", 1)[0].split("#", 1)[0].strip().lower()
        clean = parsed.copy_with(username=None, password=None, query=None, fragment=None)
        return str(clean).rstrip("/").lower()
    except Exception:
        return raw.split("?", 1)[0].split("#", 1)[0].strip().lower()


def is_free_candidate_model(model_name: str) -> bool:
    """Return True when a candidate model is explicitly a zero-credit `:free` route."""
    clean = str(model_name or "").strip().lower()
    return clean == "openrouter/free" or ":free" in clean or clean.endswith("-free")


class FailureScope(str, Enum):
    MODEL = "model"  # Issue specific to this model name (e.g. 404 Model Not Found)
    CREDENTIAL = "credential"  # Issue invalidates the API key (e.g. 401 Invalid Key, 402 Billing)
    ENDPOINT = "endpoint"  # Issue invalidates the entire base URL (e.g. 503 DNS / Host unreachable)


@dataclass(frozen=True)
class BackendIdentity:
    provider: str
    model_name: str
    credential_hash: str = ""
    endpoint_url: str = ""

    @classmethod
    def create(
        cls,
        provider: str,
        model_name: str,
        api_key: Optional[str] = None,
        endpoint_url: Optional[str] = None,
    ) -> BackendIdentity:
        c_hash = ""
        if api_key:
            c_hash = hashlib.sha256(api_key.strip().encode("utf-8")).hexdigest()[:16]
        return cls(
            provider=provider.strip().lower(),
            model_name=model_name.strip(),
            credential_hash=c_hash,
            endpoint_url=sanitize_endpoint_url(endpoint_url),
        )


def scope_for_failover_reason(reason: Any) -> Optional[FailureScope]:
    """Map a FailoverReason enum/value onto a FailureScope, or None if transient."""
    val = str(getattr(reason, "value", reason) or "").strip().lower()
    if val in ("auth_permanent", "billing", "billing_exhausted", "hard_quota_exhausted"):
        return FailureScope.CREDENTIAL
    if val in ("model_not_found", "model_entitlement", "model_overloaded"):
        return FailureScope.MODEL
    if val in ("network_connection", "upstream_blocked"):
        return FailureScope.ENDPOINT
    return None


class FailoverCandidateSkipper:
    """
    Maintains a thread-safe temporal registry of failed scopes to skip futile retry candidates.
    TTL defaults to 300 seconds (5 minutes) for credential/endpoint blackouts.
    """

    def __init__(self, ttl_seconds: float = 300.0):
        self.ttl_seconds = ttl_seconds
        self._lock = threading.RLock()
        self._failed_models: Dict[str, float] = {}  # model_key -> expiry_time
        self._failed_credentials: Dict[str, float] = {}  # cred_hash -> expiry_time
        self._billing_only_credentials: set[str] = set()  # cred_hash where blackout is billing-only
        self._failed_endpoints: Dict[str, float] = {}  # endpoint_url -> expiry_time

    def _clean_expired(self) -> None:
        now = time.monotonic()
        self._failed_models = {k: v for k, v in self._failed_models.items() if v > now}
        expired_creds = [k for k, v in self._failed_credentials.items() if v <= now]
        for k in expired_creds:
            self._failed_credentials.pop(k, None)
            self._billing_only_credentials.discard(k)
        self._failed_endpoints = {k: v for k, v in self._failed_endpoints.items() if v > now}

    def record_failure(
        self,
        identity: BackendIdentity,
        scope: FailureScope,
        *,
        billing_only: bool = False,
    ) -> None:
        """Record a failure at the designated failure scope."""
        with self._lock:
            expiry = time.monotonic() + self.ttl_seconds

            if scope == FailureScope.MODEL:
                m_key = f"{identity.provider}::{identity.model_name}"
                self._failed_models[m_key] = expiry
                logger.info(f"[CandidateSkipper] Blacklisted MODEL scope: '{m_key}' for {self.ttl_seconds}s")

            elif scope == FailureScope.CREDENTIAL:
                if identity.credential_hash:
                    self._failed_credentials[identity.credential_hash] = expiry
                    if billing_only:
                        self._billing_only_credentials.add(identity.credential_hash)
                    else:
                        self._billing_only_credentials.discard(identity.credential_hash)
                    logger.warning(
                        f"[CandidateSkipper] Blacklisted CREDENTIAL scope for provider '{identity.provider}' "
                        f"(hash {identity.credential_hash}, billing_only={billing_only}) for {self.ttl_seconds}s"
                    )

            elif scope == FailureScope.ENDPOINT:
                if identity.endpoint_url:
                    self._failed_endpoints[identity.endpoint_url] = expiry
                    logger.warning(
                        f"[CandidateSkipper] Blacklisted ENDPOINT scope: '{identity.endpoint_url}' for {self.ttl_seconds}s"
                    )

    def record_success(self, identity: BackendIdentity) -> None:
        """Clear any prior failure records matched by a successful candidate."""
        with self._lock:
            m_key = f"{identity.provider}::{identity.model_name}"
            self._failed_models.pop(m_key, None)
            if identity.credential_hash:
                self._failed_credentials.pop(identity.credential_hash, None)
                self._billing_only_credentials.discard(identity.credential_hash)
            if identity.endpoint_url:
                self._failed_endpoints.pop(identity.endpoint_url, None)

    def should_skip(self, identity: BackendIdentity) -> Tuple[bool, str]:
        """
        Determine whether a failover candidate should be skipped.
        Spares `:free` models from paid-credit/billing-only credential blackouts.
        """
        with self._lock:
            self._clean_expired()

            if identity.endpoint_url and identity.endpoint_url in self._failed_endpoints:
                return True, f"Endpoint '{identity.endpoint_url}' is in temporary blackout."

            if identity.credential_hash and identity.credential_hash in self._failed_credentials:
                if identity.credential_hash in self._billing_only_credentials and is_free_candidate_model(
                    identity.model_name
                ):
                    return False, ""
                return True, f"Credential for provider '{identity.provider}' is in blackout (billing/auth failure)."

            m_key = f"{identity.provider}::{identity.model_name}"
            if m_key in self._failed_models:
                return True, f"Model '{m_key}' is in temporary blackout."

            return False, ""

    def clear(self) -> None:
        with self._lock:
            self._failed_models.clear()
            self._failed_credentials.clear()
            self._billing_only_credentials.clear()
            self._failed_endpoints.clear()
