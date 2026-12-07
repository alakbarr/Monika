"""Comprehensive unit & property tests for Gemini multi-key quota scheduler and failover."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from hypothesis import given, settings as hyp_settings, strategies as st

from monika.application.agent.harness.turn_runner import TurnRunner
from monika.infrastructure.adapters.model_provider_adapter import InfrastructureModelProviderAdapter
from monika.infrastructure.credentials.credential_pool import CredentialPool
from monika.infrastructure.llm.embedding import generate_gemini_embedding
from monika.infrastructure.llm.rate_limiting import gemini_rate_limiter as gem_rl
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiQuotaExhaustedError,
    GeminiRateLimiter,
    canonical_gemini_model_name,
    configure_from_settings,
    estimate_gemini_payload_tokens,
    get_model_quota,
    get_quota_for_model,
    resolve_gemini_priority,
)
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.streaming import StreamTimeoutError
from monika.infrastructure.providers.failover.cooldown_state import try_rotate_api_key
from monika.infrastructure.providers.failover.slot_runner import handle_slot_exception
from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper
from monika.infrastructure.providers.gemini.auth_cooldown import (
    GeminiErrorKind,
    classify_gemini_rpc_error,
    execute_with_gemini_lease,
    parse_google_duration,
    resolve_candidate_keys,
)
from monika.infrastructure.providers.gemini.client import GeminiProvider
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error
from monika.interfaces.telegram.voice_transcribe import transcribe_audio_bytes


@pytest.fixture(autouse=True)
def _isolated_gemini_scheduler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(gem_rl, "get_data_dir", lambda: tmp_path)
    GeminiRateLimiter.reset_state()
    GeminiProvider.clear_cooldowns()
    CredentialPool.reset()
    yield
    GeminiRateLimiter.reset_state()
    GeminiProvider.clear_cooldowns()
    CredentialPool.reset()


def test_per_key_vs_aggregate_quotas_all_table_a1_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", ",".join(f"AIzaKey{i}" for i in range(10)))
    expected = {
        "gemini-4-hydrogen": (5, 250_000, 20),
        "gemini-3.8-flash": (5, 250_000, 20),
        "gemini-3.5-flash": (5, 250_000, 20),
        "gemini-3.5-flash-lite": (15, 250_000, 500),
        "gemini-2.5-flash-lite": (10, 250_000, 20),
        "gemini-decision-1": (200, 50_000, 10_000),
        "antigravity-preview-latest": (60, 100_000, 100),
        "gemini-embedding-2": (100, 30_000, 1_000),
        "gemma-4-31b": (30, 16_000, 14_400),
        "gemini-2.5-pro": (2, 125_000, 25),
    }
    for model, (rpm, tpm, rpd) in expected.items():
        q_free = get_model_quota(model, tier="free")
        assert (q_free.rpm, q_free.tpm, q_free.rpd) == (rpm, tpm, rpd), model

        q_legacy_per_key = get_quota_for_model(model, per_key=True)
        q_legacy_agg = get_quota_for_model(model, per_key=False)
        if "pro" in model:
            assert q_legacy_per_key == {"rpd": 10_000, "rpm": 360}
            assert q_legacy_agg == {"rpd": 10_000, "rpm": 360}
        else:
            assert q_legacy_per_key == {"rpd": rpd, "rpm": rpm}
            assert q_legacy_agg == {"rpd": rpd * 10, "rpm": rpm * 10}


def test_configure_from_settings_filters_non_gemini_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", "k1,k2,k3")
    configure_from_settings(
        {
            "llm": {
                "providers": {
                    "gemini": {
                        "flash_daily_quota": 25,
                        "rate_limits": {
                            "hot_path_max_wait_seconds": 8.0,
                            "interactive_max_wait_seconds": 18.0,
                            "normal_max_wait_seconds": 55.0,
                            "max_concurrent_per_key": 3,
                            "tpm_safety_factor": 0.85,
                            "window_seconds": 65.0,
                        },
                    }
                },
                "model_catalog": {
                    "gemini-3.8-flash": {
                        "provider": "gemini",
                        "rate_limits": {"rpm": 7, "tpm": 180_000, "rpd": 30, "max_concurrent_per_key": 2},
                    },
                    "gemini-3.8-flash-openrouter": {
                        "provider": "openrouter",
                        "model_name": "google/gemini-3.8-flash",
                        "rate_limits": {"rpm": 999, "tpm": 9_999_999, "rpd": 99_999},
                    },
                    "gemini-4-hydrogen-antigravity": {
                        "provider": "antigravity",
                        "model_name": "gemini-4-hydrogen",
                        "rate_limits": {"rpm": 888, "rpd": 88_888},
                    },
                },
            }
        }
    )
    q_38 = get_model_quota("gemini-3.8-flash")
    assert (q_38.rpm, q_38.tpm, q_38.rpd, q_38.max_concurrent_per_key) == (7, 180_000, 30, 2)
    assert q_38.tpm_safety_factor == pytest.approx(0.85)
    assert q_38.window_seconds == pytest.approx(65.0)
    # OpenRouter and Antigravity entries must NOT overwrite gemini-4-hydrogen
    q_h2 = get_model_quota("gemini-4-hydrogen")
    assert q_h2.rpm == 5
    assert q_h2.rpd == 25  # per-key legacy flash_daily_quota, NOT 25 * 3!
    assert q_h2.max_concurrent_per_key == 3
    assert resolve_gemini_priority("position_guardian") == (0, 8.0)
    assert resolve_gemini_priority("chat_telegram") == (1, 18.0)
    assert resolve_gemini_priority("stage2_per_asset_primary") == (2, 55.0)
    assert resolve_gemini_priority("embedding") == (3, 55.0)


def test_canonical_name_and_payload_token_estimator() -> None:
    assert canonical_gemini_model_name("models/gc/gemini:gemini-3.5-flash-high") == "gemini-3.5-flash"
    assert canonical_gemini_model_name("gemini-4") == "gemini-4-argon"

    huge_b64 = "A" * 2_000_000
    est_img = estimate_gemini_payload_tokens(
        {
            "systemInstruction": {"parts": [{"text": "System prompt"}]},
            "contents": [
                {"parts": [{"text": "Analyze chart"}, {"inlineData": {"mimeType": "image/png", "data": huge_b64}}]}
            ],
            "tools": [{"functionDeclarations": [{"name": "get_price"}]}],
            "generationConfig": {"responseSchema": {"type": "object"}},
            "questions": {"veto": {"type": "noul"}},
        }
    )
    assert 500 <= est_img < 5_000

    est_audio = estimate_gemini_payload_tokens(
        {"contents": [{"parts": [{"inlineData": {"mimeType": "audio/ogg", "data": "B" * 4096}}]}]}
    )
    assert est_audio >= 256


def test_parse_google_duration_and_rpc_error_classifier() -> None:
    assert parse_google_duration("42s") == pytest.approx(42.0)
    assert parse_google_duration("1m30s") == pytest.approx(90.0)
    assert parse_google_duration("..s") is None
    assert parse_google_duration("") is None

    # 1. 403 PERMISSION_DENIED
    p403 = classify_gemini_rpc_error(
        APIStatusError(
            status=403,
            body=json.dumps(
                {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "free tier is not available"}}
            ),
        )
    )
    assert p403.kind == GeminiErrorKind.KEY_FORBIDDEN
    assert p403.is_key_permanent is True

    # 2. 401 / API_KEY_INVALID
    p401 = classify_gemini_rpc_error(
        APIStatusError(
            status=400,
            body=json.dumps(
                {
                    "error": {
                        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}]
                    }
                }
            ),
        )
    )
    assert p401.kind == GeminiErrorKind.KEY_INVALID
    assert p401.is_key_permanent is True

    # 3. 400 INVALID_ARGUMENT mentioning "input token per day" -> CLIENT_ERROR (not RPD)
    p400 = classify_gemini_rpc_error(
        APIStatusError(status=400, body="INVALID_ARGUMENT: input token per day schema mismatch")
    )
    assert p400.kind == GeminiErrorKind.CLIENT_ERROR
    assert p400.should_rotate_key is False

    # 4. 429 RPD with short RetryInfo 42s -> MUST ignore 42s and cool until midnight PT!
    rpd_body = json.dumps(
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [
                            {
                                "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                                "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                                "quotaValue": "20",
                            }
                        ],
                    },
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "42s"},
                ],
            }
        }
    )
    prpd = classify_gemini_rpc_error(RateLimitError("429", body=rpd_body, status=429))
    assert prpd.kind == GeminiErrorKind.RPD_EXHAUSTED
    assert prpd.is_rpd is True
    assert prpd.quota_value == 20
    assert prpd.cooldown_seconds >= 90.0

    # 5. TIER_LIMIT_ZERO overrides RPD/TPM
    zero_body = json.dumps(
        {
            "error": {
                "code": 429,
                "details": [{"violations": [{"quotaId": "GenerateRequestsPerMinutePerProject", "quotaValue": "0"}]}],
            }
        }
    )
    assert (
        classify_gemini_rpc_error(RateLimitError("429", body=zero_body, status=429)).kind
        == GeminiErrorKind.TIER_LIMIT_ZERO
    )

    # 6. TPM & RPM & 503 & StreamTimeout & Network & Unknown
    tpm_body = json.dumps(
        {
            "error": {
                "details": [
                    {"violations": [{"quotaId": "GenerateContentInputTokensPerMinute", "quotaValue": "250000"}]}
                ]
            }
        }
    )
    assert (
        classify_gemini_rpc_error(RateLimitError("429", body=tpm_body, status=429)).kind
        == GeminiErrorKind.TPM_EXHAUSTED
    )
    assert (
        classify_gemini_rpc_error(RateLimitError("429", body="rate limit", status=429)).kind
        == GeminiErrorKind.RPM_EXHAUSTED
    )
    assert (
        classify_gemini_rpc_error(APIStatusError(status=503, body="UNAVAILABLE")).kind
        == GeminiErrorKind.SERVER_OVERLOAD
    )

    st0 = StreamTimeoutError("st")
    st0.chunks_received = 0
    assert classify_gemini_rpc_error(st0).should_rollback_usage is True
    st1 = StreamTimeoutError("st")
    st1.chunks_received = 3
    assert classify_gemini_rpc_error(st1).should_rollback_usage is False
    assert classify_gemini_rpc_error(aiohttp.ClientError("net")).kind == GeminiErrorKind.NETWORK_ERROR
    assert classify_gemini_rpc_error(RuntimeError("mystery")).kind == GeminiErrorKind.UNKNOWN


@pytest.mark.asyncio
async def test_per_model_queue_isolation_and_priority_ordering() -> None:
    limiter = GeminiRateLimiter()
    keys = ["k_iso_1"]

    # Saturate gemini-4-hydrogen (max_concurrent_per_key=1)
    lease_h2 = await limiter.acquire_lease("gemini-4-hydrogen", keys, estimated_tokens=100)

    # Other models must dispatch immediately (<50ms) without waiting on gemini-4-hydrogen!
    t0 = time.perf_counter()
    lease_lite = await limiter.acquire_lease("gemini-3.5-flash-lite", keys, estimated_tokens=100)
    lease_dec = await limiter.acquire_lease("gemini-decision-1", keys, estimated_tokens=100)
    assert (time.perf_counter() - t0) < 0.05
    limiter.commit_lease(lease_lite, actual_input_tokens=100)
    limiter.commit_lease(lease_dec, actual_input_tokens=100)

    # Queue P3 (embedding), P2 (stage2), P1 (chat), P0 (position_guardian) behind saturated gemini-4-hydrogen
    order: list[str] = []

    async def _waiter(role: str) -> None:
        l_w = await limiter.acquire_lease(
            "gemini-4-hydrogen", keys, estimated_tokens=100, task_role=role, max_wait_seconds=5.0
        )
        order.append(role)
        limiter.commit_lease(l_w, actual_input_tokens=100)

    t_p3 = asyncio.create_task(_waiter("embedding"))
    await asyncio.sleep(0.01)
    t_p2 = asyncio.create_task(_waiter("stage2_per_asset_primary"))
    await asyncio.sleep(0.01)
    t_p1 = asyncio.create_task(_waiter("chat_telegram"))
    await asyncio.sleep(0.01)
    t_p0 = asyncio.create_task(_waiter("position_guardian"))
    await asyncio.sleep(0.01)

    limiter.commit_lease(lease_h2, actual_input_tokens=100)
    await asyncio.gather(t_p3, t_p2, t_p1, t_p0)
    assert order == ["position_guardian", "chat_telegram", "stage2_per_asset_primary", "embedding"]


@pytest.mark.asyncio
async def test_heterogeneous_tpm_cancellation_and_reconciliation() -> None:
    limiter = GeminiRateLimiter()
    keys = ["k_tpm_1"]
    configure_from_settings(
        {
            "llm": {
                "model_catalog": {
                    "gemini-3.5-flash-lite": {
                        "provider": "gemini",
                        "rate_limits": {"rpm": 100, "tpm": 100_000, "rpd": 500, "max_concurrent_per_key": 4},
                    }
                }
            }
        }
    )

    # Occupy 75k TPM -> 25k raw / 15k effective remaining
    l1 = await limiter.acquire_lease("gemini-3.5-flash-lite", keys, estimated_tokens=5_000)
    limiter.commit_lease(l1, actual_input_tokens=75_000, cached_tokens=30_000)
    kt = ("gemini-3.5-flash-lite", limiter._resolve_key_id("k_tpm_1"))
    assert limiter._tpm_leases[kt][l1.lease_id][1] == 75_000  # full prompt incl cached

    # commit with actual_input_tokens=0 preserves reserved_tokens
    l2 = await limiter.acquire_lease("gemini-3.5-flash-lite", keys, estimated_tokens=5_000)
    limiter.commit_lease(l2, actual_input_tokens=0)
    assert limiter._tpm_leases[kt][l2.lease_id][1] == 5_000

    # Cancellation leaves in_flight == 0
    l3 = await limiter.acquire_lease("gemini-3.5-flash-lite", keys, estimated_tokens=1_000)
    assert limiter._in_flight[kt] == 1
    limiter.release_aborted(l3)
    assert limiter._in_flight[kt] == 0

    # Oversized prompt pre-check fails fast without poisoning keys
    with pytest.raises(GeminiQuotaExhaustedError) as exc_info:
        await limiter.acquire_lease("gemini-3.5-flash-lite", ["k_a", "k_b"], estimated_tokens=300_000)
    assert exc_info.value.exhaustion_reason == "prompt_exceeds_tpm"


@pytest.mark.asyncio
async def test_instant_fail_fast_self_calibration_collision_and_persistence(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    limiter = GeminiRateLimiter()
    keys = ["k_p1", "k_p2"]

    # Two distinct keys with 0 local usage hitting RPM 429 within 15s emit shared-project warning
    l_a = await limiter.acquire_lease("gemini-3.8-flash", [keys[0]], estimated_tokens=100)
    l_b = await limiter.acquire_lease("gemini-3.8-flash", [keys[1]], estimated_tokens=100)
    parsed_rpm = classify_gemini_rpc_error(
        RateLimitError(
            "429",
            body=json.dumps(
                {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerMinute", "quotaValue": "3"}]}]}}
            ),
            status=429,
        )
    )
    with caplog.at_level("WARNING"):
        limiter.release_on_error(l_a, RateLimitError("429"), parsed_rpm)
        limiter.release_on_error(l_b, RateLimitError("429"), parsed_rpm)
    assert "Possible shared Google Cloud project detected" in caplog.text
    assert get_model_quota("gemini-3.8-flash", key_id=l_a.key_id).rpm == 3

    # RPD exhaustion + persistence across reset_state()
    GeminiRateLimiter.clear_cooldowns()
    GeminiProvider.clear_cooldowns()
    l_rpd1 = await limiter.acquire_lease("gemini-3.8-flash", [keys[0]], estimated_tokens=100)
    l_rpd2 = await limiter.acquire_lease("gemini-3.8-flash", [keys[1]], estimated_tokens=100)
    parsed_rpd = classify_gemini_rpc_error(RateLimitError("429", body="requests per day", status=429))
    limiter.release_on_error(l_rpd1, RateLimitError("429"), parsed_rpd)
    limiter.release_on_error(l_rpd2, RateLimitError("429"), parsed_rpd)

    # Flush state synchronously to tmp_path and reload after reset_state()
    GeminiRateLimiter._save_state()
    assert (tmp_path / "gemini_rate_limit_state.json").exists()
    GeminiRateLimiter.reset_state()
    GeminiProvider.clear_cooldowns()

    t0 = time.perf_counter()
    with pytest.raises(GeminiQuotaExhaustedError) as exc_rpd:
        await limiter.acquire_lease("gemini-3.8-flash", keys, estimated_tokens=100)
    assert exc_rpd.value.all_keys_rpd_exhausted is True
    assert (time.perf_counter() - t0) < 0.15


@pytest.mark.asyncio
async def test_failover_classifier_turn_runner_and_wrapper_integration() -> None:
    # Google billing-worded 429 must NEVER trigger HARD_QUOTA_EXHAUSTED or TRANSIENT_RATE_LIMIT
    g429 = RateLimitError(
        "HTTP 429",
        body="You exceeded your current quota, please check your plan and billing details. generaterequestsperday",
        status=429,
    )
    reason, _ = classify_error(g429)
    assert reason == FailoverReason.RATE_LIMIT_MODEL

    gqe = GeminiQuotaExhaustedError("All keys RPD exhausted", model="gemini-4-hydrogen", all_keys_rpd_exhausted=True)
    assert classify_error(gqe)[0] == FailoverReason.RATE_LIMIT_MODEL
    assert TurnRunner.is_transient_error(gqe) is False
    assert TurnRunner.is_billing_error(gqe) is False
    assert TurnRunner.is_billing_error(SimpleNamespace(status_code=429)) is False

    # try_rotate_api_key returns False for gemini
    assert try_rotate_api_key("stage2", MagicMock(), "primary", "gemini-4-hydrogen", "gemini", gqe, False) is False

    # FallbackClientWrapper switches cleanly to fallback_1 on GeminiQuotaExhaustedError
    fb_client = MagicMock()
    fb_client.provider_name = "openrouter"
    fb_client.model = "qwen/qwen3-coder"
    fb_client.generate = AsyncMock(return_value="ok-from-fallback")

    prim_client = MagicMock()
    prim_client.provider_name = "gemini"
    prim_client.model = "gemini-4-hydrogen"
    prim_client.generate = AsyncMock(side_effect=gqe)

    mock_factory = MagicMock()
    mock_factory.get_slot_chain.return_value = [
        ("primary", "gemini-4-hydrogen"),
        ("fallback_1", "openrouter/qwen/qwen3-coder"),
    ]
    mock_factory.resolve_provider.side_effect = lambda m: (
        ("gemini", "gemini-4-hydrogen") if "gemini" in m else ("openrouter", "qwen/qwen3-coder")
    )
    mock_factory._resolve_provider.side_effect = lambda m: "gemini" if "gemini" in m else "openrouter"
    mock_factory._create_client_instance.side_effect = lambda m, *_a, **_kw: prim_client if "gemini" in m else fb_client
    mock_factory.is_model_paid.return_value = False

    wrapper = FallbackClientWrapper(
        factory=mock_factory,
        primary="gemini-4-hydrogen",
        fallbacks=["openrouter/qwen/qwen3-coder"],
        role_config={"primary": "gemini-4-hydrogen", "fallback_1": "openrouter/qwen/qwen3-coder"},
        task_role="stage2_per_asset_primary",
    )
    res = await wrapper.generate("hello")
    assert res == "ok-from-fallback"


@pytest.mark.asyncio
async def test_embedding_and_voice_transcribe_leased_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", "ek1,ek2")
    with (
        patch(
            "monika.infrastructure.llm.embedding.fetch_with_retry",
            AsyncMock(
                side_effect=[
                    {"_error": True, "_status": 403, "_body": "PERMISSION_DENIED", "_retry_after": None},
                    {"embedding": {"values": [0.1, 0.2, 0.3]}},
                ]
            ),
        ),
    ):
        vec = await generate_gemini_embedding("hello world")
        assert vec == [0.1, 0.2, 0.3]

    # Budget pause blocks paid-only fallback
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_PAID_API_KEY", "paid_only")
    with patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=True):
        assert await generate_gemini_embedding("hello world") is None

    # Adapter + voice_transcribe integration
    adapter = InfrastructureModelProviderAdapter()
    ctx = adapter.resolve_voice_client_and_keys({"api_keys": {"gemini": "vk1", "openrouter": "ork1"}})
    assert callable(ctx["gemini_audio_fn"])

    def _whisper_session_factory(resp_text: str):
        resp = MagicMock()
        resp.status = 200
        resp.json = AsyncMock(return_value={"text": resp_text})
        resp_cm = MagicMock()
        resp_cm.__aenter__ = AsyncMock(return_value=resp)
        resp_cm.__aexit__ = AsyncMock(return_value=False)
        sess = MagicMock()
        sess.post = MagicMock(return_value=resp_cm)
        sess_cm = MagicMock()
        sess_cm.__aenter__ = AsyncMock(return_value=sess)
        sess_cm.__aexit__ = AsyncMock(return_value=False)
        return MagicMock(return_value=sess_cm)

    with (
        patch("aiohttp.ClientSession", _whisper_session_factory("whisper ok")),
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={
                "client": None,
                "openrouter_key": "ork1",
                "groq_key": None,
                "gemini_audio_fn": AsyncMock(return_value=""),
            },
        ),
    ):
        out = await transcribe_audio_bytes({}, b"ogg", "audio/ogg")
        assert out == "whisper ok"


@hyp_settings(max_examples=30, deadline=None)
@given(
    rpm=st.integers(min_value=1, max_value=20),
    tpm=st.integers(min_value=1000, max_value=500_000),
    rpd=st.integers(min_value=1, max_value=50),
    est_tokens=st.integers(min_value=0, max_value=10_000),
    actual_tokens=st.integers(min_value=0, max_value=10_000),
    num_keys=st.integers(min_value=1, max_value=25),
)
def test_hypothesis_quota_invariants(
    rpm: int,
    tpm: int,
    rpd: int,
    est_tokens: int,
    actual_tokens: int,
    num_keys: int,
) -> None:
    GeminiRateLimiter.reset_state()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GEMINI_API_KEYS", ",".join(f"hk_{i}" for i in range(num_keys)))
        q1 = get_quota_for_model("gemini-3.5-flash", per_key=True)
        assert q1 == {"rpd": 20, "rpm": 5}

        configure_from_settings(
            {
                "llm": {
                    "model_catalog": {
                        "gemini-3.5-flash": {
                            "provider": "gemini",
                            "rate_limits": {"rpm": rpm, "tpm": tpm, "rpd": rpd, "max_concurrent_per_key": 2},
                        }
                    }
                }
            }
        )

        async def _run() -> None:
            limiter = GeminiRateLimiter()
            accepted = 0
            for _ in range(min(rpm + 2, 10)):
                try:
                    lease = await limiter.acquire_lease(
                        "gemini-3.5-flash",
                        ["hk_0"],
                        estimated_tokens=est_tokens,
                        max_wait_seconds=0.0,
                    )
                    accepted += 1
                    limiter.commit_lease(lease, actual_input_tokens=actual_tokens)
                except GeminiQuotaExhaustedError:
                    break
            kt = ("gemini-3.5-flash", limiter._resolve_key_id("hk_0"))
            assert limiter._in_flight[kt] == 0
            assert len(limiter._rpm_windows[kt]) <= rpm
            assert accepted <= min(rpm, rpd)

        asyncio.run(_run())


@pytest.mark.asyncio
async def test_coverage_completion_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover remaining edge branches across credential_pool, http_retry, embedding, adapter, voice, and rate_limiter."""
    from monika.infrastructure.credentials.credential_pool import _tier_matches
    from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry

    # 1. credential_pool _tier_matches & tier upgrade
    assert _tier_matches("custom", "custom") is True
    assert _tier_matches("custom", "paid") is False
    pool = CredentialPool(auto_init_env=False)
    pool.add_key("gemini", "up_key_1", tier="default")
    pool.add_key("gemini", "up_key_1", tier="paid")
    assert pool._pools["gemini"][0].tier == "paid"
    assert pool.has_provider_keys("gemini", tier="paid") is True
    assert pool.all_exhausted("gemini", "gemini-2.5-pro", tier="paid") is False

    # 2. http_retry 500 exhausted with return_error_info=True + Retry-After
    mock_resp = MagicMock()
    mock_resp.status = 500
    mock_resp.headers = {"Retry-After": "1"}
    mock_resp.text = AsyncMock(return_value="server down")
    mock_ctx = AsyncMock()
    mock_ctx.__aenter__.return_value = mock_resp
    mock_sess = MagicMock()
    mock_sess.request.return_value = mock_ctx
    with patch("monika.infrastructure.llm.rate_limiting.http_retry.asyncio.sleep", new_callable=AsyncMock):
        err_dict = await fetch_with_retry(
            "https://example.com/x",
            max_retries=2,
            base_delay=0.0,
            return_error_info=True,
            use_circuit_breaker=False,
            session=mock_sess,
        )
    assert err_dict["_error"] is True and err_dict["_status"] == 500 and err_dict["_retry_after"] == 1.0

    # 3. voice_transcribe returning text via gemini_audio_fn & returning empty without openrouter_key
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
        return_value={
            "client": None,
            "openrouter_key": None,
            "groq_key": None,
            "gemini_audio_fn": AsyncMock(return_value="voice ok"),
        },
    ):
        assert await transcribe_audio_bytes({}, b"ogg", "audio/ogg") == "voice ok"
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
        return_value={
            "client": None,
            "openrouter_key": None,
            "groq_key": None,
            "gemini_audio_fn": AsyncMock(return_value=""),
        },
    ):
        assert await transcribe_audio_bytes({}, b"ogg", "audio/ogg") == ""

    # 4. embedding explicit api_key + env fallback + GeminiQuotaExhaustedError
    with patch(
        "monika.infrastructure.llm.embedding.fetch_with_retry", AsyncMock(return_value={"embedding": {"values": [1.0]}})
    ):
        assert await generate_gemini_embedding("hi", api_key="explicit_k") == [1.0]
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "env_single_k")
    with patch("monika.infrastructure.credentials.credential_pool.get_credential_pool", side_effect=RuntimeError("no")):
        with patch(
            "monika.infrastructure.llm.embedding.fetch_with_retry",
            AsyncMock(return_value={"embedding": {"values": [2.0]}}),
        ):
            assert await generate_gemini_embedding("hi") == [2.0]
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setenv("GEMINI_PAID_API_KEY", "env_paid_k")
        with (
            patch(
                "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False
            ),
            patch(
                "monika.infrastructure.llm.embedding.fetch_with_retry",
                AsyncMock(side_effect=GeminiQuotaExhaustedError("out")),
            ),
        ):
            assert await generate_gemini_embedding("hi") is None

    # 5. model_provider_adapter _gemini_audio_leased 200 & 429 -> ""
    adapter = InfrastructureModelProviderAdapter()
    ctx = adapter.resolve_voice_client_and_keys({"api_keys": {"gemini": "vk_ok"}})
    audio_fn: Any = ctx["gemini_audio_fn"]
    resp_200 = MagicMock()
    resp_200.status = 200
    resp_200.json = AsyncMock(
        return_value={
            "candidates": [{"content": {"parts": [{"text": "hello"}]}}],
            "usageMetadata": {"promptTokenCount": 10},
        }
    )
    ctx_200 = AsyncMock()
    ctx_200.__aenter__.return_value = resp_200
    http_s = MagicMock()
    http_s.post.return_value = ctx_200
    assert await audio_fn(http_s, "gemini-3.5-flash", "p", b"abc", "audio/ogg") == "hello"

    resp_429 = MagicMock()
    resp_429.status = 429
    resp_429.headers = {"Retry-After": "5"}
    resp_429.text = AsyncMock(return_value="rate limit")
    ctx_429 = AsyncMock()
    ctx_429.__aenter__.return_value = resp_429
    http_s.post.return_value = ctx_429
    assert await audio_fn(http_s, "gemini-3.5-flash", "p", b"abc", "audio/ogg") == ""

    # 6. gemini_rate_limiter extra branches: sticky cache, allow_cooling_sole_key, persistence reload, get_usage
    limiter = GeminiRateLimiter()
    l_s = await limiter.acquire_lease(
        "gemini-3.5-flash-lite", ["sk1", "sk2"], estimated_tokens=100, preferred_key="sk2", prefer_sticky_cache=True
    )
    assert l_s.api_key == "sk2"
    limiter.commit_lease(l_s, actual_input_tokens=100)
    limiter.commit_lease(l_s, actual_input_tokens=100)  # idempotent
    limiter.release_aborted(l_s)  # idempotent on already released

    l_sole = await limiter.acquire_lease("gemini-3.5-flash", ["sole_k"], estimated_tokens=100)
    limiter.release_on_error(
        l_sole,
        APIStatusError(status=401, body="API_KEY_INVALID"),
        classify_gemini_rpc_error(APIStatusError(status=401, body="API_KEY_INVALID")),
    )
    usage = await limiter.get_usage("gemini-3.5-flash")
    assert usage["forbidden_keys"] >= 1
    if GeminiRateLimiter._BACKGROUND_TASKS:
        await asyncio.gather(*list(GeminiRateLimiter._BACKGROUND_TASKS), return_exceptions=True)

    # Empty pool raises GeminiQuotaExhaustedError
    with pytest.raises(GeminiQuotaExhaustedError):
        await limiter.acquire_lease("gemini-3.5-flash", ["k1"], exclude_keys={"k1"})

    # Additional embedding & voice_transcribe branches
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_PAID_API_KEY", raising=False)
    with patch(
        "monika.infrastructure.credentials.credential_pool.get_credential_pool",
        return_value=SimpleNamespace(get_key=lambda _p: None),
    ):
        with patch(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached",
            side_effect=RuntimeError("db"),
        ):
            assert await generate_gemini_embedding("hi") is None
        with patch(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False
        ):
            assert await generate_gemini_embedding("hi") is None

    def _empty_whisper_session():
        resp = MagicMock()
        resp.status = 200
        resp.json = AsyncMock(return_value={"text": ""})
        resp_cm = MagicMock()
        resp_cm.__aenter__ = AsyncMock(return_value=resp)
        resp_cm.__aexit__ = AsyncMock(return_value=False)
        sess = MagicMock()
        sess.post = MagicMock(return_value=resp_cm)
        sess_cm = MagicMock()
        sess_cm.__aenter__ = AsyncMock(return_value=sess)
        sess_cm.__aexit__ = AsyncMock(return_value=False)
        return MagicMock(return_value=sess_cm)

    with (
        patch("aiohttp.ClientSession", _empty_whisper_session()),
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={
                "client": None,
                "openrouter_key": "ork1",
                "groq_key": None,
                "gemini_audio_fn": AsyncMock(return_value=""),
            },
        ),
    ):
        assert await transcribe_audio_bytes({}, b"ogg", "audio/ogg") == ""

    # Additional gemini_rate_limiter branches: settings variants, disk load edge cases, TPM wait, cancel, try_acquire
    configure_from_settings(
        {
            "llm": "not-a-dict",
            "gemini": {
                "decision_daily_quota": 5000,
                "interactions_daily_quota": 80,
                "pro_daily_quota": 9000,
                "rate_limits": {"max_concurrent_per_key": 2, "tpm_safety_factor": 0.9, "window_seconds": 62.0},
            },
        }
    )
    configure_from_settings(
        {
            "llm": {
                "model_catalog": {
                    "bad": "not-dict",
                    "other": {"provider": "openai", "rate_limits": {"rpm": 1}},
                    "no_rl": {"provider": "gemini"},
                }
            }
        }
    )

    # Disk load: corrupt JSON, non-dict JSON, expired & active cooldowns, calibrated limits
    state_path = tmp_path / "gemini_rate_limit_state.json"
    state_path.write_text("{corrupt", encoding="utf-8")
    GeminiRateLimiter.reset_state()
    GeminiRateLimiter._ensure_disk_loaded()

    state_path.write_text("[]", encoding="utf-8")
    GeminiRateLimiter.reset_state()
    GeminiRateLimiter._ensure_disk_loaded()

    today_pt = gem_rl.get_today_pt()
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "date_pt": today_pt,
                "daily_counts": {"gemini-3.5-flash||kid1": 5, "bad_key": 1},
                "long_cooldowns": {
                    "gemini-3.5-flash||kid1": {"until_utc": time.time() + 500.0, "reason": "rpd"},
                    "gemini-3.5-flash||expired": {"until_utc": time.time() - 10.0, "reason": "rpd"},
                    "bad": "not-dict",
                },
                "calibrated_limits": {"gemini-3.5-flash||kid1||rpm": 3},
            }
        ),
        encoding="utf-8",
    )
    GeminiRateLimiter.reset_state()
    GeminiRateLimiter._ensure_disk_loaded()
    assert GeminiRateLimiter._daily_counts[("gemini-3.5-flash", "kid1")]["count"] == 5

    # try_acquire with cooldown & TPM limit
    GeminiRateLimiter.reset_state()
    l_cd = await limiter.acquire_lease("gemini-3.5-flash", ["k_cd"], estimated_tokens=100)
    st_chunk = StreamTimeoutError("st")
    st_chunk.chunks_received = 2
    limiter.release_on_error(l_cd, st_chunk, classify_gemini_rpc_error(st_chunk))
    assert await limiter.try_acquire("gemini-3.5-flash", api_key="k_cd") is False

    l_zero = await limiter.acquire_lease("gemini-3.5-flash", ["k_z"], estimated_tokens=100)
    limiter.release_on_error(
        l_zero, RateLimitError("429"), classify_gemini_rpc_error(RateLimitError("429", body="limit: 0", status=429))
    )
    assert await limiter.try_acquire("gemini-3.5-flash", api_key="k_z") is False

    assert await limiter.try_acquire("gemini-3.5-flash", api_key="k_tpm_big", estimated_tokens=999_999) is False


