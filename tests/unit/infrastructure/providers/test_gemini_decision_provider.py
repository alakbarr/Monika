"""Unit & contract tests for GeminiDecisionProvider (/v1beta/decisions) and Decision Model integration."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typesafe_sdk import Choice, ChoiceAnswer, Noul, NoulAnswer, Score, ScoreAnswer, SystemOneResponse, Usage

from monika.core.analytics.gemini_model_families import is_gemini_decision_model, strip_gemini_prefix
from monika.core.analytics.pricing import cost_usd, get_price, infer_provider_from_model, is_paid_model
from monika.core.primitives._decision_batch import classify_news_batch_with_decision_model
from monika.core.primitives.decision_primitives import (
    normalize_decisions_questions,
    parse_decisions_json_response,
    parse_decision_response_to_dict,
)
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter, get_quota_for_model
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.capabilities import get_model_capabilities
from monika.infrastructure.providers.failover.payload_adapter import compute_slot_timeout
from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper
from monika.infrastructure.providers.factory.factory import LLMFactory
from monika.infrastructure.providers.factory.provider_resolver import (
    is_model_compatible_with_provider,
    resolve_provider,
)
from monika.infrastructure.providers.gemini.client import GeminiProvider
from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error


class _FakeResponse:
    def __init__(self, status: int, body: dict | str):
        self.status = status
        self._text = json.dumps(body) if isinstance(body, dict) else body

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def post(self, url: str, *, headers=None, json=None, timeout=None) -> _FakeResponse:
        self.calls.append({"url": url, "headers": dict(headers or {}), "json": json, "timeout": timeout})
        if not self._responses:
            raise AssertionError("Unexpected extra HTTP POST call")
        return self._responses.pop(0)


class _DummyAsyncSessionCtx:
    async def __aenter__(self):
        return MagicMock()

    async def __aexit__(self, exc_type, exc, tb):
        return None


@pytest.fixture(autouse=True)
def _reset_gemini_state():
    GeminiProvider.clear_cooldowns()
    GeminiProvider._key_index = 0
    GeminiRateLimiter._daily_counts.clear()
    GeminiRateLimiter._rpm_windows.clear()
    GeminiRateLimiter._initialized = True
    yield
    GeminiProvider.clear_cooldowns()
    GeminiProvider._key_index = 0
    GeminiRateLimiter._daily_counts.clear()
    GeminiRateLimiter._rpm_windows.clear()


def test_decision_model_predicates_pricing_and_routing():
    assert is_gemini_decision_model("gemini-decision-1") is True
    assert is_gemini_decision_model("gemini:gemini-decision-1") is True
    assert is_gemini_decision_model("models/gemini-decision-1") is True
    assert is_gemini_decision_model("antigravity/gemini-decision-1") is False
    assert strip_gemini_prefix("gemini:models/gemini-decision-1") == "gemini-decision-1"

    assert infer_provider_from_model("gemini-decision-1") == "gemini"
    assert infer_provider_from_model("gemini:gemini-decision-1") == "gemini"
    assert is_paid_model("gemini-decision-1", provider="gemini") is False
    assert is_paid_model("gemini-decision-1", provider="gemini", is_direct_free_tier=False) is True
    assert get_price("gemini:gemini-decision-1").input == 0.10
    assert get_price("gemini:gemini-decision-1").output == 0.0
    assert cost_usd("gemini-decision-1", 1_000_000, 0, provider="gemini", is_direct_free_tier=False) == 0.10
    assert cost_usd("gemini-decision-1", 1_000_000, 0, provider="gemini") == 0.0

    caps = get_model_capabilities("gemini-decision-1")
    assert caps.supports_native_decisions is True
    assert caps.supports_tool_choice is False
    assert caps.supports_streaming is False
    assert caps.supports_native_thinking is False
    assert caps.context_window == 262144

    # Strict provider compatibility prevents OpenRouter / 9Router / local Antigravity hijacking
    assert is_model_compatible_with_provider("gemini-decision-1", "gemini", {}) is True
    assert is_model_compatible_with_provider("gemini-decision-1", "openrouter", {}) is False
    assert is_model_compatible_with_provider("gemini-decision-1", "9router", {}) is False
    assert is_model_compatible_with_provider("gemini-decision-1", "antigravity", {}) is False
    assert resolve_provider("gemini-decision-1", {}, {}, role_config={"provider": "openrouter"}) == "gemini"


def test_normalize_questions_folds_noul_criteria_and_parses_score_int_keys():
    questions = {
        "is_fresh": Noul(
            instructions="Is this a fresh catalyst?",
            criteria={"true": "Unexpected central bank hike", "false": "Stale recap"},
        ),
        "dict_noul": {
            "type": "noul",
            "instructions": "Is spread safe?",
            "criteria": {"true": "Normal spread", "false": "Wide spread"},
        },
        "action": Choice(
            instructions="Pick action",
            criteria={"buy": "Bullish", "sell": "Bearish", "hold": "Wait"},
        ),
        "urgency": Score(
            instructions="Rate urgency",
            criteria=["None", "Low", "Med", "High", "Critical"],
        ),
        "dict_score": {
            "type": "score",
            "instructions": "Rate severity",
            "criteria": {"2": "High", "1": "Low"},
        },
    }
    wire = normalize_decisions_questions(questions, fold_noul_criteria=True)
    assert "criteria" not in wire["is_fresh"]
    assert "Unexpected central bank hike" in wire["is_fresh"]["instructions"]
    assert "Stale recap" in wire["is_fresh"]["instructions"]
    assert "criteria" not in wire["dict_noul"]
    assert "Normal spread" in wire["dict_noul"]["instructions"]
    assert wire["action"]["type"] == "choice"
    assert wire["urgency"]["criteria"] == ["None", "Low", "Med", "High", "Critical"]
    assert wire["dict_score"]["criteria"] == ["Low", "High"]

    with pytest.raises(ValueError, match="at least 2"):
        normalize_decisions_questions(
            {"bad_choice": {"type": "choice", "instructions": "x", "criteria": {"a": "a"}}}, strict=True
        )
    with pytest.raises(ValueError, match="at least 2"):
        normalize_decisions_questions(
            {"bad_score": {"type": "score", "instructions": "x", "criteria": ["only_one"]}}, strict=True
        )

    parsed = parse_decisions_json_response(
        {
            "answers": {
                "is_fresh": {"type": "noul", "noul": 0.94, "confidence": 0.94},
                "action": {
                    "type": "choice",
                    "choice": "buy",
                    "confidence": 0.98,
                    "probabilities": {"buy": 0.98, "sell": 0.01, "hold": 0.01},
                },
                "urgency": {
                    "type": "score",
                    "score": 3.0,
                    "confidence": 0.85,
                    "legend": {"0": "None", "1": "Low", "2": "Med", "3": "High", "4": "Critical"},
                    "probabilities": {"0": 0.01, "1": 0.02, "2": 0.05, "3": 0.85, "4": 0.07},
                },
            },
            "usage": {"total_input_tokens": 210, "total_output_tokens": 0},
        },
        default_model="gemini-decision-1",
    )
    assert isinstance(parsed, SystemOneResponse)
    assert isinstance(parsed.answers["is_fresh"], NoulAnswer)
    assert isinstance(parsed.answers["action"], ChoiceAnswer)
    score_ans = parsed.answers["urgency"]
    assert isinstance(score_ans, ScoreAnswer)
    assert 0 in score_ans.legend and 3 in score_ans.probabilities
    assert parsed.usage.input_tokens == 210
    assert parsed.usage.output_tokens == 0

    # Schema with minimum=1 shifts 0-indexed Google score (3.0 -> 4)
    schema_1_to_5 = {
        "type": "object",
        "properties": {
            "is_fresh": {"type": "boolean"},
            "urgency": {"type": "integer", "minimum": 1, "maximum": 5},
        },
    }
    as_dict_shifted = parse_decision_response_to_dict(parsed, schema=schema_1_to_5)
    assert as_dict_shifted["is_fresh"] is True
    assert as_dict_shifted["urgency"] == 4

    # Without schema, score stays raw 0-indexed (3.0)
    as_dict_raw = parse_decision_response_to_dict(parsed, schema=None)
    assert as_dict_raw["urgency"] == 3.0


@pytest.mark.asyncio
async def test_decision_provider_decide_classify_json_and_generate_content():
    fake_session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "answers": {
                        "veto_trade": {"type": "noul", "noul": 0.05, "confidence": 0.95},
                        "risk_level": {
                            "type": "choice",
                            "choice": "LOW",
                            "confidence": 0.92,
                            "probabilities": {"LOW": 0.92, "HIGH": 0.08},
                        },
                    },
                    "usage": {"total_input_tokens": 180, "total_output_tokens": 0},
                },
            ),
            _FakeResponse(
                200,
                {
                    "answers": {
                        "veto_trade": {"type": "noul", "noul": 0.05, "confidence": 0.95},
                    },
                    "usage": {"total_input_tokens": 120, "total_output_tokens": 0},
                },
            ),
        ]
    )
    provider = GeminiDecisionProvider(
        model="gemini-decision-1",
        free_api_keys=["AIzaFakeKeyOne1234567890"],
        confidence_threshold=0.70,
    )
    provider._save_token_usage = AsyncMock()
    assert provider.supports_native_decisions is True
    assert provider.supports_non_streaming is False

    with (
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=fake_session)),
        ),
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.get_session", return_value=_DummyAsyncSessionCtx()
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
    ):
        # 1. classify_json with dict state and NoulCriteria
        res = await provider.classify_json(
            prompt="",
            state={"symbol": "XAUUSD", "spread": 12},
            decision_questions={
                "veto_trade": Noul(instructions="Veto?", criteria={"true": "Tail risk", "false": "Safe"}),
                "risk_level": Choice(instructions="Risk?", criteria={"LOW": "Safe", "HIGH": "Danger"}),
            },
        )
        assert res is not None
        assert res["veto_trade"] == "NO"
        assert res["risk_level"] == "LOW"
        assert res["_is_high_confidence"] is True
        assert fake_session.calls[0]["headers"]["x-goog-api-key"] == "AIzaFakeKeyOne1234567890"
        assert isinstance(fake_session.calls[0]["json"]["input"], str)
        assert fake_session.calls[0]["json"]["questions"]["veto_trade"]["criteria"] == {
            "true_description": "Tail risk",
            "false_description": "Safe",
        }
        provider._save_token_usage.assert_awaited_once()
        assert provider._save_token_usage.call_args.kwargs["output_tokens"] == 0
        assert provider._save_token_usage.call_args.kwargs["cost_source"] == "gemini_free_tier"

        # 2. generate_content with decision_questions and response_schema=None (Goldfish P0.1!)
        gc_str = await provider.generate_content(
            system_prompt="Risk check",
            user_message="XAUUSD clean setup",
            response_schema=None,
            decision_questions={"veto_trade": Noul(instructions="Veto?")},
        )
        assert gc_str is not None
        gc_parsed = json.loads(gc_str)
        assert gc_parsed["veto_trade"] == "NO"

    # Fail-closed unsupported methods
    with pytest.raises(NotImplementedError):
        await provider.generate("hello")
    with pytest.raises(NotImplementedError):
        await provider.generate_content(system_prompt="s", user_message="u")
    with pytest.raises(NotImplementedError):
        await provider.run_tool_agent([], [], "sys")
    with pytest.raises(NotImplementedError):
        await provider.run_agent()
    with pytest.raises(NotImplementedError):
        provider.generate_content_stream()

    # Schemaless and array-schema classify_json return None cleanly
    assert await provider.classify_json("hello") is None
    assert await provider.classify_json("hello", schema={"type": "array"}) is None


@pytest.mark.asyncio
async def test_decision_provider_403_permanent_cooldown_rotates_and_fails_closed():
    key_bad = "AIzaBadKey17Forbidden12345"
    key_good = "AIzaGoodKey18Healthy12345"
    fake_session = _FakeSession(
        [
            _FakeResponse(
                403,
                {
                    "error": {
                        "code": 403,
                        "status": "PERMISSION_DENIED",
                        "message": "The Gemini API free tier is not available for this project.",
                    }
                },
            ),
            _FakeResponse(
                200,
                {
                    "answers": {"ok": {"type": "noul", "noul": 0.99, "confidence": 0.99}},
                    "usage": {"total_input_tokens": 50, "total_output_tokens": 0},
                },
            ),
        ]
    )
    mock_pool = MagicMock()
    provider = GeminiDecisionProvider(model="gemini-decision-1", free_api_keys=[key_bad, key_good])
    provider._save_token_usage = AsyncMock()

    with (
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=fake_session)),
        ),
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.get_session", return_value=_DummyAsyncSessionCtx()
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
        patch("monika.infrastructure.credentials.credential_pool.get_credential_pool", return_value=mock_pool),
    ):
        resp = await provider.decide("XAUUSD bullish", {"ok": Noul(instructions="Bullish?")})
        assert resp.answers["ok"].noul == pytest.approx(0.99)
        assert ("FORBIDDEN", key_bad) in GeminiProvider._key_cooldowns
        assert ("ALL", key_bad) in GeminiProvider._key_cooldowns
        assert fake_session.calls[0]["headers"]["x-goog-api-key"] == key_bad
        assert fake_session.calls[1]["headers"]["x-goog-api-key"] == key_good
        mock_pool.report_failure.assert_called_once_with(
            "gemini", key_bad, reason="project_free_tier_forbidden_403", is_permanent=True
        )

    # Classifier recognizes PERMISSION_DENIED with underscore & free-tier 403 message
    err_403 = APIStatusError(
        status=403,
        message="403 PERMISSION_DENIED: The Gemini API free tier is not available for this project.",
    )
    reason, _ = classify_error(err_403)
    assert reason == FailoverReason.MODEL_ENTITLEMENT

    # When ALL keys are 403-forbidden, _get_api_key fails closed (returns None)
    with patch("monika.infrastructure.credentials.credential_pool.get_credential_pool", return_value=mock_pool):
        provider._mark_key_forbidden(key_good, err_403, "decide")
    assert provider._get_api_key(sticky=False) is None


def test_gemini_rate_limiter_per_key_decision_and_interactions_quotas(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GEMINI_API_KEYS", ",".join(f"AIzaTestKey{i:02d}00000000000000" for i in range(20)))
    q_dec_key = get_quota_for_model("gemini-decision-1", per_key=True)
    assert q_dec_key == {"rpd": 10000, "rpm": 200}
    q_dec_agg = get_quota_for_model("gemini-decision-1", per_key=False)
    assert q_dec_agg == {"rpd": 200000, "rpm": 4000}
    q_int_key = get_quota_for_model("antigravity-preview-latest", per_key=True)
    assert q_int_key == {"rpd": 100, "rpm": 60}


@pytest.mark.asyncio
async def test_fallback_wrapper_timeout_slot_selector_and_decision_batch_integration():
    settings = {
        "llm": {
            "providers": {"gemini": {"enabled": True}},
            "model_catalog": {
                "gemini-decision-1": {"provider": "gemini"},
                "gemini-3.5-flash-lite": {"provider": "gemini"},
            },
            "task_roles": {
                "stage2_prescreen": {
                    "primary": "gemini-decision-1",
                    "fallback_1": "gemini-3.5-flash-lite",
                    "max_tokens": 2048,
                    "thinking": "none",
                }
            },
        }
    }
    factory = LLMFactory(settings)
    wrapper = FallbackClientWrapper(
        factory,
        primary="gemini-decision-1",
        fallbacks=["gemini-3.5-flash-lite"],
        role_config=settings["llm"]["task_roles"]["stage2_prescreen"],
        task_role="stage2_prescreen",
    )
    assert wrapper.supports_native_decisions is True

    dec_client = GeminiDecisionProvider(model="gemini-decision-1", free_api_keys=["AIzaKey1"])
    # Timeout short-circuits <= 30s even when per_model_timeout is 360s
    assert compute_slot_timeout(wrapper, dec_client, "classify_json", "gemini-decision-1", None, 360.0, {}) == 30.0

    # 1. Native classify_json passes decision_questions untouched and does NOT set _is_fallback=True
    captured_kwargs: dict = {}

    async def fake_dec_classify(prompt, **kw):
        captured_kwargs.update(kw)
        return {"decision": "YES", "_confidence": 0.96, "_is_high_confidence": True}

    dec_client.classify_json = AsyncMock(side_effect=fake_dec_classify)
    fb_client = MagicMock()
    fb_client.provider_name = "gemini"
    fb_client.model = "gemini-3.5-flash-lite"
    fb_client.generate = AsyncMock(return_value="fallback-prose")
    fb_client.classify_json = AsyncMock(return_value={"repaired": True})

    def fake_create(model, role_cfg, slot_name=None, task_role=None):
        return dec_client if model == "gemini-decision-1" else fb_client

    wrapper.factory._create_client_instance = fake_create

    res = await wrapper.classify_json(
        prompt="XAUUSD breakout",
        decision_questions={"decision": Noul(instructions="Proceed?")},
    )
    assert res["decision"] == "YES"
    assert res.get("_is_fallback") is not True
    assert res["_confidence"] == pytest.approx(0.96)
    assert "decision_questions" in captured_kwargs
    assert "schema" not in captured_kwargs or captured_kwargs["schema"] is None

    # 2. Schemaless classify_json (output_verifier pattern) and generate() skip gemini-decision-1 cleanly to fallback_1
    repaired = await wrapper.classify_json("Fix this JSON")
    assert repaired["repaired"] is True
    prose = await wrapper.generate("Summarize market")
    assert prose == "fallback-prose"

    # 3. _decision_batch invokes wrapper.decide() directly (does NOT bypass FallbackClientWrapper!)
    wrapper.decide = AsyncMock(
        return_value=SystemOneResponse(
            model="gemini-decision-1",
            answers={
                "impact": ChoiceAnswer(choice="HIGH", confidence=0.92, probabilities={"HIGH": 0.92}),
                "surprise_magnitude": ChoiceAnswer(
                    choice="moderate", confidence=0.88, probabilities={"moderate": 0.88}
                ),
                "cb_stance": ChoiceAnswer(choice="hawkish", confidence=0.85, probabilities={"hawkish": 0.85}),
                "inflation_impact": ChoiceAnswer(
                    choice="inflationary", confidence=0.80, probabilities={"inflationary": 0.80}
                ),
                "is_fresh_catalyst": NoulAnswer(noul=0.90),
                "is_deescalation": NoulAnswer(noul=0.05),
                "is_risk_off": NoulAnswer(noul=0.80),
                "is_risk_on": NoulAnswer(noul=0.10),
                "is_geopolitical_risk": NoulAnswer(noul=0.10),
                "key_asset_classes": ChoiceAnswer(choice="FX", confidence=0.90, probabilities={"FX": 0.90}),
            },
            usage=Usage(input_tokens=100, output_tokens=0),
        )
    )
    from datetime import datetime, timezone

    news_item = SimpleNamespace(
        id=1,
        title="US CPI rises 0.5% vs 0.3% expected",
        summary="Hot core CPI pushes Fed hike expectations higher",
        fetched_at=datetime.now(timezone.utc),
    )
    batch_out = await classify_news_batch_with_decision_model(wrapper, [news_item], datetime.now(timezone.utc))
    assert batch_out is not None and len(batch_out) == 1
    assert batch_out[0]["impact"] == "HIGH"
    wrapper.decide.assert_awaited_once()


def test_normalize_decision_input_fail_closed_and_multimodal():
    """Verify _normalize_decision_input rejects empty values and preserves multimodal blocks."""
    from monika.infrastructure.providers.gemini.decision_provider import _normalize_decision_input

    with pytest.raises(ValueError, match="non-empty input state"):
        _normalize_decision_input(None)
    with pytest.raises(ValueError, match="non-empty input string"):
        _normalize_decision_input("   \n\t ")
    with pytest.raises(ValueError, match="serialized empty input state"):
        _normalize_decision_input({})

    blocks = [{"type": "text", "text": "Market snapshot"}, {"type": "image_url", "url": "https://example.com/a.png"}]
    assert _normalize_decision_input(blocks) == blocks


@pytest.mark.asyncio
async def test_gemini_decision_provider_edge_paths_timeout_and_rejects():
    """Cover empty questions guard, TimeoutError path, classify_json modes, low-conf rejection, and run_agent_from_messages."""
    from unittest.mock import patch

    from monika.core.primitives.decision_primitives import DecisionResponse, Noul, NoulAnswer, Usage

    from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider

    provider = GeminiDecisionProvider(
        model="gemini-decision-1", free_api_keys=["AIzaTestEdgeKey1"], confidence_threshold=0.80
    )

    # Empty questions fails closed
    with pytest.raises(ValueError, match="non-empty typed questions"):
        await provider.decide("market state", {})

    # run_agent_from_messages is unsupported
    with pytest.raises(NotImplementedError, match="run_agent_from_messages"):
        await provider.run_agent_from_messages([])

    # TimeoutError inside HTTP post propagates cleanly after logging
    class _TimeoutPostCtx:
        async def __aenter__(self):
            raise TimeoutError("simulated timeout")

        async def __aexit__(self, exc_type, exc, tb):
            return False

    fake_http_session = MagicMock()
    fake_http_session.post = MagicMock(return_value=_TimeoutPostCtx())
    fake_http_factory = MagicMock()
    fake_http_factory.get_session = AsyncMock(return_value=fake_http_session)

    async def _direct_lease(**kw):
        res, *_ = await kw["attempt_fn"]("AIzaTestEdgeKey1", None)
        return res, "AIzaTestEdgeKey1"

    with (
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.HttpClientFactory.get_instance",
            return_value=fake_http_factory,
        ),
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.execute_with_gemini_lease",
            side_effect=_direct_lease,
        ),
        pytest.raises(TimeoutError),
    ):
        await provider.decide("state", {"ok": Noul(instructions="Proceed?")}, timeout=2.0)

    # classify_json returning empty question map from schema converter -> returns None without calling decide
    with patch(
        "monika.infrastructure.providers.gemini.decision_provider.schema_to_decision_questions",
        return_value={},
    ):
        assert await provider.classify_json("prompt", schema={"type": "object", "properties": {}}) is None

    # classify_json with list decision_questions + prompt-only state + low confidence handling
    low_resp = DecisionResponse(
        model="gemini-decision-1",
        answers={"ok": NoulAnswer(noul=0.60)},
        usage=Usage(input_tokens=5, output_tokens=0),
    )
    provider.decide = AsyncMock(return_value=low_resp)

    kept_low = await provider.classify_json(
        "Check setup",
        decision_questions=[{"name": "ok", "type": "noul", "instructions": "Proceed?"}],
        min_confidence=0.80,
        reject_low_confidence=False,
    )
    assert kept_low is not None and kept_low["ok"] == "YES"
    assert provider.decide.call_args.kwargs["state"] == "Check setup"

    rejected_low = await provider.classify_json(
        "Check setup",
        schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
        min_confidence=0.80,
        reject_low_confidence=True,
    )
    assert rejected_low is None


@pytest.mark.asyncio
async def test_execute_with_gemini_lease_aborts_after_3_zero_usage_429s_and_logs_rpc_detail(
    caplog: pytest.LogCaptureFixture,
):
    """Verify 24-key pool stops rotating after 3 consecutive zero-usage 429s, logs RPC details, and keeps 21 keys clean."""
    import logging
    from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiQuotaExhaustedError
    from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError
    from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease

    keys_24 = [f"AIzaTestKey{i:02d}00000000000000" for i in range(24)]
    body_429 = json.dumps(
        {
            "error": {
                "code": 429,
                "message": "Resource exhausted",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [
                            {
                                "quotaId": "DecisionsPerMinutePerProject",
                                "quotaMetric": "generativelanguage.googleapis.com/decisions",
                                "quotaValue": "200",
                            }
                        ],
                    },
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "30s"},
                ],
            }
        }
    )

    attempted: list[str] = []

    async def _always_429(api_key: str, _lease):
        attempted.append(api_key)
        raise RateLimitError("429", body=body_429, retry_after=30.0, status=429)

    with (
        caplog.at_level(logging.WARNING, logger="TradingAgent.GeminiProvider"),
        pytest.raises(GeminiQuotaExhaustedError) as exc_info,
    ):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-decision-1",
            candidate_keys=keys_24,
            tier="free",
            estimated_tokens=200,
            task_role="news_classification",
            method_name="decide",
            attempt_fn=_always_429,
            rate_limiter_cls=GeminiRateLimiter,
        )

    assert len(attempted) == 3
    assert exc_info.value.exhaustion_reason == "shared_project_or_burst_429"
    assert exc_info.value.earliest_ready_in is not None and exc_info.value.earliest_ready_in >= 30.0
    assert "DecisionsPerMinutePerProject" in caplog.text
    assert "limit=200" in caplog.text
    assert "retry_delay=30.0s" in caplog.text
    assert (
        "Aborting key rotation for 'gemini-decision-1' after 3 consecutive zero-usage rpm_exhausted errors"
        in caplog.text
    )

    # Non-zero-usage / non-RPM 429 resets counter and continues rotating to a healthy key
    GeminiRateLimiter.reset_state()
    GeminiProvider.clear_cooldowns()
    keys_5 = [f"AIzaMixedKey{i:02d}0000000000000" for i in range(5)]
    call_idx = 0

    async def _mixed_attempts(api_key: str, _lease):
        nonlocal call_idx
        call_idx += 1
        if call_idx in (1, 2):
            raise RateLimitError("429 rpm", body="rpm", status=429)
        if call_idx == 3:
            raise APIStatusError(status=503, body="temporary overload")
        return ("ok", 50, 0, 0, 0)

    res, used = await execute_with_gemini_lease(
        provider_obj=None,
        model="gemini-decision-1",
        candidate_keys=keys_5,
        tier="free",
        estimated_tokens=100,
        task_role="news_classification",
        method_name="decide",
        attempt_fn=_mixed_attempts,
        rate_limiter_cls=GeminiRateLimiter,
    )
    assert res == "ok"
    assert call_idx == 4
    assert used in keys_5
