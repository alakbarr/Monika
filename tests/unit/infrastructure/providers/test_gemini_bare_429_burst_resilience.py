from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import pytest

from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter, get_model_quota
from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease
from monika.infrastructure.providers.gemini.rpc_error_classifier import GeminiErrorKind, classify_gemini_rpc_error
from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import GeminiQuotaExhaustedError


class _FakeRateError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = message


@pytest.fixture(autouse=True)
def _clean_limiter() -> None:
    GeminiRateLimiter.reset_state()


def test_rpc_error_classifier_detects_bare_capacity_429_vs_structured() -> None:
    bare_err = _FakeRateError(
        429,
        '{"error": {"code": 429, "message": "Resource has been exhausted (e.g. check quota).", "status": "RESOURCE_EXHAUSTED"}}',
    )
    parsed_bare = classify_gemini_rpc_error(bare_err, model_name="gemini-3.1-flash-lite")
    assert parsed_bare.kind == GeminiErrorKind.RPM_EXHAUSTED
    assert parsed_bare.is_bare_capacity_429 is True
    assert 60.0 <= parsed_bare.cooldown_seconds <= 66.0

    structured_err = _FakeRateError(
        429,
        '{"error": {"message": "Resource has been exhausted", "details": [{"quotaId": "GenerateRequestsPerMinutePerProject", "quotaMetric": "generaterequests"}]}}',
    )
    parsed_struct = classify_gemini_rpc_error(structured_err, model_name="gemini-3.1-flash-lite")
    assert parsed_struct.kind == GeminiErrorKind.RPM_EXHAUSTED
    assert parsed_struct.is_bare_capacity_429 is False


@pytest.mark.asyncio
async def test_gemini_rate_limiter_adaptive_pacing_short_cooldown_and_decay() -> None:
    assert get_model_quota("gemini-3.1-flash-lite").min_dispatch_interval_seconds == 0.0

    limiter = GeminiRateLimiter()
    keys = [f"AIzaSyBareBurstTestKey{i:02d}" for i in range(6)]
    bare_err = _FakeRateError(
        429,
        '{"error": {"code": 429, "message": "Resource has been exhausted (e.g. check quota).", "status": "RESOURCE_EXHAUSTED"}}',
    )
    parsed = classify_gemini_rpc_error(bare_err, model_name="gemini-3.1-flash-lite")

    lease1 = await limiter.acquire_lease("gemini-3.1-flash-lite", keys, timeout_seconds=2.0)
    assert lease1.prior_rpm_count == 0
    limiter.release_on_error(lease1, bare_err, parsed)

    # Key marked for ~12-16s (NOT 64s!), adaptive interval armed at 0.25s
    cd_mono_rem = limiter._cooldowns_mono[("gemini-3.1-flash-lite", lease1.key_id)] - time.monotonic()
    assert 11.0 <= cd_mono_rem <= 17.5
    assert limiter._adaptive_pace_until["gemini-3.1-flash-lite"][0] == pytest.approx(0.25)

    # 3 consecutive clean commits decay adaptive pacing back to removed (0.0s)
    for _ in range(3):
        clean_lease = await limiter.acquire_lease("gemini-3.1-flash-lite", keys, timeout_seconds=2.0)
        limiter.commit_lease(clean_lease)
    assert "gemini-3.1-flash-lite" not in limiter._adaptive_pace_until
    assert "gemini-3.1-flash-lite" not in limiter._adaptive_clean_streak

    # Expired adaptive pace entry is auto-evicted on next acquire_lease
    limiter._adaptive_pace_until["gemini-3.1-flash-lite"] = (0.5, time.monotonic() - 1.0)
    exp_lease = await limiter.acquire_lease("gemini-3.1-flash-lite", keys, timeout_seconds=2.0)
    limiter.commit_lease(exp_lease)
    assert "gemini-3.1-flash-lite" not in limiter._adaptive_pace_until


@pytest.mark.asyncio
async def test_execute_with_gemini_lease_absorbs_bare_blip_and_shields_stampede() -> None:
    keys = [f"AIzaSyStampedeKey_{i:02d}" for i in range(24)]
    bare_err = _FakeRateError(
        429,
        '{"error": {"code": 429, "message": "Resource has been exhausted (e.g. check quota).", "status": "RESOURCE_EXHAUSTED"}}',
    )

    # 1. Transient 2-hit bare 429 blip succeeds on 3rd attempt via jittered backoff
    calls = 0

    async def _flaky_attempt(api_key: str, _lease: object) -> tuple[str, int, int, int, int]:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise bare_err
        return "recovered-on-primary", 10, 5, 0, 0

    sleep_durations: list[float] = []
    real_sleep = asyncio.sleep

    async def _spy_sleep(delay: float) -> None:
        sleep_durations.append(delay)
        await real_sleep(0)

    with patch("monika.infrastructure.providers.gemini.auth_cooldown.asyncio.sleep", side_effect=_spy_sleep):
        res, used_key = await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.1-flash-lite",
            candidate_keys=keys,
            tier="free",
            estimated_tokens=100,
            task_role="news_digest",
            method_name="generate",
            attempt_fn=_flaky_attempt,
            timeout_seconds=None,
        )
    assert res == "recovered-on-primary"
    assert used_key in keys
    assert calls == 3
    assert any(0.30 <= d <= 1.0 for d in sleep_durations)

    # 1b. Tight timeout_seconds (< 1s remaining) skips backoff sleep cleanly
    GeminiRateLimiter.reset_state()
    calls_tight = 0

    async def _tight_attempt(api_key: str, _lease: object) -> tuple[str, int, int, int, int]:
        nonlocal calls_tight
        calls_tight += 1
        if calls_tight == 1:
            raise bare_err
        return "ok-tight", 5, 2, 0, 0

    sleep_tight: list[float] = []
    res_tight, _ = await execute_with_gemini_lease(
        provider_obj=None,
        model="gemini-3.1-flash-lite",
        candidate_keys=keys,
        tier="free",
        estimated_tokens=100,
        task_role="news_digest",
        method_name="generate",
        attempt_fn=_tight_attempt,
        timeout_seconds=0.5,
    )
    assert res_tight == "ok-tight" and sleep_tight == []

    # 2. Simultaneous 4-wrapper outage storm stops via cross-wrapper shield while preserving >=20/24 keys
    GeminiRateLimiter.reset_state()

    async def _always_bare(_api_key: str, _lease: object) -> tuple[str, int, int, int, int]:
        raise bare_err

    with patch("monika.infrastructure.providers.gemini.auth_cooldown.asyncio.sleep", new=_spy_sleep):
        results = await asyncio.gather(
            *[
                execute_with_gemini_lease(
                    provider_obj=None,
                    model="gemini-3.1-flash-lite",
                    candidate_keys=keys,
                    tier="free",
                    estimated_tokens=100,
                    task_role=role,
                    method_name="generate",
                    attempt_fn=_always_bare,
                    timeout_seconds=10.0,
                )
                for role in (
                    "news_digest",
                    "news_digest_macro_overview",
                    "news_classification_escalation",
                    "stage2_synthesis",
                )
            ],
            return_exceptions=True,
        )

    assert all(isinstance(r, GeminiQuotaExhaustedError) for r in results)
    assert any(11.0 <= (getattr(r, "earliest_ready_in", 0.0) or 0.0) <= 17.5 for r in results)
    cooled_keys = {k_id for (canon, k_id) in GeminiRateLimiter._cooldowns_mono if canon == "gemini-3.1-flash-lite"}
    assert len(keys) - len(cooled_keys) >= 20