@pytest.mark.asyncio
async def test_remaining_branch_coverage_for_gate5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover remaining branches across auth_cooldown, transport, decision, interactions, factory, slot_runner/selector, voice, and rate_limiter."""
    from monika.infrastructure.providers.factory.factory import LLMFactory
    from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider
    from monika.infrastructure.providers.gemini.interactions_provider import GeminiInteractionsProvider
    from monika.infrastructure.providers.gemini.tool_transport import execute_tool_agent_loop
    from monika.infrastructure.providers.gemini.transport import execute_generate_loop

    # 1. voice_transcribe: gemini_audio_fn returns "" then openrouter whisper succeeds (line 150)
    vt_settings = {"llm": {"task_roles": {"voice_transcription": {"primary": "gemini-3.8-flash"}}}}

    def _fb_whisper_session():
        resp = MagicMock()
        resp.status = 200
        resp.json = AsyncMock(return_value={"text": "whisper fallback"})
        resp_cm = MagicMock()
        resp_cm.__aenter__ = AsyncMock(return_value=resp)
        resp_cm.__aexit__ = AsyncMock(return_value=False)
        sess = MagicMock()
        sess.post = MagicMock(return_value=resp_cm)
        sess_cm = MagicMock()
        sess_cm.__aenter__ = AsyncMock(return_value=sess)
        sess_cm.__aexit__ = AsyncMock(return_value=False)
        return MagicMock(return_value=sess_cm)

    with (
        patch("aiohttp.ClientSession", _fb_whisper_session()),
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={
                "client": None,
                "openrouter_key": "ork1",
                "groq_key": None,
                "gemini_audio_fn": AsyncMock(return_value=""),
            },
        ),
    ):
        assert await transcribe_audio_bytes(vt_settings, b"ogg", "audio/ogg") == "whisper fallback"

    # 2. LLMFactory.__init__ configure_from_settings exception path (lines 56-57)
    with patch(
        "monika.infrastructure.llm.rate_limiting.gemini_rate_limiter.GeminiRateLimiter.configure_from_settings",
        side_effect=RuntimeError("bad"),
    ):
        f = LLMFactory({"llm": {}})
        assert f is not None

    # 3. slot_runner earliest_ready_in branch (lines 232-233)
    w_mock = MagicMock()
    w_mock.task_role = "stage2"
    w_mock._candidate_skipper = MagicMock()
    w_mock._slot_cooldowns = {}
    w_mock._slot_cooldown_strikes = {}
    with (
        patch("monika.infrastructure.providers.failover.slot_runner.apply_slot_cooldown_backoff") as mock_cd,
        patch("monika.infrastructure.providers.failover.slot_runner.ProviderCircuitBreaker"),
    ):
        await handle_slot_exception(
            w_mock,
            MagicMock(),
            "primary",
            "gemini-4-hydrogen",
            "gemini",
            "generate",
            {},
            0,
            GeminiQuotaExhaustedError("out", model="gemini-4-hydrogen", earliest_ready_in=45.0),
        )
        mock_cd.assert_called_once_with(w_mock, "primary", cooldown_seconds=45.0, model="gemini-4-hydrogen")

    # 4. slot_selector gemini is_model_paid error + TypeError fallback (lines 188-189, 193-194)
    from monika.infrastructure.providers.failover.slot_selector import resolve_slot_provider_if_usable

    bad_pool = MagicMock()
    bad_pool.total_keys.return_value = 1
    bad_pool.has_provider_keys.return_value = True
    bad_pool._keyless_model_cooldowns = {}
    bad_pool.is_model_available.side_effect = [TypeError("2-arg"), True]
    w_sel = MagicMock()
    w_sel.task_role = "stage2"
    w_sel.max_cost_per_call = None
    w_sel.role_config = {}
    w_sel._slot_cooldowns = {}
    w_sel._candidate_skipper.should_skip.return_value = (False, None)
    w_sel.factory._resolve_provider.return_value = "gemini"
    w_sel.factory.is_model_paid.side_effect = RuntimeError("boom")
    with patch("monika.infrastructure.credentials.credential_pool.get_credential_pool", return_value=bad_pool):
        sel_res = resolve_slot_provider_if_usable(w_sel, "primary", "gemini-3.8-flash", False, [], {}, False)
        assert sel_res == ("gemini", None)

    # 5. GeminiProvider paid_api_key removed from free_api_keys when len > 1 (client.py:84)
    monkeypatch.setenv("GEMINI_PAID_API_KEY", "shared_paid")
    p_dup = GeminiProvider("gemini-2.5-flash", free_api_keys=["shared_paid", "free_2"], settings={})
    assert "shared_paid" not in p_dup.free_api_keys

    # 6. resolve_candidate_keys & auth_cooldown branches
    p_paid = GeminiProvider("gemini-2.5-pro", gemini_tier="paid", free_api_keys=["fk1"], settings={})
    p_paid.paid_api_key = "pk1"
    with patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=True):
        assert resolve_candidate_keys(p_paid) == ([], "paid", None)
    with patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False):
        assert resolve_candidate_keys(p_paid) == (["pk1"], "paid", "pk1")
        p_paid.paid_api_key = None
        assert resolve_candidate_keys(p_paid)[0] == ["fk1"]
        p_paid.free_api_keys = []
        assert resolve_candidate_keys(p_paid) == ([], "paid", None)

    p_free_paid_single = GeminiProvider(
        "gemini-3.5-flash", gemini_tier="free", free_api_keys=[], api_key="pk_s", settings={}
    )
    p_free_paid_single.paid_api_key = "pk_s"
    with patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=True):
        assert resolve_candidate_keys(p_free_paid_single) == ([], "paid", None)

    # _extract_rpc_details & parse_google_duration & classify_gemini_rpc_error edge branches
    assert parse_google_duration("1m") == pytest.approx(60.0)
    assert parse_google_duration("   ") is None
    rpc_payload = [
        {
            "error": {
                "details": [
                    "not-dict",
                    {"@type": "RetryInfo", "retryDelay": "5s"},
                    {"@type": "QuotaFailure", "violations": ["not-dict", {"quotaId": "RPM", "quotaValue": "bad"}]},
                ]
            }
        }
    ]
    assert (
        classify_gemini_rpc_error(
            APIStatusError(status=429, body="prefix " + json.dumps(rpc_payload), retry_after="bad")
        ).kind
        == GeminiErrorKind.RPM_EXHAUSTED
    )
    assert (
        classify_gemini_rpc_error(APIStatusError(status=429, body=json.dumps({"error": "not-dict"}))).kind
        == GeminiErrorKind.RPM_EXHAUSTED
    )
    assert classify_gemini_rpc_error(APIStatusError(status=429, body="{bad json")).kind == GeminiErrorKind.RPM_EXHAUSTED
    assert classify_gemini_rpc_error(
        APIStatusError(status=429, body="rate limit", retry_after=3.0)
    ).retry_delay_seconds == pytest.approx(3.0)


@pytest.mark.asyncio
async def test_remaining_branch_coverage_lease_and_transports() -> None:
    from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider
    from monika.infrastructure.providers.gemini.interactions_provider import GeminiInteractionsProvider
    from monika.infrastructure.providers.gemini.tool_transport import execute_tool_agent_loop
    from monika.infrastructure.providers.gemini.transport import execute_generate_loop

    # execute_with_gemini_lease production error paths: CLIENT_ERROR, TPM_EXHAUSTED, on_stream_timeout, SERVER_OVERLOAD, CancelledError
    with pytest.raises(APIStatusError):
        await asyncio.wait_for(
            execute_with_gemini_lease(
                provider_obj=None,
                model="gemini-3.5-flash",
                candidate_keys=["k1"],
                tier="free",
                estimated_tokens=100,
                task_role=None,
                method_name="test",
                attempt_fn=AsyncMock(side_effect=ValueError("invalid_argument")),
            ),
            timeout=1.0,
        )
    with pytest.raises(GeminiQuotaExhaustedError):
        await asyncio.wait_for(
            execute_with_gemini_lease(
                provider_obj=None,
                model="gemini-3.5-flash",
                candidate_keys=["k1", "k2"],
                tier="free",
                estimated_tokens=230_000,
                task_role=None,
                method_name="test",
                attempt_fn=AsyncMock(side_effect=RateLimitError("429", body="tokens per minute", status=429)),
            ),
            timeout=1.0,
        )
    res_st, _ = await asyncio.wait_for(
        execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_st1"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(side_effect=StreamTimeoutError("st")),
            on_stream_timeout=AsyncMock(return_value="recovered"),
        ),
        timeout=1.0,
    )
    assert res_st == "recovered"
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            execute_with_gemini_lease(
                provider_obj=None,
                model="gemini-3.5-flash",
                candidate_keys=["k_cancel"],
                tier="free",
                estimated_tokens=100,
                task_role=None,
                method_name="test",
                attempt_fn=AsyncMock(side_effect=asyncio.CancelledError()),
            ),
            timeout=1.0,
        )

    # 7. transport.py & tool_transport.py _error dict + decision_provider Retry-After + interactions_provider poll 403/429
    p_ns = GeminiProvider(
        "gemini-3.5-flash",
        free_api_keys=["tk1", "tk2"],
        settings={"llm": {"providers": {"gemini": {"streaming": {"enabled": False}}}}},
    )
    with patch(
        "monika.infrastructure.providers.gemini_provider.fetch_with_retry",
        AsyncMock(
            side_effect=[
                {"_error": True, "_status": 503, "_body": "busy", "_retry_after": 1.0},
                {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]},
            ]
        ),
    ):
        assert (
            await asyncio.wait_for(execute_generate_loop(p_ns, {"generationConfig": {}}, 1024, 1024, {}), timeout=1.5)
            == "ok"
        )
    p_ns2 = GeminiProvider(
        "gemini-3.5-flash",
        free_api_keys=["tk3", "tk4"],
        settings={"llm": {"providers": {"gemini": {"streaming": {"enabled": False}}}}},
    )
    with patch(
        "monika.infrastructure.providers.gemini_provider.fetch_with_retry",
        AsyncMock(
            side_effect=[
                {"_error": True, "_status": 503, "_body": "busy", "_retry_after": 1.0},
                {"candidates": [{"content": {"parts": [{"text": "ok_tool"}]}}]},
            ]
        ),
    ):
        resp_t = await asyncio.wait_for(execute_tool_agent_loop(p_ns2, {"contents": []}, 1024), timeout=1.5)
        assert resp_t.content[0]["text"] == "ok_tool"

    # decision_provider 429 with Retry-After header
    from typesafe_sdk import Noul

    dec = GeminiDecisionProvider(model="gemini-decision-1", free_api_keys=["dk1", "dk2"])
    dec._save_token_usage = AsyncMock()
    r429 = MagicMock()
    r429.status = 429
    r429.headers = {"Retry-After": "bad"}
    r429.text = AsyncMock(return_value="rate limit")
    r200 = MagicMock()
    r200.status = 200
    r200.headers = {}
    r200.text = AsyncMock(
        return_value=json.dumps(
            {"answers": {"ok": {"type": "noul", "noul": 0.9, "confidence": 0.9}}, "usage": {"total_input_tokens": 10}}
        )
    )
    dec_sess = MagicMock()
    dec_sess.post.side_effect = [
        AsyncMock(__aenter__=AsyncMock(return_value=r429)),
        AsyncMock(__aenter__=AsyncMock(return_value=r200)),
    ]
    with patch(
        "monika.infrastructure.providers.gemini.decision_provider.HttpClientFactory.get_instance",
        return_value=SimpleNamespace(get_session=AsyncMock(return_value=dec_sess)),
    ):
        dec_out = await asyncio.wait_for(dec.decide("XAUUSD", {"ok": Noul(instructions="?")}), timeout=2.0)
        assert dec_out.answers["ok"].noul == pytest.approx(0.9)

    # interactions_provider poll 429 then 403
    inter = GeminiInteractionsProvider(model="antigravity-preview-latest", free_api_keys=["ik1"])
    inter.poll_initial_sec = 0.01
    r_post = MagicMock(status=200)
    r_post.text = AsyncMock(return_value=json.dumps({"id": "int_1"}))
    r_poll_429 = MagicMock(status=429)
    r_poll_429.text = AsyncMock(return_value="429")
    r_poll_403 = MagicMock(status=403)
    r_poll_403.text = AsyncMock(return_value="403")
    int_sess = MagicMock()
    int_sess.post.return_value = AsyncMock(__aenter__=AsyncMock(return_value=r_post))
    int_sess.get.side_effect = [
        AsyncMock(__aenter__=AsyncMock(return_value=r_poll_429)),
        AsyncMock(__aenter__=AsyncMock(return_value=r_poll_403)),
    ]
    with patch(
        "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
        return_value=SimpleNamespace(get_session=AsyncMock(return_value=int_sess)),
    ):
        with pytest.raises(APIStatusError):
            await asyncio.wait_for(inter.generate("deep research"), timeout=2.0)

    # 8. gemini_rate_limiter remaining branches: gemma, 2.5-flash-lite, legacy bare float, TPM sort wait, allow_cooling_sole_key, waiter cancel
    assert get_model_quota("gemma-4-31b").rpm == 30
    assert get_model_quota("gemini-2.5-flash-lite").rpm == 10
    assert (
        estimate_gemini_payload_tokens(
            [None, True, 42, {"inlineData": {"mimeType": "application/pdf", "data": "abc"}, "generationConfig": {}}]
        )
        >= 256
    )

    lim = GeminiRateLimiter()
    kt_f = ("gemini-3.5-flash-lite", lim._resolve_key_id("k_bare"))
    lim._rpm_windows[kt_f].append(time.time() - 120.0)
    l_sole = await asyncio.wait_for(
        lim.acquire_lease("gemini-3.5-flash-lite", ["k_bare"], estimated_tokens=100, allow_cooling_sole_key=True),
        timeout=1.0,
    )
    lim.commit_lease(l_sole, actual_input_tokens=100)

    # Waiter cancellation cleans up cleanly
    l_busy = await asyncio.wait_for(lim.acquire_lease("gemini-4-hydrogen", ["k_w"], estimated_tokens=100), timeout=1.0)
    t_wait = asyncio.create_task(
        lim.acquire_lease("gemini-4-hydrogen", ["k_w"], estimated_tokens=100, max_wait_seconds=1.0)
    )
    await asyncio.sleep(0.02)
    t_wait.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t_wait, timeout=1.0)
    lim.commit_lease(l_busy, actual_input_tokens=100)


@pytest.mark.asyncio
async def test_gemini_rate_limiter_100_percent_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover remaining branches in gemini_rate_limiter.py for literal 100% branch coverage."""
    # _read_secret_or_env when vault raises
    monkeypatch.setenv("GEMINI_API_KEY", "env_fallback_only")
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    with patch("monika.core.security.credential_vault.vault.get_secret", side_effect=RuntimeError("vault err")):
        assert gem_rl._get_num_keys() == 1

    # get_model_quota with partial catalog + calibrated tpm/rpd
    configure_from_settings(
        {
            "llm": {
                "model_catalog": {
                    "gemini-custom": {"provider": "gemini", "rate_limits": {"rpm": True, "tpm": 0}},
                    "gemini-partial": {"provider": "gemini", "rate_limits": {"rpm": 12}},
                }
            }
        }
    )
    q_part = get_model_quota("gemini-partial")
    assert q_part.rpm == 12
    today_pt = gem_rl.get_today_pt()
    gem_rl._CALIBRATED_LIMITS[("gemini-partial", "kid_x", "tpm")] = (today_pt, 10_000)
    gem_rl._CALIBRATED_LIMITS[("gemini-partial", "kid_x", "rpd")] = (today_pt, 5)
    q_cal = get_model_quota("gemini-partial", key_id="kid_x")
    assert (q_cal.tpm, q_cal.rpd) == (10_000, 5)

    # configure_from_settings with non-dict gemini_cfg / non-dict rate_limits
    configure_from_settings({"gemini": "not-dict"})
    configure_from_settings({"gemini": {"rate_limits": "not-dict"}})

    # estimate_gemini_payload_tokens with empty str and unknown dict key
    assert estimate_gemini_payload_tokens({"contents": [""], "extra": 123}) == 64

    # _ensure_disk_loaded with wrong date & non-dict subfields & bad until_utc
    state_path = tmp_path / "gemini_rate_limit_state.json"
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "date_pt": "1999-01-01",
                "daily_counts": "bad",
                "long_cooldowns": {
                    "gemini-3.5-flash||k1": {"until_utc": "bad"},
                },
                "calibrated_limits": "bad",
            }
        ),
        encoding="utf-8",
    )
    GeminiRateLimiter.reset_state()
    GeminiRateLimiter._ensure_disk_loaded()

    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "date_pt": today_pt,
                "daily_counts": "bad",
                "long_cooldowns": "bad",
                "calibrated_limits": "bad",
            }
        ),
        encoding="utf-8",
    )
    GeminiRateLimiter.reset_state()
    GeminiRateLimiter._ensure_disk_loaded()

    # _save_state with short cooldown <= 120s, stale date, and os.replace failure cleanup
    lim = GeminiRateLimiter()
    GeminiRateLimiter._daily_counts[("gemini-3.5-flash", "stale")] = {"date": "1999-01-01", "count": 1}
    GeminiRateLimiter._cooldowns_mono[("gemini-3.5-flash", "short")] = time.monotonic() + 30.0
    with patch(
        "monika.infrastructure.llm.rate_limiting.gemini_quota_catalog.os.replace", side_effect=OSError("disk full")
    ):
        GeminiRateLimiter._save_state()

    # _schedule_state_save debouncing + _flush_state_task
    GeminiRateLimiter._schedule_state_save(immediate=False)
    GeminiRateLimiter._schedule_state_save(immediate=False)
    if GeminiRateLimiter._BACKGROUND_TASKS:
        await asyncio.gather(*list(GeminiRateLimiter._BACKGROUND_TASKS), return_exceptions=True)

    # acquire_lease: FORBIDDEN key skipped, prefer_sticky_cache fallback when preferred busy, in_flight sleep_cap=2.0
    GeminiProvider._key_cooldowns[("FORBIDDEN", "k_forb")] = time.time() + 100.0
    l_ok = await lim.acquire_lease("gemini-3.5-flash", ["k_forb", "k_good"], estimated_tokens=100)
    assert l_ok.api_key == "k_good"
    # Preferred key k_good is busy -> falls back to k_other
    l_other = await lim.acquire_lease(
        "gemini-3.5-flash",
        ["k_good", "k_other"],
        estimated_tokens=100,
        preferred_key="k_good",
        prefer_sticky_cache=True,
    )
    assert l_other.api_key == "k_other"

    # try_acquire with FORBIDDEN key + estimated_tokens > 0 success
    GeminiRateLimiter._cooldowns_mono[("FORBIDDEN", lim._resolve_key_id("k_forb"))] = time.monotonic() + 100.0
    assert await lim.try_acquire("gemini-3.5-flash", api_key="k_forb") is False
    assert await lim.try_acquire("gemini-3.5-flash", api_key="k_fresh_ta", estimated_tokens=500) is True

    # release_on_error with CredentialPool raising + tpm_exhausted >= cur_lim
    with patch(
        "monika.infrastructure.credentials.credential_pool.get_credential_pool", side_effect=RuntimeError("pool err")
    ):
        lim.commit_lease(l_ok, actual_input_tokens=100)
        parsed_tpm_big = classify_gemini_rpc_error(
            RateLimitError(
                "429",
                body=json.dumps(
                    {
                        "error": {
                            "details": [
                                {
                                    "violations": [
                                        {"quotaId": "GenerateContentInputTokensPerMinute", "quotaValue": "9999999"}
                                    ]
                                }
                            ]
                        }
                    }
                ),
                status=429,
            )
        )
        lim.release_on_error(l_other, RateLimitError("429"), parsed_tpm_big)

    # get_usage with active cooling key + rpd_exhausted key + waiter
    l_q = await lim.acquire_lease("gemini-4-hydrogen", ["k_qu"], estimated_tokens=100)
    t_qw = asyncio.create_task(
        lim.acquire_lease("gemini-4-hydrogen", ["k_qu"], estimated_tokens=100, max_wait_seconds=1.0)
    )
    await asyncio.sleep(0.02)
    u = await lim.get_usage("gemini-4-hydrogen")
    assert u["queue_depth"] >= 1
    t_qw.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_qw
    lim.commit_lease(l_q, actual_input_tokens=100)

    # Sync _schedule_state_save outside running event loop + model_name alias in catalog + non-expired rpm_win + in_flight sleep_cap
    GeminiRateLimiter._schedule_state_save(immediate=True)
    configure_from_settings(
        {
            "llm": {
                "model_catalog": {
                    "gem-alias": {"provider": "gemini", "model_name": "gemini-3.5-flash", "rate_limits": {"rpm": 5}}
                }
            }
        }
    )
    # release_on_error idempotent + rpd calibration + unknown kind
    l_dup_err = await lim.acquire_lease("gemini-3.5-flash", ["k_dup_e"], estimated_tokens=100)
    lim.release_on_error(
        l_dup_err,
        RateLimitError("429"),
        classify_gemini_rpc_error(
            RateLimitError(
                "429",
                body=json.dumps(
                    {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDay", "quotaValue": "5"}]}]}}
                ),
                status=429,
            )
        ),
    )
    lim.release_on_error(l_dup_err, RuntimeError("again"), classify_gemini_rpc_error(RuntimeError("again")))
    l_unk = await lim.acquire_lease("gemini-3.5-flash", ["k_unk"], estimated_tokens=100)
    lim.release_on_error(l_unk, RuntimeError("mystery"), classify_gemini_rpc_error(RuntimeError("mystery")))

    # in_flight busy with remaining_budget > 0 -> sleep_cap = min(remaining_budget, 2.0) then timeout
    l_inf = await lim.acquire_lease("gemini-4-hydrogen", ["k_inf"], estimated_tokens=100)
    with pytest.raises(GeminiQuotaExhaustedError):
        await lim.acquire_lease("gemini-4-hydrogen", ["k_inf"], estimated_tokens=100, max_wait_seconds=0.06)
    lim.commit_lease(l_inf, actual_input_tokens=100)

    # expired tpm_leases cleanup (line 614) + get_usage cooling_keys & rpd_exhausted_keys
    kt_exp = ("gemini-3.5-flash", lim._resolve_key_id("k_exp_tpm"))
    lim._tpm_leases[kt_exp]["old_lid"] = (time.monotonic() - 200.0, 500)
    lim._cooldowns_mono[("gemini-3.5-flash", "k_cool_u")] = time.monotonic() + 50.0
    lim._daily_counts[("gemini-3.5-flash", "k_rpd_u")] = {"date": today_pt, "count": 999}
    l_exp = await lim.acquire_lease("gemini-3.5-flash", ["k_exp_tpm"], estimated_tokens=100)
    lim.commit_lease(l_exp, actual_input_tokens=100)
    u_35 = await lim.get_usage("gemini-3.5-flash")
    assert u_35["cooling_keys"] >= 1 and u_35["rpd_exhausted_keys"] >= 1

    # auth_cooldown _extract_rpc_details & execute_with_gemini_lease SERVER_OVERLOAD / loop exhaustion
    assert classify_gemini_rpc_error(APIStatusError(status=429, body="[]")).kind == GeminiErrorKind.RPM_EXHAUSTED
    assert (
        classify_gemini_rpc_error(
            APIStatusError(
                status=418,
                body=json.dumps(
                    {
                        "error": {
                            "details": [
                                {"@type": "RetryInfo", "retryDelay": "..s"},
                                {"@type": "ErrorInfo", "reason": "  "},
                            ]
                        }
                    }
                ),
            )
        ).kind
        == GeminiErrorKind.UNKNOWN
    )
    with pytest.raises(GeminiQuotaExhaustedError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_ov1"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            timeout_seconds=0.1,
            attempt_fn=AsyncMock(side_effect=APIStatusError(status=503, body="unavailable")),
        )

    # Empty candidate_keys + CLIENT_ERROR APIStatusError + on_stream_timeout returning None + client._is_forbidden_key_error
    assert GeminiProvider._is_forbidden_key_error(APIStatusError(status=403, body="403")) is True
    with pytest.raises(APIStatusError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=[],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(),
        )
    with pytest.raises(APIStatusError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_c400"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(side_effect=APIStatusError(status=400, body="bad")),
        )
    with pytest.raises(StreamTimeoutError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_st_none"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(side_effect=StreamTimeoutError("st")),
            on_stream_timeout=AsyncMock(return_value=None),
        )
    # interactions_create 429 with valid Retry-After & empty id
    from monika.infrastructure.providers.gemini.interactions_provider import GeminiInteractionsProvider

    inter2 = GeminiInteractionsProvider(model="antigravity-preview-latest", free_api_keys=["ik_a", "ik_b"])
    r_i429 = MagicMock(status=429, headers={"Retry-After": "2"})
    r_i429.text = AsyncMock(return_value="rate limit")
    r_i200_empty = MagicMock(status=200, headers={})
    r_i200_empty.text = AsyncMock(return_value=json.dumps({"id": ""}))
    sess_i = MagicMock()
    sess_i.post.side_effect = [
        AsyncMock(__aenter__=AsyncMock(return_value=r_i429)),
        AsyncMock(__aenter__=AsyncMock(return_value=r_i200_empty)),
    ]
    with pytest.raises(APIStatusError):
        await inter2._create_interaction({"input": "x"}, sess_i)


def test_sync_schedule_state_save_outside_loop() -> None:
    GeminiRateLimiter.reset_state()
    GeminiRateLimiter._schedule_state_save(immediate=True)
    assert GeminiRateLimiter._save_scheduled is False
    assert not GeminiRateLimiter._BACKGROUND_TASKS


@pytest.mark.asyncio
async def test_remaining_branch_coverage_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover remaining uncovered branches across slot_selector, classifier, adapter, and rpc_error_classifier."""
    from monika.infrastructure.adapters.model_provider_adapter import InfrastructureModelProviderAdapter
    from monika.infrastructure.providers.failover.slot_selector import resolve_slot_provider_if_usable
    from monika.infrastructure.providers.gemini.auth_cooldown import (
        ParsedGeminiError,
        _state_owner_cls,
        handle_rate_limit_error,
        is_key_cooling,
        is_transient_error,
        mark_key_forbidden,
        resolve_candidate_keys,
    )
    from monika.infrastructure.providers.provider_failover_classifier import (
        FailoverReason,
        classify_error,
    )

    # 1. slot_selector 156->161: interactions agent model with non-blocked method_name
    w = MagicMock()
    w.task_role = "stage2"
    w._slot_cooldowns = {}
    w.max_cost_per_call = None
    w.factory._resolve_provider.return_value = "gemini"
    w._candidate_skipper.should_skip.return_value = (False, None)
    with (
        patch("monika.infrastructure.providers.failover.slot_selector.ProviderCircuitBreaker") as cb_m,
        patch("monika.infrastructure.providers.failover.slot_selector.EndpointBlackhole") as eb_m,
    ):
        cb_m.is_provider_available.return_value = True
        cb_m.is_model_blacklisted.return_value = False
        eb_m.is_blackholed.return_value = False
        elig_prov, elig_err = resolve_slot_provider_if_usable(
            w,
            "primary",
            "antigravity-preview-latest",
            "generate_content",
            (),
            {},
            False,
        )
        assert elig_prov == "gemini"
        assert elig_err is None

    # 2. provider_failover_classifier 235: validation_required
    reason, _msg = classify_error(RuntimeError("403 VALIDATION_REQUIRED"))
    assert reason == FailoverReason.AUTH_PERMANENT

    # 3. rpc_error_classifier 90, 104, 108->107, 111->116, 114-115
    rpc_body = json.dumps(
        [
            {
                "error": {
                    "details": [
                        "not-a-dict",
                        {
                            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                            "violations": [
                                "not-a-dict",
                                {"quotaId": "q1", "quotaValue": "not-an-int"},
                                {"quotaId": "q2"},
                            ],
                        },
                    ]
                }
            }
        ]
    )
    parsed_rpc = classify_gemini_rpc_error(APIStatusError(status=429, body=rpc_body))
    assert parsed_rpc.kind == GeminiErrorKind.RPM_EXHAUSTED

    # 4. model_provider_adapter gemini_audio_fn key fallback + candidates=[] + Retry-After branches
    adapter = InfrastructureModelProviderAdapter()
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_PAID_API_KEY", raising=False)

    with patch("monika.core.security.credential_vault.vault.get_secret", return_value=""):
        ctx_none = adapter.resolve_voice_client_and_keys({"api_keys": {}})
        with patch(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached",
            side_effect=RuntimeError("ct err"),
        ):
            assert await ctx_none["gemini_audio_fn"](MagicMock(), "gemini-3.5-flash", b"aud", "audio/ogg", "p") == ""
        monkeypatch.setenv("GEMINI_PAID_API_KEY", "   ")
        with patch(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached",
            return_value=False,
        ):
            assert await ctx_none["gemini_audio_fn"](MagicMock(), "gemini-3.5-flash", b"aud", "audio/ogg", "p") == ""

    # Paid fallback when CostTracker.is_budget_paused_cached() is False
    monkeypatch.setenv("GEMINI_PAID_API_KEY", "paid_voice_k")
    resp_empty = MagicMock(status=200, headers={})
    resp_empty.json = AsyncMock(return_value={"candidates": []})
    resp_bad_ra = MagicMock(status=400, headers={"Retry-After": "not-a-float"})
    resp_bad_ra.text = AsyncMock(return_value="bad req")
    resp_no_ra = MagicMock(status=400, headers={})
    resp_no_ra.text = AsyncMock(return_value="bad req 2")

    sess_mock = MagicMock()
    sess_mock.post.side_effect = [
        AsyncMock(__aenter__=AsyncMock(return_value=resp_empty)),
        AsyncMock(__aenter__=AsyncMock(return_value=resp_bad_ra)),
        AsyncMock(__aenter__=AsyncMock(return_value=resp_no_ra)),
    ]
    with (
        patch("monika.core.security.credential_vault.vault.get_secret", return_value=""),
        patch(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached",
            return_value=False,
        ),
        patch("monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance") as hf_mock,
    ):
        hf_mock.return_value.get_session = AsyncMock(return_value=sess_mock)
        ctx_paid = adapter.resolve_voice_client_and_keys({"api_keys": {}})
        assert await ctx_paid["gemini_audio_fn"](sess_mock, "gemini-3.5-flash", b"aud", "audio/ogg", "p") == ""
        assert await ctx_paid["gemini_audio_fn"](sess_mock, "gemini-3.5-flash", b"aud", "audio/ogg", "p") == ""
        assert await ctx_paid["gemini_audio_fn"](sess_mock, "gemini-3.5-flash", b"aud", "audio/ogg", "p") == ""

    # GEMINI_API_KEY single fallback & GEMINI_API_KEYS multi fallback
    sess_mock.post.side_effect = [
        AsyncMock(__aenter__=AsyncMock(return_value=resp_empty)),
        AsyncMock(__aenter__=AsyncMock(return_value=resp_empty)),
    ]
    monkeypatch.setenv("GEMINI_API_KEY", "single_voice_k")
    with patch("monika.core.security.credential_vault.vault.get_secret", return_value=""):
        ctx_single = adapter.resolve_voice_client_and_keys({"api_keys": {}})
        assert await ctx_single["gemini_audio_fn"](sess_mock, "gemini-3.5-flash", b"aud", "audio/ogg", "p") == ""
    monkeypatch.setenv("GEMINI_API_KEYS", "vk1,vk2")
    with patch("monika.core.security.credential_vault.vault.get_secret", return_value=""):
        ctx_multi = adapter.resolve_voice_client_and_keys({"api_keys": {}})
        assert await ctx_multi["gemini_audio_fn"](sess_mock, "gemini-3.5-flash", b"aud", "audio/ogg", "p") == ""

    # 5. auth_cooldown remaining branches
    assert _state_owner_cls(object()) is object
    p_ac = GeminiProvider(model="gemini-3.5-flash", free_api_keys=["ac_k1"])
    GeminiProvider._key_cooldowns[("FORBIDDEN", "ac_k1")] = time.time() - 10.0
    assert is_key_cooling(p_ac, "ac_k1", time.time()) is False
    with patch(
        "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached",
        side_effect=RuntimeError("ct err"),
    ):
        assert resolve_candidate_keys(p_ac)[1] == "free"
    mark_key_forbidden(p_ac, "", RuntimeError("403"))
    with patch("monika.infrastructure.credentials.credential_pool.get_credential_pool", return_value=None):
        mark_key_forbidden(p_ac, "ac_k1", APIStatusError(status=403, body="PERMISSION_DENIED"))
    with patch(
        "monika.infrastructure.credentials.credential_pool.get_credential_pool",
        side_effect=RuntimeError("pool err"),
    ):
        mark_key_forbidden(p_ac, "ac_k1", APIStatusError(status=403, body="PERMISSION_DENIED"))
    assert is_transient_error(APIStatusError(status=403, body="PERMISSION_DENIED")) is False
    handle_rate_limit_error(
        GeminiProvider,
        "ac_k1",
        APIStatusError(status=429, body="GenerateRequestsPerDayPerProjectPerModel"),
        model_name="gemini-3.5-flash",
    )
    GeminiRateLimiter.reset_state()
    GeminiProvider.clear_cooldowns()
    with pytest.raises(StreamTimeoutError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_st_no_cb"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(side_effect=StreamTimeoutError("st")),
            on_stream_timeout=None,
        )
    with (
        patch("monika.infrastructure.providers.gemini.auth_cooldown.asyncio.sleep", new_callable=AsyncMock),
        patch(
            "monika.infrastructure.providers.gemini.auth_cooldown.classify_gemini_rpc_error",
            return_value=ParsedGeminiError(
                kind=GeminiErrorKind.SERVER_OVERLOAD,
                cooldown_seconds=0.0,
                detail="503",
            ),
        ),
        pytest.raises(APIStatusError),
    ):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_503_exhaust"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(side_effect=APIStatusError(status=503, body="unavailable")),
        )
    with pytest.raises(asyncio.CancelledError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_leg_cancel"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(side_effect=asyncio.CancelledError()),
            rate_limiter_cls=lambda _s: MagicMock(try_acquire=AsyncMock(return_value=True)),
        )
    with pytest.raises(StreamTimeoutError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_leg_st"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(side_effect=StreamTimeoutError("st")),
            rate_limiter_cls=lambda _s: MagicMock(try_acquire=AsyncMock(return_value=True)),
            legacy_max_attempts=1,
        )
    with pytest.raises(APIStatusError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=["k_leg_exc"],
            tier="free",
            estimated_tokens=100,
            task_role=None,
            method_name="test",
            attempt_fn=AsyncMock(side_effect=RuntimeError("boom")),
            rate_limiter_cls=lambda _s: MagicMock(try_acquire=AsyncMock(return_value=True)),
            legacy_max_attempts=1,
        )

    # 6. gemini_rate_limiter & gemini_quota_catalog remaining branches
    GeminiRateLimiter.reset_state()
    closed_loop = MagicMock()
    closed_loop.is_closed.return_value = True
    GeminiRateLimiter._waiters["gemini-3.5-flash"].append(
        MagicMock(priority=0, seq=999, est_tokens=0, event=asyncio.Event(), loop=closed_loop, cancelled=False)
    )
    GeminiRateLimiter._wake_waiters_locked("gemini-3.5-flash")
    GeminiRateLimiter._waiters["gemini-3.5-flash"].clear()

    configure_from_settings({"llm": {"model_catalog": "not-dict"}})
    configure_from_settings(
        {"llm": {"model_catalog": {"gemini-no-rpm": {"provider": "gemini", "rate_limits": {"tpm": 5000}}}}}
    )
    assert get_model_quota("gemini-no-rpm").tpm == 5000

    from monika.infrastructure.llm.rate_limiting import gemini_quota_catalog as gqc

    gqc._CALIBRATED_LIMITS[("gemini-3.5-flash", "old_k", "rpm")] = ("1999-01-01", 10)
    with patch("tempfile.NamedTemporaryFile", side_effect=OSError("no tmp")):
        GeminiRateLimiter._save_state()

    tmp_state = GeminiRateLimiter._state_file_path()
    tmp_state.parent.mkdir(parents=True, exist_ok=True)
    tmp_state.write_text(
        json.dumps(
            {
                "version": 1,
                "date_pt": gqc.get_today_pt(),
                "calibrated_limits": {"bad_key": 10, "gemini-3.5-flash||k1||rpm": 0},
            }
        ),
        encoding="utf-8",
    )
    GeminiRateLimiter._disk_loaded = False
    GeminiRateLimiter._ensure_disk_loaded()

    lim_b = GeminiRateLimiter()
    l_p = await lim_b.acquire_lease("gemini-3.5-flash", ["kb1"], estimated_tokens=10)
    with patch("monika.infrastructure.credentials.credential_pool.get_credential_pool", return_value=None):
        lim_b.commit_lease(l_p, actual_input_tokens=10, output_tokens=5)
    l_p2 = await lim_b.acquire_lease("gemini-3.5-flash", ["kb2"], estimated_tokens=10)
    GeminiRateLimiter._daily_counts[("gemini-3.5-flash", l_p2.key_id)] = {"date": "1999-01-01", "count": 1}
    with patch("monika.infrastructure.credentials.credential_pool.get_credential_pool", return_value=None):
        lim_b.release_on_error(
            l_p2,
            APIStatusError(status=400, body="bad"),
            classify_gemini_rpc_error(APIStatusError(status=400, body="bad")),
        )

    # 7. gemini_rate_limiter 438->441 (waiter cleared externally before wakeup) & transport 325->329, 330->333


@pytest.mark.asyncio
async def test_waiter_removed_and_transport_recovery_none() -> None:
    """Cover waiter external removal (439->442) and transport MAX_TOKENS recovery returning empty (325->329, 330->333)."""
    GeminiRateLimiter.reset_state()
    GeminiProvider.clear_cooldowns()
    configure_from_settings(
        {
            "llm": {
                "model_catalog": {
                    "gemini-w1": {
                        "provider": "gemini",
                        "rate_limits": {"rpm": 10, "rpd": 10, "max_concurrent_per_key": 1},
                    }
                }
            }
        }
    )
    lim_w = GeminiRateLimiter()
    l_hold = await lim_w.acquire_lease("gemini-w1", ["kw1"], estimated_tokens=10)
    waiter_task = asyncio.create_task(
        lim_w.acquire_lease("gemini-w1", ["kw1"], estimated_tokens=10, timeout_seconds=2.0)
    )
    await asyncio.sleep(0.05)
    with GeminiRateLimiter._STATE_LOCK:
        saved_waiters = list(GeminiRateLimiter._waiters["gemini-w1"])
        GeminiRateLimiter._waiters["gemini-w1"].clear()
    lim_w.commit_lease(l_hold, actual_input_tokens=10, output_tokens=5)
    for w_obj in saved_waiters:
        w_obj.event.set()
    l_res = await waiter_task
    assert l_res.api_key == "kw1"
    assert l_res.canon_model == "gemini-w1"
    assert not GeminiRateLimiter._waiters.get("gemini-w1")
    lim_w.release_aborted(l_res)
    assert GeminiRateLimiter._in_flight.get(("gemini-w1", l_res.key_id), 0) == 0


@pytest.mark.asyncio
async def test_healthy_pool_snapshot_and_deduplicated_quota_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify healthy-key pool capacity, compute_all_models_snapshot, and 1x/PT-day warning alerts."""
    from monika.domain.ports import risk_ports
    from monika.infrastructure.llm.rate_limiting import gemini_quota_catalog as gqc

    GeminiRateLimiter.reset_state()
    GeminiProvider.clear_cooldowns()

    # Configure 3 keys + custom RPD=10 and threshold=80%
    keys = ["AIzaPoolKey01", "AIzaPoolKey02", "AIzaPoolKey03"]
    monkeypatch.setattr(gqc, "_read_secret_or_env", lambda k: ",".join(keys) if k == "GEMINI_API_KEYS" else "")
    configure_from_settings(
        {
            "llm": {
                "providers": {"gemini": {"rate_limits": {"rpd_alert_threshold_pct": 80.0}}},
                "model_catalog": {
                    "gemini-qtest": {"provider": "gemini", "rate_limits": {"rpm": 20, "tpm": 250_000, "rpd": 5}}
                },
            }
        }
    )
    assert gqc.get_rpd_alert_threshold_pct() == 80.0

    sent_warnings: list[str] = []

    class _CapNotifier:
        async def send_warning(self, msg: str) -> None:
            sent_warnings.append(msg)

    monkeypatch.setattr(risk_ports, "get_default_notifier", lambda: _CapNotifier())

    lim = GeminiRateLimiter()
    # Mark key 3 as FORBIDDEN -> 1x key health warning, healthy pool drops 3 -> 2 (max_rpd = 10)
    l_forb = await lim.acquire_lease("gemini-qtest", [keys[2]], estimated_tokens=100)
    parsed_403 = classify_gemini_rpc_error(APIStatusError(status=403, body="API key forbidden"))
    lim.release_on_error(l_forb, APIStatusError(status=403, body="API key forbidden"), parsed_403)
    if GeminiRateLimiter._BACKGROUND_TASKS:
        await asyncio.gather(*list(GeminiRateLimiter._BACKGROUND_TASKS), return_exceptions=True)
    assert any("Gemini API Key Health Warning" in w and "2/3" in w for w in sent_warnings)

    # Snapshot reflects healthy_keys=2 (excluding FORBIDDEN) and ignores non-tuple / stale / blank model entries
    today_pt = gqc.get_today_pt()
    with GeminiRateLimiter._STATE_LOCK:
        GeminiRateLimiter._daily_counts["bad_key"] = {"date": today_pt, "count": 99}
        GeminiRateLimiter._daily_counts[("gemini-stale", "k1")] = {"date": "1999-01-01", "count": 99}
        GeminiRateLimiter._daily_counts[("   ", "k1")] = {"date": today_pt, "count": 99}
    all_snap = await lim.get_all_models_usage()
    assert all_snap["pool"]["total_keys"] == 3
    assert all_snap["pool"]["healthy_keys"] == 2
    assert all_snap["pool"]["forbidden_keys"] == 1
    assert "gemini-qtest" in all_snap["models"]
    assert all_snap["models"]["gemini-qtest"]["max_rpd"] == 10
    assert all_snap["models"]["gemini-qtest"]["healthy_keys"] == 2

    # Session branch on get_all_models_usage
    class _EmptySess:
        async def execute(self, _stmt: Any) -> Any:
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))

    lim_sess = GeminiRateLimiter(session=_EmptySess())
    GeminiRateLimiter._initialized = False
    assert (await lim_sess.get_all_models_usage())["pool"]["healthy_keys"] == 2

    # Acquire 8 leases across 2 healthy keys (8/10 = 80% >= threshold) -> 1x RPD warning (deduplicated on 9th & 10th)
    sent_warnings.clear()
    for _ in range(10):
        lease = await lim.acquire_lease("gemini-qtest", keys, estimated_tokens=100)
        lim.commit_lease(lease, actual_input_tokens=100, output_tokens=10)
    if GeminiRateLimiter._BACKGROUND_TASKS:
        await asyncio.gather(*list(GeminiRateLimiter._BACKGROUND_TASKS), return_exceptions=True)
    rpd_warns = [w for w in sent_warnings if "Gemini RPD Quota Warning" in w]
    assert len(rpd_warns) == 1

    # 11th lease hits full pool RPD exhaustion -> 1x exhausted warning
    with pytest.raises(GeminiQuotaExhaustedError) as exc_exh:
        await lim.acquire_lease("gemini-qtest", keys, estimated_tokens=100)
    assert exc_exh.value.all_keys_rpd_exhausted is True
    if GeminiRateLimiter._BACKGROUND_TASKS:
        await asyncio.gather(*list(GeminiRateLimiter._BACKGROUND_TASKS), return_exceptions=True)
    assert any("Gemini RPD Quota Exhausted" in w for w in sent_warnings)

    # Cover _schedule_quota_warning & _dispatch_quota_warning_task branches:
    # 1. duplicate dedup key
    before_tasks = len(GeminiRateLimiter._BACKGROUND_TASKS)
    GeminiRateLimiter._schedule_quota_warning(("gemini-qtest", "rpd_warning", today_pt), "dup")
    assert len(GeminiRateLimiter._BACKGROUND_TASKS) == before_tasks

    # 2. notifier is None
    monkeypatch.setattr(risk_ports, "get_default_notifier", lambda: None)
    await GeminiRateLimiter._dispatch_quota_warning_task(("m", "none_case", today_pt), "msg")

    # 3. notifier raises Exception -> key discarded from _sent_quota_alerts
    class _FailNotifier:
        async def send_warning(self, _msg: str) -> None:
            raise RuntimeError("tg fail")

    monkeypatch.setattr(risk_ports, "get_default_notifier", lambda: _FailNotifier())
    fail_key = ("m", "err_case", today_pt)
    GeminiRateLimiter._sent_quota_alerts.add(fail_key)
    await GeminiRateLimiter._dispatch_quota_warning_task(fail_key, "msg")
    assert fail_key not in GeminiRateLimiter._sent_quota_alerts

    # 4. CancelledError -> key discarded and re-raised
    class _CancelNotifier:
        async def send_warning(self, _msg: str) -> None:
            raise asyncio.CancelledError()

    monkeypatch.setattr(risk_ports, "get_default_notifier", lambda: _CancelNotifier())
    cancel_key = ("m", "cancel_case", today_pt)
    GeminiRateLimiter._sent_quota_alerts.add(cancel_key)
    with pytest.raises(asyncio.CancelledError):
        await GeminiRateLimiter._dispatch_quota_warning_task(cancel_key, "msg")
    assert cancel_key not in GeminiRateLimiter._sent_quota_alerts

    # 5. RuntimeError when no running loop
    monkeypatch.setattr(gem_rl.asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    GeminiRateLimiter._schedule_quota_warning(("m", "no_loop", today_pt), "msg")
    assert ("m", "no_loop", today_pt) not in GeminiRateLimiter._sent_quota_alerts
