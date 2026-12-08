"""Comprehensive tests for Gemini Decision 1 QPS_BURST prevention, active gating, and failover."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError
from typesafe_sdk import ChoiceAnswer, NoulAnswer
from typesafe_sdk._core.response_types import Usage

from monika.core.config._schemas_platform import NewsClassificationConfig
from monika.core.primitives._decision_batch import (
    _is_fatal_rate_limit_error,
    classify_news_batch_with_decision_model,
)
from monika.core.primitives.decision_primitives import DecisionResponse
from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import (
    GeminiQuotaExhaustedError,
    configure_from_settings,
    get_model_quota,
)
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError
from monika.infrastructure.providers.base.call_prep import extract_retry_after
from monika.infrastructure.providers.failover.slot_runner import handle_slot_exception
from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper
from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease
from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error


def _make_item(idx: int, title: str, summary: str = "Market update", mins_ago: int = 5) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=1000 + idx,
        source="Reuters",
        title=title,
        summary=summary,
        fetched_at=now - timedelta(minutes=mins_ago),
    )


def _ok_answers_for_prefix(prefix: str = "", impact: str = "HIGH", conf: float = 0.90) -> dict[str, Any]:
    return {
        f"{prefix}impact": ChoiceAnswer(choice=impact, confidence=conf, probabilities={impact: conf}),
        f"{prefix}surprise_magnitude": ChoiceAnswer(choice="none", confidence=0.85, probabilities={"none": 0.85}),
        f"{prefix}cb_stance": ChoiceAnswer(choice="none", confidence=0.80, probabilities={"none": 0.80}),
        f"{prefix}inflation_impact": ChoiceAnswer(choice="none", confidence=0.80, probabilities={"none": 0.80}),
        f"{prefix}is_fresh_catalyst": NoulAnswer(noul=0.1),
        f"{prefix}is_deescalation": NoulAnswer(noul=0.1),
        f"{prefix}is_risk_off": NoulAnswer(noul=0.1),
        f"{prefix}is_risk_on": NoulAnswer(noul=0.1),
        f"{prefix}is_geopolitical_risk": NoulAnswer(noul=0.1),
        f"{prefix}key_asset_classes": ChoiceAnswer(choice="forex", confidence=0.85, probabilities={"forex": 0.85}),
    }


def test_news_classification_config_qps_fields_and_bounds() -> None:
    cfg = NewsClassificationConfig.model_validate({})
    assert cfg.decision_max_concurrency == 4
    assert cfg.decision_pacing_seconds == pytest.approx(0.75)
    assert cfg.decision_multi_item_batch is True
    assert cfg.decision_multi_item_chunk_size == 12

    custom = NewsClassificationConfig.model_validate(
        {
            "decision_max_concurrency": 2,
            "decision_pacing_seconds": 1.25,
            "decision_multi_item_batch": False,
            "decision_multi_item_chunk_size": 8,
        }
    )
    assert custom.decision_pacing_seconds == pytest.approx(1.25)
    assert custom.decision_multi_item_batch is False
    assert custom.decision_multi_item_chunk_size == 8

    with pytest.raises(ValidationError):
        NewsClassificationConfig.model_validate({"decision_multi_item_chunk_size": 0})
    with pytest.raises(ValidationError):
        NewsClassificationConfig.model_validate({"decision_pacing_seconds": -0.1})


def test_gemini_quota_catalog_min_dispatch_interval_validation() -> None:
    GeminiRateLimiter.reset_state()
    configure_from_settings(
        {
            "llm": {
                "model_catalog": {
                    "gemini-decision-1": {
                        "provider": "gemini",
                        "rate_limits": {
                            "rpm": 200,
                            "tpm": 50000,
                            "rpd": 10000,
                            "min_dispatch_interval_seconds": 0.5,
                        },
                    },
                    "gemini-3.5-flash-lite": {
                        "provider": "gemini",
                        "rate_limits": {"min_dispatch_interval_seconds": True},  # bool rejected
                    },
                    "gemini-3.1-flash-lite": {
                        "provider": "gemini",
                        "rate_limits": {"min_dispatch_interval_seconds": float("nan")},  # non-finite rejected
                    },
                }
            }
        }
    )
    q_dec = get_model_quota("gemini-decision-1")
    assert q_dec.min_dispatch_interval_seconds == pytest.approx(0.5)
    assert get_model_quota("gemini-3.5-flash-lite").min_dispatch_interval_seconds == 0.0
    assert get_model_quota("gemini-3.1-flash-lite").min_dispatch_interval_seconds == 0.0
    GeminiRateLimiter.reset_state()


def test_extract_retry_after_google_rpc_and_adversarial_inputs() -> None:
    rpc_30 = json.dumps(
        {
            "error": {
                "code": 429,
                "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "30s"}],
            }
        }
    )
    rpc_90 = json.dumps(
        {
            "error": {
                "code": 429,
                "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "1m30s"}],
            }
        }
    )
    rpc_empty = json.dumps(
        {
            "error": {
                "code": 429,
                "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": ""}],
            }
        }
    )
    assert extract_retry_after(RateLimitError("HTTP 429", body=rpc_30)) == pytest.approx(30.0)
    assert extract_retry_after(RateLimitError("HTTP 429", body=rpc_90)) == pytest.approx(90.0)
    assert extract_retry_after(RateLimitError("HTTP 429", body=rpc_empty)) is None
    assert (
        extract_retry_after(
            RateLimitError(
                "HTTP 429",
                body=json.dumps({"error": {"details": [{"retryDelay": "0s"}]}}),
            )
        )
        is None
    )
    assert extract_retry_after(RateLimitError("HTTP 429", retry_after=12.5)) == pytest.approx(12.5)
    assert extract_retry_after(SimpleNamespace(retry_after=True, body=None)) is None
    assert extract_retry_after(SimpleNamespace(retry_after=float("nan"), body=None)) is None


@pytest.mark.asyncio
async def test_rate_limiter_qps_gate_min_interval_fair_rpd_and_preemption() -> None:
    GeminiRateLimiter.reset_state()
    limiter = GeminiRateLimiter()
    keys = [f"AIzaKey{i:02d}" for i in range(4)]

    # 1. Fair 1% RPD bucket: keys with 4 vs 5 out of 10,000 rotate evenly instead of pinning key 0!
    for idx, k in enumerate(keys):
        kid = limiter._resolve_key_id(k)
        limiter._daily_counts[("gemini-decision-1", kid)] = {"date": "2099-01-01", "count": 4 if idx == 0 else 5}
    with patch("monika.infrastructure.llm.rate_limiting.gemini_rate_limiter.get_today_pt", return_value="2099-01-01"):
        picked: list[str] = []
        for _ in range(4):
            lease = await limiter.acquire_lease("gemini-decision-1", keys, estimated_tokens=100)
            picked.append(lease.api_key)
            limiter.commit_lease(lease, actual_input_tokens=100)
        assert set(picked) == set(keys)

    # 2. Expired _model_qps_until entry is cleaned up automatically
    GeminiRateLimiter._model_qps_until["gemini-decision-1"] = time.monotonic() - 1.0
    lease_clean = await limiter.acquire_lease("gemini-decision-1", keys, estimated_tokens=100)
    assert "gemini-decision-1" not in GeminiRateLimiter._model_qps_until
    limiter.commit_lease(lease_clean, actual_input_tokens=100)

    # 3. Short _model_qps_until (<= 5s) waits atomically when budget allows
    GeminiRateLimiter._model_qps_until["gemini-decision-1"] = time.monotonic() + 0.08
    t0 = time.monotonic()
    lease_short = await limiter.acquire_lease("gemini-decision-1", keys, estimated_tokens=100, timeout_seconds=10.0)
    assert (time.monotonic() - t0) >= 0.05
    limiter.commit_lease(lease_short, actual_input_tokens=100)

    # 4. Cross-role min_dispatch_interval_seconds spacing + budget exhaustion
    configure_from_settings(
        {
            "llm": {
                "model_catalog": {
                    "gemini-decision-1": {"provider": "gemini", "rate_limits": {"min_dispatch_interval_seconds": 0.08}}
                }
            }
        }
    )
    l_p1 = await limiter.acquire_lease("gemini-decision-1", keys, estimated_tokens=100, timeout_seconds=10.0)
    limiter.commit_lease(l_p1, actual_input_tokens=100)
    # Tight budget fails fast on pace_wait
    with pytest.raises(GeminiQuotaExhaustedError) as exc_pace:
        await limiter.acquire_lease("gemini-decision-1", keys, estimated_tokens=100, timeout_seconds=0.01)
    assert exc_pace.value.exhaustion_reason == "qps_pacing"

    # Adequate budget waits for min_dispatch_interval_seconds cleanly
    l_p2 = await limiter.acquire_lease("gemini-decision-1", keys, estimated_tokens=100, timeout_seconds=5.0)
    limiter.commit_lease(l_p2, actual_input_tokens=100)

    # 5. Disjoint exclude_keys: P0 excluded k_a while k_b cools briefly (0.5s < budget 1.5s) -> P2 acquires k_a immediately!
    GeminiRateLimiter.reset_state()
    limiter2 = GeminiRateLimiter()
    k2 = ["k_a", "k_b"]
    kid_b = limiter2._resolve_key_id("k_b")
    GeminiRateLimiter._cooldowns_mono[("gemini-decision-1", kid_b)] = time.monotonic() + 0.5
    p0_task = asyncio.create_task(
        limiter2.acquire_lease(
            "gemini-decision-1",
            k2,
            exclude_keys={"k_a"},
            task_role="position_guardian",
            max_wait_seconds=1.5,
        )
    )
    await asyncio.sleep(0.03)
    p2_lease = await asyncio.wait_for(
        limiter2.acquire_lease("gemini-decision-1", k2, task_role="news_classification", max_wait_seconds=1.0),
        timeout=0.3,
    )
    assert p2_lease.api_key == "k_a"
    limiter2.commit_lease(p2_lease, actual_input_tokens=50)
    p0_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await p0_task

    # 6. Strictly higher priority P0 in waiter queue preempts P2 when key becomes ready
    GeminiRateLimiter.reset_state()
    configure_from_settings(
        {
            "llm": {
                "model_catalog": {
                    "gemini-decision-1": {
                        "provider": "gemini",
                        "rate_limits": {"max_concurrent_per_key": 1, "min_dispatch_interval_seconds": 0.0},
                    }
                }
            }
        }
    )
    limiter3 = GeminiRateLimiter()
    held = await limiter3.acquire_lease("gemini-decision-1", [keys[0]], estimated_tokens=100)
    order: list[str] = []

    async def _paced_worker(name: str, role: str, est_tok: int) -> None:
        ls = await limiter3.acquire_lease(
            "gemini-decision-1", [keys[0]], estimated_tokens=est_tok, task_role=role, max_wait_seconds=3.0
        )
        order.append(name)
        limiter3.commit_lease(ls, actual_input_tokens=est_tok)

    # P0 enters waiter queue first; P2 enters while P0's event is cleared/after commit so P2 hits strictly_higher
    t_p0 = asyncio.create_task(_paced_worker("p0_large", "position_guardian", 4000))
    await asyncio.sleep(0.02)
    t_p2 = asyncio.create_task(_paced_worker("p2_small", "news_classification", 200))
    await asyncio.sleep(0.02)
    limiter3.commit_lease(held, actual_input_tokens=100)
    await asyncio.gather(t_p0, t_p2)
    assert order == ["p0_large", "p2_small"]

    # Also cover strictly_higher waking a P0 whose event is NOT yet set when P2 checks ready_candidates
    GeminiRateLimiter.reset_state()
    limiter3b = GeminiRateLimiter()
    from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import _QueueWaiter

    kid_0 = limiter3b._resolve_key_id(keys[0])
    w_already_set = _QueueWaiter(
        priority=0,
        seq=0,
        est_tokens=100,
        event=asyncio.Event(),
        loop=asyncio.get_running_loop(),
        key_ids=frozenset({kid_0}),
    )
    w_already_set.event.set()
    w_unwoken = _QueueWaiter(
        priority=0,
        seq=1,
        est_tokens=100,
        event=asyncio.Event(),
        loop=asyncio.get_running_loop(),
        key_ids=frozenset({kid_0}),
    )
    GeminiRateLimiter._waiters["gemini-decision-1"].extend([w_already_set, w_unwoken])
    t_p2b = asyncio.create_task(
        limiter3b.acquire_lease(
            "gemini-decision-1", [keys[0]], estimated_tokens=100, task_role="news_classification", max_wait_seconds=0.15
        )
    )
    await asyncio.sleep(0.02)
    assert w_unwoken.event.is_set()
    w_already_set.cancelled = True
    w_unwoken.cancelled = True
    lease_3b = await t_p2b
    limiter3b.commit_lease(lease_3b, actual_input_tokens=100)

    # 7. remaining_budget <= 0 when strictly_higher blocks -> raises GeminiQuotaExhaustedError
    GeminiRateLimiter.reset_state()
    limiter4 = GeminiRateLimiter()
    w_p0 = _QueueWaiter(
        priority=0,
        seq=1,
        est_tokens=100,
        event=asyncio.Event(),
        loop=asyncio.get_running_loop(),
        key_ids=frozenset({kid_0}),
    )
    GeminiRateLimiter._waiters["gemini-decision-1"].append(w_p0)
    with pytest.raises(GeminiQuotaExhaustedError):
        await limiter4.acquire_lease(
            "gemini-decision-1",
            [keys[0]],
            estimated_tokens=100,
            task_role="news_classification",
            max_wait_seconds=0.0,
        )

    # 8. Multi-lease TPM eviction loop (82->79) and unbreakable >effective_tpm loop exhaustion (79->84)
    GeminiRateLimiter.reset_state()
    limiter5 = GeminiRateLimiter()
    l_t1 = await limiter5.acquire_lease("gemini-decision-1", [keys[0]], estimated_tokens=20_000)
    limiter5.commit_lease(l_t1, actual_input_tokens=20_000)
    l_t2 = await limiter5.acquire_lease("gemini-decision-1", [keys[0]], estimated_tokens=20_000)
    limiter5.commit_lease(l_t2, actual_input_tokens=20_000)
    with pytest.raises(GeminiQuotaExhaustedError):
        await limiter5.acquire_lease("gemini-decision-1", [keys[0]], estimated_tokens=15_000, max_wait_seconds=0.01)
    with pytest.raises(GeminiQuotaExhaustedError):
        await limiter5.acquire_lease("gemini-decision-1", [keys[0]], estimated_tokens=48_000, max_wait_seconds=0.01)
    GeminiRateLimiter.reset_state()


@pytest.mark.asyncio
async def test_slot_runner_transient_rate_limit_jitter_and_long_retry_failover() -> None:
    wrapper = MagicMock()
    wrapper.task_role = "news_classification"
    wrapper.fallbacks = ["opencode/jev-1.13-free"]
    wrapper._slot_cooldowns = {}
    wrapper._slot_backoff_count = {}
    wrapper._slot_cooldown_reasons = {}
    wrapper._candidate_skipper = MagicMock()
    client = MagicMock()

    # >25s Retry-After fails over immediately instead of stalling inline
    exc_30 = RateLimitError(
        "429 requests per minute",
        body='{"error":{"details":[{"@type":"type.googleapis.com/google.rpc.RetryInfo","retryDelay":"30s"}]}}',
        status=429,
    )
    should_retry, retries, last_err, failed = await handle_slot_exception(
        wrapper, client, "primary", "gemini-decision-1", "gemini", "decide", {}, 0, exc_30
    )
    assert should_retry is False
    assert retries == 0
    assert last_err is exc_30
    assert failed is not None and failed["reason"] == "transient_rate_limit"

    # Short upstream retry (4.0s) honors max(backoff, upstream_retry) + jitter
    exc_4 = RateLimitError("429 requests per minute", retry_after=4.0, status=429)
    with (
        patch("monika.infrastructure.providers.failover.slot_runner.asyncio.sleep", AsyncMock()) as mock_sleep,
        patch("monika.infrastructure.providers.failover.slot_runner.random.uniform", return_value=0.75),
    ):
        should_retry_s, retries_s, _, _ = await handle_slot_exception(
            wrapper, client, "primary", "gemini-decision-1", "gemini", "decide", {}, 0, exc_4
        )
    assert should_retry_s is True
    assert retries_s == 1
    mock_sleep.assert_awaited_once_with(15.75)

    # provider_failover_classifier distinguishes qps_burst detail
    gqe_qps = GeminiQuotaExhaustedError("qps", model="gemini-decision-1", reason="qps_burst", earliest_ready_in=30.0)
    rsn, det = classify_error(gqe_qps)
    assert rsn == FailoverReason.RATE_LIMIT_MODEL
    assert "QPS burst cooldown" in det


@pytest.mark.asyncio
async def test_multi_item_batching_and_single_item_fatal_rate_limit_abort() -> None:
    now = datetime.now(timezone.utc)
    assert _is_fatal_rate_limit_error(GeminiQuotaExhaustedError("pool", reason="qps_burst")) is True
    assert _is_fatal_rate_limit_error(RateLimitError("429", status=429)) is True
    assert _is_fatal_rate_limit_error(RuntimeError("The query-per-second limit exceeded")) is True
    assert _is_fatal_rate_limit_error(RuntimeError("generic qps metric warning")) is False

    # Multi-item batch of 7 items with chunk_size=5 -> 2 HTTP calls!
    items = [_make_item(i, f"US CPI headline {i} prints 3.{i}% vs 3.0% expected") for i in range(1, 8)]
    calls: list[tuple[dict[str, Any], dict[str, Any]]] = []

    class _MultiClient:
        supports_native_decisions = True

        async def decide(
            self, state: dict[str, Any], questions: dict[str, Any], timeout: float = 20.0
        ) -> DecisionResponse:
            calls.append((state, questions))
            answers: dict[str, Any] = {}
            n_items = len(state["items"])
            for pos in range(1, n_items + 1):
                answers.update(_ok_answers_for_prefix(f"i{pos}_", impact="HIGH", conf=0.88))
            return DecisionResponse(
                model="gemini-decision-1", usage=Usage(input_tokens=500, output_tokens=0), answers=answers
            )

    # Empty batch with valid client returns None
    assert await classify_news_batch_with_decision_model(_MultiClient(), [], now_utc=now) is None

    with patch("asyncio.sleep", AsyncMock()) as mock_sleep:
        res = await classify_news_batch_with_decision_model(
            _MultiClient(),
            items,
            now_utc=now,
            macro_context="Fed Net Liquidity $5.8T",
            pacing_seconds=0.5,
            multi_item_batch=True,
            multi_item_chunk_size=5,
        )
    assert res is not None and len(res) == 7
    assert [r["index"] for r in res] == [1, 2, 3, 4, 5, 6, 7]
    assert len(calls) == 2
    assert len(calls[0][0]["items"]) == 5 and len(calls[1][0]["items"]) == 2
    assert "rubric" in calls[0][0] and "macro_context" in calls[0][0]
    mock_sleep.assert_awaited_once_with(0.5)

    # Empty response in multi-item chunk escalates cleanly to None
    class _EmptyMultiClient:
        supports_native_decisions = True

        async def decide(
            self, state: dict[str, Any], questions: dict[str, Any], timeout: float = 20.0
        ) -> DecisionResponse:
            return DecisionResponse(
                model="gemini-decision-1", usage=Usage(input_tokens=10, output_tokens=0), answers={}
            )

    assert (
        await classify_news_batch_with_decision_model(
            _EmptyMultiClient(), items[:2], now_utc=now, multi_item_batch=True, multi_item_chunk_size=5
        )
        is None
    )

    # Non-fatal chunk error continues to next chunk; fatal rate limit aborts remaining chunks
    chunk_attempt = 0

    class _MixedFailClient:
        supports_native_decisions = True

        async def decide(
            self, state: dict[str, Any], questions: dict[str, Any], timeout: float = 20.0
        ) -> DecisionResponse:
            nonlocal chunk_attempt
            chunk_attempt += 1
            if chunk_attempt == 1:
                raise RuntimeError("transient single chunk glitch")
            raise RateLimitError("HTTP 429 QPS", status=429)

    out_mixed = await classify_news_batch_with_decision_model(
        _MixedFailClient(), items[:6], now_utc=now, multi_item_batch=True, multi_item_chunk_size=2
    )
    assert out_mixed is None
    assert chunk_attempt == 2  # Chunk 3 skipped via fatal rate limit break!

    # Single-item mode aborts queued items after fatal rate limit
    single_calls = 0

    class _SingleFatalClient:
        supports_native_decisions = True

        async def decide(
            self, state: dict[str, Any], questions: dict[str, Any], timeout: float = 20.0
        ) -> DecisionResponse:
            nonlocal single_calls
            single_calls += 1
            raise GeminiQuotaExhaustedError("qps", reason="qps_burst", earliest_ready_in=30.0)

    out_single = await classify_news_batch_with_decision_model(
        _SingleFatalClient(),
        items[:4],
        now_utc=now,
        max_concurrency=1,
        pacing_seconds=0.01,
        multi_item_batch=False,
    )
    assert out_single is None
    assert single_calls == 1

    # Single-item concurrent abort checks both post-sem (566) and post-pace_lock (575)
    concurrent_calls = 0

    class _SlowFatalClient:
        supports_native_decisions = True

        async def decide(
            self, state: dict[str, Any], questions: dict[str, Any], timeout: float = 20.0
        ) -> DecisionResponse:
            nonlocal concurrent_calls
            concurrent_calls += 1
            await asyncio.sleep(0.02)
            raise GeminiQuotaExhaustedError("qps", reason="qps_burst", earliest_ready_in=30.0)

    out_conc = await classify_news_batch_with_decision_model(
        _SlowFatalClient(),
        items[:4],
        now_utc=now,
        max_concurrency=2,
        pacing_seconds=0.06,
        multi_item_batch=False,
    )
    assert out_conc is None
    assert concurrent_calls == 1

    # Tight timeout with short retry_delay (2.0s <= 5.0s, but 3.0 * 0.5 <= 2.0) fails fast on auth_cooldown line 588
    GeminiRateLimiter.reset_state()
    short_exc = RateLimitError("429 qps", body="identical or near-identical request payloads", retry_after=2.0)
    with pytest.raises(GeminiQuotaExhaustedError) as exc_tight:
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-decision-1",
            candidate_keys=["AIzaTight1"],
            tier="free",
            estimated_tokens=50,
            task_role="news_classification",
            attempt_fn=AsyncMock(side_effect=short_exc),
            method_name="decide",
            timeout_seconds=3.0,
        )
    assert exc_tight.value.exhaustion_reason == "qps_burst"
    GeminiRateLimiter.reset_state()


@pytest.mark.asyncio
async def test_end_to_end_gemini_decision_qps_burst_failover_to_opencode() -> None:
    """Full pipeline integration: GeminiDecisionProvider QPS_BURST -> clean instant failover -> OpenCode fallback."""
    GeminiRateLimiter.reset_state()
    FallbackClientWrapper._shared_role_slot_cooldowns.clear()
    FallbackClientWrapper._shared_role_backoff.clear()
    FallbackClientWrapper._shared_role_cooldown_reasons.clear()

    keys = [f"AIzaIntegKey{i:02d}000000000000" for i in range(4)]
    dec_provider = GeminiDecisionProvider(model="gemini-decision-1", free_api_keys=keys)

    fb_resp = DecisionResponse(
        model="opencode/jev-1.13-free",
        usage=Usage(input_tokens=300, output_tokens=0),
        answers={**_ok_answers_for_prefix("i1_"), **_ok_answers_for_prefix("i2_")},
    )
    fb_client = MagicMock()
    fb_client.supports_native_decisions = True
    fb_client.model = "opencode/jev-1.13-free"
    fb_client.decide = AsyncMock(return_value=fb_resp)

    factory = MagicMock()
    factory._settings = {}
    factory._resolve_provider = lambda m, **_kw: "gemini" if "gemini" in m else "opencode"
    factory._resolve_thinking_level = lambda *_a, **_kw: "none"
    factory.is_model_paid = lambda *_a, **_kw: False
    factory._create_client_instance = lambda m, *_a, **_kw: dec_provider if "gemini" in m else fb_client

    wrapper = FallbackClientWrapper(
        factory=factory,
        primary="gemini-decision-1",
        fallbacks=["opencode/jev-1.13-free"],
        role_config={"temperature": 0.0},
        task_role="news_classification",
    )

    body_qps = json.dumps(
        {
            "error": {
                "code": 429,
                "message": "The query-per-second (QPS) limit for identical or near-identical request payloads has been exceeded.",
                "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "30s"}],
            }
        }
    )

    class _MockResp:
        status = 429
        headers: dict[str, str] = {}

        async def text(self) -> str:
            return body_qps

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    post_calls = 0

    class _MockHttpSession:
        def post(self, *_a, **_kw):
            nonlocal post_calls
            post_calls += 1
            return _MockResp()

    mock_http_factory = MagicMock()
    mock_http_factory.get_session = AsyncMock(return_value=_MockHttpSession())

    with (
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.HttpClientFactory.get_instance",
            return_value=mock_http_factory,
        ),
        patch("monika.infrastructure.providers.failover.cooldown_state.is_budget_paused_now", return_value=False),
        patch(
            "monika.infrastructure.providers.gemini.auth_cooldown.resolve_candidate_keys",
            return_value=(keys, "free", None),
        ),
    ):
        items = [_make_item(1, "Fed Holds Rates Steady"), _make_item(2, "Gold Hits Record High")]
        t0 = time.monotonic()
        res = await classify_news_batch_with_decision_model(
            wrapper,
            items,
            now_utc=datetime.now(timezone.utc),
            multi_item_batch=True,
            multi_item_chunk_size=5,
        )
        elapsed = time.monotonic() - t0

    assert res is not None and len(res) == 2
    assert post_calls == 1  # Exact 1 Google hit — zero 24-key storm!
    assert fb_client.decide.await_count == 1
    assert elapsed < 2.0  # Instant failover instead of 45s timeout!
    assert GeminiRateLimiter._cooldowns_mono == {}
    GeminiRateLimiter.reset_state()
    FallbackClientWrapper._shared_role_slot_cooldowns.clear()
    FallbackClientWrapper._shared_role_backoff.clear()
    FallbackClientWrapper._shared_role_cooldown_reasons.clear()
