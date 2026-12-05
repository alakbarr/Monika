# ==============================================================================
# File: infrastructure/adapters/runtime_introspection_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for RuntimeIntrospectionPort."""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from monika.core.security.log_redactor import redact_sensitive_text
from monika.domain.ports.runtime_introspection_port import RuntimeIntrospectionPort
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.providers.circuit_breaker import ProviderCircuitBreaker


class InfrastructureRuntimeIntrospectionAdapter(RuntimeIntrospectionPort):
    """Collects thread-safe live provider cooldowns, blacklists, and rate-limiter snapshots."""

    def get_provider_cooldowns_and_quotas(
        self,
        *,
        settings: Optional[Mapping[str, object]] = None,
    ) -> dict[str, object]:
        now_wall = time.time()
        now_mono = time.monotonic()

        circuits: list[dict[str, Any]] = []
        blacklisted: list[dict[str, Any]] = []
        with ProviderCircuitBreaker._lock:
            for key, state in sorted(ProviderCircuitBreaker._states.items()):
                failures = int(ProviderCircuitBreaker._consecutive_failures.get(key, 0))
                open_until = float(ProviderCircuitBreaker._open_until.get(key, 0.0))
                remaining_s = round(max(0.0, open_until - now_wall), 1)
                if state != "CLOSED" or failures > 0:
                    circuits.append(
                        {
                            "target": key,
                            "state": state,
                            "consecutive_failures": failures,
                            "cooldown_remaining_seconds": remaining_s,
                        }
                    )
            for (prov, model), until_ts in sorted(ProviderCircuitBreaker._blacklisted_models.items()):
                if until_ts > now_wall:
                    reason = ProviderCircuitBreaker._blacklist_reasons.get((prov, model), "")
                    blacklisted.append(
                        {
                            "provider": prov,
                            "model": model,
                            "remaining_seconds": round(until_ts - now_wall, 1),
                            "reason": redact_sensitive_text(str(reason)),
                        }
                    )

        gemini_cooldowns: list[dict[str, Any]] = []
        gemini_daily_counts: dict[str, dict[str, Any]] = {}
        with GeminiRateLimiter._STATE_LOCK:
            for kt, until_mono in GeminiRateLimiter._cooldowns_mono.items():
                if until_mono > now_mono:
                    raw_reason = GeminiRateLimiter._cooldown_reasons.get(kt, "")
                    gemini_cooldowns.append(
                        {
                            "key": str(kt[0]) if isinstance(kt, tuple) and kt else str(kt),
                            "key_hash": str(kt[1]) if isinstance(kt, tuple) and len(kt) > 1 else "default",
                            "cooldown_remaining_seconds": round(until_mono - now_mono, 1),
                            "reason": redact_sensitive_text(str(raw_reason)),
                        }
                    )
            for kt, usage in GeminiRateLimiter._daily_counts.items():
                if not isinstance(usage, dict):
                    continue
                model_key = str(kt[0]) if isinstance(kt, tuple) and kt else str(kt)
                slot = gemini_daily_counts.setdefault(model_key, {"date": usage.get("date"), "requests": 0, "keys": 0})
                slot["requests"] = int(slot["requests"]) + int(usage.get("count", 0) or 0)
                slot["keys"] = int(slot["keys"]) + 1

        return {
            "provider_circuits": circuits,
            "blacklisted_models": blacklisted,
            "gemini_cooldowns": gemini_cooldowns,
            "gemini_daily_counts": gemini_daily_counts,
        }


__all__ = ["InfrastructureRuntimeIntrospectionAdapter"]
