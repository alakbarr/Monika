# ==============================================================================
# File: infrastructure/providers/circuit_breaker.py
# ==============================================================================

"""
Provider Circuit Breaker & Endpoint Blackhole Cache.
Prevents cascade failures across AI providers and local endpoint timeouts.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Dict, Optional

logger = logging.getLogger(__name__)

# Memoized routes that reject native response_format / json_schema
_UNSUPPORTED_SCHEMA_ROUTES: set[tuple[str, str]] = set()

# Trading hot-path roles requiring zero-downtime eager failover
HOT_PATH_ROLES: set[str] = {
    "debate",
    "debate_judge",
    "debate_bull",
    "debate_bear",
    "bull_debater",
    "bear_debater",
    "bull_analyst",
    "bear_analyst",
    "macro_bull",
    "macro_bear",
    "macro_judge",
    "judge",
    "investment_judge",
    "portfolio_synthesis",
    "risk_gate",
    "risk_gate_aggressive",
    "risk_gate_conservative",
    "risk_gate_neutral",
    "aggressive_risk",
    "conservative_risk",
    "neutral_risk",
    "pre_commit_gate",
    "execution_verifier",
    "position_guardian",
    "decision_position_guard",
    "decision_trigger_validator",
    "trailing_stop",
    "trigger_evaluator",
    "reactive_graph",
    "alpha_synthesis",
    "signal_arbitrator",
}

# Isolated priority lane for Quant Cognitive Audit (Track 1 / Track 2).
# Never shares circuit-breaker keys with PositionGuardian or general AI debate roles.
QUANT_PRIORITY_ROLES: frozenset[str] = frozenset(
    {
        "track1_quant_audit",
        "track2_zoma_visual",
        "quant_audit",
        "quant_cognitive_audit",
        "cognitive_strategy_audit",
        "pattern_context_verifier",
    }
)
_QUANT_TRACK1_ROLES: frozenset[str] = frozenset({"track1_quant_audit", "quant_audit"})
_POSITION_GUARDIAN_ROLES: frozenset[str] = frozenset({"position_guardian", "decision_position_guard"})
QUANT_TRACK1_DEADLINE_SECONDS: float = 12.0
QUANT_TRACK2_DEADLINE_SECONDS: float = 25.0


def resolve_circuit_lane(task_role: Optional[str] = None, *, lane: Optional[str] = None) -> str:
    """Resolve isolated circuit-breaker namespace for a task role or explicit lane."""
    explicit = (lane or "").strip().lower()
    if explicit:
        return explicit
    role_clean = (task_role or "").strip().lower()
    if role_clean in QUANT_PRIORITY_ROLES:
        return "quant_priority"
    if role_clean in _POSITION_GUARDIAN_ROLES:
        return "position_guardian"
    return "default"


def get_quant_deadline_seconds(task_role: Optional[str]) -> Optional[float]:
    """Return tight per-track deadline for Quant Cognitive Audit roles (<=12s Track 1 / <=25s Track 2)."""
    role_clean = (task_role or "").strip().lower()
    if role_clean not in QUANT_PRIORITY_ROLES:
        return None
    if role_clean in _QUANT_TRACK1_ROLES:
        return QUANT_TRACK1_DEADLINE_SECONDS
    return QUANT_TRACK2_DEADLINE_SECONDS


class ProviderCircuitBreaker:
    """
    Tracks consecutive 5xx/timeouts and permanent entitlement errors across providers.
    States: CLOSED (normal), OPEN (cooldown after 3 failures), HALF_OPEN (1 canary probe).
    Thread-safe and prevents HALF_OPEN thundering herds.
    """

    _lock: threading.RLock = threading.RLock()
    _states: dict[str, str] = {}
    _consecutive_failures: dict[str, int] = {}
    _open_until: dict[str, float] = {}
    _half_open_in_flight: set[str] = set()
    _blacklisted_models: dict[tuple[str, str], float] = {}
    _blacklist_reasons: dict[tuple[str, str], str] = {}

    FAILURE_THRESHOLD: int = 3
    COOLDOWN_SECONDS: float = 60.0

    @classmethod
    def _check_circuit_key(cls, key: str, label: str, now: float) -> bool:
        state = cls._states.get(key, "CLOSED")
        if state == "OPEN":
            if now >= cls._open_until.get(key, 0.0):
                cls._states[key] = "HALF_OPEN"
                cls._half_open_in_flight.add(key)
                logger.info(f"[CircuitBreaker] {label} '{key}' transitioning OPEN -> HALF_OPEN (canary probe allowed)")
                return True
            return False
        if state == "HALF_OPEN":
            if key in cls._half_open_in_flight:
                return False
            cls._half_open_in_flight.add(key)
            return True
        return True

    @classmethod
    def _scope_provider(cls, provider: str, lane: Optional[str], task_role: Optional[str]) -> str:
        eff_lane = resolve_circuit_lane(task_role=task_role, lane=lane)
        return provider if eff_lane == "default" else f"{eff_lane}::{provider}"

    @classmethod
    def is_provider_available(
        cls,
        provider: str,
        model: Optional[str] = None,
        *,
        lane: Optional[str] = None,
        task_role: Optional[str] = None,
    ) -> bool:
        scoped_provider = cls._scope_provider(provider, lane, task_role)
        with cls._lock:
            now = time.time()
            if not cls._check_circuit_key(scoped_provider, "Provider", now):
                return False
            if model:
                key = f"{scoped_provider}:{model}"
                if not cls._check_circuit_key(key, "Model", now):
                    return False
            return True

    @classmethod
    def record_provider_success(
        cls,
        provider: str,
        model: Optional[str] = None,
        *,
        lane: Optional[str] = None,
        task_role: Optional[str] = None,
    ) -> None:
        scoped_provider = cls._scope_provider(provider, lane, task_role)
        with cls._lock:
            if cls._consecutive_failures.get(scoped_provider, 0) > 0 or cls._states.get(scoped_provider) != "CLOSED":
                logger.info(f"[CircuitBreaker] Provider '{scoped_provider}' healthy. Circuit CLOSED.")
            cls._consecutive_failures[scoped_provider] = 0
            cls._states[scoped_provider] = "CLOSED"
            cls._open_until.pop(scoped_provider, None)
            cls._half_open_in_flight.discard(scoped_provider)

            if model:
                key = f"{scoped_provider}:{model}"
                if cls._consecutive_failures.get(key, 0) > 0 or cls._states.get(key) != "CLOSED":
                    logger.info(f"[CircuitBreaker] Model '{key}' healthy. Circuit CLOSED.")
                cls._consecutive_failures[key] = 0
                cls._states[key] = "CLOSED"
                cls._open_until.pop(key, None)
                cls._half_open_in_flight.discard(key)

    @classmethod
    def record_provider_failure(
        cls,
        provider: str,
        is_server_or_timeout: bool = True,
        reason: str = "",
        model: Optional[str] = None,
        *,
        lane: Optional[str] = None,
        task_role: Optional[str] = None,
    ) -> None:
        scoped_provider = cls._scope_provider(provider, lane, task_role)
        with cls._lock:
            target_key = f"{scoped_provider}:{model}" if model else scoped_provider
            label = "Model" if model else "Provider"
            was_half_open = cls._states.get(target_key) == "HALF_OPEN"
            cls._half_open_in_flight.discard(target_key)

            if is_server_or_timeout:
                cnt = cls._consecutive_failures.get(target_key, 0) + 1
                cls._consecutive_failures[target_key] = cnt
                if was_half_open or cnt >= cls.FAILURE_THRESHOLD:
                    cls._states[target_key] = "OPEN"
                    cls._open_until[target_key] = time.time() + cls.COOLDOWN_SECONDS
                    logger.warning(
                        f"[CircuitBreaker] {label} '{target_key}' circuit OPEN "
                        f"({cnt} consecutive server/timeout errors). "
                        f"Cooldown for {cls.COOLDOWN_SECONDS:.0f}s. Reason: {reason}"
                    )

    @classmethod
    def blacklist_model(
        cls,
        provider: str,
        model: str,
        reason: str,
        duration: float = 1800.0,
        *,
        lane: Optional[str] = None,
        task_role: Optional[str] = None,
    ) -> None:
        scoped_provider = cls._scope_provider(provider, lane, task_role)
        with cls._lock:
            key = (scoped_provider, model)
            cls._blacklisted_models[key] = time.time() + duration
            cls._blacklist_reasons[key] = reason
            logger.warning(
                f"[CapabilityBlacklist] Blacklisting model '{model}' ({scoped_provider}) for {duration:.0f}s. Reason: {reason}"
            )

    @classmethod
    def is_model_blacklisted(
        cls,
        provider: str,
        model: str,
        *,
        lane: Optional[str] = None,
        task_role: Optional[str] = None,
    ) -> bool:
        scoped_provider = cls._scope_provider(provider, lane, task_role)
        with cls._lock:
            key = (scoped_provider, model)
            if key in cls._blacklisted_models:
                if time.time() < cls._blacklisted_models[key]:
                    return True
                cls._blacklisted_models.pop(key, None)
                cls._blacklist_reasons.pop(key, None)
            return False

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._states.clear()
            cls._consecutive_failures.clear()
            cls._open_until.clear()
            cls._half_open_in_flight.clear()
            cls._blacklisted_models.clear()
            cls._blacklist_reasons.clear()


class EndpointBlackhole:
    """
    30-second blackhole cache for unresponsive local models (Ollama/vLLM) or hanging endpoints.
    Enables sub-100ms instant failover on subsequent turns without waiting for full network timeouts.
    """

    _lock: threading.RLock = threading.RLock()
    _blackhole: Dict[str, float] = {}

    @classmethod
    def is_blackholed(cls, endpoint_or_model: str) -> bool:
        with cls._lock:
            expire_at = cls._blackhole.get(endpoint_or_model)
            if expire_at:
                if time.time() < expire_at:
                    return True
                cls._blackhole.pop(endpoint_or_model, None)
            return False

    @classmethod
    def blackhole_endpoint(cls, endpoint_or_model: str, ttl_seconds: float = 30.0) -> None:
        with cls._lock:
            cls._blackhole[endpoint_or_model] = time.time() + ttl_seconds
            logger.warning(
                f"[EndpointBlackhole] Blackholing '{endpoint_or_model}' for {ttl_seconds:.0f}s due to connection failure."
            )

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._blackhole.clear()
