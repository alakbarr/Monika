"""Comprehensive behavioral coverage tests for all 11 modules in application/analysis/validators/."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.validators.adjudication_verifier import verify_adjudication
from monika.application.analysis.validators.adversarial_check import run_adversarial_check
from monika.application.analysis.validators.confluence_verifier import verify_confluence
from monika.application.analysis.validators.core_data_validator import CoreDataValidator
from monika.application.analysis.validators.cross_timeframe_gate import CrossTimeframeConfirmationGate
from monika.application.analysis.validators.fundamental_verifier import verify_fundamental_brief
from monika.application.analysis.validators.in_harness_grounding import (
    InHarnessGroundingValidator,
    extract_verified_anchors,
)
from monika.application.analysis.validators.market_snapshot import VerifiedMarketSnapshot
from monika.application.analysis.validators.output_verifier import OutputVerifier
from monika.application.analysis.validators.precommit_gate import TradePreCommitGate


class _UnfloatableFloat(float):
    """Float subclass that raises ValueError on explicit float() coercion."""

    def __float__(self) -> float:
        raise ValueError("cannot cast")


@pytest.mark.asyncio
async def test_confluence_verifier_full_coverage(db_session) -> None:
    fixed_now = datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc)
    with patch(
        "monika.application.analysis.validators.confluence_verifier.calculate_confluence",
        new=AsyncMock(
            side_effect=[
                {"computed_score": 4, "blocking_issues": []},
                {"computed_score": 4, "blocking_issues": []},
                {"computed_score": 4, "blocking_issues": []},
            ]
        ),
    ) as calc_mock:
        ana_bad_json = SimpleNamespace(
            symbol="EURUSD",
            decision="BUY",
            entry_zone="{bad-json",
            price_at_analysis=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            confluence_factors_json="{bad",
            specialist_biases_json="{bad",
            generated_at=fixed_now,
            confluence_score=10,
        )
        res_bad = await verify_confluence(db_session, ana_bad_json, settings={})
        assert res_bad["verified"] is False
        assert res_bad["discrepancy"] == 6
        assert any("Score inflation suspected" in item for item in res_bad["blocking_issues"])

        ana_good = SimpleNamespace(
            symbol="BTCUSD",
            decision="SELL",
            entry_zone=json.dumps({"price": 60000.0}),
            price_at_analysis=59900.0,
            stop_loss=61000.0,
            take_profit=58000.0,
            confluence_factors=["bos", "fvg"],
            specialist_biases={"technical": "bearish"},
            created_at=fixed_now,
            confluence_score=8,
        )
        res_good = await verify_confluence(db_session, ana_good, settings={})
        assert res_good["verified"] is True

        ana_minimal = SimpleNamespace(
            symbol="EURUSD",
            decision="WAIT",
            entry_zone=None,
            price_at_analysis=1.1000,
            stop_loss=None,
            take_profit=None,
            confluence_score=4,
        )
        res_min = await verify_confluence(db_session, ana_minimal, settings={})
        assert res_min["verified"] is True
        assert res_min["computed_score"] == 4
        assert calc_mock.await_count == 3


@pytest.mark.asyncio
async def test_fundamental_verifier_full_coverage(db_session) -> None:
    brief = SimpleNamespace(
        structured_json=json.dumps(
            {
                "macro_narrative": "Fed remains hawkish",
                "currency_bias": {"USD": "bullish"},
                "currency_confidence": {"USD": 0.8},
                "risk_sentiment": "neutral",
                "confidence": 0.85,
                "invalidation_conditions": {"USD": "dovish pivot"},
                "strongest_counter_thesis": "CPI drops below 2.0%",
            }
        ),
        confidence=0.85,
    )

    client = SimpleNamespace(
        classify_json=AsyncMock(
            side_effect=[
                None,
                {
                    "internally_consistent": True,
                    "contradictions_found": [],
                    "contradiction_bias_vs_narrative": True,
                    "contradiction_risk_vs_bias": 0.85,
                    "contradiction_confidence_vs_uncertainty": True,
                    "contradiction_data_vs_conclusion": 0.1,
                    "recommended_confidence_cap": None,
                    "verdict": "reject",
                },
                {
                    "internally_consistent": True,
                    "contradictions_found": ["Narrative tone contradicts currency bias"],
                    "contradiction_bias_vs_narrative": True,
                    "recommended_confidence_cap": None,
                    "verdict": "flag_for_review",
                },
                {
                    "internally_consistent": True,
                    "contradictions_found": [],
                    "recommended_confidence_cap": None,
                    "verdict": "pass",
                },
                {
                    "internally_consistent": True,
                    "contradictions_found": [],
                    "recommended_confidence_cap": 0.72,
                    "verdict": "pass",
                },
                RuntimeError("llm boom"),
            ]
        )
    )
    with patch(
        "monika.application.analysis.validators.fundamental_verifier.get_client_for_task",
        return_value=client,
    ):
        r_none = await verify_fundamental_brief(db_session, brief, {})
        assert r_none["verdict"] == "UNVERIFIED"

        r_reject = await verify_fundamental_brief(db_session, brief, {})
        assert r_reject["recommended_confidence_cap"] == 0.50
        assert len(r_reject["contradictions_found"]) == 3

        r_flag = await verify_fundamental_brief(db_session, brief, {})
        assert r_flag["recommended_confidence_cap"] == 0.65
        assert len(r_flag["contradictions_found"]) == 1

        r_pass_fallback = await verify_fundamental_brief(db_session, brief, {})
        assert r_pass_fallback["recommended_confidence_cap"] == 0.85

        r_pass_num = await verify_fundamental_brief(db_session, brief, {})
        assert r_pass_num["recommended_confidence_cap"] == 0.72

        brief_empty = SimpleNamespace(structured_json=None, confidence=None)
        r_exc = await verify_fundamental_brief(db_session, brief_empty, {})
        assert r_exc["verdict"] == "UNVERIFIED"
        assert r_exc["recommended_confidence_cap"] == 0.6


@pytest.mark.asyncio
async def test_adjudication_verifier_full_coverage() -> None:
    client = SimpleNamespace(
        classify_json=AsyncMock(
            side_effect=[
                None,
                None,
                None,
                None,
                None,
                None,
                {
                    "verdict": "CONTRADICTS_OWN_FRAMEWORK",
                    "mismatch_explanation": "",
                    "mismatch_category": "direction_conflict",
                    "expected_outcome_per_rules": "wait",
                },
                {
                    "verdict": "CONTRADICTS_OWN_FRAMEWORK",
                    "mismatch_explanation": "NO",
                    "mismatch_category": "none",
                    "expected_outcome_per_rules": "wait",
                },
                {
                    "verdict": "CONFIRM",
                    "mismatch_explanation": "YES",
                    "mismatch_category": None,
                    "expected_outcome_per_rules": "buy",
                },
                {
                    "verdict": "CONFIRM",
                    "mismatch_explanation": "All rules respected.",
                    "expected_outcome_per_rules": "buy",
                },
                RuntimeError("timeout"),
                RuntimeError("timeout2"),
            ]
        )
    )
    with patch(
        "monika.application.analysis.validators.adjudication_verifier.get_client_for_task",
        return_value=client,
    ):
        # Empty response -> deterministic gate contradiction (confluence < threshold)
        r_gate = await verify_adjudication(
            {},
            "EURUSD",
            {"technical": "bullish"},
            {"technical": 0.8},
            "BUY",
            "ok",
            specialist_trust_weights={"technical": "bad"},
            confluence_score=4,
            effective_threshold=8,
            reeval_trigger={"bars": 4},
        )
        assert r_gate["verdict"] == "CONTRADICTS_OWN_FRAMEWORK"

        # Empty response -> deterministic buy vs bear contradiction (with unparseable trust weight)
        r_buy_bear = await verify_adjudication(
            {},
            "EURUSD",
            {"technical": "bearish"},
            {"technical": 0.8},
            "BUY",
            "ok",
            specialist_trust_weights={"technical": "bad"},
        )
        assert r_buy_bear["verdict"] == "CONTRADICTS_OWN_FRAMEWORK"

        # Empty response -> deterministic sell vs bull contradiction
        r_sell_bull = await verify_adjudication(
            {},
            "EURUSD",
            {"technical": "bullish"},
            {"technical": 0.8},
            "SELL",
            "ok",
        )
        assert r_sell_bull["verdict"] == "CONTRADICTS_OWN_FRAMEWORK"

        # Empty response -> trust-weighted buy opposed (< -0.5)
        r_wt_buy = await verify_adjudication(
            {},
            "EURUSD",
            {"tech": "bullish", "macro": "bearish", "other": "neutral"},
            {"tech": 0.6, "macro": 0.9},
            "BUY",
            "ok",
            specialist_trust_weights={"tech": 0.1, "macro": 1.0},
        )
        assert r_wt_buy["verdict"] == "CONTRADICTS_OWN_FRAMEWORK"

        # Empty response -> trust-weighted sell opposed (> 0.5)
        r_wt_sell = await verify_adjudication(
            {},
            "EURUSD",
            {"tech": "bearish", "macro": "bullish"},
            {"tech": 0.6, "macro": 0.9},
            "SELL",
            "ok",
            specialist_trust_weights={"tech": 0.1, "macro": 1.0},
        )
        assert r_wt_sell["verdict"] == "CONTRADICTS_OWN_FRAMEWORK"

        # Empty response -> UNVERIFIED (WAIT has no contradiction)
        r_unv = await verify_adjudication(
            {},
            "EURUSD",
            {},
            {},
            "WAIT",
            "wait",
        )
        assert r_unv["verdict"] == "UNVERIFIED"

        # Mismatch explanation category & CONTRADICTS fallback & CONFIRM branches
        r_cat = await verify_adjudication({}, "EURUSD", {"t": "bullish"}, {}, "BUY", "ok")
        assert "direction_conflict" in r_cat["mismatch_explanation"]

        r_con_expl = await verify_adjudication({}, "EURUSD", {"t": "bullish"}, {}, "BUY", "ok")
        assert "Contradicts framework" in r_con_expl["mismatch_explanation"]

        r_yes = await verify_adjudication({}, "EURUSD", {"t": "bullish"}, {}, "BUY", "ok")
        assert r_yes["mismatch_explanation"] == ""

        r_explicit = await verify_adjudication({}, "EURUSD", {"t": "bullish"}, {}, "BUY", "ok")
        assert r_explicit["mismatch_explanation"] == "All rules respected."

        # Exception path: contradiction vs unverified
        r_exc_con = await verify_adjudication(
            {},
            "EURUSD",
            {"t": "bearish"},
            {},
            "BUY",
            "ok",
        )
        assert r_exc_con["verdict"] == "CONTRADICTS_OWN_FRAMEWORK"

        r_exc_unv = await verify_adjudication({}, "EURUSD", {}, {}, "WAIT", "ok")
        assert r_exc_unv["verdict"] == "UNVERIFIED"


@pytest.mark.asyncio
async def test_adversarial_check_full_coverage(db_session) -> None:
    ana = SimpleNamespace(
        id=11,
        symbol="EURUSD",
        decision="buy",
        entry_price=None,
        entry_zone=json.dumps({"price": 1.1000}),
        price_at_analysis=1.1000,
        stop_loss=1.0980,
        take_profit=1.1020,
        confluence_score=4,
        priced_in_score=9,
        invalidation_price=None,
        invalidation_direction=None,
        invalidation="below 1.098",
        rationale="Detailed entry thesis. [STRESS TEST: check downside 1.095]",
    )

    sl_hits = [{"exit_reason": "sl_hit"} for _ in range(3)]
    port = SimpleNamespace(
        get_paper_trades=AsyncMock(return_value=sl_hits),
        get_system_config=AsyncMock(side_effect=[json.dumps({"approve": False, "hard_block": True}), None, None]),
        set_system_config=AsyncMock(return_value=None),
    )

    with (
        patch("monika.application.analysis.validators.adversarial_check.get_analysis_data_port", return_value=port),
        patch(
            "monika.application.analysis.debate.fact_sheet.build_fact_sheet",
            new=AsyncMock(return_value={"symbol": "EURUSD"}),
        ),
        patch("monika.application.analysis.validators.adversarial_check.get_client_for_task") as get_cli,
        patch(
            "monika.application.analysis.validators.adversarial_check.invoke_validated_json_with_repair",
            new=AsyncMock(
                side_effect=[
                    {
                        "primary_risk_category": "bad_rr",
                        "strongest_counter_argument": "YES",
                        "hard_block": True,
                        "hard_block_reason": "YES",
                        "recommend_block": True,
                        "block_reason": "NO",
                        "quality": "low",
                        "approve": False,
                    },
                    {},
                    {
                        "overall_quality": "medium",
                        "hard_block": True,
                        "recommend_block": False,
                        "approve": False,
                    },
                    {
                        "overall_quality": "high",
                        "hard_block": False,
                        "recommend_block": True,
                        "approve": True,
                    },
                    {"error": "unparseable"},
                    {"error": "retry_fail"},
                    RuntimeError("boom1"),
                    RuntimeError("boom2"),
                ]
            ),
        ),
        patch("asyncio.sleep", new=AsyncMock(return_value=None)),
    ):
        get_cli.return_value = SimpleNamespace(generate_content=lambda *_a, **_k: None)

        # 1. Cache hit path
        r_cached = await run_adversarial_check(db_session, ana, settings={})
        assert r_cached["approve"] is False

        # 2. Live execution + normalize Jev primary_risk_category aliases + persist to port
        r_norm1 = await run_adversarial_check(db_session, ana, settings={})
        assert r_norm1["overall_quality"] == "low"
        assert "Fatal flaw: bad_rr" in r_norm1["hard_block_reason"]

        # 3. Retry succeeds after initial empty dict error; entry_zone malformed -> price_at_analysis fallback
        ana_bad_ez = SimpleNamespace(**{**ana.__dict__, "entry_zone": "{bad", "entry_price": None})
        r_retry_ok = await run_adversarial_check(db_session, ana_bad_ez, settings={})
        assert r_retry_ok["hard_block_reason"] == "Fatal flaw detected"
        assert r_retry_ok["quality"] == "medium"

    # 4. recommend_block fallback + port is None + fact_sheet failure + notify + fail_closed=True & False
    ana_min = SimpleNamespace(
        id=None,
        symbol="GBPUSD",
        decision="sell",
        entry_price=1.2500,
        entry_zone=None,
        price_at_analysis=1.2500,
        stop_loss=None,
        take_profit=None,
        confluence_score=8,
        priced_in_score=2,
        invalidation_price=1.2600,
        invalidation_direction="above",
        invalidation="above 1.26",
        rationale="",
    )
    notifier_bad = SimpleNamespace(send_warning=AsyncMock(side_effect=RuntimeError("tg down")))
    notifier_ok = SimpleNamespace(send_warning=AsyncMock(return_value=None))

    port_err = SimpleNamespace(
        get_paper_trades=AsyncMock(side_effect=RuntimeError("db down")),
        get_system_config=AsyncMock(return_value=None),
        set_system_config=AsyncMock(return_value=None),
    )
    with (
        patch(
            "monika.application.analysis.validators.adversarial_check.get_analysis_data_port",
            side_effect=[port_err, None, None, None, None, None],
        ),
        patch(
            "monika.application.analysis.debate.fact_sheet.build_fact_sheet",
            new=AsyncMock(side_effect=RuntimeError("fs err")),
        ),
        patch(
            "monika.application.analysis.validators.adversarial_check.get_client_for_task",
            return_value=SimpleNamespace(),
        ),
        patch(
            "monika.application.analysis.validators.adversarial_check.invoke_validated_json_with_repair",
            new=AsyncMock(
                side_effect=[
                    {
                        "overall_quality": "medium",
                        "hard_block": False,
                        "recommend_block": True,
                        "approve": False,
                    },
                    {
                        "primary_risk_category": "liquidity",
                        "strongest_counter_argument": "Existing counter",
                        "hard_block": False,
                        "recommend_block": True,
                        "block_reason": "Already blocked",
                        "hard_block_reason": "Already hard",
                        "quality": "low",
                        "overall_quality": "low",
                        "approve": False,
                    },
                    {"primary_risk_category": "none", "hard_block": False, "recommend_block": False, "approve": True},
                    {"error": "fail1"},
                    {"error": "fail2"},
                    RuntimeError("fail3"),
                    RuntimeError("fail4"),
                ]
            ),
        ),
        patch(
            "monika.application.analysis.validators.adversarial_check.get_notifier",
            side_effect=[notifier_ok, None, None, None],
        ),
        patch("asyncio.sleep", new=AsyncMock(return_value=None)),
    ):
        r_rec = await run_adversarial_check(db_session, ana_min, settings={})
        assert r_rec["block_reason"] == "Recommended block"
        assert r_rec["hard_block_reason"] == "Recommended block"

        r_existing = await run_adversarial_check(
            db_session,
            SimpleNamespace(
                id=2,
                symbol="EURUSD",
                decision="BUY",
                confidence_score=0.5,
                entry_price=None,
                entry_zone='{"low": 1.09, "high": 1.10}',
                price_at_analysis=1.10,
                stop_loss=1.10,
                take_profit=1.12,
                confluence_score=8,
                priced_in_score=2,
                rationale="",
            ),
            settings={},
        )
        assert r_existing["block_reason"] == "Already blocked"

        r_clean_none = await run_adversarial_check(db_session, ana_min, settings={})
        assert r_clean_none["approve"] is True

        r_fail_closed = await run_adversarial_check(
            db_session, ana_min, settings={"adversarial_check": {"fail_closed": True}}
        )
        assert r_fail_closed["hard_block"] is True
        assert r_fail_closed["approve"] is False

        r_fail_open = await run_adversarial_check(
            db_session, ana_min, settings={"adversarial_check": {"fail_closed": False}}
        )
        assert r_fail_open["risk_damping_multiplier"] == 0.75

    # Ensure get_notifier itself raising is swallowed safely
    with (
        patch(
            "monika.application.analysis.validators.adversarial_check.get_client_for_task",
            side_effect=RuntimeError("cli init fail"),
        ),
        patch(
            "monika.application.analysis.validators.adversarial_check.get_notifier",
            side_effect=RuntimeError("notifier broken"),
        ),
        patch("asyncio.sleep", new=AsyncMock(return_value=None)),
    ):
        r_no_notifier = await run_adversarial_check(db_session, ana_min, settings={})
        assert r_no_notifier["approve"] is False


@pytest.mark.asyncio
async def test_core_data_validator_full_coverage(db_session, monkeypatch) -> None:
    wed_now = datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc)
    sat_now = datetime(2026, 5, 9, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: wed_now)
    monkeypatch.setattr("monika.core.primitives.clock.get_eod_cutoff", lambda dt: dt)

    v = CoreDataValidator(db_session, {})

    # No macro port / empty DB
    with patch("monika.application.analysis.validators.core_data_validator.get_macro_data_port", return_value=None):
        ok_none, _cd_none, iss_none = await v.validate_and_fetch_core_data()
        assert ok_none is False
        assert "No fundamental brief in database" in iss_none

    # Malformed / missing brief, aged brief >24h, implausible VIX, implausible DXY, DXY contradiction
    port_variants = SimpleNamespace(
        get_latest_fundamental_brief=AsyncMock(
            side_effect=[
                {"id": 1, "generated_at": wed_now - timedelta(hours=30), "structured_json": "{}"},
                {"id": 2, "generated_at": wed_now, "structured_json": ""},
                {"id": 3, "generated_at": wed_now, "structured_json": "{bad-json"},
                {
                    "id": 4,
                    "generated_at": wed_now,
                    "structured_json": json.dumps({"currency_bias": {"USD": "bullish"}}),
                },
                {
                    "id": 5,
                    "generated_at": wed_now,
                    "structured_json": json.dumps(
                        {
                            "_data_quality_degraded": True,
                            "currency_bias": {"USD": "bearish", "EUR": "bullish", "GBP": "bullish"},
                        }
                    ),
                },
                {
                    "id": 6,
                    "generated_at": wed_now - timedelta(hours=16),
                    "structured_json": json.dumps(
                        {
                            "_data_quality_degraded": True,
                            "currency_bias": {"USD": "bullish", "EUR": "bullish", "GBP": "bullish", "JPY": "bearish"},
                        }
                    ),
                },
            ]
        ),
        get_latest_vix=AsyncMock(
            side_effect=[
                {"date": date(2026, 4, 20), "close": 18.0},
                {"date": wed_now, "close": 250.0},
                {"date": wed_now - timedelta(days=1), "close": 16.0},
                {"date": wed_now - timedelta(days=1), "close": 16.0},
                {"date": wed_now - timedelta(days=1), "close": 16.0},
                {"date": wed_now - timedelta(days=1), "close": 16.0},
            ]
        ),
        get_latest_dxy=AsyncMock(
            side_effect=[
                [{"close": 70.0, "date": wed_now}],
                [
                    {"close": 100.0, "date": wed_now},
                    {"close": 99.9, "date": wed_now - timedelta(days=1)},
                    {"close": 100.0, "date": wed_now - timedelta(days=2)},
                ],
                [
                    {"close": 102.0, "date": wed_now},
                    {"close": 100.5, "date": wed_now - timedelta(days=1)},
                    {"close": 100.0, "date": wed_now - timedelta(days=2)},
                ],
                [
                    {"close": 98.0, "date": wed_now},
                    {"close": 99.5, "date": wed_now - timedelta(days=1)},
                    {"close": 100.0, "date": wed_now - timedelta(days=2)},
                ],
                [
                    {"close": 102.0, "date": wed_now},
                    {"close": 100.5, "date": wed_now - timedelta(days=1)},
                    {"close": 100.0, "date": wed_now - timedelta(days=2)},
                ],
                [
                    {"close": 100.0, "date": wed_now},
                    {"close": 100.0, "date": wed_now - timedelta(days=1)},
                    {"close": 100.0, "date": wed_now - timedelta(days=2)},
                ],
            ]
        ),
    )
    with patch(
        "monika.application.analysis.validators.core_data_validator.get_macro_data_port", return_value=port_variants
    ):
        assert (await v.validate_and_fetch_core_data())[0] is False  # >24h + stale VIX + implausible DXY
        assert (await v.validate_and_fetch_core_data())[
            0
        ] is False  # empty structured_json + implausible VIX + neutral DXY
        assert (await v.validate_and_fetch_core_data())[0] is False  # malformed JSON
        assert (await v.validate_and_fetch_core_data())[0] is False  # missing currencies, not degraded

        ok_deg_contra, cd_contra, iss_contra = await v.validate_and_fetch_core_data()
        assert ok_deg_contra is True  # degraded missing > allowed -> warning; strengthening vs bearish -> warning
        assert "cross_validation_warning" in cd_contra
        assert len(iss_contra) >= 2

        ok_aging, cd_aging, _ = await v.validate_and_fetch_core_data()
        assert ok_aging is True
        assert cd_aging["brief"] if "brief" in cd_aging else cd_aging["fundamental_brief"]["confidence"] <= 0.55

    # Weekend branch + naive VIX date + non-date VIX date error log branch + DXY weakening contradiction
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: sat_now)
    v._cross_validate_dxy_vs_brief({"trend_5d": "weakening"}, {"currency_bias": {"USD": "bullish"}})
    v._cross_validate_dxy_vs_brief({"trend_5d": "strengthening"}, {"currency_bias": {"USD": "bullish"}})

    port_bad_vix_dt = SimpleNamespace(
        get_latest_vix=AsyncMock(return_value={"date": "not-a-date", "close": 15.0}),
    )
    with patch(
        "monika.application.analysis.validators.core_data_validator.get_macro_data_port", return_value=port_bad_vix_dt
    ):
        with pytest.raises(TypeError):
            await v._validate_vix()

    port_naive_vix = SimpleNamespace(
        get_latest_vix=AsyncMock(return_value={"date": datetime(2026, 5, 8, 12, 0), "close": 15.0}),
        get_latest_dxy=AsyncMock(return_value=[{"close": 100.5, "date": wed_now}]),
    )
    with patch(
        "monika.application.analysis.validators.core_data_validator.get_macro_data_port", return_value=port_naive_vix
    ):
        ok_nv, nv_data, _ = await v._validate_vix()
        assert ok_nv is True and nv_data["close"] == 15.0
        ok_dxy_short, dxy_short, _ = await v._validate_dxy()
        assert ok_dxy_short is True and dxy_short["trend_5d"] == "neutral"


def test_cross_timeframe_gate_full_coverage() -> None:
    gate = CrossTimeframeConfirmationGate
    assert gate.verify_htf_alignment("wait", {})[0] is True

    # Invalid dealing_range_pos + string market_regime & dict market_regime + liquidity sweep
    ok_d, _, meta_d = gate.verify_htf_alignment(
        "buy",
        {
            "precomputed_invariants": {"dealing_range_pos": "bad", "regime_classification": "RANGE"},
            "dealing_range_pos": "bad2",
        },
        symbol="EURUSD",
    )
    assert ok_d is True and meta_d["dealing_range_pos"] is None

    _, _, meta_mr_dict = gate.verify_htf_alignment(
        "buy",
        {"regime_classification": "", "market_regime": {"EURUSD": "DISCOUNT_ACCUMULATION"}},
        symbol="EURUSD",
    )
    assert meta_mr_dict["regime_classification"] == "DISCOUNT_ACCUMULATION"

    _, _, meta_mr_str = gate.verify_htf_alignment(
        "sell",
        {"market_regime": "PREMIUM_DISTRIBUTION"},
        symbol="EURUSD",
    )
    assert meta_mr_str["regime_classification"] == "PREMIUM_DISTRIBUTION"

    # H4 + H1 bearish (structure breaks timestamp ordering & EMA / price history) vs BUY
    bundle_bear = {
        "get_technical_indicators_H4": {"indicators": {"EMA_20": {"value": 1.09}, "EMA_50": 1.10}, "close": None},
        "get_price_history_H4": {"bars": [{"close": 1.095}, {"close": 1.085}]},
        "get_structure_breaks_H1": {
            "breaks": [
                {"time": "2026-05-01T00:00:00Z", "direction": "bullish"},
                {"time": "2026-05-02T00:00:00Z", "direction": "bearish"},
            ]
        },
    }
    ok_rej_buy, _, _ = gate.verify_htf_alignment("buy", bundle_bear, symbol="EURUSD")
    assert ok_rej_buy is False
    assert gate.verify_htf_alignment("buy", bundle_bear, symbol="EURUSD", dealing_range_pos=0.25)[0] is True

    # H4 + H1 bullish via price history (> 0.8%) & structure breaks vs SELL
    bars_up = [{"close": 1.00} for _ in range(9)] + [{"close": 1.02}]
    bundle_bull = {
        "get_price_history_H4": {"bars": bars_up},
        "get_technical_indicators_H1": {"indicators": {"EMA_50": {"ema": 1.00}, "EMA_20": 1.01}, "close": 1.02},
    }
    assert gate.verify_htf_alignment("sell", bundle_bull, symbol="EURUSD")[0] is False
    assert gate.verify_htf_alignment("sell", bundle_bull, symbol="EURUSD", dealing_range_pos=0.75)[0] is True
    assert (
        gate.verify_htf_alignment("sell", {"get_price_history_H4": {"bars": [{"close": 1.0}] * 10}}, symbol="EURUSD")[0]
        is True
    )

    # allow_single_tf_pullback=False against H4 bearish (no spatial reversal)
    bundle_h4_bear_only = {
        "get_structure_breaks": {"breaks": [{"formed_at": "2026-05-01", "type": "bearish_bos"}]},
    }
    assert gate.verify_htf_alignment("buy", bundle_h4_bear_only, allow_single_tf_pullback=False)[0] is False
    assert (
        gate.verify_htf_alignment("buy", bundle_h4_bear_only, allow_single_tf_pullback=False, has_liquidity_sweep=True)[
            0
        ]
        is True
    )

    bars_down = [{"close": 1.02} for _ in range(9)] + [{"close": 1.00}]
    assert (
        gate.verify_htf_alignment("sell", {"get_price_history_H4": {"bars": bars_down}}, allow_single_tf_pullback=True)[
            0
        ]
        is True
    )
    assert gate._extract_timeframe_bias({"get_price_history_H4": {"bars": [{"close": 0.0}] * 10}}, "H4") == "neutral"
    assert gate._extract_timeframe_bias({"get_technical_indicators_H4": {"trend": "up"}}, "H4") == "bullish"
    assert gate._extract_timeframe_bias({"get_technical_indicators_H4": {"trend": "down"}}, "H4") == "bearish"
    assert (
        gate._extract_timeframe_bias({"get_structure_breaks_H4": {"breaks": [{"direction": "bull"}]}}, "H4")
        == "bullish"
    )
    assert (
        gate._extract_timeframe_bias({"get_technical_indicators_H4": {"close": 1.0, "EMA_50": {"value": None}}}, "H4")
        == "neutral"
    )
    assert (
        gate._extract_timeframe_bias(
            {"get_technical_indicators_H4": {"close": 1.05, "EMA_20": 0.95, "EMA_50": 1.00}}, "H4"
        )
        == "neutral"
    )
    assert gate._extract_timeframe_bias({"get_structure_breaks_H4": {"breaks": []}}, "H4") == "neutral"
    assert (
        gate._extract_timeframe_bias(
            {
                "get_structure_breaks_H4": {
                    "breaks": [
                        {"time": "2026-05-05", "direction": "neutral", "type": "range"},
                        {"time": "2026-05-01", "direction": "bearish"},
                    ]
                }
            },
            "H4",
        )
        == "neutral"
    )
    assert gate._extract_timeframe_bias({"get_price_history_H4": {"bars": [{"close": 1.0}] * 3}}, "H4") == "neutral"
    assert (
        gate.verify_htf_alignment(
            "buy",
            {"regime_classification": "RANGE", "get_price_history_H4": {"bars": bars_up}},
            allow_single_tf_pullback=False,
        )[0]
        is True
    )
    assert (
        gate.verify_htf_alignment("buy", {"regime_classification": "EXPANSION"}, regime_classification="EXPANSION")[2][
            "regime_classification"
        ]
        == "EXPANSION"
    )


def test_in_harness_grounding_full_coverage() -> None:
    non_dict_val: object = "bad"
    assert extract_verified_anchors(non_dict_val) == {}
    assert extract_verified_anchors(
        {
            "current_price": "bad",
            "price": 1.10,
            "atr": "bad",
            "atr_14": 0.01,
            "user_chart_workspace": {"declared_figures": {"tp": 1.12, "flag": True, "nan": float("nan")}},
        }
    ) == {"current_price": 1.1, "atr_14": 0.01, "user_chart_figures": {"tp": 1.12}}
    assert extract_verified_anchors({"user_chart_workspace": {"declared_figures": {"flag": True}}}) == {}
    assert extract_verified_anchors({"user_chart_workspace": "not_dict"}) == {}
    assert extract_verified_anchors({"user_chart_workspace": {"declared_figures": "not_dict"}}) == {}

    assert InHarnessGroundingValidator.extract_numbers_from_text("") == []
    with patch("re.findall", return_value=["not-num"]):
        assert InHarnessGroundingValidator.extract_numbers_from_text("x") == []

    # Invalid payload & WAIT high-confluence check
    assert InHarnessGroundingValidator.verify_grounding(non_dict_val, {})[0] is False
    ok_wait_bad, errs_wb, meta_wb = InHarnessGroundingValidator.verify_grounding(
        {"decision": "WAIT", "confluence_score": 8, "rationale": "short"},
        {},
    )
    assert ok_wait_bad is False and meta_wb["suspicious_wait"] is True and errs_wb
    assert (
        InHarnessGroundingValidator.verify_grounding(
            {"decision": "WAIT", "confluence_score": "bad", "rationale": "x"},
            {},
        )[0]
        is True
    )

    # Namespaced price history, ATR, ADR ceiling, SMC zones, key evidence, scratchpad & provenance error
    bundle_ph_dict_close = {
        "current_price": "bad",
        "get_price_history_H4": {"close": ["bad"]},
        "get_price_history_H1": {"candles": [{"close": "bad"}]},
        "price_history_D1_recent": [{"close": "bad"}],
        "get_price_history": {"close": [1.1000]},
        "atr": "bad",
        "get_technical_indicators_H4": {"atr_14": "bad"},
        "get_technical_indicators": "not_dict",
        "get_atr_H4": {"atr": "bad"},
        "get_atr": {"atr": 0.01},
        "get_daily_range_context": {"target_sl_max_distance": "bad"},
        "daily_adr": "bad",
        "get_smc_zones_H4": [{"high": 1.1050, "low": 1.1000, "is_mitigated": False}],
        "equity": -100.0,
    }
    payload_bad = {
        "decision": "BUY",
        "entry_price": 1.2500,
        "stop_loss": 1.2490,
        "nearest_entry_zone": {"low": 1.5000, "high": 1.5100},
        "key_evidence": ["Qualitative claim without digits"],
        "lot_size": 0.5,
    }
    with patch(
        "monika.application.analysis.memory.working_scratchpad.WorkingScratchpad.read_scratchpad",
        return_value={"bias": "BEARISH", "invalidation_price": 1.2000},
    ):
        ok_g, errs_g, meta_g = InHarnessGroundingValidator.verify_grounding(
            payload_bad, bundle_ph_dict_close, symbol="EURUSD"
        )
        assert ok_g is False
        assert meta_g["hallucination_flags"] >= 1
        assert any("directly contradicts" in e for e in errs_g)
        assert any("above structural invalidation" in e for e in errs_g)

    # Secondary paths: candles list + H1 technical indicators atr + ADR clamping + valid cited zone + scratchpad SELL invalidation + provenance crash
    bundle_alt = {
        "get_price_history_H4": {"candles": [{"close": 1.1000}]},
        "get_technical_indicators_H4": {"atr": 0.01},
        "get_daily_range_context": {"target_sl_max_distance": 0.005},
        "get_smc_zones": {"zones": [{"high": 1.1020, "low": 1.0990}]},
    }
    payload_sell_ok = {
        "decision": "SELL",
        "entry_price": 1.1000,
        "stop_loss": 1.0950,
        "nearest_entry_zone": {"low": 1.0990, "high": 1.1020},
        "key_evidence": ["Resistance at 1.1020"],
    }
    with (
        patch(
            "monika.application.analysis.memory.working_scratchpad.WorkingScratchpad.read_scratchpad",
            return_value={"bias": "SELL", "invalidation_price": 1.1050},
        ),
        patch(
            "monika.application.analysis.grounding.provenance_tagger.ProvenanceLedger.verify_trade_parameters",
            side_effect=RuntimeError("prov boom"),
        ),
    ):
        ok_sell_g, errs_sell_g, _ = InHarnessGroundingValidator.verify_grounding(
            payload_sell_ok, bundle_alt, symbol="EURUSD"
        )
        assert ok_sell_g is False
        assert any("below structural invalidation" in e for e in errs_sell_g)

    # Invalid float entry / sl + cited zone parse error + scratchpad read exception
    bundle_list_bar = {
        "get_price_history": [{"close": 1.1000}],
        "atr_14": 0.01,
        "daily_adr": 0.01,
        "smc_zones": [{"high": 1.102, "low": 1.099}],
    }
    with patch(
        "monika.application.analysis.memory.working_scratchpad.WorkingScratchpad.read_scratchpad",
        side_effect=RuntimeError("sp fail"),
    ):
        ok_bad_nums, errs_bn, _ = InHarnessGroundingValidator.verify_grounding(
            {
                "decision": "BUY",
                "entry_price": "bad",
                "stop_loss": "bad",
                "nearest_entry_zone": {"low": "bad", "high": 1.10},
            },
            bundle_list_bar,
            symbol="EURUSD",
        )
        assert ok_bad_nums is False and len(errs_bn) >= 2

    # Cover empty/non-matching price history/atr/smc/zone shapes + no symbol + valid SELL invalidation
    bundle_sparse = {
        "get_price_history_H4": {"other": 1},
        "get_price_history_H1": "non_dict_str",
        "price_history_D1_recent": ["not_a_dict"],
        "get_technical_indicators_H4": {"other": 1},
        "get_atr_H4": {"other": 1},
        "get_smc_zones_H4": {"zones": []},
        "smc_zones": [
            "not_a_dict",
            {"is_mitigated": True, "high": 1.10, "low": 1.09},
            {"is_mitigated": False, "high": None, "low": None},
            {"is_mitigated": False, "high": 1.11, "low": 1.10},
        ],
    }
    assert (
        InHarnessGroundingValidator.verify_grounding(
            {"decision": "BUY", "nearest_entry_zone": {"note": "missing prices"}},
            {**bundle_sparse, "atr_14": 0.01},
            symbol="",
        )[0]
        is True
    )
    assert (
        InHarnessGroundingValidator.verify_grounding(
            {"decision": "BUY", "entry_price": 1.10, "stop_loss": 1.09},
            {"current_price": 1.10},
            symbol="",
        )[0]
        is True
    )
    assert (
        InHarnessGroundingValidator.verify_grounding(
            {"decision": "BUY"},
            {
                "get_smc_zones_H4": {"zones": []},
                "get_smc_zones": {"zones": "not_list"},
                "get_technical_indicators_H4": {"other": 1},
            },
            symbol="",
        )[0]
        is True
    )
    with patch(
        "monika.application.analysis.memory.working_scratchpad.WorkingScratchpad.read_scratchpad",
        return_value={"bias": "SELL", "invalidation_price": 1.12},
    ):
        _, _, meta_valid_inv = InHarnessGroundingValidator.verify_grounding(
            {"decision": "SELL", "entry_price": 1.10, "stop_loss": 1.125},
            {},
            symbol="EURUSD",
        )
        assert meta_valid_inv["verified_anchors"] >= 1


@pytest.mark.asyncio
async def test_market_snapshot_full_coverage(db_session) -> None:
    snap_helper = VerifiedMarketSnapshot()
    now = datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc)

    # Cache hit when as_of is None
    fake_svc = SimpleNamespace(get_snapshot=lambda *_a, **_k: SimpleNamespace(to_dict=lambda: {"symbol": "EURUSD"}))
    with patch(
        "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance", return_value=fake_svc
    ):
        res_cached = await snap_helper.compute("EUR/USD", db_session, as_of=None)
        assert res_cached["symbol"] == "EURUSD" and "GROUND TRUTH" in res_cached["note"]

    # DB port rows: duplicate keys skipped, dict + scalar + string + bad json, flat price gains (avg_loss == 0 -> rsi=100), plus malformed OHLCV bars filtered
    bars_16 = [
        {
            "timestamp": now - timedelta(hours=20 - i),
            "open": 1.10 + i * 0.001,
            "high": 1.101 + i * 0.001,
            "low": 1.099 + i * 0.001,
            "close": 1.10 + i * 0.001,
        }
        for i in range(16)
    ]
    bars_bad_close = bars_16 + [{"timestamp": now, "open": 1.1, "high": 1.1, "low": 1.1, "close": None}]
    ind_rows = [
        {"indicator_name": "EMA_20", "value_json": json.dumps(1.11)},
        {"indicator_name": "EMA_20", "value_json": json.dumps(1.99)},  # duplicate ignored
        {"indicator_name": "MACD", "value_json": json.dumps({"hist": 0.002, "signal": "bullish"})},
        {"indicator_name": "MACD", "value_json": json.dumps({"hist": 0.999})},  # duplicate full_k ignored
        {"indicator_name": "REGIME", "value_json": json.dumps("TRENDING")},
        {"indicator_name": "REGIME", "value_json": json.dumps("IGNORED")},  # duplicate ignored
        {"indicator_name": "BROKEN", "value_json": "{bad-json"},
    ]
    port_ok = SimpleNamespace(
        get_ohlcv_bars=AsyncMock(side_effect=[bars_16[-1:], list(reversed(bars_bad_close))]),
        get_latest_indicators_batch=AsyncMock(side_effect=[[], ind_rows]),
    )
    with patch("monika.application.analysis.validators.market_snapshot.get_analysis_data_port", return_value=port_ok):
        res_snap = await snap_helper.compute("EURUSD", db_session, as_of=now)
        assert res_snap["ema_20"] == 1.11
        assert res_snap["macd_signal"] == "bullish"
        assert res_snap["rsi_14"] == 100.0
        assert res_snap["atr_14"] > 0

    # Fallback indicator edge cases: get_ohlcv_bars raises -> early return; <15 valid bars; negative diffs; format_as_markdown; validate_plan missing/BUY/SELL
    port_err = SimpleNamespace(
        get_ohlcv_bars=AsyncMock(side_effect=[bars_16[-1:], RuntimeError("db err")]),
        get_latest_indicators_batch=AsyncMock(return_value=[]),
    )
    with patch("monika.application.analysis.validators.market_snapshot.get_analysis_data_port", return_value=port_err):
        res_err = await snap_helper.compute("EURUSD", db_session, as_of=now)
        assert "rsi_14" not in res_err

    port_short = SimpleNamespace(
        get_ohlcv_bars=AsyncMock(
            side_effect=[bars_16[-1:], [{"timestamp": now, "open": 1.1, "high": 1.1, "low": 1.1, "close": None}] * 15]
        ),
        get_latest_indicators_batch=AsyncMock(return_value=[]),
    )
    with patch(
        "monika.application.analysis.validators.market_snapshot.get_analysis_data_port", return_value=port_short
    ):
        res_short = await snap_helper.compute("EURUSD", db_session, as_of=now)
        assert "atr_14" not in res_short

    # Fewer than 15 raw bars (line 136), compute() exception skip (lines 116-117), only RSI / only ATR present, and down-trending RSI
    bars_down_16 = [
        {
            "timestamp": now - timedelta(hours=20 - i),
            "open": 1.20 - i * 0.001,
            "high": 1.201 - i * 0.001,
            "low": 1.199 - i * 0.001,
            "close": 1.20 - i * 0.001,
        }
        for i in range(16)
    ]
    bars_mixed_mix = list(bars_down_16)
    bars_mixed_mix[0] = {**bars_mixed_mix[0], "timestamp": None}
    with patch(
        "monika.application.analysis.validators.market_snapshot.get_analysis_data_port",
        return_value=SimpleNamespace(
            get_ohlcv_bars=AsyncMock(side_effect=[bars_16[-1:], bars_16[:5]]),
            get_latest_indicators_batch=AsyncMock(return_value=[]),
        ),
    ):
        res_tiny = await snap_helper.compute("EURUSD", db_session, as_of=now)
        assert "atr_14" not in res_tiny
    with patch(
        "monika.application.analysis.validators.market_snapshot.get_analysis_data_port",
        return_value=SimpleNamespace(
            get_ohlcv_bars=AsyncMock(side_effect=[bars_16[-1:], bars_mixed_mix]),
            get_latest_indicators_batch=AsyncMock(return_value=[]),
        ),
    ):
        res_sort_err = await snap_helper.compute("EURUSD", db_session, as_of=now)
        assert "rsi_14" not in res_sort_err
    with patch(
        "monika.application.analysis.validators.market_snapshot.get_analysis_data_port",
        return_value=SimpleNamespace(
            get_ohlcv_bars=AsyncMock(side_effect=[bars_16[-1:], bars_down_16]),
            get_latest_indicators_batch=AsyncMock(
                return_value=[{"indicator_name": "RSI_14", "value_json": json.dumps(55.0)}]
            ),
        ),
    ):
        res_only_rsi = await snap_helper.compute("EURUSD", db_session, as_of=now)
        assert res_only_rsi["rsi_14"] == 55.0 and res_only_rsi["atr_14"] > 0
    with patch(
        "monika.application.analysis.validators.market_snapshot.get_analysis_data_port",
        return_value=SimpleNamespace(
            get_ohlcv_bars=AsyncMock(side_effect=[bars_16[-1:], bars_down_16]),
            get_latest_indicators_batch=AsyncMock(
                return_value=[{"indicator_name": "ATR_14", "value_json": json.dumps(0.002)}]
            ),
        ),
    ):
        res_only_atr = await snap_helper.compute("EURUSD", db_session, as_of=now)
        assert res_only_atr["atr_14"] == 0.002 and res_only_atr["rsi_14"] == 0.0

    md = VerifiedMarketSnapshot.format_as_markdown({"symbol": "EURUSD"})
    assert "DETERMINISTIC MARKET GROUND TRUTH" in md

    assert VerifiedMarketSnapshot.validate_plan_against_snapshot({}, {})[0] is False
    assert VerifiedMarketSnapshot.validate_plan_against_snapshot({"action": "WAIT"}, {"latest_close": 1.1})[0] is True
    ok_buy_ok, _ = VerifiedMarketSnapshot.validate_plan_against_snapshot(
        {"action": "BUY", "order_type": "LIMIT", "entry_price": 1.05, "stop_loss": 1.04, "take_profit": 1.08},
        {"latest_close": 1.10, "atr_14": 0.01},
    )
    assert ok_buy_ok is True
    ok_sell_ok, _ = VerifiedMarketSnapshot.validate_plan_against_snapshot(
        {"action": "SELL", "entry_price": 1.10, "stop_loss": 1.11, "take_profit": 1.08},
        {"latest_close": 1.10, "atr_14": 0.01},
    )
    assert ok_sell_ok is True
    ok_sell_none, iss_sn = VerifiedMarketSnapshot.validate_plan_against_snapshot(
        {"action": "SELL", "entry_price": 1.10, "stop_loss": None, "take_profit": None},
        {"latest_close": 1.10, "atr_14": 0.01},
    )
    assert ok_sell_none is False and len(iss_sn) == 2
    ok_buy_bad, iss_buy = VerifiedMarketSnapshot.validate_plan_against_snapshot(
        {"action": "BUY", "entry_price": 1.25, "stop_loss": None, "take_profit": None},
        {"latest_close": 1.10, "atr_14": 0.01},
    )
    assert ok_buy_bad is False and len(iss_buy) >= 3
    ok_sell_bad, iss_sell = VerifiedMarketSnapshot.validate_plan_against_snapshot(
        {"action": "SELL", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.11},
        {"latest_close": 1.10, "atr_14": 0.01},
    )
    assert ok_sell_bad is False and len(iss_sell) == 2


@pytest.mark.asyncio
async def test_output_verifier_full_coverage(db_session) -> None:
    ov = OutputVerifier(settings={"trading": {"risk": {"min_rr_ratio": 1.5}}})
    non_dict_ov: object = "not_dict"
    assert ov._extract_price_levels(non_dict_ov) == []
    assert ov._extract_atr(non_dict_ov) is None
    assert ov._find_nearest(1.1, []) == []

    # Invalid dict + non-dict output + float conversion error + missing fields
    out_not_dict, _ = await ov.verify_and_correct(db_session, {}, "EURUSD", non_dict_ov, {}, None, max_retries=0)
    assert out_not_dict["decision"] == "wait"

    out_bad_num, _ = await ov.verify_and_correct(
        db_session,
        {},
        "EURUSD",
        {"decision": "buy", "entry_price": "bad", "stop_loss": 1.09, "take_profit": 1.12},
        {},
        None,
        max_retries=0,
    )
    assert out_bad_num["is_verified"] is False

    # Self-correction via generate_content, generate, generate_text, classify_json, empty retry, and retry exception
    for cli_attr, ret_val in (
        ("generate_content", '{"decision": "wait"}'),
        ("generate_content", ""),
        ("generate", '{"decision": "avoid"}'),
        ("generate", ""),
        ("generate_text", ""),
        ("generate_text", '{"decision": "wait"}'),
    ):
        cli = SimpleNamespace(**{cli_attr: AsyncMock(return_value=ret_val)})
        out_c, corr_c = await ov.verify_and_correct(
            db_session,
            {},
            "EURUSD",
            {"decision": "buy", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.12},
            {},
            cli,
            max_retries=1,
        )
        if ret_val:
            assert out_c["is_verified"] is True and corr_c
        else:
            assert out_c["decision"] == "wait"

    cli_cj_ok = SimpleNamespace(classify_json=AsyncMock(side_effect=[{}, {"decision": "wait"}]))
    out_cj, _ = await ov.verify_and_correct(
        db_session,
        {},
        "EURUSD",
        {"decision": "buy", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.12},
        {},
        cli_cj_ok,
        max_retries=2,
    )
    assert out_cj["is_verified"] is True

    cli_boom = SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("llm down")))
    out_boom, _ = await ov.verify_and_correct(
        db_session,
        {},
        "EURUSD",
        {"decision": "buy", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.12},
        {},
        cli_boom,
        max_retries=1,
    )
    assert out_boom["decision"] == "wait"

    # Snapping pass resolves initial failure on attempt 0 cleanly without LLM call!
    cli_unused = SimpleNamespace(classify_json=AsyncMock(side_effect=AssertionError("should not call llm")))
    ctx_snap = {
        "fvg_zones": [1.1000, _UnfloatableFloat(1.0), -1.0, {"price": "bad"}, {"price": 1.1005}, "ignored"],
        "order_blocks": {"zones": [{"high": 1.1004, "low": 1.0998}], "price": 1.1002},
        "other_ignored": {"foo": 1},
        "atr_14": 0.0020,
    }
    snap_ok_out, snap_ok_corr = await ov.verify_and_correct(
        db_session,
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        {
            "decision": "buy",
            "entry_condition": {"price": 1.1003},
            "stop_loss": 1.0990,
            "take_profit": 1.1020,
            "confluence_score": 8,
            "priced_in_score": 2,
        },
        ctx_snap,
        cli_unused,
        max_retries=1,
    )
    assert snap_ok_out["is_verified"] is True and snap_ok_corr

    # Snapping inverted SL/TP corrections & TimesFM Q90 / Q10 snapping + 0 sl_dist guard + unknown client + wait/missing snap early exit
    out_empty_cli, _ = await ov.verify_and_correct(
        db_session, {}, "EURUSD", {"decision": "buy", "entry_price": "bad"}, {}, SimpleNamespace(), max_retries=1
    )
    assert out_empty_cli["decision"] == "wait"
    assert ov._apply_deterministic_math_snapping({"decision": "wait"}, [], {}, "EURUSD", None)[1] == []
    assert ov._apply_deterministic_math_snapping({"decision": "buy"}, [], {}, "EURUSD", None)[1] == []

    with patch("monika.domain.risk.position_sizing.get_instrument_spec", return_value=None):
        ov._apply_deterministic_math_snapping(
            {"decision": "buy", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.12},
            [],
            {},
            "EURUSD",
            None,
        )

    with patch("monika.domain.risk.position_sizing.get_instrument_spec", side_effect=RuntimeError("no spec")):
        out_inv, snaps_inv = ov._apply_deterministic_math_snapping(
            {"decision": "buy", "entry_price": 1.10, "stop_loss": 1.10, "take_profit": 1.12},
            [],
            {},
            "EURUSD",
            None,
        )
        assert snaps_inv == [] and out_inv["stop_loss"] == 1.10

    # SELL TimesFM Q10 cap + min 1.0x ATR preservation + ADR check (both TypeError fallback & band violations)
    class _TfmFloor:
        def __init__(self, _s: dict) -> None:
            pass

        async def get_latest_forecast(self, *_a, **_k) -> dict:
            return {"is_fallback": False, "quantiles": {"q10": [1.0950], "q90": [1.1050]}}

    adr_band_ok = {
        "target_tp_min_distance": 0.010,
        "target_tp_max_distance": 0.020,
        "target_sl_min_distance": 0.005,
        "target_sl_max_distance": 0.006,
    }
    with (
        patch(
            "monika.application.analysis.validators.output_verifier.compute_daily_range_context",
            side_effect=[TypeError("legacy sig"), adr_band_ok, adr_band_ok, adr_band_ok],
        ),
        patch("monika.domain.ports.runtime_ports.get_timesfm_engine", return_value=_TfmFloor),
    ):
        # SELL violates TP ceiling/Q10 floor -> snapped cleanly by attempt 0
        out_sell_tfm, _ = await ov.verify_and_correct(
            db_session,
            {"trading": {"risk": {"min_rr_ratio": 1.5}}},
            "EURUSD",
            {
                "decision": "sell",
                "entry_price": 1.1000,
                "stop_loss": 1.1005,
                "take_profit": 1.0500,
                "confluence_score": 8,
                "priced_in_score": 2,
            },
            {"get_atr_H4": {"atr": _UnfloatableFloat(1.0)}, "bundle_data": {"atr_14": 0.0020}},
            None,
            max_retries=0,
        )
        assert out_sell_tfm["decision"] == "sell" and out_sell_tfm["is_verified"] is True

        # BUY with adopted_bracket resolving entry + inverted BUY/SELL failures + ADR fail + near_any_level miss
        ctx_bracket = {
            "precomputed_invariants": {
                "atr_14": _UnfloatableFloat(1.0),
                "bracket_options": {"long_option_a": {"entry": 1.1000, "sl": 1.0990, "tp": 1.1010}},
            },
            "swing_points": [{"high": 1.2000}],
        }
        failures_buy = await ov._run_all_checks(
            db_session,
            {},
            "EURUSD",
            {
                "decision": "buy",
                "adopted_bracket": "LONG_OPTION_A",
                "stop_loss": 1.0999,
                "take_profit": 1.1001,
            },
            ctx_bracket,
        )
        assert any("outside ADR band" in f for f in failures_buy)

    with (
        patch(
            "monika.application.analysis.validators.output_verifier.compute_daily_range_context",
            side_effect=[adr_band_ok, adr_band_ok, RuntimeError("adr err")],
        ),
        patch("monika.domain.ports.runtime_ports.get_timesfm_engine", return_value=_TfmFloor),
    ):
        f_buy_tight_sl = await ov._run_all_checks(
            db_session,
            {},
            "EURUSD",
            {
                "decision": "buy",
                "entry_price": 1.1000,
                "stop_loss": 1.0990,
                "take_profit": 1.2000,
                "confluence_score": 8,
                "priced_in_score": 2,
            },
            {"swing_points": [{"high": 1.2000}]},
        )
        assert any("below ADR minimum" in f for f in f_buy_tight_sl)
        assert any("Q90 ceiling" in f for f in f_buy_tight_sl)

        f_buy_wide_sl = await ov._run_all_checks(
            db_session,
            {},
            "EURUSD",
            {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0500, "take_profit": 1.1150},
            {},
        )
        assert any("exceeds ADR ceiling" in f for f in f_buy_wide_sl)
        f_adr_boom = await ov._run_all_checks(
            db_session,
            {},
            "EURUSD",
            {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.1050, "take_profit": 1.0900},
            {},
        )
        assert any("BUY direction error" in f for f in f_adr_boom)

    # Snapping improves geometry but missing confluence_score still requires LLM retry (51->55)
    with patch(
        "monika.application.analysis.validators.output_verifier.compute_daily_range_context",
        side_effect=RuntimeError("adr err"),
    ):
        out_snap_still_fails, corr_still = await ov.verify_and_correct(
            db_session,
            {"trading": {"risk": {"min_rr_ratio": 1.5}}},
            "EURUSD",
            {"decision": "buy", "entry_price": 1.1003, "stop_loss": 1.0990, "take_profit": 1.1020},
            {"fvg_zones": [1.1000], "atr_14": 0.0020},
            SimpleNamespace(classify_json=AsyncMock(return_value={"decision": "wait"})),
            max_retries=1,
        )
        assert out_snap_still_fails["decision"] == "wait" and len(corr_still) >= 2

    # _extract_atr edge cases + direction error + TFM Q90 snap + post-snap inversion guard
    ov._extract_atr({"get_atr_H4": {"atr": "bad"}, "get_atr": -1.0, "get_atr_H1": {"atr": {"atr": "bad"}}})
    ov._extract_atr(
        {
            "daily_range_context": {"atr_h4": _UnfloatableFloat(1.0)},
            "get_technical_indicators_H4": {"ATR_14": {"value": 0.004}},
        }
    )
    ov._extract_atr({"get_technical_indicators_H4": {"indicators": {"atr": _UnfloatableFloat(1.0)}}})
    assert ov._near_any_level(1.10, [1.20], tolerance_pct=0.01, atr=None) is False
    assert ov._near_any_level(1.10, [], tolerance_pct=0.01, atr=None) is True

    _, snaps_q90 = ov._apply_deterministic_math_snapping(
        {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0995, "take_profit": 1.1020},
        ["BUY TP exceeds TimesFM 3.0 Q90 ceiling (1.1002)."],
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        {"atr_14": 0.0010},
    )
    assert any("TimesFM Q90 ceiling" in s for s in snaps_q90)

    # Direct post-snap direction guard + invalid/wait/avoid + _extract_price_levels/_extract_atr extra branches
    ov._apply_deterministic_math_snapping(
        {"decision": "buy", "entry_price": 2000.00, "stop_loss": 1999.99, "take_profit": 2000.03},
        ["TimesFM 3.0 Q90 ceiling (2000.01)."],
        {"trading": {"risk": {"min_rr_ratio": 3.0}}},
        "XAUUSD",
        {"atr_14": 0.004},
    )
    ov._apply_deterministic_math_snapping(
        {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.1050, "take_profit": 1.1200},
        ["R:R = 0.5 < minimum 1.5"],
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        None,
    )
    ov._apply_deterministic_math_snapping(
        {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0950, "take_profit": 1.0900},
        [],
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        None,
    )
    ov._apply_deterministic_math_snapping(
        {"decision": "sell", "entry_price": 2000.00, "stop_loss": 2000.01, "take_profit": 1999.97},
        ["TimesFM 3.0 Q10 floor (1999.99)."],
        {"trading": {"risk": {"min_rr_ratio": 3.0}}},
        "XAUUSD",
        {"atr_14": 0.004},
    )
    ov._apply_deterministic_math_snapping(
        {"decision": "sell", "entry_price": 1.1000, "stop_loss": 1.0950, "take_profit": 1.0800},
        ["R:R = 0.5 < minimum 1.5"],
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        None,
    )
    ov._apply_deterministic_math_snapping(
        {"decision": "sell", "entry_price": 1.1000, "stop_loss": 1.1050, "take_profit": 1.1100},
        [],
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        None,
    )
    ov._apply_deterministic_math_snapping(
        {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0998, "take_profit": 1.1050},
        [
            "TimesFM 3.0 Q90 ceiling (bad)",
            "TimesFM 3.0 Q90 ceiling (1.0900).",
            "TimesFM 3.0 Q10 floor (1.0950).",
            "other",
        ],
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        {"fvg_zones": [1.0997, {"note": "missing_px"}], "atr_14": 0.0020},
    )
    ov._apply_deterministic_math_snapping(
        {"decision": "buy", "entry_price": 1.2500, "stop_loss": 1.2400, "take_profit": 1.2700},
        [],
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        {"fvg_zones": [1.1000], "atr_14": 0.0010},
    )
    ov._apply_deterministic_math_snapping(
        {"decision": "sell", "entry_price": 1.1000, "stop_loss": 1.1010, "take_profit": 1.0900},
        [
            "TimesFM 3.0 Q10 floor (bad)",
            "TimesFM 3.0 Q10 floor (1.1200).",
            "TimesFM 3.0 Q90 ceiling (1.1050).",
            "TimesFM 3.0 Q10 floor (1.0999).",
            "R:R = 0.5 < minimum 1.5",
        ],
        {"trading": {"risk": {"min_rr_ratio": 1.5}}},
        "EURUSD",
        {"atr_14": 0.0020},
    )
    assert ov._extract_atr({"raw_bundle_data": {"atr": 0.004}}) == 0.004
    assert (
        ov._extract_atr(
            {
                "get_atr_H4": {"atr": -1.0},
                "get_atr": {"other": 1},
                "get_atr_H1": {"atr": -1.0},
                "bundle_data": {},
                "precomputed_invariants": {"other": 1},
                "daily_range_context": {"atr_h4": -1.0},
                "get_technical_indicators_H4": {"other": 1},
                "get_technical_indicators_H1": {"atr": -1.0},
            }
        )
        is None
    )
    assert ov._extract_atr({"get_technical_indicators_H4": {"ATR_14": _UnfloatableFloat(1.0)}}) is None
    assert (
        ov._extract_price_levels(
            {
                "fvg_list": [[1], {"price": _UnfloatableFloat(1.0)}, {"price": None}, {"price": -1.0}],
                "fvg_scalar": 1.2,
                "smc": {"zones": "no"},
            }
        )
        == []
    )
    assert any(
        "SL distance cannot be 0." in x
        for x in await ov._run_all_checks(
            db_session,
            {},
            "EURUSD",
            {
                "decision": "buy",
                "adopted_bracket": "LONG_OPTION_A",
                "entry_price": 1.10,
                "stop_loss": 1.10,
                "take_profit": 1.12,
            },
            {"bracket_options": "bad"},
        )
    )
    await ov._run_all_checks(
        db_session,
        {},
        "EURUSD",
        {"decision": "sell", "adopted_bracket": "LONG_OPTION_A", "stop_loss": 1.11, "take_profit": 1.09},
        {"bracket_options": {"long_option_a": {"entry": None}}},
    )

    class _TfmNoQ10:
        def __init__(self, _s: dict) -> None:
            pass

        async def get_latest_forecast(self, *_a, **_k) -> dict:
            return {"is_fallback": False, "quantiles": {"q50": [1.1000]}}

    with patch("monika.domain.ports.runtime_ports.get_timesfm_engine", return_value=_TfmFloor):
        await ov._run_all_checks(
            db_session,
            {},
            "EURUSD",
            {"decision": "sell", "entry_price": 1.1000, "stop_loss": 1.1050, "take_profit": 1.0980},
            {},
        )
    with patch("monika.domain.ports.runtime_ports.get_timesfm_engine", return_value=_TfmNoQ10):
        await ov._run_all_checks(
            db_session,
            {},
            "EURUSD",
            {"decision": "sell", "entry_price": 1.1000, "stop_loss": 1.1050, "take_profit": 1.0980},
            {},
        )
    assert ov._extract_atr({"get_technical_indicators_H4": {"indicators": "bad", "atr": {"atr": "bad"}}}) is None
    assert ov._extract_atr({"bundle_data": {"atr": 0.003}}) == 0.003
    assert any(
        "Invalid decision" in x for x in await ov._run_all_checks(db_session, {}, "EURUSD", {"decision": "bogus"}, {})
    )
    wait_out = {"decision": "wait"}
    assert await ov._run_all_checks(db_session, {}, "EURUSD", wait_out, {}) == []
    assert "reevaluation_trigger" in wait_out
    assert await ov._run_all_checks(db_session, {}, "EURUSD", {"decision": "avoid"}, {}) == []
    assert (
        await ov._run_all_checks(
            db_session, {}, "EURUSD", {"decision": "wait", "reevaluation_trigger": {"type": "x"}}, {}
        )
        == []
    )
    with patch(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        side_effect=RuntimeError("tfm broken"),
    ):
        f_sell_dir = await ov._run_all_checks(
            db_session,
            {},
            "EURUSD",
            {"decision": "sell", "entry_price": 1.1000, "stop_loss": 1.0990, "take_profit": 1.1050},
            {"swing_points": [{"price": 1.2000}]},
        )
        assert any("SELL direction error" in f for f in f_sell_dir)
        assert any("far" in f for f in f_sell_dir)


@pytest.mark.asyncio
async def test_precommit_gate_full_coverage(db_session, monkeypatch) -> None:
    fixed_now = datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: fixed_now)
    monkeypatch.setattr("monika.core.primitives.clock.get_eod_cutoff", lambda dt: dt)

    gate = TradePreCommitGate(settings={"trading": {"risk": {"min_rr_ratio": 1.5}}})
    assert (await gate.verify_precommit(db_session, {"decision": "wait"}, "EURUSD"))[0] is True

    # Fallback via analysis_id with bad JSON entry_zone + entry_price + price_at_analysis + stale bar + snapshot fail + crisis VIX + news event
    ana_row = {
        "stop_loss": 1.1100,
        "take_profit": 1.0900,
        "entry_zone": "{bad",
        "entry_price": None,
        "price_at_analysis": 1.1000,
    }
    a_port = SimpleNamespace(
        get_analysis_by_id=AsyncMock(return_value=ana_row),
        get_ohlcv_bars=AsyncMock(
            side_effect=[
                [{"close": 1.2500}],
                [{"close": 1.2500}],
                [{"close": 1.2500}],
            ]
        ),
        get_latest_indicators_batch=AsyncMock(return_value=[]),
    )
    m_port = SimpleNamespace(
        get_latest_vix=AsyncMock(return_value={"close": 40.0}),
        get_economic_calendar=AsyncMock(
            return_value=[{"impact": "HIGH", "currency": "EUR", "event_name": "ECB Rate Decision"}]
        ),
    )
    with (
        patch("monika.application.analysis.validators.precommit_gate.get_analysis_data_port", return_value=a_port),
        patch("monika.application.analysis.validators.precommit_gate.get_macro_data_port", return_value=m_port),
        patch("monika.application.analysis.validators.market_snapshot.get_analysis_data_port", return_value=a_port),
    ):
        ok_pc, fails_pc = await gate.verify_precommit(
            db_session,
            {
                "decision": "buy",
                "analysis_id": 7,
                "timestamp": fixed_now,
                "confluence_score": 3,
            },
            "EURUSD",
        )
        assert ok_pc is False
        assert any("GEOMETRY: Buy SL" in f for f in fails_pc)
        assert any("GEOMETRY: Buy TP" in f for f in fails_pc)
        assert any("STALENESS:" in f for f in fails_pc)
        assert any("SNAPSHOT_VALIDATION:" in f for f in fails_pc)
        assert any("REGIME COHERENCE:" in f for f in fails_pc)
        assert any("CALENDAR PROXIMITY:" in f for f in fails_pc)

    # DB fallback variants: analysis missing, entry_zone JSON with price, entry_price, no entry + LIMIT + good MARKET + high confluence VIX + bad timestamp
    a_port_fb = SimpleNamespace(
        get_analysis_by_id=AsyncMock(
            side_effect=[
                None,
                {
                    "stop_loss": 1.09,
                    "take_profit": 1.12,
                    "entry_zone": json.dumps({"price": 1.10}),
                    "entry_price": None,
                },
                {"stop_loss": None, "take_profit": None, "entry_zone": json.dumps({"low": 1.09}), "entry_price": 1.10},
                {
                    "stop_loss": 1.09,
                    "take_profit": 1.12,
                    "entry_zone": None,
                    "entry_price": None,
                    "price_at_analysis": None,
                },
                {"stop_loss": 1.09, "take_profit": 1.12, "entry_zone": None},
            ]
        ),
        get_ohlcv_bars=AsyncMock(return_value=[{"close": 1.1000}]),
        get_latest_indicators_batch=AsyncMock(return_value=[]),
    )
    m_port_calm = SimpleNamespace(
        get_latest_vix=AsyncMock(
            side_effect=[None, {"close": 40.0}, {"close": 20.0}, {"close": 20.0}, {"close": 20.0}]
        ),
        get_economic_calendar=AsyncMock(return_value=[]),
    )
    with (
        patch("monika.application.analysis.validators.precommit_gate.get_analysis_data_port", return_value=a_port_fb),
        patch("monika.application.analysis.validators.precommit_gate.get_macro_data_port", return_value=m_port_calm),
        patch("monika.application.analysis.validators.market_snapshot.get_analysis_data_port", return_value=None),
    ):
        assert (
            await gate.verify_precommit(
                db_session,
                {"decision": "buy", "analysis_id": 99, "order_type": "LIMIT", "stop_loss": 1.09, "take_profit": 1.12},
                "EURUSD",
            )
        )[0] is False
        assert (
            await gate.verify_precommit(
                db_session,
                {"decision": "buy", "analysis_id": 100, "confluence_score": 15},
                "EURUSD",
            )
        )[0] is True
        ok_bad_ts, fails_bad_ts = await gate.verify_precommit(
            db_session,
            {
                "decision": "buy",
                "analysis_id": 101,
                "stop_loss": 1.09,
                "take_profit": 1.12,
                "timestamp": "not-an-iso",
            },
            "EURUSD",
        )
        assert ok_bad_ts is False and any("SNAPSHOT_ERROR:" in f for f in fails_bad_ts)
        ok_no_entry, fails_no_entry = await gate.verify_precommit(
            db_session,
            {"decision": "buy", "analysis_id": 102, "stop_loss": 1.09, "take_profit": 1.12},
            "EURUSD",
        )
        assert ok_no_entry is False and any("Entry price must be strictly positive" in f for f in fails_no_entry)
        assert (
            await gate.verify_precommit(
                db_session,
                {"decision": "buy", "analysis_id": 103, "entry_price": 1.10, "confluence_score": 15},
                "EURUSD",
            )
        )[0] is True

    # Error exception paths + SELL geometry + identical SL/TP + clean pass
    a_port_err = SimpleNamespace(
        get_analysis_by_id=AsyncMock(side_effect=RuntimeError("ana err")),
        get_ohlcv_bars=AsyncMock(side_effect=RuntimeError("bar err")),
    )
    m_port_err = SimpleNamespace(
        get_latest_vix=AsyncMock(side_effect=RuntimeError("vix err")),
        get_economic_calendar=AsyncMock(side_effect=RuntimeError("cal err")),
    )
    with (
        patch("monika.application.analysis.validators.precommit_gate.get_analysis_data_port", return_value=a_port_err),
        patch("monika.application.analysis.validators.precommit_gate.get_macro_data_port", return_value=m_port_err),
        patch(
            "monika.application.analysis.validators.market_snapshot.VerifiedMarketSnapshot.compute",
            new=AsyncMock(side_effect=RuntimeError("snap err")),
        ),
    ):
        ok_err, fails_err = await gate.verify_precommit(
            db_session,
            {
                "decision": "sell",
                "analysis_id": 8,
                "entry_price": 1.1000,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "timestamp": fixed_now.isoformat().replace("+00:00", "Z"),
            },
            "EURUSD",
        )
        assert ok_err is False
        assert any("Sell SL" in f for f in fails_err)
        assert any("Sell TP" in f for f in fails_err)
        assert any("STALENESS_CHECK_ERROR:" in f for f in fails_err)
        assert any("SNAPSHOT_ERROR:" in f for f in fails_err)
        assert any("VIX_CHECK_ERROR:" in f for f in fails_err)
        assert any("CALENDAR_CHECK_ERROR:" in f for f in fails_err)
        ok_db_err, _ = await gate.verify_precommit(
            db_session,
            {"decision": "buy", "analysis_id": 8},
            "EURUSD",
        )
        assert ok_db_err is False

    # Identical SL == TP + valid pass when all ports clean
    ok_eq, fails_eq = await gate.verify_precommit(
        db_session,
        {"decision": "buy", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.09},
        "EURUSD",
    )
    assert ok_eq is False and any("cannot be identical" in f for f in fails_eq)

    with (
        patch("monika.application.analysis.validators.precommit_gate.get_analysis_data_port", return_value=None),
        patch("monika.application.analysis.validators.precommit_gate.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.validators.market_snapshot.get_analysis_data_port", return_value=None),
    ):
        ok_pass, fails_pass = await gate.verify_precommit(
            db_session,
            {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0950, "take_profit": 1.1100},
            "EURUSD",
        )
        assert ok_pass is True and fails_pass == []
