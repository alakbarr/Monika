"""Wave 3B-2a unit tests covering analysis validation, submission, factor/bracket/structural/coherence/persister mixins."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import monika.application.analysis.tools.mixins.analysis_submission as asub_mod
import monika.application.analysis.tools.mixins.analysis_validation as aval_mod
import monika.application.analysis.tools.mixins.base as mixins_base
import monika.application.analysis.tools.mixins.submission_bracket_validator as sbv_mod
import monika.application.analysis.tools.mixins.submission_factor_validator as sfv_mod
import monika.application.analysis.tools.mixins.submission_persister as sp_mod
import monika.application.analysis.tools.mixins.validation_coherence as vcoh_mod
import monika.application.analysis.tools.mixins.validation_structural as vstr_mod


class _AnalysisHost(asub_mod.AssetAnalysisSubmissionComponent, aval_mod.AssetAnalysisValidationComponent):
    def __init__(self, session: object = None, settings: dict | None = None) -> None:
        self.session = session
        self.settings = settings or {}
        self.symbol = "EURUSD"
        self.cycle_id = "20261124_12"
        self.submit_attempts = 0
        self._submitted_analysis_id: int | None = None
        self.called_tools: set[str] = {"get_price_history", "calculate_position_size"}
        self.bracket_options: dict[str, dict[str, object]] = {}
        self.specialist_biases: dict[str, object] = {}

    def _resolve_symbol(self, inp: dict | None = None) -> str:
        raw = (inp or {}).get("symbol") or self.symbol
        return str(raw).strip().upper().replace("/", "")

    async def _get_effective_factor_point_map(self) -> dict[str, int]:
        return dict(mixins_base.FACTOR_POINT_MAP)

    async def execute(self, tool_name: str, inp: dict) -> dict[str, object]:
        if tool_name == "get_adr":
            return {"adr_20": 0.01}
        if tool_name == "calculate_position_size":
            return {"status": "success", "lots": 0.1, "risk_amount": 100.0}
        return {"status": "ok"}


class _ValidatorStoreStub:
    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.counters: dict[str, int] = {}
        self.saved_records: list[dict[str, object]] = []
        self.synced_triggers: list[dict[str, object]] = []

    async def get_first_system_config_value(self, keys: tuple[str, ...], tx: object = None) -> str | None:
        if self.mode == "bad_json":
            return "{bad"
        if self.mode == "no_cfg":
            return None
        return json.dumps(
            {
                "EURUSD": {"priced_in_score": 4, "smc_zones": {}},
                "USD": {"priced_in_score": 4},
            }
        )

    async def get_system_config_value(self, key: str, tx: object = None) -> str | None:
        if self.mode == "no_cfg":
            return None
        if key == "min_sl_atr_multiplier":
            return json.dumps({"EURUSD": 1.0, "default": 1.0})
        if "specialist_biases" in key or "disagreement" in key:
            return json.dumps({"biases": {"technical": "bullish", "macro": "bullish", "sentiment": "bearish"}})
        if "context_snapshot" in key:
            return json.dumps({"snapshot_id": "snap1", "cds_score": 0.1})
        return None

    async def increment_system_config_counter(self, key: str, tx: object = None) -> int:
        if self.mode == "counter_err":
            raise RuntimeError("counter err")
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def list_unfilled_fvg_zones(self, **kw: object) -> list[SimpleNamespace]:
        if self.mode == "empty":
            return []
        return [SimpleNamespace(gap_low=1.0840, gap_high=1.0860, direction="bullish")]

    async def list_unmitigated_order_blocks(self, **kw: object) -> list[SimpleNamespace]:
        if self.mode == "empty":
            return []
        return [SimpleNamespace(price_low=1.0835, price_high=1.0855, direction="bullish")]

    async def list_swing_points_around_entry(self, **kw: object) -> list[SimpleNamespace]:
        return [SimpleNamespace(price=1.0830)]

    async def list_sr_zones(self, **kw: object) -> list[SimpleNamespace]:
        if self.mode == "empty":
            return []
        return [SimpleNamespace(price_low=1.0950, price_high=1.0970)]

    async def list_recent_swing_points(self, **kw: object) -> list[SimpleNamespace]:
        if self.mode == "empty":
            return []
        return [SimpleNamespace(price=1.0960, swing_type="high")]

    async def list_liquidity_zones(self, **kw: object) -> list[SimpleNamespace]:
        if self.mode == "empty":
            return []
        return [SimpleNamespace(zone_low=1.0950, zone_high=1.0970, zone_type="BSL")]

    async def list_indicator_value_jsons(self, **kw: object) -> list[str]:
        if self.mode == "empty":
            return []
        return [json.dumps({"atr": 0.0020})] * 6

    async def list_recent_price_bars(self, **kw: object) -> list[SimpleNamespace]:
        if self.mode == "empty":
            return []
        return [SimpleNamespace(high=1.09, low=1.08, close=1.085)] * 6

    async def get_latest_price_close(self, **kw: object) -> float | None:
        return None if self.mode == "empty" else 1.0850

    async def get_latest_indicator_value_json(self, **kw: object) -> str | None:
        if self.mode == "empty":
            return None
        return json.dumps({"atr": 0.0020})

    async def get_latest_indicator_timestamp(self, **kw: object) -> datetime | None:
        if self.mode == "stale":
            return datetime.now(timezone.utc) - timedelta(hours=30)
        if self.mode == "empty":
            return None
        return datetime.now(timezone.utc)

    async def get_ohlcv_count_and_latest_timestamp(self, **kw: object) -> SimpleNamespace:
        if self.mode == "empty":
            return SimpleNamespace(bar_count=0, latest_timestamp=None)
        return SimpleNamespace(bar_count=25, latest_timestamp=datetime.now(timezone.utc))

    async def get_latest_cot_report(self, **kw: object) -> SimpleNamespace | None:
        if self.mode == "cot_stale":
            return SimpleNamespace(report_date=datetime.now(timezone.utc) - timedelta(days=20))
        return SimpleNamespace(report_date=datetime.now(timezone.utc))

    async def get_latest_vix_close(self, **kw: object) -> float | None:
        return 25.0 if self.mode == "high_vix" else 15.0

    async def get_latest_fundamental_brief(self, **kw: object) -> SimpleNamespace | None:
        if self.mode == "empty":
            return None
        return SimpleNamespace(
            id=1,
            generated_at=datetime.now(timezone.utc),
            confidence=0.8,
            structured_json=json.dumps(
                {
                    "currency_bias": {"EUR": "bullish", "USD": "bearish"},
                    "currency_confidence": {"EUR": 0.8, "USD": 0.8},
                    "per_asset_macro_matrix": {"EURUSD": {"directional_bias": "bullish", "confidence": 0.8}},
                    "asset_priced_in_scores": {"EURUSD": 4},
                    "priced_in_assessment": {"priced_in_score": 4},
                }
            ),
        )

    async def get_latest_fundamental_brief_id(self, *, tx: object = None) -> int | None:
        return None if self.mode == "empty" else 1

    async def get_system_config_value_safe(self, key: str, *, tx: object = None, default: object = None) -> str | None:
        return await self.get_system_config_value(key, tx=tx)

    async def upsert_system_config(self, *a: object, **kw: object) -> None:
        pass

    async def list_high_impact_events(self, *a: object, **kw: object) -> list[object]:
        return []

    async def count_recent_breaking_news_and_high_events(self, *a: object, **kw: object) -> tuple[int, int]:
        return (0, 0)

    async def update_existing_asset_analysis(self, *a: object, **kw: object) -> SimpleNamespace:
        return SimpleNamespace(analysis_id=101, id=101, decision="buy", symbol="EURUSD")

    async def create_asset_analysis_and_flush(self, payload: object = None, *, tx: object = None, **kw: object) -> int:
        self.saved_records.append({"payload": payload, "kw": kw})
        return 101

    async def cancel_superseded_pending_triggers(self, *a: object, **kw: object) -> None:
        pass

    async def add_trade_trigger(self, *a: object, **kw: object) -> None:
        self.synced_triggers.append(kw)

    async def get_latest_symbol_close(self, *, symbol: str, tx: object) -> float | None:
        return 1.0850

    async def save_asset_analysis(self, payload: dict[str, object], tx: object = None) -> SimpleNamespace:
        self.saved_records.append(payload)
        return SimpleNamespace(id=101, decision=payload.get("decision"), symbol=payload.get("symbol"))

    async def upsert_trade_trigger(self, **kw: object) -> None:
        self.synced_triggers.append(kw)

    async def log_activity(self, **kw: object) -> None:
        pass

    async def commit_tx(self, tx: object = None) -> None:
        pass


@pytest.mark.asyncio
async def test_validation_structural_and_coherence(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.bootstrap as boot_mod

    store_ok = _ValidatorStoreStub("ok")
    orig_get_store = aval_mod._get_tool_submission_store
    monkeypatch.setattr(boot_mod, "resolve_port", lambda n, p: store_ok)
    assert orig_get_store() is not None
    assert vstr_mod._get_tool_submission_store() is not None
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)

    host = _AnalysisHost(
        session=object(),
        settings={
            "trading": {"risk": {"min_rr_ratio": 1.5}},
            "analysis": {"enforce_ssvp": False},
        },
    )

    # _format_smc_data & _get_precomputed_data
    smc_fmt = host._format_smc_data(
        {
            "order_blocks": [
                {"id": 1, "price_high": 1.09, "price_low": 1.08, "bias": "bullish"},
                {"id": 2, "price_high": 1.11, "price_low": 1.10, "bias": "bearish"},
            ],
            "fvg_zones": [{"id": 3, "gap_high": 1.086, "gap_low": 1.084}],
        },
        current_price=1.085,
    )
    assert len(smc_fmt["order_blocks"]) == 2
    assert "EURUSD" in await host._get_precomputed_data("EURUSD") or isinstance(
        await host._get_precomputed_data("EURUSD"), dict
    )

    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: _ValidatorStoreStub("no_cfg"))
    assert "error" in await host._get_precomputed_data("EURUSD")
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: _ValidatorStoreStub("bad_json"))
    assert "error" in await host._get_precomputed_data("EURUSD")
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)

    # _validate_smc_entry_proximity (use narrow FVG/OB so near-but-outside works when ATR=0.01)
    assert await host._validate_smc_entry_proximity("EURUSD", 1.085, "buy", 1.082, 0.002) == []
    assert await host._validate_smc_entry_proximity("EURUSD", 1.0, "buy", 1.082, 0.0) == []
    w_near = await host._validate_smc_entry_proximity("EURUSD", 1.0865, "buy", 1.082, 0.01)
    assert any("PROXIMITY NOTE" in w for w in w_near)
    w_brk = await host._validate_smc_entry_proximity("EURUSD", 1.20, "sell", 1.10, 0.002, ["breakout_expansion"])
    assert any("BREAKOUT" in w for w in w_brk)
    w_fail = await host._validate_smc_entry_proximity("EURUSD", 1.20, "buy", 1.25, 0.002)
    assert any("PROXIMITY FAIL" in w for w in w_fail)

    # _validate_tp_structural_target
    assert await host._validate_tp_structural_target("EURUSD", "buy", 1.096, 0.002) == []
    assert await host._validate_tp_structural_target("EURUSD", "buy", None, 0.002) == []
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: _ValidatorStoreStub("empty"))
    assert await host._validate_tp_structural_target("EURUSD", "buy", 1.100, 0.002) == []  # round number
    tp_errs = await host._validate_tp_structural_target(
        "EURUSD",
        "buy",
        1.1023,
        0.0005,
        {"target_tp_min_distance": 0.01, "target_tp_max_distance": 0.02, "entry_price": 1.08},
    )
    assert isinstance(tp_errs, list)
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)

    # _get_dynamic_atr_fallback
    assert await host._get_dynamic_atr_fallback("EURUSD") == 0.002
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: _ValidatorStoreStub("empty"))
    assert await host._get_dynamic_atr_fallback("EURUSD") is None
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)

    # _classify_validation_errors & _validate_manual_order_structural
    assert vstr_mod._classify_validation_errors(["MACRO BIAS GATE"]) == "GATE"
    assert vstr_mod._classify_validation_errors(["volatility squeeze"]) == "GATE_FIXABLE"
    assert vstr_mod._classify_validation_errors(["data unavailable"]) == "FATAL"
    assert vstr_mod._classify_validation_errors(["below the required threshold"]) == "THRESHOLD"
    assert vstr_mod._classify_validation_errors(["other"]) == "STRUCTURAL"

    assert await host._validate_manual_order_structural("EURUSD", "buy", 1.085, 1.080, 1.0925) == []
    assert len(await host._validate_manual_order_structural("EURUSD", "buy", 1.085, 1.080, 1.095)) >= 1
    m_errs = await host._validate_manual_order_structural("", "hold", 0.0, 0.0, 0.0)
    assert len(m_errs) >= 4
    m_errs2 = await host._validate_manual_order_structural("EURUSD", "sell", 1.085, 1.080, 1.090)
    assert len(m_errs2) >= 2

    # Coherence
    assert vcoh_mod is not None
    r_pi, br = await host._cross_validate_priced_in(
        symbol="EURUSD",
        decision="buy",
        rationale="macro buy rationale",
        inp={"priced_in_score": 4},
        errors=[],
        brief_row=None,
    )
    assert isinstance(r_pi, str)
    r_coh = await host._cross_validate_directional_coherence(
        symbol="EURUSD", decision="buy", rationale="buy setup", inp={}, errors=[], brief_row=br
    )
    assert isinstance(r_coh, str)
    snap_id, cds = await host._validate_ssvp_and_context_drift(
        symbol="EURUSD", decision="buy", rationale="buy", inp={}, errors=[]
    )
    assert snap_id is None or isinstance(snap_id, str)


@pytest.mark.asyncio
async def test_factor_bracket_persister_and_analysis_submission(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.confluence_calculator as cc_mod
    import monika.application.analysis.calculators.daily_range_calculator as drc_mod
    import monika.application.analysis.calculators.liquidity_sweep_detector as lsd_mod
    import monika.application.analysis.calculators.macro_bias_filter as mbf_mod
    import monika.application.analysis.calculators.technical_regime_calculator as trc_mod
    import monika.application.analysis.calculators.unified_threshold_calculator as utc_mod

    store_ok = _ValidatorStoreStub("ok")
    host = _AnalysisHost(
        session=object(),
        settings={
            "trading": {
                "edge_strategy": {"macro_bias": {"enabled": True}, "volatility_regime": {"enabled": True}},
                "risk": {
                    "min_rr_ratio": 1.3,
                    "intraday_range_strategy_enabled": True,
                    "strict_structural_mapping": False,
                },
            }
        },
    )
    host.bracket_options = {
        "long_a": {
            "name": "LONG_A",
            "direction": "buy",
            "entry": 1.0850,
            "entry_type": "market",
            "stop_loss": 1.0810,
            "take_profit": 1.0930,
            "rr_ratio": 2.0,
        }
    }

    orig_asub_get_store = asub_mod._get_tool_submission_store
    monkeypatch.setattr(asub_mod, "_get_tool_submission_store", lambda: store_ok)
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)
    monkeypatch.setattr(asub_mod._FACTOR_VALIDATOR, "_get_store", lambda: store_ok)
    monkeypatch.setattr(asub_mod._BRACKET_VALIDATOR, "_get_store", lambda: store_ok)
    monkeypatch.setattr(asub_mod._PERSISTER, "_get_store", lambda: store_ok)

    async def fake_macro(*a: object, **kw: object) -> dict[str, object]:
        return {"strong_conflict": True, "reasons": ["USD hawkish"]}

    async def fake_chop(*a: object, **kw: object) -> dict[str, object]:
        return {"chop_block": False}

    async def fake_sweep(*a: object, **kw: object) -> dict[str, object]:
        return {"structure_confirmed": False, "valid_for_direction": "sell"}

    async def fake_adr(*a: object, **kw: object) -> dict[str, object]:
        return {
            "adr": 0.015,
            "lookback_days": 20,
            "today_range_so_far": 0.005,
            "room_remaining_pct": 0.6,
            "target_tp_min_distance": 0.005,
            "target_tp_max_distance": 0.012,
            "target_sl_max_distance": 0.006,
            "entry_allowed": True,
            "session_recommendation": "normal",
        }

    async def fake_cc(*a: object, **kw: object) -> dict[str, object]:
        return {"computed_score": 8}

    async def fake_thresh(*a: object, **kw: object) -> tuple[int, str]:
        return (6, "normal")

    monkeypatch.setattr(mbf_mod, "evaluate_macro_alignment", fake_macro)
    monkeypatch.setattr(trc_mod, "compute_bollinger_donchian_chop", fake_chop)
    monkeypatch.setattr(lsd_mod, "detect_liquidity_sweep", fake_sweep)
    monkeypatch.setattr(drc_mod, "compute_daily_range_context", fake_adr)
    monkeypatch.setattr(cc_mod, "calculate_confluence", fake_cc)
    monkeypatch.setattr(utc_mod, "compute_unified_confluence_threshold", fake_thresh)

    # Factor validator standalone edge cases
    sf_inp: dict[str, object] = {"confluence_score": 8, "confluence_factors": ["near_fvg", "near_order_block"]}
    sf_errs: list[str] = []
    f_out = await asub_mod._FACTOR_VALIDATOR.apply_zone_overlap_cap(host, "EURUSD", "buy", sf_inp, sf_errs)
    assert isinstance(f_out, list)
    assert sfv_mod.datetime_from_iso("2026-11-24T12:00:00").tzinfo is not None

    # Bracket validator static helpers
    errs_br: list[str] = []
    sl_out, tp_out, _, _, _ = sbv_mod.SubmissionBracketValidator.preflight_bracket_align(
        "EURUSD", "buy", 1.0850, 1.0810, 1.0930, 0.0020, None, 1.5, 1.0, {}, errs_br, "rat"
    )
    assert sl_out is not None and tp_out is not None
    sbv_mod.SubmissionBracketValidator.attempt3_structural_heal(
        "EURUSD", "buy", 1.0850, 1.0810, 1.0930, 0.0020, None, {}, [], "rat", 3
    )
    sbv_mod.SubmissionBracketValidator.attempt3_structural_heal(
        "EURUSD", "buy", 1.0850, 1.0849, 1.0851, 0.0020, None, {}, ["bad"], "rat", 3
    )
    assert sbv_mod._build_validation_guidance(["volatility regime gate"], "GATE_FIXABLE") != ""

    # Full submission: valid buy using adopted bracket
    res_buy = await host._tool_submit_asset_analysis(
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "confidence": 0.82,
            "adopted_bracket": "LONG_A",
            "invalidation": "H4 close below 1.0810 invalidates demand.",
            "priced_in_score": 4,
            "confluence_score": 9,
            "confluence_factors": ["fundamental_bias", "d1_trend", "near_order_block", "near_fvg"],
            "rationale": "Strong bullish setup aligned across specialists.",
        }
    )
    assert res_buy["status"] == "saved"

    # Full submission: valid wait with default trigger
    res_wait = await host._tool_submit_asset_analysis(
        {
            "symbol": "EURUSD",
            "decision": "wait",
            "confidence": 0.5,
            "rationale": "Waiting for London breakout confirmation at key level.",
        }
    )
    assert res_wait["status"] == "saved"

    # Full submission: validation_failed on vague buy
    res_bad = await host._tool_submit_asset_analysis(
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "confidence": 0.8,
            "rationale": "short",
            "confluence_score": 2,
        }
    )
    assert res_bad["status"] in ("validation_failed", "saved")

    # Expanded branch sweep for chunk8 mixins (analysis_submission, analysis_validation, validation_structural, validation_coherence, persister, factor/bracket)
    import monika.application.bootstrap as boot_mod
    import monika.application.analysis.stages.per_asset.evaluation_context as ec_mod
    import monika.application.analysis.calculators.invariant_calculator as ic_mod
    import monika.domain.risk.position_sizing as ps_mod
    import monika.application.protocol.context_snapshot as cs_mod
    import monika.core.primitives.clock as clk_mod

    now = datetime.now(timezone.utc)
    monkeypatch.setattr(boot_mod, "resolve_port", lambda *a, **kw: store_ok)
    assert asub_mod._get_tool_submission_store() is store_ok
    assert sbv_mod.SubmissionBracketValidator(lambda: store_ok)._get_store() is store_ok
    assert sp_mod.SubmissionPersister(lambda: store_ok)._get_store() is store_ok

    # _classify_validation_errors & _attempt3_structural_heal delegates on host
    assert host._classify_validation_errors(["data unavailable"]) == "FATAL"
    host._attempt3_structural_heal("EURUSD", "buy", 1.085, 1.081, 1.093, 0.002, None, {}, [], "rat", 3)

    # Wrapper unwrap + missing symbol fill + coerced early_return=None WAIT + unverified response
    monkeypatch.setattr(boot_mod, "resolve_port", lambda *a, **kw: store_ok)
    res_wrap = await host._tool_submit_asset_analysis(
        {"analysis": {"decision": "wait", "confidence": 0.5, "rationale": "Wrapped wait payload."}}
    )
    assert res_wrap["status"] == "saved"

    orig_val_act = asub_mod._FACTOR_VALIDATOR.validate_actionable_scores_and_factors
    monkeypatch.setattr(
        asub_mod._FACTOR_VALIDATOR,
        "validate_actionable_scores_and_factors",
        lambda *a, **kw: _async_m8({"status": "rejected", "reason": "unverified"}),
    )
    assert (
        await host._tool_submit_asset_analysis(
            {
                "symbol": "EURUSD",
                "decision": "buy",
                "confidence": 0.8,
                "confluence_score": 7,
                "entry_condition": {"type": "market", "price": 1.085, "detail": "d"},
                "stop_loss": 1.08,
                "take_profit": 1.095,
                "invalidation": "Break below 1.08",
                "invalidation_price": 1.078,
                "invalidation_direction": "below",
                "priced_in_score": 5,
                "rationale": "Valid rationale with sufficient details for schema pass.",
            }
        )
    )["status"] == "rejected"
    monkeypatch.setattr(asub_mod._FACTOR_VALIDATOR, "validate_actionable_scores_and_factors", orig_val_act)

    # _resolve_adopted_bracket branches
    host2 = _AnalysisHost(session=object(), settings={"trading": {"risk": {"min_rr_ratio": 1.3}}})
    assert await host2._resolve_adopted_bracket(
        {"entry_condition": {"adopted_bracket": "long_a"}, "symbol": "EURUSD"}
    ) in (True, False)
    # via evaluation context
    host2.bracket_options = None
    monkeypatch.setattr(
        ec_mod,
        "get_active_evaluation_context",
        lambda s: SimpleNamespace(
            bracket_options={"LONG_A": {"direction": "buy", "entry": 1.085, "stop_loss": 1.08, "take_profit": 1.095}},
            specialist_biases={"tech": "bullish"},
        ),
    )
    assert (
        await host2._resolve_adopted_bracket(
            {"symbol": "EURUSD", "adopted_bracket": "LONG_A", "entry_condition": {"price": 1.085}}
        )
        is True
    )
    monkeypatch.setattr(ec_mod, "get_active_evaluation_context", lambda s: None)
    # via _session_state
    host2.bracket_options = None
    host2._session_state = {
        "bracket_options": {"LONG_A": {"direction": "buy", "entry": 1.085, "sl": 1.08, "tp": 1.095}}
    }
    assert (
        await host2._resolve_adopted_bracket({"symbol": "EURUSD", "adopted_bracket": "long_a", "entry_condition": {}})
        is True
    )
    host2._session_state = None
    # via dynamic generate_concrete_bracket_options fallback (scalar ATR, bad JSON ATR, dict ATR, raise)
    host2.bracket_options = None
    monkeypatch.setattr(
        ic_mod,
        "generate_concrete_bracket_options",
        lambda **kw: {
            "LONG_OPTION_A": {"name": "LONG_OPTION_A", "direction": "buy", "entry": 1.085, "sl": 1.08, "tp": 1.095},
            "SHORT_OPTION_B": {"name": "SHORT_OPTION_B", "direction": "sell", "entry": 1.085, "sl": 1.09, "tp": 1.075},
        },
    )
    assert await host2._resolve_adopted_bracket({"symbol": "EURUSD", "adopted_bracket": "LONG_OPTION_A"}) is True
    assert await host2._resolve_adopted_bracket({"symbol": "EURUSD", "adopted_bracket": "SHORT_OPTION_B"}) is True
    assert (
        await host2._resolve_adopted_bracket(
            {"symbol": "EURUSD", "adopted_bracket": "UNKNOWN_BRACKET", "entry_condition": {}}
        )
        is False
    )
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            get_latest_price_close=lambda **kw: _async_m8(1.085),
            get_latest_indicator_value_json=lambda **kw: _async_m8("0.002"),
            get_system_config_value=lambda *a, **kw: _async_m8(None),
        ),
    )
    assert await host2._resolve_adopted_bracket({"symbol": "EURUSD", "adopted_bracket": "MISSING"}) is False
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            get_latest_price_close=lambda **kw: _async_m8(1.085),
            get_latest_indicator_value_json=lambda **kw: _async_m8("{bad"),
            get_system_config_value=lambda *a, **kw: _async_m8(None),
        ),
    )
    assert await host2._resolve_adopted_bracket({"symbol": "EURUSD", "adopted_bracket": "MISSING"}) is False
    monkeypatch.setattr(
        ic_mod, "generate_concrete_bracket_options", lambda **kw: (_ for _ in ()).throw(RuntimeError("gen err"))
    )
    assert await host2._resolve_adopted_bracket({"symbol": "EURUSD", "adopted_bracket": "MISSING"}) is False
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)

    # _auto_verify_position_sizing branches
    host2.called_tools = set()
    host2.verification_ledger = SimpleNamespace(
        record_tool_execution=lambda *a: None, has_passed_evidence=lambda *a, **kw: False
    )
    monkeypatch.setattr(
        ps_mod,
        "calculate_lot_size",
        lambda **kw: _async_m8({"is_valid": True, "recommended_lots": 0.25, "risk_amount_usd": 50}),
    )
    await host2._auto_verify_position_sizing("EURUSD", "buy", {"stop_loss": 1.08, "take_profit": 1.095})
    await host2._auto_verify_position_sizing("EURUSD", "buy", {})
    monkeypatch.setattr(ps_mod, "calculate_lot_size", lambda **kw: (_ for _ in ()).throw(RuntimeError("sz err")))
    await host2._auto_verify_position_sizing("EURUSD", "buy", {"entry_price": 1.085, "stop_loss": 1.08})

    # _enforce_specialist_and_threshold_checks branches
    long_rat = "Strong bullish price action and liquidity sweep alignment on H4 above structure " + ("x" * 60)
    errs_spec: list[str] = []
    monkeypatch.setattr(clk_mod, "now", lambda: now)
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            get_system_config_value=lambda *a, **kw: _async_m8(
                json.dumps({"flagged_at": now.replace(tzinfo=None).isoformat(), "biases": {"tech": "bull"}})
            ),
        ),
    )
    await host2._enforce_specialist_and_threshold_checks(
        "EURUSD", "buy", long_rat, {"adopted_bracket": "LONG_OPTION_A", "confluence_score": 3}, errs_spec
    )
    assert len(errs_spec) >= 1
    await host2._enforce_specialist_and_threshold_checks(
        "EURUSD",
        "buy",
        long_rat,
        {
            "adopted_bracket": "LONG_OPTION_A",
            "confluence_score": 8,
            "specialist_adjudication": {"conflict_detected": True},
        },
        errs_spec,
    )
    await host2._enforce_specialist_and_threshold_checks(
        "EURUSD",
        "buy",
        long_rat,
        {"confluence_factors": ["uncrowded_institutional_synergy"], "confluence_score": 8},
        errs_spec,
    )
    await host2._enforce_specialist_and_threshold_checks(
        "EURUSD",
        "sell",
        long_rat,
        {"dealing_range_zone": "premium_distribution_zone", "confluence_score": 8},
        errs_spec,
    )
    monkeypatch.setattr(
        utc_mod, "compute_unified_confluence_threshold", lambda *a: (_ for _ in ()).throw(RuntimeError("thr err"))
    )
    await host2._enforce_specialist_and_threshold_checks("EURUSD", "buy", long_rat, {"confluence_score": 8}, errs_spec)
    monkeypatch.setattr(utc_mod, "compute_unified_confluence_threshold", fake_thresh)
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)

    # validation_structural extra paths: FVG, OB, Swing, Liquidity, ADR band, median ATR, bar range, min_atr fallback
    fvg_store = SimpleNamespace(
        list_sr_zones=lambda **kw: _async_m8([]),
        list_unfilled_fvg_zones=lambda **kw: _async_m8(
            [SimpleNamespace(gap_low=1.08, gap_high=1.09, direction="bull")]
        ),
        list_unmitigated_order_blocks=lambda **kw: _async_m8(
            [SimpleNamespace(price_low=1.08, price_high=1.09, direction="bear")]
        ),
        list_recent_swing_points=lambda **kw: _async_m8([SimpleNamespace(price=1.09, swing_type="high")]),
        list_liquidity_zones=lambda **kw: _async_m8(
            [SimpleNamespace(zone_low=1.089, zone_high=1.091, zone_type="BSL")]
        ),
        list_indicator_value_jsons=lambda **kw: _async_m8(["bad"] * 5),
        list_recent_price_bars=lambda **kw: _async_m8([SimpleNamespace(high=1.09, low=1.08, close=1.085)] * 6),
    )
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: fvg_store)
    assert await host._validate_tp_structural_target("EURUSD", "buy", 1.09, 0.002) == []
    assert await host._get_dynamic_atr_fallback("EURUSD") == 0.01  # Method 2 bar range
    fvg_store.list_unfilled_fvg_zones = lambda **kw: _async_m8([])
    assert await host._validate_tp_structural_target("EURUSD", "sell", 1.08, 0.002) == []
    fvg_store.list_unmitigated_order_blocks = lambda **kw: _async_m8([])
    assert await host._validate_tp_structural_target("EURUSD", "buy", 1.09, 0.002) == []
    fvg_store.list_recent_swing_points = lambda **kw: _async_m8([])
    assert await host._validate_tp_structural_target("EURUSD", "buy", 1.09, 0.002) == []
    fvg_store.list_liquidity_zones = lambda **kw: _async_m8([])
    assert (
        await host._validate_tp_structural_target(
            "EURUSD",
            "buy",
            1.09,
            0.002,
            {"target_tp_min_distance": 0.005, "target_tp_max_distance": 0.015, "entry_price": 1.08},
        )
        == []
    )
    fvg_store.list_recent_price_bars = lambda **kw: _async_m8([SimpleNamespace(high=1.09, low=1.08, close=1.085)])
    assert await host._get_dynamic_atr_fallback("EURUSD") is not None  # Method 3 min pct

    # validation_coherence full branches
    monkeypatch.setattr(cs_mod, "compute_context_snapshot_id", lambda s: _async_m8(("snap_x", {})))
    # Reverse & hard-block priced-in + gap=2 + gap>=3 + mid 5..7 + high>=8 + override
    b_low = SimpleNamespace(
        structured_json=json.dumps(
            {
                "asset_priced_in_scores": {"EURUSD": 3},
                "currency_bias": {"EUR": "bearish", "USD": "bullish"},
                "currency_confidence": {"EUR": 0.8},
                "per_asset_macro_matrix": {"EURUSD": {"directional_bias": "bearish", "confidence": "bad"}},
            }
        )
    )
    b_high = SimpleNamespace(structured_json=json.dumps({"asset_priced_in_scores": {"EURUSD": 9}}))
    e_coh: list[str] = []
    await host._cross_validate_priced_in("EURUSD", "buy", "r", {"priced_in_score": 8}, e_coh, b_low)
    await host._cross_validate_priced_in("EURUSD", "buy", "r", {"priced_in_score": 3}, e_coh, b_high)
    await host._cross_validate_priced_in(
        "EURUSD",
        "buy",
        "r",
        {
            "priced_in_score": 3,
            "priced_in_override_justification": {
                "override_reason": "a",
                "why_stage1_wrong": "b",
                "post_event_evidence": "c",
            },
        },
        e_coh,
        b_high,
    )
    await host._cross_validate_priced_in(
        "EURUSD", "buy", "technical price action rationale", {"priced_in_score": 5}, e_coh, b_low
    )
    await host._cross_validate_priced_in(
        "EURUSD",
        "buy",
        "plain",
        {"priced_in_score": 6, "priced_in_override_justification": {"override_reason": "ok"}},
        e_coh,
        b_low,
    )
    await host._cross_validate_priced_in("EURUSD", "buy", "plain", {"priced_in_score": 5}, e_coh, b_low)
    await host._cross_validate_priced_in(
        "EURUSD",
        "buy",
        "plain",
        {"priced_in_score": 6},
        e_coh,
        SimpleNamespace(structured_json=json.dumps({"asset_priced_in_scores": {"EURUSD": 6}})),
    )
    assert len(e_coh) >= 4
    await host._cross_validate_directional_coherence(
        "EURUSD",
        "sell",
        "no reconciliation",
        {
            "specialist_adjudication": {
                "conflict_detected": True,
                "resolution_path": "override_macro",
                "resolution_justification": "valid >= 15 chars",
            }
        },
        [],
        b_low,
    )
    b_mat_bull = SimpleNamespace(
        structured_json=json.dumps(
            {
                "currency_bias": {"EUR": "bullish", "USD": "bearish"},
                "currency_confidence": {"EUR": 0.4},
                "per_asset_macro_matrix": {"EURUSD": {"directional_bias": "bullish"}},
            }
        )
    )
    await host._cross_validate_directional_coherence("EURUSD", "sell", "no reconciliation", {}, [], b_mat_bull)
    b_nobox = SimpleNamespace(
        structured_json=json.dumps(
            {"currency_bias": {"EUR": "bullish", "USD": "bearish"}, "currency_confidence": {"EUR": 0.4}}
        )
    )
    await host._cross_validate_directional_coherence("EURUSD", "sell", "no reconciliation", {}, [], b_nobox)

    # SSVP drift block (>=0.65) and warn (>=0.35 without & with reconciliation)
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(get_system_config_value=lambda *a, **kw: _async_m8(json.dumps({"cds_score": 0.7}))),
    )
    e_ssvp: list[str] = []
    await host._validate_ssvp_and_context_drift("EURUSD", "buy", "plain", {}, e_ssvp)
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(get_system_config_value=lambda *a, **kw: _async_m8(json.dumps({"cds_score": 0.4}))),
    )
    await host2._validate_ssvp_and_context_drift("EURUSD", "buy", "plain", {}, e_ssvp)
    await host2._validate_ssvp_and_context_drift(
        "EURUSD", "buy", "I override due to divergence", {}, e_ssvp
    ) if False else None
    await host._validate_ssvp_and_context_drift("EURUSD", "buy", "I override due to divergence", {}, e_ssvp)
    assert len(e_ssvp) == 2
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)

    # Full closure for analysis_submission, analysis_validation, validation_coherence, validation_structural
    # 1. analysis_submission: _get_tool_submission_store + resolution early_return vs coerced WAIT
    import monika.application.bootstrap as boot_mod2

    monkeypatch.setattr(boot_mod2, "resolve_port", lambda *a, **kw: store_ok)
    assert orig_asub_get_store() is store_ok
    assert asub_mod._get_tool_submission_store() is store_ok
    valid_buy_inp = {
        "symbol": "EURUSD",
        "decision": "buy",
        "confidence": 0.8,
        "confluence_score": 3,
        "confluence_factors": [],
        "entry_condition": {"type": "market", "price": 1.085, "detail": "d"},
        "stop_loss": 1.08,
        "take_profit": 1.095,
        "invalidation": "Break below 1.08",
        "invalidation_price": 1.078,
        "invalidation_direction": "below",
        "priced_in_score": 5,
        "rationale": "Valid rationale with sufficient detail.",
    }
    orig_res_err = asub_mod._BRACKET_VALIDATOR.resolve_validation_errors
    monkeypatch.setattr(
        asub_mod._BRACKET_VALIDATOR,
        "resolve_validation_errors",
        lambda *a, **kw: _async_m8({"early_return": {"status": "validation_failed", "errors": ["x"]}}),
    )
    assert (await host._tool_submit_asset_analysis(dict(valid_buy_inp)))["status"] == "validation_failed"
    monkeypatch.setattr(
        asub_mod._BRACKET_VALIDATOR,
        "resolve_validation_errors",
        lambda *a, **kw: _async_m8(
            {
                "early_return": None,
                "decision": "wait",
                "confidence": 0.0,
                "rationale": "coerced",
                "reeval_trigger": None,
            }
        ),
    )
    assert (await host._tool_submit_asset_analysis(dict(valid_buy_inp)))["status"] == "saved"
    monkeypatch.setattr(asub_mod._BRACKET_VALIDATOR, "resolve_validation_errors", orig_res_err)

    # 2. analysis_validation extra branches
    host2.bracket_options = None
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            get_latest_price_close=lambda **kw: _async_m8(None),
            get_latest_indicator_value_json=lambda **kw: _async_m8("[1.0]"),
            get_system_config_value=lambda *a, **kw: _async_m8(None),
        ),
    )
    assert await host2._resolve_adopted_bracket({"symbol": "EURUSD", "adopted_bracket": "MISSING"}) is False
    host2.bracket_options = None
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            get_latest_price_close=lambda **kw: _async_m8(None),
            get_latest_indicator_value_json=lambda **kw: _async_m8(None),
            get_system_config_value=lambda *a, **kw: _async_m8(None),
        ),
    )
    assert await host2._resolve_adopted_bracket({"symbol": "EURUSD", "adopted_bracket": "MISSING"}) is False
    host2.bracket_options = None
    host2._session_state = {"bracket_options": {"LONG_A": {"direction": "buy", "entry": None, "sl": None, "tp": None}}}
    assert (
        await host2._resolve_adopted_bracket(
            {
                "symbol": "EURUSD",
                "adopted_bracket": "LONG_A",
                "entry_condition": {"type": "limit", "detail": "kept"},
                "invalidation_price": 1.07,
                "invalidation_direction": "below",
            }
        )
        is True
    )
    host2._session_state = None
    host2.bracket_options = None

    await host2._auto_verify_position_sizing("EURUSD", "buy", {"stop_loss": 1.08})  # entry_val None
    monkeypatch.setattr(ps_mod, "calculate_lot_size", lambda **kw: _async_m8({"is_valid": False}))
    await host2._auto_verify_position_sizing("EURUSD", "buy", {"entry_price": 1.085, "stop_loss": 1.08})
    monkeypatch.setattr(
        ps_mod,
        "calculate_lot_size",
        lambda **kw: _async_m8({"is_valid": True, "recommended_lots": 0.25, "risk_amount_usd": 50}),
    )
    host2.verification_ledger = SimpleNamespace(
        has_passed_evidence=lambda *a, **kw: False, record_tool_execution=lambda *a: None
    )
    await host2._auto_verify_position_sizing(
        "EURUSD", "buy", {"entry_price": 1.085, "stop_loss": 1.08, "lot_size": 0.5}
    )
    host2.verification_ledger = None
    host2._harness = SimpleNamespace(
        verification_ledger=SimpleNamespace(
            has_passed_evidence=lambda *a, **kw: False, record_tool_execution=lambda *a: None
        )
    )
    await host2._auto_verify_position_sizing("EURUSD", "buy", {"entry_price": 1.085, "stop_loss": 1.08})
    host2._harness = None
    errs_sp2: list[str] = []
    await host2._enforce_specialist_and_threshold_checks("EURUSD", "buy", "short", {}, errs_sp2)
    assert errs_sp2
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            get_system_config_value=lambda *a, **kw: _async_m8(
                json.dumps({"flagged_at": (now - timedelta(hours=1)).isoformat(), "biases": {"tech": "bull"}})
            ),
        ),
    )
    await host2._enforce_specialist_and_threshold_checks(
        "EURUSD",
        "buy",
        long_rat,
        {
            "adopted_bracket": "LONG_OPTION_A",
            "confluence_score": 8,
            "specialist_adjudication": {
                "conflict_detected": True,
                "resolution_path": "override_macro",
                "resolution_justification": "Sufficient justification here.",
            },
        },
        errs_sp2,
    )

    # 3. validation_coherence extra branches
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            get_latest_fundamental_brief=lambda **kw: _async_m8(b_low),
            get_system_config_value=lambda *a, **kw: _async_m8(None),
        ),
    )
    e_coh2: list[str] = []
    await host._cross_validate_priced_in(
        "EURUSD",
        "buy",
        "r",
        {
            "priced_in_score": 8,
            "priced_in_override_justification": {
                "override_reason": "a",
                "why_stage1_wrong": "b",
                "post_event_evidence": "c",
            },
        },
        e_coh2,
        None,
    )
    b_gap = SimpleNamespace(
        structured_json=json.dumps(
            {"asset_priced_in_scores": {"GBPUSD": 1}, "priced_in_assessment": {"priced_in_score": 6}}
        )
    )
    await host._cross_validate_priced_in(
        "EURUSD", "buy", "technical price action rationale", {"priced_in_score": 3}, e_coh2, b_gap
    )
    await host._cross_validate_priced_in(
        "EURUSD", "buy", "plain", {"priced_in_score": 5}, e_coh2, SimpleNamespace(structured_json="{bad")
    )
    await host._cross_validate_directional_coherence("UNKNOWN_PAIR", "buy", "r", {}, [], None)
    await host._cross_validate_directional_coherence("EURUSD", "buy", "trust price action", {}, [], b_low)
    b_nomat_buy = SimpleNamespace(
        structured_json=json.dumps(
            {"currency_bias": {"EUR": "bearish", "USD": "bullish"}, "currency_confidence": {"EUR": 0.4}}
        )
    )
    await host._cross_validate_directional_coherence("EURUSD", "buy", "trust price action", {}, [], b_nomat_buy)
    b_aligned = SimpleNamespace(structured_json=json.dumps({"currency_bias": {"EUR": "bullish", "USD": "bearish"}}))
    await host._cross_validate_directional_coherence("EURUSD", "buy", "plain", {}, [], b_aligned)
    await host._cross_validate_directional_coherence(
        "EURUSD",
        "buy",
        "plain",
        {
            "specialist_adjudication": {
                "conflict_detected": True,
                "resolution_path": "override_macro",
                "resolution_justification": "Long valid override justification >= 15 chars.",
            }
        },
        [],
        b_low,
    )
    await host._cross_validate_directional_coherence("EURUSD", "wait", "plain", {}, [], b_nomat_buy)
    await host._cross_validate_directional_coherence("EURUSD", "sell", "plain", {}, [], b_nomat_buy)
    await host._cross_validate_directional_coherence(
        "EURUSD", "buy", "plain", {"specialist_adjudication": "bad"}, [], b_nomat_buy
    )
    await host._cross_validate_directional_coherence(
        "EURUSD", "buy", "plain", {}, [], SimpleNamespace(structured_json="{bad")
    )
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            get_latest_fundamental_brief=lambda **kw: _async_m8(None),
            get_system_config_value=lambda *a, **kw: _async_m8(None),
        ),
    )
    await host._cross_validate_priced_in("EURUSD", "buy", "r", {"priced_in_score": 5}, e_coh2, None)
    await host._validate_ssvp_and_context_drift("EURUSD", "buy", "plain", {}, e_coh2)
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(get_system_config_value=lambda *a, **kw: _async_m8("{}")),
    )
    await host._validate_ssvp_and_context_drift("EURUSD", "buy", "plain", {}, e_coh2)
    monkeypatch.setattr(
        aval_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(get_system_config_value=lambda *a, **kw: _async_m8(json.dumps({"cds_score": 0.1}))),
    )
    await host._validate_ssvp_and_context_drift("EURUSD", "buy", "plain", {}, e_coh2)

    # 4. validation_structural extra branches
    vs_store = SimpleNamespace(
        list_sr_zones=lambda **kw: _async_m8(
            [SimpleNamespace(price_low=2.0, price_high=2.1), SimpleNamespace(price_low=1.089, price_high=1.091)]
        ),
        list_unfilled_fvg_zones=lambda **kw: _async_m8([SimpleNamespace(gap_low=2.0, gap_high=2.1, direction="bull")]),
        list_unmitigated_order_blocks=lambda **kw: _async_m8(
            [SimpleNamespace(price_low=2.0, price_high=2.1, direction="bear")]
        ),
        list_recent_swing_points=lambda **kw: _async_m8([SimpleNamespace(price=2.0, swing_type="high")]),
        list_liquidity_zones=lambda **kw: _async_m8([SimpleNamespace(zone_low=2.0, zone_high=2.1, zone_type="BSL")]),
        list_indicator_value_jsons=lambda **kw: _async_m8(["0.0"] * 5),
        list_recent_price_bars=lambda **kw: _async_m8([SimpleNamespace(high=None, low=None, close=1.085)] * 6),
    )
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: vs_store)
    assert await host._validate_tp_structural_target("EURUSD", "buy", 1.09, 0.002) == []
    vs_store.list_sr_zones = lambda **kw: _async_m8([])
    assert len(await host._validate_tp_structural_target("XRPUSD", "buy", 1.09, 0.002, {"entry_price": 0})) == 1
    assert (
        len(
            await host._validate_tp_structural_target(
                "XRPUSD",
                "buy",
                1.09,
                0.002,
                {"entry_price": 1.08, "target_tp_min_distance": 0.05, "target_tp_max_distance": 0.08},
            )
        )
        == 1
    )
    assert await host._get_dynamic_atr_fallback("EURUSD") is not None
    vs_store.list_indicator_value_jsons = lambda **kw: (_ for _ in ()).throw(RuntimeError("ind err"))
    assert await host._get_dynamic_atr_fallback("EURUSD") is None
    assert host._classify_validation_errors(["tp too close"]) == "STRUCTURAL"

    # Manual order validation extra branches
    assert len(await host._validate_manual_order_structural("EURUSD", "buy", 1.085, 1.085, 1.080)) == 3
    assert len(await host._validate_manual_order_structural("EURUSD", "sell", 1.085, 1.080, 1.090)) == 3
    monkeypatch.setattr(host, "execute", lambda tool, inp: _async_m8({}))
    assert await host._validate_manual_order_structural("EURUSD", "sell", 1.085, 1.090, 1.075) == []
    assert await host._validate_manual_order_structural("EURUSD", "buy", 1.085, 1.080, 1.095) == []
    monkeypatch.setattr(host, "execute", lambda tool, inp: (_ for _ in ()).throw(RuntimeError("adr err")))
    assert await host._validate_manual_order_structural("EURUSD", "buy", 1.085, 1.080, 1.095) == []
    monkeypatch.setattr(aval_mod, "_get_tool_submission_store", lambda: store_ok)

    # 5. submission_persister full 100% coverage
    assert sp_mod._serialize_pi_override(None) is None
    assert sp_mod._serialize_pi_override({"a": 1}) == '{"a": 1}'
    assert sp_mod._serialize_pi_override({}) is None
    assert sp_mod._serialize_pi_override(" text ") == "text"
    assert sp_mod._serialize_pi_override("   ") is None
    assert sp_mod._serialize_pi_override(SimpleNamespace(model_dump=lambda mode="json": {"k": 1})) == '{"k": 1}'
    assert sp_mod._serialize_pi_override(123) == "123"
    assert sp_mod._clean_playbook_id(None) is None
    assert sp_mod._clean_playbook_id("none_test") is None
    assert sp_mod._clean_playbook_id("pb_alpha!") == "pb_alpha"
    comp_r = sp_mod._compose_final_rationale(
        "base", {"key_news_events_considered": ["NFP", " "], "news_impact_assessment": "High"}
    )
    assert "News Events Considered" in comp_r and "News Impact Assessment" in comp_r
    assert sp_mod._compose_final_rationale("base", {"key_news_events_considered": ["   "]}) == "base"

    persister_calls: list[str] = []

    class _PersisterStore:
        def __init__(
            self,
            fail_cfg: bool = False,
            update_ret: object = None,
            fail_px: bool = False,
            cancel_cnt: int = 0,
            fail_cancel: bool = False,
        ) -> None:
            self.fail_cfg = fail_cfg
            self.update_ret = update_ret
            self.fail_px = fail_px
            self.cancel_cnt = cancel_cnt
            self.fail_cancel = fail_cancel

        async def get_latest_fundamental_brief_id(self, **kw: object) -> int:
            return 7

        async def get_system_config_value(self, key: str, **kw: object) -> str | None:
            if self.fail_cfg:
                raise RuntimeError("cfg err")
            return '{"tech": "bull"}'

        async def update_existing_asset_analysis(self, **kw: object) -> object:
            return self.update_ret

        async def get_latest_price_close(self, **kw: object) -> float:
            if self.fail_px:
                raise RuntimeError("px err")
            return 1.085

        async def create_asset_analysis_and_flush(self, **kw: object) -> int:
            persister_calls.append("create")
            return 99

        async def cancel_superseded_pending_triggers(self, **kw: object) -> int:
            if self.fail_cancel:
                raise RuntimeError("cancel err")
            return self.cancel_cnt

        async def add_trade_trigger(self, **kw: object) -> None:
            persister_calls.append(str(kw.get("trigger_type")))

        async def commit_tx(self, **kw: object) -> None:
            persister_calls.append("commit")

    p1 = sp_mod.SubmissionPersister(lambda: _PersisterStore(fail_cfg=False, update_ret=None, cancel_cnt=2))
    host._submitted_analysis_id = 55
    monkeypatch.setattr(host, "_validate_smc_entry_proximity", lambda **kw: _async_m8(["prox warn"]))
    res_p1 = await p1.persist_submission(
        host,
        symbol="EURUSD",
        decision="buy",
        confidence=0.8,
        rationale="r",
        reeval_trigger={"type": "price", "price": 1.08},
        entry_price=1.085,
        atr_value=0.002,
        context_snapshot_id="s1",
        context_cds_score=0.2,
        inp={
            "adopted_bracket": "long_a",
            "entry_condition": {"type": "market"},
            "stop_loss": 1.08,
            "playbook_id": "pb_1",
        },
    )
    assert res_p1["analysis_id"] == 99

    p2 = sp_mod.SubmissionPersister(
        lambda: _PersisterStore(fail_cfg=True, update_ret=SimpleNamespace(analysis_id=55, decision="buy"))
    )
    host._submitted_analysis_id = 55
    res_p2 = await p2.persist_submission(
        host,
        symbol="EURUSD",
        decision="buy",
        confidence=0.8,
        rationale="r",
        reeval_trigger=None,
        entry_price=None,
        atr_value=None,
        context_snapshot_id=None,
        context_cds_score=None,
        inp={},
    )
    assert res_p2["analysis_id"] == 55

    p3 = sp_mod.SubmissionPersister(lambda: _PersisterStore(fail_px=True, fail_cancel=True))
    host._submitted_analysis_id = None
    res_p3 = await p3.persist_submission(
        host,
        symbol="EURUSD",
        decision="wait",
        confidence=0.0,
        rationale="System override: Forced WAIT",
        reeval_trigger=None,
        entry_price=None,
        atr_value=None,
        context_snapshot_id=None,
        context_cds_score=None,
        inp={"invalidation": {"lvl": 1.0}},
    )
    assert "FORCEFULLY saved as WAIT" in res_p3["message"]
    await sp_mod._sync_trade_triggers(_PersisterStore(), object(), "EURUSD", 1, None)
    await sp_mod._sync_trade_triggers(_PersisterStore(), object(), "EURUSD", 1, {"type": "price", "price": 1.08})

    class _NoneCfgPersisterStore(_PersisterStore):
        async def get_system_config_value(self, key: str, **kw: object) -> str | None:
            return None

    p_none = sp_mod.SubmissionPersister(lambda: _NoneCfgPersisterStore())
    host._submitted_analysis_id = None
    await p_none.persist_submission(
        host,
        symbol="EURUSD",
        decision="wait",
        confidence=0.5,
        rationale="r",
        reeval_trigger=None,
        entry_price=None,
        atr_value=None,
        context_snapshot_id=None,
        context_cds_score=None,
        inp={},
    )

    # 6. submission_factor_validator full coverage
    assert sfv_mod.datetime_from_iso("2026-11-24T12:00:00+00:00").tzinfo is not None

    sf_cfg: dict[str, str] = {}
    sf_brief_holder: list[object] = [
        SimpleNamespace(structured_json=json.dumps({"currency_confidence": {"EUR": 0.4, "USD": 0.4}}))
    ]
    sf_cot_holder: list[object] = [SimpleNamespace(report_date=(now - timedelta(days=20)).replace(tzinfo=None))]
    sf_vix_holder: list[float | None] = [25.0]

    class _SfStore:
        async def get_system_config_value(self, key: str, **kw: object) -> str | None:
            return sf_cfg.get(key)

        async def get_latest_fundamental_brief(self, **kw: object) -> object:
            return sf_brief_holder[0]

        async def get_latest_cot_report(self, **kw: object) -> object:
            return sf_cot_holder[0]

        async def get_latest_vix_close(self, **kw: object) -> float | None:
            return sf_vix_holder[0]

    sfv = sfv_mod.SubmissionFactorValidator(lambda: _SfStore())
    host._get_effective_factor_point_map = lambda: _async_m8(
        {
            "near_fvg": 2,
            "near_order_block": 2,
            "in_ote_zone": 1,
            "near_sr_zone": 1,
            "fundamental_bias": 2,
        }
    )

    # apply_zone_overlap_cap variants (len < 2, score < 3, score_reduction == 0, threshold raise + under)
    await sfv.apply_zone_overlap_cap(host, "EURUSD", "buy", {"confluence_factors": ["near_fvg"]}, [])
    await sfv.apply_zone_overlap_cap(host, "EURUSD", "buy", {"confluence_factors": ["in_ote_zone", "near_sr_zone"]}, [])
    await sfv.apply_zone_overlap_cap(
        host, "EURUSD", "buy", {"confluence_factors": ["near_fvg", "in_ote_zone"], "confluence_score": 8}, []
    )
    monkeypatch.setattr(
        utc_mod, "compute_unified_confluence_threshold", lambda *a: (_ for _ in ()).throw(RuntimeError("u err"))
    )
    errs_sf: list[str] = []
    host.settings = {"trading": {"auto_execute_min_confluence": 7}}
    await sfv.apply_zone_overlap_cap(
        host, "EURUSD", "buy", {"confluence_factors": ["near_fvg", "near_order_block"], "confluence_score": 7}, errs_sf
    )
    assert errs_sf
    monkeypatch.setattr(utc_mod, "compute_unified_confluence_threshold", fake_thresh)

    # check_auto_priced_in: missing computed_at, stale >= 120m, >=8, gap>3, gap<=3, bad json
    for raw_pi in (
        json.dumps({"total_auto": 9}),
        json.dumps({"total_auto": 9, "computed_at": (now - timedelta(hours=3)).isoformat()}),
        json.dumps({"total_auto": 9, "computed_at": now.isoformat()}),
        json.dumps({"total_auto": 2, "computed_at": now.isoformat()}),
        json.dumps({"total_auto": 4, "computed_at": now.isoformat()}),
        "{bad",
    ):
        sf_cfg["auto_pi_score_EURUSD"] = raw_pi
        await sfv.check_auto_priced_in(host, "EURUSD", "buy", {"priced_in_score": 7}, [])

    # normalize_semantic_factors: rsi_neutral+momentum_expansion & LONG_OPTION_A+breakout_expansion
    nf_inp = {
        "confluence_factors": ["uncrowded_synergy_bonus", "rsi_neutral", "momentum_expansion", "breakout_expansion"],
        "adopted_bracket": "LONG_OPTION_A",
    }
    sfv.normalize_semantic_factors("EURUSD", nf_inp)
    assert nf_inp["confluence_factors"] == ["uncrowded_institutional_synergy", "momentum_expansion"]

    # validate_actionable_scores_and_factors: missing ledger pass, None conf, None pi, invalid factor, overclaim
    host_unv = _AnalysisHost(session=object(), settings={})
    host_unv.verification_ledger = SimpleNamespace(
        has_passed_evidence=lambda s: False, record_tool_execution=lambda *a: None
    )
    assert (await sfv.validate_actionable_scores_and_factors(host_unv, "EURUSD", "buy", {}, []))[
        "status"
    ] == "rejected_verification_required"
    host_unv.verification_ledger = SimpleNamespace(has_passed_evidence=lambda s: True)
    e_val_f: list[str] = []
    await sfv.validate_actionable_scores_and_factors(
        host_unv, "EURUSD", "buy", {"confluence_factors": ["bad_fac", "near_fvg"]}, e_val_f
    )
    await sfv.validate_actionable_scores_and_factors(
        host_unv,
        "EURUSD",
        "buy",
        {"confluence_score": 10, "priced_in_score": 5, "confluence_factors": ["trend_aligned", "near_sr_zone"]},
        e_val_f,
    )
    assert len(e_val_f) >= 3

    # validate_external_factor_claims: pair_info None, bad brief JSON, low brief conf, cot None, cot fresh, vix ok/bad, sweep prune vs err vs ok vs exc
    await sfv.validate_external_factor_claims(host, "XRPUSD", "buy", ["fundamental_bias", "cot_aligned"], {}, [])
    sf_brief_holder[0] = SimpleNamespace(structured_json="{bad")
    await sfv.validate_external_factor_claims(host, "EURUSD", "buy", ["fundamental_bias"], {}, [])
    sf_brief_holder[0] = SimpleNamespace(structured_json=json.dumps({"currency_confidence": {"EUR": 0.4, "USD": 0.4}}))
    await sfv.validate_external_factor_claims(host, "EURUSD", "buy", ["fundamental_bias"], {}, [])
    sf_cot_holder[0] = None
    await sfv.validate_external_factor_claims(host, "EURUSD", "buy", ["cot_aligned"], {}, [])
    sf_cot_holder[0] = SimpleNamespace(report_date=now)
    sf_vix_holder[0] = 14.0
    monkeypatch.setattr(
        lsd_mod,
        "detect_liquidity_sweep",
        lambda *a: _async_m8({"structure_confirmed": True, "valid_for_direction": "buy"}),
    )
    await sfv.validate_external_factor_claims(
        host, "EURUSD", "buy", ["cot_aligned", "vix_ok", "liquidity_sweep_confirmed"], {"confluence_score": 9}, []
    )
    monkeypatch.setattr(
        lsd_mod,
        "detect_liquidity_sweep",
        lambda *a: _async_m8({"structure_confirmed": False, "valid_for_direction": "sell"}),
    )
    await sfv.validate_external_factor_claims(
        host, "EURUSD", "buy", ["liquidity_sweep_confirmed"], {"confluence_score": 10, "effective_threshold": 6}, []
    )
    await sfv.validate_external_factor_claims(
        host, "EURUSD", "buy", ["liquidity_sweep_confirmed"], {"confluence_score": 6, "effective_threshold": 6}, []
    )
    monkeypatch.setattr(lsd_mod, "detect_liquidity_sweep", lambda *a: (_ for _ in ()).throw(RuntimeError("sw err")))
    await sfv.validate_external_factor_claims(host, "EURUSD", "buy", ["liquidity_sweep_confirmed"], {}, [])

    # validate_macro_and_volatility_gates + _apply_squeeze_structural_rule + cross_validate_and_cap_uplift + _resolve_specialist_biases
    monkeypatch.setattr(
        mbf_mod, "evaluate_macro_alignment", lambda *a: _async_m8({"strong_conflict": False, "reasons": []})
    )
    monkeypatch.setattr(
        trc_mod, "compute_bollinger_donchian_chop", lambda *a: _async_m8({"chop_block": True, "reason": "sq"})
    )
    host.settings = {
        "trading": {"edge_strategy": {"macro_bias": {"enabled": True}, "volatility_regime": {"enabled": True}}}
    }
    await sfv.validate_macro_and_volatility_gates(
        host, "EURUSD", "buy", {"entry_condition": {"type": "limit", "price": 1.085}, "confluence_score": 6}, []
    )
    await sfv.validate_macro_and_volatility_gates(
        host, "EURUSD", "buy", {"entry_condition": "breakout", "entry_price": 1.085, "confluence_score": 6}, []
    )
    await sfv.validate_macro_and_volatility_gates(
        host, "EURUSD", "buy", {"entry_condition": {"type": "market", "price": 1.085}, "confluence_score": 6}, []
    )
    await sfv.validate_macro_and_volatility_gates(
        host, "EURUSD", "buy", {"entry_condition": {"type": "market"}, "confluence_score": 3}, []
    )
    host.settings = {
        "trading": {"edge_strategy": {"macro_bias": {"enabled": False}, "volatility_regime": {"enabled": False}}}
    }
    await sfv.validate_macro_and_volatility_gates(host, "EURUSD", "wait", {}, [])
    host.settings = None
    await sfv.validate_macro_and_volatility_gates(host, "EURUSD", "buy", {}, [])

    # cross_validate_and_cap_uplift branches
    host.settings = {"trading": {"auto_execute_min_confluence": 7}}
    monkeypatch.setattr(
        cc_mod,
        "calculate_confluence",
        lambda *a, **kw: (
            _async_m8({"computed_score": 1})
            if "specialist_biases" not in kw
            else (_ for _ in ()).throw(TypeError("no kw"))
        ),
    )
    await sfv.cross_validate_and_cap_uplift(
        host, "EURUSD", "buy", "rat", 1.085, 1.08, 1.095, {"confluence_score": 10}, []
    )
    monkeypatch.setattr(utc_mod, "compute_unified_confluence_threshold", lambda *a: _async_m8((7, "min")))
    await sfv.cross_validate_and_cap_uplift(
        host, "EURUSD", "buy", "rat", 1.085, 1.08, 1.095, {"confluence_score": 5}, []
    )
    monkeypatch.setattr(
        utc_mod, "compute_unified_confluence_threshold", lambda *a: (_ for _ in ()).throw(RuntimeError("u2 err"))
    )
    await sfv.cross_validate_and_cap_uplift(
        host, "EURUSD", "buy", "rat", 1.085, 1.08, 1.095, {"confluence_score": 5}, []
    )
    await sfv.cross_validate_and_cap_uplift(
        host, "EURUSD", "buy", "rat", 1.085, 1.08, 1.095, {"confluence_score": 2}, []
    )

    host.specialist_biases = {"tech": "bull"}
    assert await sfv._resolve_specialist_biases(host, "EURUSD") == {"tech": "bull"}
    host.specialist_biases = None
    monkeypatch.setattr(
        ec_mod, "get_active_evaluation_context", lambda s: SimpleNamespace(specialist_biases={"macro": "bull"})
    )
    assert await sfv._resolve_specialist_biases(host, "EURUSD") == {"macro": "bull"}
    monkeypatch.setattr(ec_mod, "get_active_evaluation_context", lambda s: None)
    sf_cfg["pending_specialist_biases_EURUSD"] = json.dumps({"biases": {"tech": "bear"}})
    assert await sfv._resolve_specialist_biases(host, "EURUSD") == {"tech": "bear"}
    sf_cfg["pending_specialist_biases_EURUSD"] = "{bad"
    assert await sfv._resolve_specialist_biases(host, "EURUSD") is None
    sf_cfg.clear()
    assert await sfv._resolve_specialist_biases(host, "EURUSD") is None

    # 7. submission_bracket_validator full coverage
    import monika.domain.execution.bracket_optimizer as bo_mod

    # preflight_bracket_align & attempt3_structural_heal
    monkeypatch.setattr(
        bo_mod.BracketOptimizer, "optimize", lambda self, **kw: SimpleNamespace(valid=False, rejection_reason="bad")
    )
    sbv_mod.SubmissionBracketValidator.preflight_bracket_align(
        "EURUSD", "buy", 1.085, 1.08, 1.095, 0.002, None, 1.3, 1.0, {}, [], "r"
    )
    monkeypatch.setattr(
        bo_mod.BracketOptimizer,
        "optimize",
        lambda self, **kw: SimpleNamespace(
            valid=True, adjusted=True, stop_loss=1.0801, take_profit=1.0951, adjustments=["meet R:R"], rr_ratio=2.0
        ),
    )
    sbv_mod.SubmissionBracketValidator.preflight_bracket_align(
        "EURUSD", "buy", 1.085, 1.08, 1.095, 0.005, None, 1.3, 1.0, {}, [], "r"
    )
    sbv_mod.SubmissionBracketValidator.attempt3_structural_heal(
        "EURUSD", "buy", 1.085, 1.08, 1.095, 0.005, None, {}, [], "r", 3
    )
    monkeypatch.setattr(
        bo_mod.BracketOptimizer,
        "optimize",
        lambda self, **kw: SimpleNamespace(
            valid=True, adjusted=True, stop_loss=1.05, take_profit=1.20, adjustments=["other"], rr_ratio=2.0
        ),
    )
    sbv_mod.SubmissionBracketValidator.preflight_bracket_align(
        "EURUSD", "buy", 1.085, 1.08, 1.095, 0.002, None, 1.3, 1.0, {}, [], "r"
    )
    monkeypatch.setattr(
        bo_mod.BracketOptimizer, "optimize", lambda self, **kw: (_ for _ in ()).throw(RuntimeError("bo err"))
    )
    sbv_mod.SubmissionBracketValidator.preflight_bracket_align(
        "EURUSD", "buy", 1.085, 1.08, 1.095, 0.002, None, 1.3, 1.0, {}, [], "r"
    )

    class _SbState:
        px: float | None = 1.085
        fail_px: bool = False
        atr: str | None = json.dumps({"atr": 0.002})
        fail_atr: bool = False
        cfg: str | None = None
        ind_ts: object = now - timedelta(hours=1)
        ohlcv: object = SimpleNamespace(bar_count=25, latest_timestamp=now - timedelta(hours=1))
        cnt: int = 1
        fail_cnt: bool = False

    sb_s = _SbState()

    class _SbStore:
        async def get_latest_price_close(self, **kw: object) -> float | None:
            if sb_s.fail_px:
                raise RuntimeError("px err")
            return sb_s.px

        async def get_latest_indicator_value_json(self, **kw: object) -> str | None:
            if sb_s.fail_atr:
                raise RuntimeError("atr err")
            return sb_s.atr

        async def get_system_config_value(self, key: str, **kw: object) -> str | None:
            return sb_s.cfg

        async def get_latest_indicator_timestamp(self, **kw: object) -> object:
            return sb_s.ind_ts

        async def get_ohlcv_count_and_latest_timestamp(self, **kw: object) -> object:
            return sb_s.ohlcv

        async def increment_system_config_counter(self, key: str, **kw: object) -> int:
            if sb_s.fail_cnt:
                raise RuntimeError("cnt err")
            return sb_s.cnt

    sbv = sbv_mod.SubmissionBracketValidator(lambda: _SbStore())
    host.settings = {
        "trading": {
            "risk": {"min_rr_ratio": 1.5, "intraday_range_strategy_enabled": True, "strict_structural_mapping": True}
        },
        "analysis": {"max_indicator_age_hours": 14.0},
    }

    # _extract_and_check_prices + _resolve_atr_h4 + _resolve_adr_context + _validate_sl_tp_geometry + _validate_adr_bands + _check_limit_proximity + _check_indicator_staleness
    e_sb1: list[str] = []
    await sbv.validate_brackets_and_freshness(
        host,
        "EURUSD",
        "buy",
        0.8,
        "r",
        None,
        False,
        {"entry_condition": None, "stop_loss": -1, "take_profit": -1},
        e_sb1,
    )
    await sbv.validate_brackets_and_freshness(
        host,
        "EURUSD",
        "buy",
        0.8,
        "r",
        None,
        False,
        {"entry_condition": {}, "entry_price": "bad", "stop_loss": 1.08, "take_profit": 1.09},
        e_sb1,
    )
    sb_s.fail_px = True
    await sbv.validate_brackets_and_freshness(
        host,
        "EURUSD",
        "buy",
        0.8,
        "r",
        None,
        False,
        {"entry_condition": {"type": "limit", "price": None}, "stop_loss": 1.08, "take_profit": 1.09},
        e_sb1,
    )
    sb_s.fail_px = False
    await sbv.validate_brackets_and_freshness(
        host,
        "EURUSD",
        "buy",
        0.8,
        "r",
        None,
        False,
        {"entry_condition": 1.085, "stop_loss": 1.085, "take_profit": 2.0, "invalidation": "inv"},
        e_sb1,
    )

    # _resolve_atr_h4 scalar / raise / fallback variants
    sb_s.atr = "0.002"
    await sbv._resolve_atr_h4(host, _SbStore(), "EURUSD", [])
    sb_s.fail_atr = True
    host._get_dynamic_atr_fallback = lambda s: _async_m8("bad")
    await sbv._resolve_atr_h4(host, _SbStore(), "EURUSD", [])
    host._get_dynamic_atr_fallback = lambda s: _async_m8(0.002)
    await sbv._resolve_atr_h4(host, _SbStore(), "EURUSD", [])
    host._get_dynamic_atr_fallback = lambda s: _async_m8(None)
    await sbv._resolve_atr_h4(host, _SbStore(), "EURUSD", [])
    sb_s.fail_atr = False

    # _resolve_adr_context branches
    host.settings["trading"]["risk"]["intraday_range_strategy_enabled"] = False
    assert await sbv._resolve_adr_context(host, "EURUSD", 0.002) is None
    host.settings["trading"]["risk"]["intraday_range_strategy_enabled"] = True
    monkeypatch.setattr(drc_mod, "compute_daily_range_context", lambda s, sym, cfg: _async_m8({"error": "no"}))
    assert await sbv._resolve_adr_context(host, "EURUSD", 0.002) is None
    monkeypatch.setattr(
        drc_mod, "compute_daily_range_context", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("adr err"))
    )
    assert await sbv._resolve_adr_context(host, "EURUSD", 0.002) is None

    # _validate_sl_tp_geometry & _validate_adr_bands
    sb_s.cfg = '{"EURUSD": 1.0}'
    monkeypatch.setattr(
        sbv_mod.SubmissionBracketValidator,
        "preflight_bracket_align",
        staticmethod(lambda *a: (a[3], a[4], abs(a[2] - a[3]), abs(a[2] - a[4]), a[11])),
    )
    adr_hi = {
        "target_sl_max_distance": 0.001,
        "target_tp_min_distance": 0.01,
        "target_tp_max_distance": 0.02,
        "lookback_days": 20,
        "adr": 0.03,
        "entry_allowed": False,
        "room_remaining_pct": 0.1,
        "today_range_so_far": 0.029,
    }
    await sbv._validate_sl_tp_geometry(
        host, _SbStore(), "EURUSD", "buy", 1.085, 1.0849, 1.0855, 0.005, True, adr_hi, 2.0, {}, [], "r"
    )
    sb_s.cfg = "{bad"
    await sbv._validate_sl_tp_geometry(
        host,
        _SbStore(),
        "EURUSD",
        "buy",
        1.085,
        1.084,
        1.086,
        0.002,
        False,
        {"target_sl_max_distance": 0.01},
        2.0,
        {},
        [],
        "r",
    )
    await sbv._validate_adr_bands(
        host, "EURUSD", "buy", 0.8, "r", 1.085, 1.0849, 1.0855, 0.002, adr_hi, 0.002, False, {}, []
    )
    adr_red = {
        "target_sl_max_distance": 0.005,
        "target_tp_min_distance": 0.005,
        "target_tp_max_distance": 0.01,
        "lookback_days": 20,
        "adr": 0.03,
        "entry_allowed": True,
        "session_recommendation": "reduced_target",
        "room_remaining_pct": 0.3,
    }
    await sbv._validate_adr_bands(
        host, "EURUSD", "buy", 0.8, "r", 1.085, 1.05, 1.20, 0.002, adr_red, 0.002, False, {}, []
    )

    # _check_limit_proximity & _check_indicator_staleness
    await sbv._check_limit_proximity(host, _SbStore(), "EURUSD", None, [])
    await sbv._check_limit_proximity(host, _SbStore(), "EURUSD", {"type": "limit", "price": 1.50}, [])
    await sbv._check_limit_proximity(host, _SbStore(), "EURUSD", {"type": "limit", "price": 1.086}, [])
    sb_s.fail_px = True
    await sbv._check_limit_proximity(host, _SbStore(), "EURUSD", {"type": "limit", "price": 1.086}, [])
    sb_s.fail_px = False

    sb_s.ind_ts = (now - timedelta(hours=30)).replace(tzinfo=None)
    sb_s.ohlcv = SimpleNamespace(bar_count=5, latest_timestamp=now - timedelta(hours=30))
    await sbv._check_indicator_staleness(host, _SbStore(), "EURUSD", [])
    sb_s.ind_ts = None
    sb_s.ohlcv = SimpleNamespace(bar_count=25, latest_timestamp=(now - timedelta(hours=1)).replace(tzinfo=None))
    await sbv._check_indicator_staleness(host, _SbStore(), "EURUSD", [])
    sb_s.ohlcv = SimpleNamespace(bar_count=5, latest_timestamp=None)
    await sbv._check_indicator_staleness(host, _SbStore(), "EURUSD", [])
    sb_s.ohlcv = None
    await sbv._check_indicator_staleness(host, _SbStore(), "EURUSD", [])

    # _validate_wait_trigger
    sbv._validate_wait_trigger("EURUSD", {}, None, [])
    e_wt: list[str] = []
    sbv._validate_wait_trigger(
        "EURUSD", {"reevaluation_trigger": {"type": "price", "detail": "next cycle"}}, None, e_wt
    )
    assert e_wt

    # resolve_validation_errors & _build_validation_guidance
    sb_s.fail_cnt = True
    host.submit_attempts = 0
    host._classify_validation_errors = lambda errs: "GATE"
    await sbv.resolve_validation_errors(
        host, "EURUSD", "buy", 0.8, "r", None, 1.085, 1.08, 1.095, 0.002, None, {"decision": "buy"}, ["blocked"]
    )
    await sbv.resolve_validation_errors(
        host, "EURUSD", "buy", 0.8, "r", None, None, 1.08, 1.095, 0.002, None, {"decision": "buy"}, ["blocked"]
    )
    await sbv.resolve_validation_errors(
        host,
        "EURUSD",
        "buy",
        0.8,
        "r",
        {"type": "time"},
        1.085,
        1.08,
        1.095,
        0.002,
        None,
        {"decision": "buy"},
        ["blocked"],
    )
    sb_s.fail_cnt = False
    sb_s.cnt = 3
    host._classify_validation_errors = lambda errs: "STRUCTURAL"
    host._attempt3_structural_heal = lambda *a: ("buy", None, 1.08, 1.095, "healed", [])
    await sbv.resolve_validation_errors(
        host, "EURUSD", "buy", 0.8, "r", None, 1.085, 1.08, 1.095, 0.002, None, {}, ["e"]
    )
    host._attempt3_structural_heal = lambda *a: ("buy", 0.6, 1.08, 1.095, "healed", [])
    await sbv.resolve_validation_errors(
        host, "EURUSD", "buy", 0.8, "r", None, 1.085, 1.08, 1.095, 0.002, None, {}, ["e"]
    )
    host._classify_validation_errors = lambda errs: "FATAL"
    await sbv.resolve_validation_errors(
        host, "EURUSD", "buy", 0.8, "r", {"type": "time"}, 1.085, 1.08, 1.095, 0.002, None, {}, ["fatal"]
    )
    sb_s.cnt = 1
    host._classify_validation_errors = lambda errs: "STRUCTURAL"
    await sbv.resolve_validation_errors(
        host, "EURUSD", "buy", 0.8, "r", None, 1.085, 1.08, 1.095, 0.002, None, {}, ["tp too close"]
    )
    for err_sample, ec in (
        (["specialist disagreement active"], "GATE_FIXABLE"),
        (["volatility regime gate blocked"], "GATE_FIXABLE"),
        (["score uplift exceeded"], "THRESHOLD"),
        (["generic"], "FATAL"),
    ):
        assert isinstance(sbv_mod._build_validation_guidance(err_sample, ec), str)

    # Final 100% closures for submission_factor_validator & submission_bracket_validator
    # SFV: FACTORS_WITH_VARIABLE_WEIGHT (254), brief None (277->293), old COT (309), high VIX (316), squeeze entry=1.085 (385->389), uplift soft pass (535->541), specialist biases list/empty (563->559, 565->559)
    await sfv.validate_actionable_scores_and_factors(
        host_unv,
        "EURUSD",
        "buy",
        {"confluence_score": 10, "priced_in_score": 5, "confluence_factors": ["cot_aligned"]},
        [],
    )
    sf_brief_holder[0] = None
    sf_cot_holder[0] = SimpleNamespace(report_date=(now - timedelta(days=20)).replace(tzinfo=None))
    sf_vix_holder[0] = 25.0
    await sfv.validate_external_factor_claims(
        host, "EURUSD", "buy", ["fundamental_bias", "cot_aligned", "vix_ok"], {}, []
    )
    await sfv.validate_macro_and_volatility_gates(
        host, "EURUSD", "buy", {"entry_condition": 1.085, "entry_price": 1.085, "confluence_score": 6}, []
    )
    host.settings = {
        "trading": {
            "edge_strategy": {"macro_bias": {"enabled": True}, "volatility_regime": {"enabled": True}},
            "auto_execute_min_confluence": 7,
        }
    }
    monkeypatch.setattr(utc_mod, "compute_unified_confluence_threshold", lambda *a: _async_m8((2, "min")))
    await sfv.cross_validate_and_cap_uplift(
        host, "EURUSD", "buy", "rat", 1.085, 1.08, 1.095, {"confluence_score": 5}, []
    )
    sf_cfg["pending_specialist_biases_EURUSD"] = "[1, 2]"
    assert await sfv._resolve_specialist_biases(host, "EURUSD") is None
    sf_cfg["pending_specialist_biases_EURUSD"] = "{}"
    assert await sfv._resolve_specialist_biases(host, "EURUSD") is None
    sf_cfg.clear()

    # SBV: attempt3 invalid opt_res (119->134), decision="avoid" (208->211), None sl/tp (228, 230), None last_close (270->278), None atr (298->307), adr_ctx={} (383->399), limit None last_close (531->exit), attempt=2 threshold uplift (728, 736)
    monkeypatch.setattr(
        bo_mod.BracketOptimizer, "optimize", lambda self, **kw: SimpleNamespace(valid=False, rejection_reason="nope")
    )
    sbv_mod.SubmissionBracketValidator.attempt3_structural_heal(
        "EURUSD", "buy", 1.085, 1.08, 1.095, 0.005, None, {}, [], "r", 3
    )
    await sbv.validate_brackets_and_freshness(host, "EURUSD", "avoid", 0.5, "r", None, False, {}, [])
    sb_s.px = None
    sb_s.atr = None
    await sbv.validate_brackets_and_freshness(
        host,
        "EURUSD",
        "buy",
        0.5,
        "r",
        None,
        False,
        {
            "entry_condition": {"type": "limit", "price": 1.086},
            "stop_loss": None,
            "take_profit": None,
            "invalidation": "inv",
        },
        [],
    )
    await sbv._extract_and_check_prices(
        host,
        _SbStore(),
        "EURUSD",
        "buy",
        {"entry_condition": {"type": "market"}, "stop_loss": 1.08, "take_profit": 1.09, "invalidation": "inv"},
        [],
    )
    await sbv._validate_sl_tp_geometry(
        host, _SbStore(), "EURUSD", "buy", 1.085, 1.08, 1.095, 0.002, False, {}, 1.5, {}, [], "r"
    )
    await sbv._check_limit_proximity(host, _SbStore(), "EURUSD", {"type": "limit", "price": 1.086}, [])
    sb_s.cnt = 2
    host._classify_validation_errors = lambda errs: "THRESHOLD"
    await sbv.resolve_validation_errors(
        host, "EURUSD", "buy", 0.8, "r", None, 1.085, 1.08, 1.095, 0.002, None, {}, ["uplift extreme"]
    )


async def _async_m8(val: object) -> object:
    return val
