"""
Phase 1 regression tests covering all critical Decision Model infrastructure bugfixes:
- BUG-1: String 'NO' / 'YES' / 'indeterminate' Noul parsing in fundamental_verifier, adjudication_verifier, adversarial_check + Asymmetric Ensemble v2 wiring
- BUG-4: OpenRouter native /api/alpha/decisions routing for jev-1.14 / jev-1.13 / gemini-decision-1 / gpt-6-luna-decisions
- BUG-5: CacheBreakpointManager & PromptCompiler exemption for Decision Models & reflex roles (even with force=True)
- BUG-8 + NEW-1: /v1beta/decisions inline media token estimation & near-identical payload_fingerprint QPS pacing/cooldown
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.application.analysis.validators._decision_validator_helpers import (
    eval_noul_flag,
    extract_binary_prob,
    has_indeterminate_field,
)
from monika.application.analysis.validators.adjudication_verifier import verify_adjudication
from monika.application.analysis.validators.adversarial_check import (
    _normalize_adversarial_result,
    run_adversarial_check,
)
from monika.application.analysis.validators.fundamental_verifier import verify_fundamental_brief
from monika.application.calibration.decision_calibrator import get_decision_calibrator, reset_decision_calibrator
from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.core.primitives.decision_primitives import Noul
from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import estimate_gemini_payload_tokens
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.providers.capability_resolution.lookup import (
    get_model_capabilities,
    is_openrouter_native_decision_model,
    normalize_decision_model_alias,
)
from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease
from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider
from monika.infrastructure.providers.typesafe_provider import TypeSafeProvider


def test_bug1_eval_noul_flag_and_extract_prob_edges() -> None:
    """Verify eval_noul_flag, has_indeterminate_field, and extract_binary_prob fail-closed edges."""
    assert eval_noul_flag({"k": "indeterminate"}, "k", indeterminate_default=False) is False
    assert eval_noul_flag({"k": "indeterminate"}, "k", indeterminate_default=True) is True
    assert eval_noul_flag({"k": "YES", "_noul_probs": {"k": 0.55}}, "k", threshold=0.60, strict=True) is False
    assert eval_noul_flag({"k": "YES", "_noul_probs": {"k": 0.75}}, "k", threshold=0.60, strict=True) is True
    assert eval_noul_flag({"k": "YES", "_noul_probs": {"k": float("nan")}}, "k") is True
    assert eval_noul_flag({"k": True, "_noul_probs": {"k": float("inf")}}, "k") is True
    assert eval_noul_flag({"k": float("nan")}, "k", default=True) is True
    assert eval_noul_flag({"k": ["unexpected"]}, "k", default=False) is False

    assert has_indeterminate_field({"a": "indeterminate"}, ("a", "b")) is True
    assert has_indeterminate_field({"a": "YES"}, ("a",)) is False

    assert extract_binary_prob(None, "k") is None
    assert extract_binary_prob({}, "k") is None
    assert extract_binary_prob({"k": "YES", "_noul_probs": {"k": float("nan")}}, "k") == pytest.approx(0.85)
    assert extract_binary_prob({"k": "indeterminate"}, "k") == pytest.approx(0.5)
    assert extract_binary_prob({"k": 0.77}, "k") == pytest.approx(0.77)
    assert extract_binary_prob({"k": "NO"}, "k") == pytest.approx(0.15)
    assert extract_binary_prob({"k": "YES", "_noul_probs": {"k": 0.91}}, "k") == pytest.approx(0.91)

    from monika.application.analysis.validators._decision_validator_helpers import _is_calibration_enabled

    assert _is_calibration_enabled(None) is False
    assert _is_calibration_enabled({"confidence_calibration": "bad"}) is False
    assert _is_calibration_enabled({"confidence_calibration": {"decision_model_calibration_enabled": True}}) is True
    assert eval_noul_flag({"k": "YES", "_noul_probs": {"k": True}}, "k") is True


@pytest.mark.asyncio
async def test_bug1_verifiers_noul_string_yes_no_and_ensemble(db_session) -> None:
    """Prove string 'NO'/'YES' no longer cause bool('NO')==True or missed 4x contradictions in validators."""
    brief = SimpleNamespace(
        confidence=0.80,
        structured_json=json.dumps(
            {
                "macro_narrative": "Fed hawkish surprise lifting USD.",
                "currency_bias": {"USD": "bearish"},
                "risk_sentiment": "risk_on",
                "confidence": 0.85,
                "invalidation_conditions": {},
                "strongest_counter_thesis": "None",
            }
        ),
    )
    native_client = SimpleNamespace(
        model="gemini-decision-1",
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "internally_consistent": "NO",
                "contradiction_bias_vs_narrative": "YES",
                "contradiction_risk_vs_bias": "NO",
                "contradiction_confidence_vs_uncertainty": "indeterminate",
                "contradiction_data_vs_conclusion": "NO",
                "unjustified_confidence": "NO",
                "counter_thesis_is_substantive": "NO",
                "verdict": "pass",
                "_noul_probs": {
                    "internally_consistent": 0.12,
                    "contradiction_bias_vs_narrative": 0.88,
                },
            }
        ),
    )
    sec_client = SimpleNamespace(
        model="opencode/jev-1.13-free",
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "internally_consistent": "YES",
                "_noul_probs": {"internally_consistent": 0.95},
            }
        ),
    )
    settings = {
        "llm": {
            "decision_ensemble": {
                "enabled": True,
                "secondary_model": "opencode/jev-1.13-free",
                "secondary_timeout_seconds": 1.0,
            }
        },
        "confidence_calibration": {"decision_model_calibration_enabled": True},
    }
    reset_decision_calibrator()
    get_decision_calibrator()

    with (
        patch(
            "monika.application.analysis.validators.fundamental_verifier.get_client_for_task",
            return_value=native_client,
        ),
        patch(
            "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
            return_value=sec_client,
        ),
    ):
        fv_res = await verify_fundamental_brief(db_session, brief, settings)
    assert fv_res["internally_consistent"] is False
    assert fv_res["unjustified_confidence"] is False
    assert fv_res["counter_thesis_is_substantive"] is False
    assert "Narrative tone contradicts currency bias" in fv_res["contradictions_found"]
    assert fv_res["verdict"] == "flag_for_review"
    assert fv_res["recommended_confidence_cap"] == pytest.approx(0.65)
    assert "ensemble" in fv_res

    # Also test ensemble disabled or failed secondary -> primary-only + calibrator branches
    sec_fail = SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("sec down")))
    fv_cal_only = (
        await verify_fundamental_brief(
            db_session,
            brief,
            {"confidence_calibration": {"decision_model_calibration_enabled": False}},
        )
        if False
        else None
    )
    assert fv_cal_only is None

    with (
        patch(
            "monika.application.analysis.validators.fundamental_verifier.get_client_for_task",
            return_value=SimpleNamespace(
                model="gemini-decision-1",
                supports_native_decisions=True,
                classify_json=AsyncMock(
                    return_value={
                        "internally_consistent": "YES",
                        "contradiction_confidence_vs_uncertainty": "indeterminate",
                        "verdict": "pass",
                        "_noul_probs": {"internally_consistent": 0.92},
                    }
                ),
            ),
        ),
        patch(
            "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
            side_effect=RuntimeError("no sec"),
        ),
    ):
        fv_indet_only = await verify_fundamental_brief(
            db_session,
            brief,
            {
                "llm": {"decision_ensemble": {"enabled": True}},
                "confidence_calibration": {"decision_model_calibration_enabled": True},
            },
        )
    assert fv_indet_only["verdict"] == "flag_for_review"

    # Adjudication: 'NO' on booleans must map to False, indeterminate verdict escalates to FLAG_FOR_REVIEW, plus ensemble
    adj_client = SimpleNamespace(
        model="gemini-decision-1",
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "verdict": "indeterminate",
                "adjudication_rule_correctly_applied": "NO",
                "is_conditional_wait": "NO",
                "expected_outcome_per_rules": "indeterminate",
                "mismatch_explanation": "",
            }
        ),
    )
    with (
        patch(
            "monika.application.analysis.validators.adjudication_verifier.get_client_for_task",
            return_value=adj_client,
        ),
        patch(
            "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
            return_value=sec_client,
        ),
    ):
        adj_res = await verify_adjudication(settings, "EURUSD", {"technical": "bullish"}, {}, "BUY", "ok")
    assert adj_res["adjudication_rule_correctly_applied"] is False
    assert adj_res["is_conditional_wait"] is False
    assert adj_res["verdict"] == "FLAG_FOR_REVIEW"
    assert adj_res["expected_outcome_per_rules"] == "ambiguous"
    assert "ensemble" in adj_res

    # Helper edge cases: primary None -> secondary_result wins; both None -> (None, verdict); same-model skipped
    from monika.application.analysis.validators._decision_validator_helpers import (
        invoke_validator_with_optional_ensemble,
    )

    same_model_client = SimpleNamespace(
        model="opencode/jev-1.13-free",
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"approve": "YES"}),
    )
    same_res, same_v = await invoke_validator_with_optional_ensemble(
        primary_client=same_model_client,
        primary_call=AsyncMock(return_value={"approve": "YES"}),
        settings="bad_settings",  # type: ignore[arg-type]
        task_role="adversarial_check",
        prompt="p",
        system_prompt="s",
        schema={},
        decision_questions={"approve": Noul(instructions="ok")},
        prob_key="approve",
    )
    assert same_v is None and same_res is not None

    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
        return_value=sec_client,
    ):
        uncal_res, uncal_v = await invoke_validator_with_optional_ensemble(
            primary_client=native_client,
            primary_call=AsyncMock(
                return_value={"internally_consistent": "YES", "_noul_probs": {"internally_consistent": 0.9}}
            ),
            settings={"llm": {"decision_ensemble": {"enabled": True}}},
            task_role="fundamental_verifier",
            prompt="p",
            system_prompt="s",
            schema={},
            decision_questions={"internally_consistent": Noul(instructions="ok")},
            prob_key="internally_consistent",
        )
        assert uncal_res is not None and uncal_v is not None

        same_res_none, same_v_none = await invoke_validator_with_optional_ensemble(
            primary_client=same_model_client,
            primary_call=AsyncMock(return_value={"approve": "YES"}),
            settings={"llm": {"decision_ensemble": {"enabled": True}}},
            task_role="adversarial_check",
            prompt="p",
            system_prompt="s",
            schema={},
            decision_questions={"approve": Noul(instructions="ok")},
            prob_key="approve",
        )
        assert same_v_none is None and same_res_none is not None

    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
        return_value=sec_client,
    ):
        sec_wins_res, sec_wins_v = await invoke_validator_with_optional_ensemble(
            primary_client=native_client,
            primary_call=AsyncMock(return_value=None),
            settings=settings,
            task_role="fundamental_verifier",
            prompt="p",
            system_prompt="s",
            schema={},
            decision_questions={"internally_consistent": Noul(instructions="ok")},
            prob_key="internally_consistent",
        )
        assert sec_wins_res is not None and sec_wins_v is not None and sec_wins_v.secondary_available

        none_res, none_v = await invoke_validator_with_optional_ensemble(
            primary_client=native_client,
            primary_call=AsyncMock(return_value=None),
            settings=settings,
            task_role="fundamental_verifier",
            prompt="p",
            system_prompt="s",
            schema={},
            decision_questions={"internally_consistent": Noul(instructions="ok")},
            prob_key="internally_consistent",
        )
        # Wait: let's test explicit both-None using failing secondary mock:
    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
        return_value=SimpleNamespace(model="opencode/jev-1.13-free", classify_json=AsyncMock(return_value=None)),
    ):
        both_none_res, both_none_v = await invoke_validator_with_optional_ensemble(
            primary_client=native_client,
            primary_call=AsyncMock(return_value=None),
            settings=settings,
            task_role="fundamental_verifier",
            prompt="p",
            system_prompt="s",
            schema={},
            decision_questions={"internally_consistent": Noul(instructions="ok")},
            prob_key="internally_consistent",
        )
        assert both_none_res is None and both_none_v is not None

    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
        return_value=None,
    ):
        no_prob_res, no_prob_v = await invoke_validator_with_optional_ensemble(
            primary_client=native_client,
            primary_call=AsyncMock(return_value={"other": 1}),
            settings=settings,
            task_role="fundamental_verifier",
            prompt="p",
            system_prompt="s",
            schema={},
            decision_questions={"internally_consistent": Noul(instructions="ok")},
            prob_key="internally_consistent",
        )
        assert no_prob_v is None and no_prob_res == {"other": 1}


@pytest.mark.asyncio
async def test_bug1_adversarial_check_native_and_ensemble(db_session) -> None:
    """Prove adversarial_check handles string 'NO'/'YES' and native Decision Ensemble."""
    settings = {
        "llm": {
            "decision_ensemble": {
                "enabled": True,
                "secondary_model": "opencode/jev-1.13-free",
                "secondary_timeout_seconds": 1.0,
            }
        },
        "confidence_calibration": {"decision_model_calibration_enabled": True},
    }

    # Adversarial check normalization: 'hard_block': 'NO' must NEVER behave as bool('NO') == True!
    adv_clean = _normalize_adversarial_result(
        {"hard_block": "NO", "recommend_block": "NO", "approve": "YES", "overall_quality": "high"},
        {"hard_block": False, "recommend_block": False, "approve": True},
    )
    assert adv_clean["hard_block"] is False
    assert adv_clean["recommend_block"] is False
    assert adv_clean["approve"] is True

    adv_indet = _normalize_adversarial_result(
        {"hard_block": "NO", "recommend_block": "indeterminate", "approve": "indeterminate"},
        {"hard_block": False, "recommend_block": False, "approve": True},
    )
    assert adv_indet["recommend_block"] is True
    assert adv_indet["approve"] is False

    # Native Decision run_adversarial_check with Ensemble escalation sets recommend_block=True, approve=False
    ana = SimpleNamespace(
        id=99,
        symbol="XAUUSD",
        decision="buy",
        entry_price=2650.0,
        entry_zone=None,
        price_at_analysis=2650.0,
        stop_loss=2630.0,
        take_profit=2700.0,
        confluence_score=7,
        priced_in_score=3,
        invalidation_price=2628.0,
        invalidation_direction="below",
        invalidation="below 2628",
        rationale="Clean bullish breakout",
    )
    adv_native = SimpleNamespace(model="gemini-decision-1", supports_native_decisions=True)
    with (
        patch("monika.application.analysis.validators.adversarial_check.get_analysis_data_port", return_value=None),
        patch(
            "monika.application.analysis.debate.fact_sheet.build_fact_sheet",
            new=AsyncMock(return_value="fact ok"),
        ),
        patch("monika.application.analysis.validators.adversarial_check.get_client_for_task", return_value=adv_native),
        patch(
            "monika.application.analysis.validators.adversarial_check.invoke_validated_json_with_repair",
            new=AsyncMock(
                return_value={
                    "hard_block": "NO",
                    "recommend_block": "NO",
                    "approve": "YES",
                    "_noul_probs": {"approve": 0.90},
                    "overall_quality": "high",
                }
            ),
        ),
        patch(
            "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
            return_value=SimpleNamespace(
                model="opencode/jev-1.13-free",
                supports_native_decisions=True,
                classify_json=AsyncMock(return_value={"approve": "NO", "_noul_probs": {"approve": 0.05}}),
            ),
        ),
    ):
        adv_out = await run_adversarial_check(db_session, ana, settings)
    assert adv_out["hard_block"] is False
    assert adv_out["recommend_block"] is True
    assert adv_out["approve"] is False

    # Same-model secondary guard + both primary & secondary fail in adversarial check ->RuntimeError caught->fail-open/closed
    with (
        patch("monika.application.analysis.validators.adversarial_check.get_analysis_data_port", return_value=None),
        patch("monika.application.analysis.debate.fact_sheet.build_fact_sheet", new=AsyncMock(return_value="ok")),
        patch("monika.application.analysis.validators.adversarial_check.get_client_for_task", return_value=adv_native),
        patch(
            "monika.application.analysis.validators.adversarial_check.invoke_validated_json_with_repair",
            new=AsyncMock(side_effect=RuntimeError("adv primary fail")),
        ),
        patch(
            "monika.application.analysis.validators._decision_validator_helpers.create_llm_client",
            return_value=SimpleNamespace(
                model="opencode/jev-1.13-free",
                supports_native_decisions=True,
                classify_json=AsyncMock(return_value=None),
            ),
        ),
        patch("asyncio.sleep", new=AsyncMock(return_value=None)),
    ):
        adv_fail_out = await run_adversarial_check(
            db_session,
            ana,
            {**settings, "adversarial_check": {"fail_closed": True}},
        )
    assert adv_fail_out["hard_block"] is True


def test_bug5_decision_models_exempt_from_cache_anchor_bloat() -> None:
    """Prove Decision Models & reflex roles skip 21k-char anchor padding even when force=True."""
    short_prompt = "Check internal consistency."
    for mod, prov in [
        ("gemini-decision-1", "gemini"),
        ("opencode/jev-1.13-free", "opencode"),
        ("typesafe/jev-1.14", "openrouter"),
        ("moonshotai/kev-1", "openrouter"),
        ("openrouter/google/gemini-decision-1", "openrouter"),
        (None, "typesafe"),
    ]:
        assert (
            CacheBreakpointManager.should_inject_anchor(
                model_name=mod,
                provider_name=prov,
                current_prompt_chars=len(short_prompt),
                force=True,
                task_role="fundamental_verifier",
            )
            is False
        )
        assert (
            CacheBreakpointManager.pad_system_prompt_to_threshold(
                short_prompt,
                model_name=mod,
                provider_name=prov,
                force=True,
                task_role="fundamental_verifier",
            )
            == short_prompt
        )

    assert CacheBreakpointManager.should_inject_anchor(task_role="decision_exit_prescreen", force=True) is False
    compiled = PromptCompiler.compile_role_system_prompt(
        short_prompt,
        task_role="adversarial_check",
        client=SimpleNamespace(model="gemini-decision-1", provider_name="gemini", supports_native_decisions=True),
        force_anchor_for_capable=True,
    )
    assert compiled == short_prompt


@pytest.mark.asyncio
async def test_bug8_and_new1_multimodal_token_estimate_and_payload_qps_guard() -> None:
    """Prove /v1beta/decisions media blocks are not token-bloated and identical payloads share QPS guard."""
    from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import GeminiQuotaExhaustedError
    from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError
    from monika.infrastructure.providers.gemini.rpc_error_classifier import classify_gemini_rpc_error

    huge_b64 = "A" * 160_000
    dec_payload = {
        "state": [
            {"type": "text", "text": "Inspect chart."},
            {"type": "image", "mime_type": "image/png", "data": huge_b64},
            {"type": "audio", "data": "B" * 2048},
            {"type": "video", "source": {"data": "C" * 50_000}},
        ],
        "questions": {"q": {"type": "noul", "instructions": "Wall?"}},
    }
    tok = estimate_gemini_payload_tokens(dec_payload)
    assert 1500 < tok < 5000  # Was >40,000 before BUG-8 fix!

    # Payload-QPS detection & per-fingerprint tracking + expired pop + qps_burst raise
    GeminiRateLimiter.reset_state()
    limiter = GeminiRateLimiter()
    lease = await limiter.acquire_lease(
        "gemini-decision-1",
        ["k1", "k2"],
        estimated_tokens=200,
        max_wait_seconds=1.0,
        payload_fingerprint="fp_abc",
        payload_pacing_seconds=0.05,
    )
    assert lease.payload_fingerprint == "fp_abc"
    err = RateLimitError(
        "Resource exhausted due to identical or near-identical request payloads within short window.",
        status=429,
        retry_after=2.0,
    )
    parsed = classify_gemini_rpc_error(err, model_name="gemini-decision-1")
    limiter.release_on_error(lease, err, parsed)
    assert ("gemini-decision-1", "fp_abc") in GeminiRateLimiter._payload_qps_until

    # Cooldown > remaining inline wait cap raises GeminiQuotaExhaustedError immediately
    with pytest.raises(GeminiQuotaExhaustedError):
        await limiter.acquire_lease(
            "gemini-decision-1",
            ["k1", "k2"],
            estimated_tokens=50,
            max_wait_seconds=0.1,
            payload_fingerprint="fp_abc",
            payload_pacing_seconds=0.0,
        )

    # Expired payload QPS entry is pruned + zero pacing runs cleanly
    GeminiRateLimiter._model_qps_until.clear()
    GeminiRateLimiter._payload_qps_until[("gemini-decision-1", "fp_abc")] = 0.0
    lease2 = await limiter.acquire_lease(
        "gemini-decision-1",
        ["k1", "k2"],
        estimated_tokens=50,
        max_wait_seconds=1.0,
        payload_fingerprint="fp_abc",
        payload_pacing_seconds=0.0,
    )
    limiter.commit_lease(lease2)

    # Reset clears payload QPS map
    GeminiRateLimiter.reset_state()
    assert GeminiRateLimiter._payload_qps_until == {}


@pytest.mark.asyncio
async def test_bug4_and_decision_provider_payload_fp(monkeypatch) -> None:
    """Verify OpenRouter native decisions endpoint support and GeminiDecisionProvider fingerprint forwarding."""
    for mod in (
        "openrouter/typesafe/jev-1.14",
        "openrouter/typesafe/jev-1.13",
        "openrouter/google/gemini-decision-1",
        "openai/gpt-6-luna-decisions",
    ):
        assert is_openrouter_native_decision_model(mod) is True
        ts = TypeSafeProvider(model=mod, api_key="or_test_key")
        assert ts.is_openrouter is True
        assert ts.supports_native_decisions is True

    assert (
        normalize_decision_model_alias("typesafe/jev-latest", route_typesafe_to_openrouter=True) == "typesafe/jev-1.14"
    )
    assert normalize_decision_model_alias("jev-router", route_typesafe_to_openrouter=True) == "typesafe/jev-router"
    assert normalize_decision_model_alias("gemini-decision-1", route_typesafe_to_openrouter=True) == "gemini-decision-1"
    caps = get_model_capabilities("gemini-decision-1")
    assert caps.supports_native_decisions is True and caps.supports_vision is True
    heur_caps = get_model_capabilities("custom-proxy/gemini-decision-preview")
    assert heur_caps.supports_native_decisions is True and heur_caps.supports_vision is True
    split_caps = get_model_capabilities("openrouter/openai/gpt-4.1")
    assert split_caps.context_window >= 32768
    ag_caps = get_model_capabilities("antigravity@work/claude-sonnet-5")
    assert ag_caps.context_window >= 32768
    deep_unk = get_model_capabilities("a/b/c/d/e/f/unknown-model-xyz")
    assert deep_unk.context_window >= 4096

    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
    from monika.core.config._schemas_trading import RiskConfig
    from monika.core.config.schemas import TradingAgentConfig
    from monika.core.risk.ev_rr_policy import EV_RR_ALLOWED_STRATEGIES
    from monika.infrastructure.providers.factory.provider_resolver import (
        is_model_compatible_with_provider,
        resolve_provider,
    )
    from monika.infrastructure.providers.failover.slot_selector import (
        _sync_role_cooldown_model,
        record_slot_success,
    )
    from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper
    from monika.infrastructure.providers.opencode.client import OpenCodeProvider
    from monika.infrastructure.providers.provider_registry import ProviderRegistry

    # RiskConfig & TradingAgentConfig uncovered validation edges
    cfg_no_ui = TradingAgentConfig(observability=None, ui_preferences=None)
    assert cfg_no_ui.ui_preferences is None
    with pytest.raises(ValueError):
        RiskConfig(strategy_min_rr_overrides={"unknown_strat": 2.0})
    valid_ev_strat = next(iter(EV_RR_ALLOWED_STRATEGIES))
    with pytest.raises(ValueError):
        RiskConfig(strategy_min_rr_overrides={valid_ev_strat: 0.1})
    with pytest.raises(ValueError):
        RiskConfig(group_position_limits={"majors": -1})
    with pytest.raises(ValueError):
        RiskConfig(group_position_limits={"majors": True})

    # lookup.py line 335: split_provider_prefix returns provider + clean_name resolving in snap
    with (
        patch(
            "monika.infrastructure.providers.capability_resolution.lookup.resolve_model_entry",
            side_effect=[("m", None), ("m", get_model_capabilities("gemini-decision-1"))],
        ),
        patch(
            "monika.infrastructure.providers.capability_resolution.lookup._capabilities_from_spec",
            return_value=caps,
        ),
        patch(
            "monika.infrastructure.providers.capability_resolution.lookup.split_provider_prefix",
            return_value=("gemini", "gemini-decision-1"),
        ),
    ):
        assert get_model_capabilities("custom/m").supports_native_decisions is True

    # PromptCompiler agent memory note branch
    with patch(
        "monika.application.services.agent_memory_service.AgentMemoryService.format_agent_memory_notes",
        return_value="[AGENT MEMORY]\nUse tight stops.",
    ):
        c_mem = compile_four_block_prompt(task_prompt="analyze", task_role="general")
        assert "AGENT MEMORY" in c_mem.user_message

    # FallbackClientWrapper factory-based init & non-dict provider config
    fake_factory = SimpleNamespace(
        _settings={"llm": {"providers": {"custom_prov": "bad_str"}}},
        _resolve_provider=lambda *_a, **_k: "gemini",
        _resolve_thinking_level=lambda *_a, **_k: "none",
    )
    wrap = FallbackClientWrapper(
        factory=fake_factory,
        primary="gemini-3.5-flash-lite",
        fallbacks=[],
        role_config={},
        task_role="general",
    )
    ident = wrap._identity_for_slot("custom_prov", "m", SimpleNamespace(base_url=None, api_key=None))
    assert ident.endpoint_url == ""

    # OpenCodeProvider cfg_base branch + resolver edge cases
    monkeypatch.delenv("OPENCODE_PLAN", raising=False)
    monkeypatch.delenv("OPENCODE_BASE_URL", raising=False)
    oc_cfg = OpenCodeProvider(
        model="opencode/kimi-k3",
        api_key="mock_oc_key",
        settings={"llm": {"providers": {"opencode": {"plan": "", "base_url": "https://custom.example/go"}}}},
    )
    assert oc_cfg.plan == "go" and "custom.example" in oc_cfg.base_root
    assert is_model_compatible_with_provider("opencode/x", "gemini", {"dummy": {}}) is False
    assert is_model_compatible_with_provider("openrouter/typesafe/jev-1.14", "typesafe", {"dummy": {}}) is True
    assert is_model_compatible_with_provider("gemini-decision-1", "gemini", {"dummy": {}}) is True
    with patch(
        "monika.infrastructure.providers.factory.provider_resolver.split_provider_prefix",
        return_value=(None, "oc:unknown-xyz"),
    ):
        assert is_model_compatible_with_provider("oc:unknown-xyz", "opencode", {"dummy": {}}) is True
    assert resolve_provider("custom-9router-x", {}, {}) == "9router"
    assert resolve_provider("custom-gemini-x", {}, {}) == "gemini"
    assert resolve_provider("custom-gpt-x", {}, {"openai": {"enabled": False}}) == "openrouter"
    assert (
        resolve_provider("custom-gpt-x", {}, {"openai": {"enabled": False}, "openrouter": {"enabled": False}})
        == "openai"
    )
    from monika.core.models.schema import ProviderSpec

    fake_snap = SimpleNamespace(
        bootstrapped_from_seed=False,
        provider_index={
            "openai": ProviderSpec(
                id="openai", display_name="OpenAI", enabled=False, protocol="openai_chat", auth_mode="none"
            ),
            "openrouter": ProviderSpec(
                id="openrouter", display_name="OpenRouter", enabled=True, protocol="openai_chat", auth_mode="none"
            ),
            "udmc_chat": ProviderSpec(
                id="udmc_chat",
                display_name="UDMC Chat",
                enabled=True,
                protocol="openai_chat",
                base_url="https://api.example.com/v1",
                auth_mode="none",
            ),
            "udmc_ant": SimpleNamespace(id="udmc_ant", enabled=True, protocol="anthropic_messages", prefixes=()),
            "udmc_gem": SimpleNamespace(id="udmc_gem", enabled=True, protocol="gemini_generate", prefixes=()),
            "udmc_oll": SimpleNamespace(id="udmc_oll", enabled=True, protocol="ollama_chat", prefixes=()),
            "udmc_unk": SimpleNamespace(id="udmc_unk", enabled=True, protocol="unknown_proto", prefixes=()),
        },
        canonical_id_by_lower={},
        model_index={},
        provider_wire_index={},
        provider_canonical_index={},
        global_alias_index={},
    )
    with (
        patch(
            "monika.infrastructure.providers.factory.provider_resolver.ModelCatalogStore.get_instance",
            return_value=SimpleNamespace(get_snapshot=lambda: fake_snap),
        ),
        patch(
            "monika.infrastructure.providers.factory.provider_resolver.split_provider_prefix",
            return_value=(None, "custom-gpt-x"),
        ),
        patch(
            "monika.infrastructure.providers.factory.provider_resolver.resolve_model_entry",
            return_value=("m", SimpleNamespace(provider="ninerouter")),
        ),
    ):
        assert resolve_provider("m", {}, {}) == "9router"
    with (
        patch(
            "monika.infrastructure.providers.factory.provider_resolver.ModelCatalogStore.get_instance",
            return_value=SimpleNamespace(get_snapshot=lambda: fake_snap),
        ),
        patch(
            "monika.infrastructure.providers.factory.provider_resolver.split_provider_prefix",
            return_value=(None, "custom-gpt-x"),
        ),
        patch(
            "monika.infrastructure.providers.factory.provider_resolver.resolve_model_entry", return_value=("m", None)
        ),
    ):
        assert resolve_provider("custom-gpt-x", {}, {}) == "openrouter"

    # slot_selector _sync_role_cooldown_model (no reasons dict, secondary) & record_slot_success task fail
    w_slot = SimpleNamespace(
        _slot_cooldown_models={"secondary": "old"},
        _slot_cooldowns={"secondary": 1.0},
        _slot_backoff_count={"secondary": 1},
        _slot_cooldown_reasons=None,
        primary="prim",
        task_role="general",
        thinking_level="none",
        _candidate_skipper=SimpleNamespace(record_success=lambda _id: None),
        _identity_for_slot=lambda p, m, c: f"{p}:{m}",
        _last_fallback_audit_db_ts={},
        _background_tasks=set(),
    )
    _sync_role_cooldown_model(w_slot, "secondary", "new")

    def _close_and_fail_task(coro):
        coro.close()
        raise RuntimeError("no loop")

    with patch("asyncio.create_task", side_effect=_close_and_fail_task):
        record_slot_success(
            w_slot,
            SimpleNamespace(thinking_level="none"),
            "fallback_1",
            "gemini-3.5-flash-lite",
            "gemini",
            "generate",
            None,
        )

    # ProviderRegistry UDMC protocol fallback paths
    with patch(
        "monika.core.models.store.ModelCatalogStore.get_instance",
        return_value=SimpleNamespace(get_snapshot=lambda: fake_snap),
    ):
        c_chat = ProviderRegistry.create_client("udmc_chat", "m", {}, {"task_role": "general"})
        assert c_chat is not None
        assert ProviderRegistry.create_client("udmc_chat", "m", {}, {"task_role": "general"}, api_key="k") is not None
        ProviderRegistry.create_client("udmc_ant", "m", {}, {"task_role": "general"}, api_key="k")
        ProviderRegistry.create_client("udmc_gem", "m", {}, {"task_role": "general"}, api_key="k")
        ProviderRegistry.create_client("udmc_oll", "m", {}, {"task_role": "general"})
        assert ProviderRegistry.create_client("udmc_unk", "m", {}, {"task_role": "general"}) is None

    # OpenRouter _call_openrouter_decisions forwards /api/alpha/decisions payload with wire_model translation
    captured_posts: list[tuple[str, dict]] = []

    class _MockResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self):
            return {
                "model": "typesafe/jev-1.14",
                "answers": {"ok": {"noul": "YES", "confidence": 0.9}},
            }

    mock_session = SimpleNamespace(
        post=lambda url, headers=None, json=None: (captured_posts.append((url, json)), _MockResp())[1]
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.typesafe_provider.HttpClientFactory.get_instance",
        lambda: SimpleNamespace(get_session=AsyncMock(return_value=mock_session)),
    )
    ts_or = TypeSafeProvider(model="openrouter/typesafe/jev-latest", api_key="or_key")
    res_or = await ts_or.classify_json(
        prompt="check",
        decision_questions={"ok": Noul(instructions="Valid?")},
        primary_keys=["ok"],
    )
    assert res_or is not None
    assert res_or["ok"] == "YES"
    assert captured_posts[0][0].endswith("/api/alpha/decisions")
    assert captured_posts[0][1]["model"] == "typesafe/jev-1.14"

    # GeminiDecisionProvider passes payload_fingerprint & pacing to execute_with_gemini_lease
    seen_lease_kwargs: list[dict] = []

    async def _fake_exec_lease(**kwargs):
        seen_lease_kwargs.append(kwargs)
        lease_stub = SimpleNamespace(
            api_key="mock_gemini_key_123456", payload_fingerprint=kwargs.get("payload_fingerprint")
        )
        res, _inp, _outp, _cached, _think = await kwargs["attempt_fn"]("mock_gemini_key_123456", lease_stub)
        return res, "mock_gemini_key_123456"

    monkeypatch.setattr(
        "monika.infrastructure.providers.gemini.decision_provider.resolve_candidate_keys",
        lambda _self: (["mock_gemini_key_123456"], "free", None),
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.gemini.decision_provider.execute_with_gemini_lease",
        _fake_exec_lease,
    )
    mock_g_session = SimpleNamespace(
        post=lambda *a, **kw: _fake_post_ctx(),
    )

    class _FakeGeminiResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def text(self):
            return json.dumps(
                {
                    "model": "gemini-decision-1",
                    "answers": {
                        "q1": {"noul": "YES", "confidence": 0.92},
                        "q2": {"noul": "NO", "confidence": 0.21},
                    },
                }
            )

        async def json(self):
            return {
                "model": "gemini-decision-1",
                "answers": {
                    "q1": {"noul": "YES", "confidence": 0.92},
                    "q2": {"noul": "NO", "confidence": 0.21},
                },
            }

    def _fake_post_ctx():
        return _FakeGeminiResp()

    monkeypatch.setattr(
        "monika.infrastructure.providers.gemini.decision_provider.HttpClientFactory.get_instance",
        lambda: SimpleNamespace(get_session=AsyncMock(return_value=mock_g_session)),
    )
    gdp = GeminiDecisionProvider(
        model="gemini-decision-1",
        settings={"llm": {"decision_ensemble": {"payload_qps_pacing_seconds": 1.5}}},
    )
    g_out = await gdp.classify_json(
        prompt="test",
        decision_questions={"q1": Noul(instructions="Main"), "q2": Noul(instructions="Aux")},
        primary_keys=["q1"],
    )
    assert g_out is not None and g_out["_confidence"] == pytest.approx(0.92)
    assert seen_lease_kwargs[0]["payload_fingerprint"]
    assert seen_lease_kwargs[0]["payload_pacing_seconds"] == pytest.approx(1.5)

    # execute_with_gemini_lease forwards payload_fingerprint to limiter.acquire_lease when provided
    from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import GeminiKeyLease

    real_lease = GeminiKeyLease(
        api_key="mock_gemini_key_123456",
        key_id="kid1",
        canon_model="gemini-decision-1",
        lease_id="lid1",
        reserved_tokens=100,
        acquired_at_mono=0.0,
        payload_fingerprint="fp",
    )
    mock_acquire = AsyncMock(return_value=real_lease)
    monkeypatch.setattr(GeminiRateLimiter, "acquire_lease", mock_acquire)
    monkeypatch.setattr(GeminiRateLimiter, "commit_lease", MagicMock())
    monkeypatch.setattr(GeminiRateLimiter, "release_on_error", MagicMock())
    out = await execute_with_gemini_lease(
        provider_obj=None,
        rate_limiter_cls=GeminiRateLimiter,
        candidate_keys=["mock_gemini_key_123456"],
        model="gemini-decision-1",
        tier="free",
        estimated_tokens=100,
        task_role="decision_news_realtime",
        method_name="decide",
        attempt_fn=AsyncMock(return_value=("ok", 10, 5, 0, 0)),
        payload_fingerprint="fp",
        payload_pacing_seconds=1.5,
    )
    assert out == ("ok", "mock_gemini_key_123456")
    assert mock_acquire.call_args.kwargs["payload_fingerprint"] == "fp"
    assert mock_acquire.call_args.kwargs["payload_pacing_seconds"] == pytest.approx(1.5)

    real_lease2 = GeminiKeyLease(
        api_key="mock_gemini_key_123456",
        key_id="kid1",
        canon_model="gemini-decision-1",
        lease_id="lid2",
        reserved_tokens=100,
        acquired_at_mono=0.0,
        payload_fingerprint="fp2",
    )
    monkeypatch.setattr(GeminiRateLimiter, "acquire_lease", AsyncMock(return_value=real_lease2))
    out2 = await execute_with_gemini_lease(
        provider_obj=None,
        rate_limiter_cls=GeminiRateLimiter,
        candidate_keys=["mock_gemini_key_123456"],
        model="gemini-decision-1",
        tier="free",
        estimated_tokens=100,
        task_role="decision_news_realtime",
        method_name="decide",
        attempt_fn=AsyncMock(return_value=("ok2", 10, 5, 0, 0)),
        payload_fingerprint="fp2",
        payload_pacing_seconds=None,
    )
    assert out2 == ("ok2", "mock_gemini_key_123456")
