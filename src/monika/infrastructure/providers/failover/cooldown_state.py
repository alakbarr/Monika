"""Budget gating, cooldown state, candidate selection, and API key rotation helpers."""

from __future__ import annotations

import copy
import logging
import sys
from typing import Any, Optional

from monika.infrastructure.providers.circuit_breaker import (
    HOT_PATH_ROLES,
    QUANT_PRIORITY_ROLES,
    get_quant_deadline_seconds,
)

logger = logging.getLogger("TradingAgent.LLMFactory")

_KEYLESS_OR_SESSION_PROVIDERS = frozenset({"antigravity", "claude_agent", "codex", "opencode", "ollama"})
_SENTINEL_API_KEYS = frozenset({"antigravity_local_token", "ollama_no_key", "local", "dummy", "placeholder"})


class _FallbackLoggerProxy(logging.Logger):
    def __init__(self) -> None:
        super().__init__("TradingAgent.LLMFactory")

    def __getattribute__(self, name: str) -> Any:
        if name in ("__init__", "__class__"):
            return super().__getattribute__(name)
        mod = sys.modules.get("monika.infrastructure.providers.llm_factory")
        if mod is not None and hasattr(mod, "logger"):
            return getattr(mod.logger, name)
        return super().__getattribute__(name)


proxy_logger: logging.Logger = _FallbackLoggerProxy()


def _safe_clone(val: Any) -> Any:
    """Deepcopy serializable data (like messages/tools) while skipping unpicklable objects (like AsyncSession)."""
    if val is None or isinstance(val, (int, float, str, bool, bytes)):
        return val
    type_name = type(val).__name__
    if any(
        unpicklable in type_name
        for unpicklable in ("Session", "Connection", "Engine", "Client", "Socket", "Loop", "Task")
    ):
        return val
    if isinstance(val, list):
        return [_safe_clone(x) for x in val]
    if isinstance(val, dict):
        return {k: _safe_clone(v) for k, v in val.items()}
    if isinstance(val, set):
        return set(val)
    if isinstance(val, tuple):
        return tuple(_safe_clone(x) for x in val)
    try:
        return copy.deepcopy(val)
    except Exception:
        return val


def is_quant_audit_role(task_role: str | None) -> bool:
    """Return True when task_role belongs to the isolated Quant Cognitive Audit lane."""
    return (task_role or "").strip().lower() in QUANT_PRIORITY_ROLES


def resolve_budget_bucket(task_role: str, subsystem: Optional[str] = None) -> str:
    try:
        from monika.infrastructure.database._cost_tracker_buckets import resolve_bucket_for_usage

        return resolve_bucket_for_usage(task_role=task_role, subsystem=subsystem)
    except Exception:
        return "quant_audit" if is_quant_audit_role(task_role) else "trading"


def is_budget_paused_now(bypass_budget: bool, bucket: str = "trading") -> bool:
    if bypass_budget:
        return False
    try:
        from monika.infrastructure.database.cost_tracker import CostTracker

        try:
            return bool(CostTracker.is_budget_paused_cached(bucket))
        except TypeError:
            return bool(CostTracker.is_budget_paused_cached())
    except Exception as e:
        proxy_logger.warning(f"[CircuitBreaker] Cached budget check failed closed ({bucket}): {e}")
        return True


def compute_per_model_timeout(
    task_role: str,
    role_config: Optional[dict],
    method_name: str,
    explicit_timeout: Any,
) -> float:
    if explicit_timeout is not None:
        return float(explicit_timeout)
    cfg_pm_timeout = (role_config or {}).get("per_model_timeout_seconds")
    if cfg_pm_timeout is not None:
        return float(cfg_pm_timeout)
    quant_deadline = get_quant_deadline_seconds(task_role)
    if quant_deadline is not None:
        return quant_deadline
    if method_name in ["run_agent", "run_agent_from_messages"]:
        max_turns = float((role_config or {}).get("max_tool_turns") or 15)
        return max(300.0, max_turns * 45.0)
    if task_role in HOT_PATH_ROLES:
        max_turns = float((role_config or {}).get("max_tool_turns") or 3)
        return max(180.0, max_turns * 45.0)
    return 360.0


def try_rotate_api_key(
    task_role: str,
    client: Any,
    slot_name: str,
    model: str,
    provider: str,
    exc: Exception,
    is_hot_path: bool,
) -> bool:
    try:
        from monika.core.config.antigravity_spec import base_provider_name, is_antigravity_provider
        from monika.infrastructure.credentials.credential_pool import CredentialPool
        from monika.infrastructure.providers.base_provider import extract_retry_after

        cred_pool = CredentialPool.get_instance()
        curr_key = getattr(client, "api_key", None) or getattr(client, "_api_key", None)
        prov_l = provider.lower()
        if prov_l == "gemini":
            return False
        if (
            prov_l in _KEYLESS_OR_SESSION_PROVIDERS
            or is_antigravity_provider(prov_l)
            or (curr_key in _SENTINEL_API_KEYS)
        ):
            if base_provider_name(prov_l) != "antigravity" or "antigravity_bridge" not in str(exc).lower():
                pre_retry_delay = extract_retry_after(exc)
                cred_pool.mark_model_rate_limited(provider, model, cooldown_seconds=pre_retry_delay or 60.0)
            return False

        if curr_key:
            pre_retry_delay = extract_retry_after(exc)
            cred_pool.report_rate_limit(provider, curr_key, model=model, retry_after=pre_retry_delay)
        next_key = cred_pool.get_key(provider, model=model, is_hot_path=is_hot_path)
        if next_key and next_key != curr_key:
            proxy_logger.info(
                f"[{task_role}] In-flight key rotation for {provider} on {slot_name}. Retrying immediately."
            )
            if hasattr(client, "set_api_key") and callable(client.set_api_key):
                client.set_api_key(next_key)
            else:
                if hasattr(client, "api_key"):
                    setattr(client, "api_key", next_key)
                if hasattr(client, "_api_key"):
                    setattr(client, "_api_key", next_key)
                underlying = getattr(client, "client", None)
                if underlying is not None and hasattr(underlying, "api_key"):
                    setattr(underlying, "api_key", next_key)
            return True
    except Exception as pool_err:
        proxy_logger.debug(f"Credential pool rotation pass-through: {pool_err}")
    return False


__all__ = [
    "_FallbackLoggerProxy",
    "_KEYLESS_OR_SESSION_PROVIDERS",
    "_SENTINEL_API_KEYS",
    "_safe_clone",
    "compute_per_model_timeout",
    "is_budget_paused_now",
    "proxy_logger",
    "resolve_budget_bucket",
    "try_rotate_api_key",
]
