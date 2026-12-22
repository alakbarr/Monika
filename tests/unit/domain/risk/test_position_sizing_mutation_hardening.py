# ==============================================================================
# File: tests/unit/domain/risk/test_position_sizing_mutation_hardening.py
# Description: Outcome-asserting mutation hardening tests for PositionSizer
# ==============================================================================

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from monika.domain.risk.position_sizing import (
    InstrumentSpec,
    PositionSizer,
    SizingResult,
    calculate_lot_size,
)


def _eurusd_spec(*, max_lot: float = 50.0, min_lot: float = 0.01) -> InstrumentSpec:
    return InstrumentSpec(
        symbol="EURUSD",
        pip_size=0.0001,
        pip_value_usd=10.0,
        contract_size=100000.0,
        min_lot=min_lot,
        max_lot=max_lot,
        lot_step=0.01,
    )


def _make_valid_sizing(symbol: str = "EURUSD", *, rr_ratio: float | None = 2.0, is_valid: bool = True) -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.2,
        recommended_lots=0.2,
        rr_ratio=rr_ratio,
        is_valid=is_valid,
        rejection_reasons=[] if is_valid else ["bad_sl"],
    )


def test_sizing_result_summary_and_sizer_init_helpers() -> None:
    """Cover SizingResult.summary, PositionSizer init/config/cache/invalid helpers."""
    s_ok = _make_valid_sizing(rr_ratio=2.5, is_valid=True)
    assert s_ok.summary() == "EURUSD BUY | Lots=0.2 | Risk=$100.00 (1.0%) | SL=50.0pips | RR=1:2.50 | OK"
    s_bad = _make_valid_sizing(rr_ratio=None, is_valid=False)
    assert s_bad.summary() == "EURUSD BUY | Lots=0.2 | Risk=$100.00 (1.0%) | SL=50.0pips | RR=1:N/A | REJECTED(bad_sl)"

    # Top-level risk section fallback + explicit risk_cfg/client/settings kwargs
    mt5_sentinel = object()
    sizer_top = PositionSizer(
        settings={"risk": {"risk_percent_per_trade": 1.75, "min_rr_ratio": 2.2}},
        client=mt5_sentinel,
    )
    assert sizer_top.risk_percent == 1.75
    assert sizer_top.min_rr == 2.2
    assert sizer_top._mt5 is mt5_sentinel
    assert sizer_top._risk_cfg() == {"risk_percent_per_trade": 1.75, "min_rr_ratio": 2.2}
    assert sizer_top._current_risk_percent() == 1.75

    sizer_kw = PositionSizer(risk_cfg={"risk_percent_per_trade": 0.8, "min_rr_ratio": 1.8})
    assert sizer_kw._explicit_risk_cfg == {"risk_percent_per_trade": 0.8, "min_rr_ratio": 1.8}
    assert sizer_kw.risk_percent == 0.8
    assert sizer_kw.min_rr == 1.8

    # _resolve_max_risk_cap boundaries
    assert PositionSizer._resolve_max_risk_cap({}) == 1000.0
    bad_cfg: Any = "not_dict"
    assert PositionSizer._resolve_max_risk_cap(bad_cfg) == 1000.0
    assert math.isinf(PositionSizer._resolve_max_risk_cap({"max_risk_amount_usd": None}))
    assert math.isinf(PositionSizer._resolve_max_risk_cap({"max_risk_amount_usd": 0.0}))
    assert math.isinf(PositionSizer._resolve_max_risk_cap({"max_risk_amount_usd": -5.0}))
    assert PositionSizer._resolve_max_risk_cap({"max_risk_amount_usd": 250.0}) == 250.0
    assert math.isnan(PositionSizer._resolve_max_risk_cap({"max_risk_amount_usd": float("inf")}))
    assert math.isnan(PositionSizer._resolve_max_risk_cap({"max_risk_amount_usd": True}))

    # update_settings ignores non-dict and clears _explicit_risk_cfg on dict
    non_dict: Any = "bad"
    sizer_kw.update_settings(non_dict)
    assert sizer_kw._explicit_risk_cfg is not None
    new_cfg = {"trading": {"risk": {"risk_percent_per_trade": 2.1, "min_rr_ratio": 3.0}}}
    sizer_kw.update_settings(new_cfg)
    assert sizer_kw.settings is new_cfg
    assert sizer_kw._explicit_risk_cfg is None
    assert sizer_kw.risk_percent == 2.1
    assert sizer_kw.min_rr == 3.0

    # update_usdjpy_cache stores exact keys
    PositionSizer.update_usdjpy_cache(154.25)
    assert PositionSizer._usdjpy_rate_cache["rate"] == 154.25
    assert isinstance(PositionSizer._usdjpy_rate_cache["ts"], datetime)

    # _invalid preserves every single field
    inv = PositionSizer._invalid("GBPUSD", "sell", 1.25, 1.26, 1.23, 5000.0, 1.2, ["err1"])
    assert inv.symbol == "GBPUSD"
    assert inv.direction == "sell"
    assert inv.entry_price == 1.25
    assert inv.stop_loss == 1.26
    assert inv.take_profit == 1.23
    assert inv.account_equity == 5000.0
    assert inv.risk_percent == 1.2
    assert inv.is_valid is False
    assert inv.rejection_reasons == ["err1"]


async def test_position_sizer_delegations_forward_all_args() -> None:
    """Verify helper delegates forward every arg and default faithfully."""
    settings = {"trading": {"risk": {"risk_percent_per_trade": 1.0}}}
    sizer = PositionSizer(settings=settings, mt5_client=object())
    sess = object()
    ts = datetime(2026, 6, 15, 9, 0, tzinfo=UTC)
    rcfg = {"risk_percent_per_trade": 1.0}

    with patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.0, 2.0)) as m_b:
        assert sizer._resolve_bounded_risk_percent(
            1.0, rcfg, "EURUSD", signal_mult=0.8, slot_decay_mult=0.5, strategy_id="st1"
        ) == (1.0, 2.0)
    m_b.assert_called_once_with(
        sizer, 1.0, rcfg, "EURUSD", signal_mult=0.8, slot_decay_mult=0.5, enforce_ceiling=False, strategy_id="st1"
    )

    with patch("monika.domain.risk.position_sizing.resolve_ai_risk_multiplier", return_value=0.7) as m_ai:
        assert sizer._resolve_ai_risk_multiplier(risk_cfg=rcfg, source_strategy_id="ai1", decision_source="ai") == 0.7
    m_ai.assert_called_once_with(
        settings, risk_cfg=rcfg, is_ai_discretionary=False, source_strategy_id="ai1", decision_source="ai"
    )

    with patch(
        "monika.domain.risk.position_sizing.get_regime_size_multiplier", new_callable=AsyncMock, return_value=0.6
    ) as m_reg:
        assert await sizer._get_regime_size_multiplier(sess, "EURUSD", as_of=ts, override_mult=0.9) == 0.6
    m_reg.assert_awaited_once_with(sess, "EURUSD", settings, as_of=ts, override_mult=0.9)

    with patch(
        "monika.domain.risk.position_sizing.resolve_instrument_spec_dynamic",
        new_callable=AsyncMock,
        return_value=_eurusd_spec(),
    ) as m_spec:
        await sizer._get_instrument_spec_dynamic(sess, "EURUSD", as_of=ts)
    m_spec.assert_awaited_once_with(sizer._mt5, sess, "EURUSD", as_of=ts, require_live_spec=False)


async def test_calculate_with_session_validation_live_info_and_margin(caplog: Any) -> None:
    """Exercise bool/NaN/zero/cent boundaries, live account info, AI council, CPPI, and calc_margin."""
    spec = _eurusd_spec()
    settings = {
        "paper_trading": {"enabled": False},
        "trading": {
            "risk": {
                "risk_percent_per_trade": 1.0,
                "is_cent_account": False,
                "ai_council_risk_percent_per_trade": 0.5,
                "ai_council_use_judge_tier_sizing": True,
            }
        },
    }
    sizer = PositionSizer(settings=settings)
    sess = object()
    ts = datetime(2026, 7, 1, 10, 0, tzinfo=UTC)

    # Invalid direction with bool entry/sl/tp and non-finite equity
    bool_val: Any = True
    bad_dir_res = await sizer.calculate_with_session(
        sess,
        "EURUSD",
        "sideways",
        bool_val,
        stop_loss=bool_val,
        take_profit=bool_val,
        account_equity=float("nan"),
    )
    assert bad_dir_res.is_valid is False
    assert bad_dir_res.entry_price == 0.0
    assert bad_dir_res.stop_loss == 0.0
    assert math.isnan(bad_dir_res.take_profit or 0.0)
    assert bad_dir_res.account_equity == 0.0
    assert bad_dir_res.risk_percent == 1.0
    assert bad_dir_res.rejection_reasons == ["Invalid trade direction 'sideways' (fail-closed)"]

    # Explicit zero/negative/bool/unparseable account_equity fails closed with exact reason
    for bad_eq in (0.0, -10.0, True, "bad_eq"):
        res_eq = await sizer.calculate_with_session(
            sess, "EURUSD", "buy", 1.1, stop_loss=1.09, take_profit=1.12, account_equity=bad_eq
        )
        assert res_eq.is_valid is False
        assert res_eq.rejection_reasons == [
            "Account equity is zero, negative, or non-finite (blown account protection)"
        ]

    # Live account_info dict with is_cent_account + margin + zero equity rejection
    res_live_zero = await sizer.calculate_with_session(
        sess,
        "EURUSD",
        "buy",
        1.1,
        stop_loss=1.09,
        account_equity=None,
        account_info={"is_cent_account": True, "normalized_equity": 0.0, "margin": 500.0},
    )
    assert res_live_zero.is_valid is False
    assert res_live_zero.rejection_reasons == [
        "Live account equity is zero, negative, or non-finite (blown account protection)"
    ]

    # Live unavailable equity fails closed (not paper, not backtest)
    res_unavail = await sizer.calculate_with_session(
        sess, "EURUSD", "buy", 1.1, stop_loss=1.09, account_equity=None, is_paper=False
    )
    assert res_unavail.is_valid is False
    assert res_unavail.account_equity == 0.0
    assert res_unavail.rejection_reasons == ["Live account equity unavailable from broker (fail-closed)"]

    # mt5_client.get_account_info error logs debug and fails closed
    failing_mt5 = SimpleNamespace(get_account_info=AsyncMock(side_effect=RuntimeError("broker_down")))
    sizer_mt5 = PositionSizer(settings=settings, mt5_client=failing_mt5)
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="monika.domain.risk.position_sizing"):
        await sizer_mt5.calculate_with_session(sess, "EURUSD", "buy", 1.1, stop_loss=1.09, account_equity=None)
    assert any("Failed to fetch live account info for sizing: broker_down" in r.message for r in caplog.records)

    # Full live path: cent equity boundary (1000 vs 1001), AI council + judge tier, ai_mult < 1, CPPI, VIX3M, calc_margin
    captured_core: list[dict[str, Any]] = []

    def _rec_core(**kw: Any) -> SizingResult:
        captured_core.append(kw)
        return _make_valid_sizing(symbol=kw["symbol"])

    margin_mt5 = SimpleNamespace(
        get_account_info=AsyncMock(
            return_value={"is_cent_account": True, "normalized_equity": 1000.0, "margin": 200.0}
        ),
        calc_margin=AsyncMock(return_value={"required_margin_usd": 0.0}),
    )
    sizer_full = PositionSizer(settings=settings, mt5_client=margin_mt5)
    with (
        patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.2, 2.0)) as m_bound,
        patch("monika.domain.risk.position_sizing.resolve_ai_risk_multiplier", return_value=0.5) as m_ai,
        patch(
            "monika.domain.risk.position_sizing.resolve_session_risk_and_cppi",
            new_callable=AsyncMock,
            return_value=(0.6, 1.0, True, 0.8, {"cppi": 1}),
        ) as m_cppi,
        patch(
            "monika.domain.risk.position_sizing.resolve_instrument_spec_dynamic",
            new_callable=AsyncMock,
            return_value=spec,
        ) as m_spec,
        patch(
            "monika.domain.risk.position_sizing.calculate_core_sizing",
            side_effect=lambda _s, _cls, **kw: _rec_core(**kw),
        ),
    ):
        res_full = await sizer_full.calculate_with_session(
            sess,
            "EURUSD",
            "buy",
            1.1,
            stop_loss=1.09,
            take_profit=1.12,
            account_equity=None,
            source_strategy_id="macro_regime_council",
            decision_source="macro_regime_council",
            judge_tier_multiplier=1.5,
            deterministic_quant=True,
            enforce_risk_ceiling=True,
            signal_risk_multiplier=1.1,
            slot_decay_multiplier=0.9,
            is_ai_discretionary=True,
            cppi_multiplier=0.75,
            vix3m_level=22.0,
            vix3m_trading_days_age=2,
            as_of=ts,
        )
    assert res_full.is_valid is True
    # normalized_equity=1000.0 must NOT be divided by 100 (boundary is > 1000)
    assert captured_core[0]["account_equity"] == 1000.0
    assert captured_core[0]["live_used_margin"] == 2.0
    assert captured_core[0]["is_backtest_run"] is True
    assert captured_core[0]["streak_scale_mult"] == 0.8
    assert captured_core[0]["emit_log"] is False
    assert captured_core[1]["emit_log"] is True
    assert captured_core[1]["mt5_margin_usd"] == 0.0
    margin_mt5.calc_margin.assert_awaited_once_with("EURUSD", 0.2, "buy", 1.1)
    assert m_bound.call_args.args[0] is sizer_full
    assert m_bound.call_args.args[1] == pytest.approx(0.75)  # 0.5 * 1.5
    assert m_bound.call_args.kwargs["signal_mult"] == 1.1
    assert m_bound.call_args.kwargs["slot_decay_mult"] == 0.9
    assert m_bound.call_args.kwargs["enforce_ceiling"] is True
    assert m_bound.call_args.kwargs["strategy_id"] == "macro_regime_council"
    assert m_ai.call_args.kwargs["is_ai_discretionary"] is True
    assert m_ai.call_args.kwargs["source_strategy_id"] == "macro_regime_council"
    assert m_ai.call_args.kwargs["decision_source"] == "macro_regime_council"
    # risk_pct=1.2*0.5=0.6, risk_ceiling=2.0*0.5=1.0
    assert m_cppi.call_args.kwargs["risk_pct"] == pytest.approx(0.6)
    assert m_cppi.call_args.kwargs["risk_ceiling"] == pytest.approx(1.0)
    assert m_cppi.call_args.kwargs["cppi_multiplier_override"] == pytest.approx(0.75)
    assert m_cppi.call_args.kwargs["vix3m_level"] == 22.0
    assert m_cppi.call_args.kwargs["vix3m_trading_days_age"] == 2
    assert m_cppi.call_args.kwargs["entry_price"] == 1.1
    assert m_cppi.call_args.kwargs["as_of"] == ts
    assert m_spec.call_args.kwargs["as_of"] == ts

    # Missing spec returns exact unavailable message
    with (
        patch(
            "monika.domain.risk.position_sizing.resolve_session_risk_and_cppi",
            new_callable=AsyncMock,
            return_value=(1.0, None, False, 1.0, {}),
        ),
        patch(
            "monika.domain.risk.position_sizing.resolve_instrument_spec_dynamic",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        res_nospec = await sizer_full.calculate_with_session(
            sess, "EURUSD", "buy", 1.1, stop_loss=1.09, account_equity=10000.0
        )
    assert res_nospec.rejection_reasons == ["Instrument specifications unavailable for EURUSD"]


def test_calculate_sync_warnings_cent_ai_vix_and_ceiling(caplog: Any) -> None:
    """Exercise sync calculate() log warnings, cent boundary, bool inputs, AI council, VIX, and ceiling."""
    spec = _eurusd_spec()
    settings = {
        "trading": {
            "risk": {
                "risk_percent_per_trade": 1.0,
                "is_cent_account": True,
                "ai_council_risk_percent_per_trade": 0.4,
                "ai_council_use_judge_tier_sizing": True,
            }
        }
    }
    sizer = PositionSizer(settings=settings)
    captured: list[dict[str, Any]] = []

    def _rec_core(_s: Any, _cls: Any, **kw: Any) -> SizingResult:
        captured.append(kw)
        return _make_valid_sizing(symbol=kw["symbol"])

    caplog.clear()
    with (
        caplog.at_level(logging.DEBUG, logger="monika.domain.risk.position_sizing"),
        patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.5, 2.0)) as m_b,
        patch("monika.domain.risk.position_sizing.resolve_ai_risk_multiplier", return_value=0.5),
        patch("monika.domain.risk.position_sizing.apply_vix_multiplier", return_value=1.2) as m_vix,
        patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=spec),
        patch("monika.domain.risk.position_sizing.calculate_core_sizing", side_effect=_rec_core),
    ):
        sizer.calculate(
            "EURUSD",
            "buy",
            1.1,
            1.09,
            None,
            1000.0,
            is_backtest=True,
            source_strategy_id="macro_regime_council",
            decision_source="macro_regime_council",
            judge_tier_multiplier=2.0,
            signal_risk_multiplier=1.2,
            slot_decay_multiplier=0.8,
            enforce_risk_ceiling=True,
            is_ai_discretionary=True,
        )
        bool_arg: Any = True
        sizer.calculate("EURUSD", "buy", bool_arg, bool_arg, bool_arg, 2000.0, is_backtest=False)

    assert any(
        "calculate() (sync) called in backtest/offline mode" in r.message
        and "ADX regime multiplier NOT applied" in r.message
        and "VIX defensive default, TimesFM, EVT, streak, churn, dynamic DB pip value skipped)." in r.message
        for r in caplog.records
    )
    assert any(
        "calculate() (sync) called outside backtest mode" in r.message
        and "Use calculate_with_session() for production trading." in r.message
        for r in caplog.records
    )
    assert m_b.call_args_list[0].args[0] is sizer
    assert m_b.call_args_list[0].args[1] == pytest.approx(0.8)  # 0.4 * 2.0
    assert m_b.call_args_list[0].kwargs["signal_mult"] == 1.2
    assert m_b.call_args_list[0].kwargs["slot_decay_mult"] == 0.8
    assert m_b.call_args_list[0].kwargs["enforce_ceiling"] is True
    assert m_vix.call_args_list[0].kwargs["default_defensive"] is False
    # equity=1000.0 NOT divided; equity=2000.0 divided to 20.0
    assert captured[0]["account_equity"] == 1000.0
    assert captured[0]["risk_pct"] == pytest.approx(1.0)  # ceiling 2.0 * 0.5 = 1.0 clamps vix 1.2 -> 1.0
    assert captured[0]["is_cent"] is True
    assert captured[0]["is_backtest_run"] is True
    assert captured[0]["emit_log"] is True
    assert captured[1]["account_equity"] == 20.0
    assert captured[1]["entry_price"] == 0.0
    assert captured[1]["stop_loss"] == 0.0
    assert math.isnan(captured[1]["take_profit"])
    assert captured[1]["is_backtest_run"] is False

    # Missing spec returns exact reason
    with patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=None):
        no_spec = sizer.calculate("EURUSD", "buy", 1.1, 1.09, 1.12, 10000.0, is_backtest=True)
    assert no_spec.rejection_reasons == ["Instrument specifications unavailable for EURUSD"]


def test_calculate_by_atr_boundaries_and_caps(caplog: Any) -> None:
    """Exercise calculate_by_atr defaults, max_lot_per_symbol vs max_lot_size, zero/min lot rejection."""
    sizer = PositionSizer(
        settings={"trading": {"risk": {"risk_percent_per_trade": 1.0, "max_lot_per_symbol": 0.5, "max_lot_size": 5.0}}}
    )
    spec = _eurusd_spec(max_lot=0.4, min_lot=0.05)
    with patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=spec):
        assert sizer.calculate_by_atr("EURUSD", 10000.0, 0.001, risk_percent=None) == 0.4
        assert sizer.calculate_by_atr("EURUSD", 10000.0, 0.0) == 0.0
        assert sizer.calculate_by_atr("EURUSD", 0.0, 0.001) == 0.0
        assert sizer.calculate_by_atr("EURUSD", 10000.0, 0.001, atr_multiplier=0.0) == 0.0
        # Test exact min_lot boundary (risk_usd=100, sl=0.002 -> lots=0.5 capped to 0.4; huge ATR -> below min_lot)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="monika.domain.risk.position_sizing"):
            assert sizer.calculate_by_atr("EURUSD", 1000.0, 0.5, risk_percent=1.0, atr_multiplier=2.0) == 0.0
        assert any("ATR calculated lot size 0.0 is below minimum 0.05" in r.message for r in caplog.records)

    # Fallback to max_lot_size when max_lot_per_symbol absent
    sizer2 = PositionSizer(settings={"trading": {"risk": {"risk_percent_per_trade": 1.0, "max_lot_size": 0.25}}})
    with patch(
        "monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=_eurusd_spec(max_lot=10.0)
    ):
        assert sizer2.calculate_by_atr("EURUSD", 100000.0, 0.001) == 0.25

    # Exact default atr_multiplier=1.5 check: risk=100, atr=0.001 -> sl=0.0015 -> $150/lot -> 0.66 lots
    sizer3 = PositionSizer(settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}})
    with patch(
        "monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=_eurusd_spec(max_lot=10.0)
    ):
        assert sizer3.calculate_by_atr("EURUSD", 10000.0, 0.001) == 0.66


async def test_calculate_lot_size_atr_direction_inference_and_forwarding() -> None:
    """Exercise calculate_lot_size ATR validation, direction inference, default broker client, and forwarding."""
    sizer = PositionSizer(settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}})

    # Invalid ATR values fail closed
    for bad_atr in (0.0, -1.0, float("nan"), "bad"):
        res = await calculate_lot_size("EURUSD", 1.1, 1.09, avg_atr=bad_atr, position_sizer=sizer)
        assert res["is_valid"] is False
        assert res["symbol"] == "EURUSD"

    # Ambiguous equal entry/sl with direction=None fails closed
    res_amb = await calculate_lot_size("EURUSD", 1.1, 1.1, direction=None, position_sizer=sizer)
    assert res_amb["is_valid"] is False
    assert "Invalid or ambiguous direction" in res_amb["rejection_reasons"][0]

    # Non-finite entry/sl with direction=None produces 0.0 in _invalid
    captured_inv: list[SizingResult] = []
    with patch(
        "monika.domain.risk.position_sizing.sizing_result_to_dict",
        side_effect=lambda r: (captured_inv.append(r), {"is_valid": r.is_valid})[1],
    ):
        await calculate_lot_size("EURUSD", float("nan"), 1.09, direction=None, position_sizer=sizer)
        await calculate_lot_size("EURUSD", 1.10, float("inf"), direction=None, position_sizer=sizer)
    assert captured_inv[0].entry_price == 0.0
    assert captured_inv[0].stop_loss == 1.09
    assert captured_inv[1].entry_price == 1.10
    assert captured_inv[1].stop_loss == 0.0

    # Infer buy when sl < entry and sell when sl > entry, plus default risk_pct=1.0 and avg_atr forwarding
    captured: list[dict[str, Any]] = []

    async def _rec_calc(**kw: Any) -> SizingResult:
        captured.append(kw)
        return _make_valid_sizing(symbol=kw["symbol"])

    sentinel_mt5 = object()
    with (
        patch("monika.domain.ports.get_default_broker_client", return_value=sentinel_mt5) as m_bc,
        patch.object(PositionSizer, "calculate_with_session", side_effect=_rec_calc),
    ):
        await calculate_lot_size(
            "EURUSD",
            1.1000,
            1.0950,
            direction=None,
            atr=0.0012,
            session="sess1",
            settings={"paper_trading": {"enabled": True}},
            account_equity=8000.0,
        )
        await calculate_lot_size(
            "EURUSD",
            1.1000,
            1.1050,
            direction=None,
            avg_atr=0.0015,
            position_sizer=sizer,
        )
    m_bc.assert_called_once_with({"paper_trading": {"enabled": True}})
    assert captured[0]["direction"] == "buy"
    assert captured[0]["risk_percent_override"] == 1.0
    assert captured[0]["avg_atr"] == 0.0012
    assert captured[0]["session"] == "sess1"
    assert captured[0]["account_equity"] == 8000.0
    assert captured[1]["direction"] == "sell"
    assert captured[1]["avg_atr"] == 0.0015


async def test_position_sizer_additional_boundaries_non_cent_and_defaults() -> None:
    """Cover non-cent margin/equity, council defaults (0.40, judge tier True), jt_mult=0, and negative calc_margin."""
    spec = _eurusd_spec()
    settings = {"paper_trading": {"enabled": False}, "trading": {"risk": {"risk_percent_per_trade": 1.0}}}
    mt5 = SimpleNamespace(calc_margin=AsyncMock(return_value={"required_margin_usd": -1.0}))
    sizer = PositionSizer(settings=settings, mt5_client=mt5)
    captured_core: list[dict[str, Any]] = []

    def _rec_core(_s: Any, _cls: Any, **kw: Any) -> SizingResult:
        captured_core.append(kw)
        return _make_valid_sizing(symbol=kw["symbol"])

    with (
        patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.0, 2.0)) as m_b,
        patch(
            "monika.domain.risk.position_sizing.resolve_session_risk_and_cppi",
            new_callable=AsyncMock,
            return_value=(1.0, 2.0, False, 1.0, {}),
        ),
        patch(
            "monika.domain.risk.position_sizing.resolve_instrument_spec_dynamic",
            new_callable=AsyncMock,
            return_value=spec,
        ),
        patch("monika.domain.risk.position_sizing.calculate_core_sizing", side_effect=_rec_core),
    ):
        await sizer.calculate_with_session(
            object(),
            "EURUSD",
            "buy",
            1.1,
            stop_loss=1.09,
            account_equity=None,
            account_info={"equity": 5000.0, "margin": 123.0},
            source_strategy_id="macro_regime_council",
            judge_tier_multiplier=0.0,
            strategy_id="strat_fb",
        )
    assert captured_core[0]["account_equity"] == 5000.0
    assert captured_core[0]["live_used_margin"] == 123.0
    assert captured_core[1]["mt5_margin_usd"] is None
    # Default ai_council_risk_percent_per_trade=0.40, jt_mult=0.0 must NOT zero out risk
    assert m_b.call_args.args[1] == pytest.approx(0.40)

    # strategy_id fallback when source_strategy_id absent + sync default 0.40 and jt_mult=0.0
    with (
        patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.0, 2.0)) as m_bs,
        patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=spec),
        patch("monika.domain.risk.position_sizing.calculate_core_sizing", side_effect=_rec_core),
    ):
        sizer.calculate(
            "EURUSD",
            "buy",
            1.1,
            1.09,
            1.12,
            5000.0,
            is_backtest=True,
            decision_source="macro_regime_council",
            judge_tier_multiplier=0.0,
            strategy_id="strat_fb",
        )
    assert m_bs.call_args.args[1] == pytest.approx(0.40)
    assert m_bs.call_args.kwargs["strategy_id"] == "strat_fb"

    # Judge tier default True applies when ai_council_use_judge_tier_sizing absent
    with (
        patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.0, 2.0)) as m_bj,
        patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=spec),
        patch("monika.domain.risk.position_sizing.calculate_core_sizing", side_effect=_rec_core),
    ):
        sizer.calculate(
            "EURUSD",
            "buy",
            1.1,
            1.09,
            1.12,
            5000.0,
            is_backtest=True,
            decision_source="macro_regime_council",
            judge_tier_multiplier=1.5,
        )
    assert m_bj.call_args.args[1] == pytest.approx(0.60)


async def test_position_sizer_deep_mutation_sweep(caplog: Any) -> None:
    """Kill remaining PositionSizer summary, init, invalid, sync, async, ATR, and helper mutants."""
    # Multi-reason summary separator, default init risk_percent=1.0, trading.risk precedence, UTC tz
    multi_bad = _make_valid_sizing(rr_ratio=None, is_valid=False)
    multi_bad.rejection_reasons = ["r1", "r2"]
    assert "REJECTED(r1, r2)" in multi_bad.summary()

    s_empty = PositionSizer()
    assert s_empty.risk_percent == 1.0
    assert s_empty._current_risk_percent() == 1.0
    s_nested = PositionSizer(settings={"trading": {"risk": {"risk_percent_per_trade": 1.4}}})
    assert s_nested.risk_percent == 1.4
    assert s_nested._current_risk_percent() == 1.4
    assert PositionSizer._resolve_max_risk_cap({"max_risk_amount_usd": 1.0}) == 1.0
    PositionSizer.update_usdjpy_cache(150.0)
    assert PositionSizer._usdjpy_rate_cache["ts"].tzinfo is UTC

    inv = PositionSizer._invalid("EURUSD", "buy", 1.1, 1.09, 1.12, 1000.0, 1.0, ["x"])
    assert (
        inv.risk_amount_usd,
        inv.sl_distance_price,
        inv.sl_distance_pips,
        inv.pip_value_per_lot,
        inv.raw_lots,
        inv.recommended_lots,
        inv.rr_ratio,
    ) == (0, 0, 0, 0, 0, 0, None)

    spec = _eurusd_spec(max_lot=10.0, min_lot=0.05)

    # calculate_with_session: parse errors, eq=1.0 boundary, normalize_cent=False, cent eq=1001, skip_live_eq, calc_margin guards
    cfg_paper = {
        "paper_trading": {"enabled": True},
        "trading": {"risk": {"is_cent_account": True, "risk_percent_per_trade": 1.0}},
    }
    mt5_skip = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 9999.0}),
        calc_margin=AsyncMock(return_value={"required_margin_usd": None}),
    )
    sp = PositionSizer(settings=cfg_paper, mt5_client=mt5_skip)

    bad_entry: Any = "not_num"
    bad_sl: Any = "not_num"
    bad_tp: Any = "not_num"
    r_parse = await sp.calculate_with_session(
        object(), "EURUSD", "INVALID", bad_entry, stop_loss=bad_sl, take_profit=bad_tp, account_equity="bad"
    )
    assert r_parse.entry_price == 0.0
    assert r_parse.stop_loss == 0.0
    assert math.isnan(r_parse.take_profit or 0.0)
    assert r_parse.account_equity == 0.0

    r_none_sl = await sp.calculate_with_session(object(), "EURUSD", "INVALID", 1.1, stop_loss=None, account_equity=1.0)
    assert r_none_sl.stop_loss == 0.0
    assert r_none_sl.account_equity == 1.0

    captured: list[dict[str, Any]] = []

    def _rec_core(_s: Any, _cls: Any, **kw: Any) -> SizingResult:
        captured.append(kw)
        return _make_valid_sizing(symbol=kw["symbol"], is_valid=kw.get("is_valid_flag", True))

    with (
        patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.0, 2.0)) as m_b,
        patch("monika.domain.risk.position_sizing.resolve_ai_risk_multiplier", return_value=1.0) as m_ai,
        patch(
            "monika.domain.risk.position_sizing.resolve_session_risk_and_cppi",
            new_callable=AsyncMock,
            return_value=(1.0, 2.0, False, 1.0, {}),
        ),
        patch(
            "monika.domain.risk.position_sizing.resolve_instrument_spec_dynamic",
            new_callable=AsyncMock,
            return_value=spec,
        ),
        patch("monika.domain.risk.position_sizing.calculate_core_sizing", side_effect=_rec_core),
    ):
        await sp.calculate_with_session(
            object(), "EURUSD", "buy", 1.1, stop_loss=1.09, account_equity=2000.0, normalize_cent=False
        )
        await sp.calculate_with_session(object(), "EURUSD", "buy", 1.1, stop_loss=1.09, account_equity=1001.0)
        mt5_skip.get_account_info.assert_not_awaited()
        await sp.calculate_with_session(
            object(), "EURUSD", "buy", 1.1, stop_loss=1.09, account_equity=1.0, is_paper=False
        )
        await sp.calculate_with_session(
            object(),
            "EURUSD",
            "buy",
            1.1,
            stop_loss=1.09,
            account_equity=None,
            account_info={"normalized_equity": 1.0},
            is_paper=False,
        )
    assert captured[0]["account_equity"] == 2000.0
    assert captured[1]["mt5_margin_usd"] is None
    assert captured[2]["account_equity"] == pytest.approx(10.01)
    assert captured[4]["account_equity"] == 1.0
    assert captured[6]["account_equity"] == 1.0
    assert m_b.call_args.kwargs["enforce_ceiling"] is False
    assert m_ai.call_args.kwargs["is_ai_discretionary"] is False
    assert m_ai.call_args.kwargs["source_strategy_id"] is None
    assert m_ai.call_args.kwargs["decision_source"] is None

    # prelim invalid -> calc_margin NOT awaited
    mt5_no_cm = SimpleNamespace(calc_margin=AsyncMock(return_value={"required_margin_usd": 50.0}))
    sp_inv = PositionSizer(settings=cfg_paper, mt5_client=mt5_no_cm)
    with (
        patch(
            "monika.domain.risk.position_sizing.resolve_session_risk_and_cppi",
            new_callable=AsyncMock,
            return_value=(1.0, None, False, 1.0, {}),
        ),
        patch(
            "monika.domain.risk.position_sizing.resolve_instrument_spec_dynamic",
            new_callable=AsyncMock,
            return_value=spec,
        ),
        patch(
            "monika.domain.risk.position_sizing.calculate_core_sizing",
            return_value=_make_valid_sizing(is_valid=False),
        ),
    ):
        await sp_inv.calculate_with_session(object(), "EURUSD", "buy", 1.1, stop_loss=1.09, account_equity=5000.0)
    mt5_no_cm.calc_margin.assert_not_awaited()

    # prelim valid with 0 lots -> calc_margin NOT awaited
    zero_lot = _make_valid_sizing(is_valid=True)
    zero_lot.recommended_lots = 0.0
    with (
        patch(
            "monika.domain.risk.position_sizing.resolve_session_risk_and_cppi",
            new_callable=AsyncMock,
            return_value=(1.0, None, False, 1.0, {}),
        ),
        patch(
            "monika.domain.risk.position_sizing.resolve_instrument_spec_dynamic",
            new_callable=AsyncMock,
            return_value=spec,
        ),
        patch("monika.domain.risk.position_sizing.calculate_core_sizing", return_value=zero_lot),
    ):
        await sp_inv.calculate_with_session(object(), "EURUSD", "buy", 1.1, stop_loss=1.09, account_equity=5000.0)
    mt5_no_cm.calc_margin.assert_not_awaited()

    # Sync calculate(): exact warnings, defaults, normalize_cent=False, equity=1.0, non-numeric entry/sl/tp, risk_pct *= ai_mult
    caplog.clear()
    sync_captured: list[dict[str, Any]] = []
    with (
        caplog.at_level(logging.DEBUG, logger="monika.domain.risk.position_sizing"),
        patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.5, 2.0)) as m_sb,
        patch("monika.domain.risk.position_sizing.resolve_ai_risk_multiplier", return_value=0.5) as m_sai,
        patch("monika.domain.risk.position_sizing.apply_vix_multiplier", side_effect=lambda rp, *_a, **_k: rp),
        patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=spec),
        patch(
            "monika.domain.risk.position_sizing.calculate_core_sizing",
            side_effect=lambda _s, _c, **kw: (sync_captured.append(kw), _make_valid_sizing())[1],
        ),
    ):
        sp.calculate(
            "EURUSD",
            "buy",
            bad_entry,
            bad_sl,
            bad_tp,
            1.0,
            normalize_cent=False,
        )
        sp.calculate("EURUSD", "buy", 1.1, 1.09, 1.12, 2000.0, normalize_cent=False, is_backtest=True)
        sp.calculate("EURUSD", "buy", 1.1, 1.09, 1.12, 0.0, is_backtest=True)
        sp.calculate("EURUSD", "buy", 1.1, 1.09, 1.12, float("nan"), is_backtest=True)
    msgs = [r.getMessage() for r in caplog.records]
    assert any(
        "[PositionSizer] calculate() (sync) called outside backtest mode — "
        "ADX regime multiplier NOT applied (dynamic session multipliers: "
        "VIX defensive default, TimesFM, EVT, streak, churn, dynamic DB pip value skipped). "
        "Use calculate_with_session() for production trading." == m
        for m in msgs
    )
    assert any(
        "[PositionSizer] calculate() (sync) called in backtest/offline mode — "
        "ADX regime multiplier NOT applied (dynamic session multipliers: "
        "VIX defensive default, TimesFM, EVT, streak, churn, dynamic DB pip value skipped)." == m
        for m in msgs
    )
    assert m_sb.call_args.kwargs["enforce_ceiling"] is False
    assert m_sai.call_args.kwargs["is_ai_discretionary"] is False
    assert m_sai.call_args.kwargs["source_strategy_id"] is None
    assert m_sai.call_args.kwargs["decision_source"] is None
    assert sync_captured[0]["symbol"] == "EURUSD"
    assert sync_captured[0]["direction"] == "buy"
    assert sync_captured[0]["entry_price"] == 0.0
    assert sync_captured[0]["stop_loss"] == 0.0
    assert sync_captured[0]["take_profit"] is None
    assert sync_captured[0]["account_equity"] == 1.0
    assert sync_captured[0]["risk_pct"] == pytest.approx(0.75)  # 1.5 * 0.5
    assert sync_captured[1]["account_equity"] == 2000.0
    assert sync_captured[1]["take_profit"] == 1.12
    assert sync_captured[2]["account_equity"] == 0.0
    assert sync_captured[3]["account_equity"] == 0.0

    # Sync calculate() with exact risk_pct == risk_ceiling does not mutate & is_cent_account=False default
    sp_noc = PositionSizer(settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}})
    with (
        patch("monika.domain.risk.position_sizing.resolve_bounded_risk_percent", return_value=(1.0, 1.0)),
        patch("monika.domain.risk.position_sizing.resolve_ai_risk_multiplier", return_value=1.0),
        patch("monika.domain.risk.position_sizing.apply_vix_multiplier", return_value=1.0),
        patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=spec),
        patch(
            "monika.domain.risk.position_sizing.calculate_core_sizing",
            side_effect=lambda _s, _c, **kw: (sync_captured.append(kw), _make_valid_sizing())[1],
        ),
    ):
        sp_noc.calculate("EURUSD", "buy", 1.1, 1.09, 1.12, 2000.0, is_backtest=True)
    assert sync_captured[-1]["is_cent"] is False
    assert sync_captured[-1]["account_equity"] == 2000.0

    # calculate_by_atr: max_lot_per_symbol enforced before spec.max_lot, exact min_lot allowed, zero pip_size/pip_value
    sp_cap = PositionSizer(
        settings={"trading": {"risk": {"risk_percent_per_trade": 1.0, "max_lot_per_symbol": 0.3, "max_lot_size": 5.0}}}
    )
    with patch(
        "monika.domain.risk.position_sizing.resolve_instrument_spec_sync",
        return_value=_eurusd_spec(max_lot=10.0, min_lot=0.05),
    ):
        assert sp_cap.calculate_by_atr("EURUSD", 10000.0, 0.001, atr_multiplier=1.0) == 0.3
        assert sp_cap.calculate_by_atr("EURUSD", 10000.0, 0.001, risk_percent=1.0, atr_multiplier=1.0) == 0.3
    sp_nocap = PositionSizer(settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}})
    # Exact min_lot boundary: eq=500, risk=1% -> $5; atr=0.001 (10 pips), mult=1 -> $100/lot -> 0.05 == min_lot
    with patch(
        "monika.domain.risk.position_sizing.resolve_instrument_spec_sync",
        return_value=_eurusd_spec(max_lot=10.0, min_lot=0.05),
    ):
        assert sp_nocap.calculate_by_atr("EURUSD", 500.0, 0.001, risk_percent=1.0, atr_multiplier=1.0) == 0.05
    zero_pip_spec = InstrumentSpec(
        symbol="EURUSD",
        pip_size=0.0,
        pip_value_usd=10.0,
        contract_size=100000.0,
        min_lot=0.01,
        max_lot=10.0,
        lot_step=0.01,
    )
    zero_val_spec = InstrumentSpec(
        symbol="EURUSD",
        pip_size=0.0001,
        pip_value_usd=0.0,
        contract_size=100000.0,
        min_lot=0.01,
        max_lot=10.0,
        lot_step=0.01,
    )
    with patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=zero_pip_spec):
        assert sp_nocap.calculate_by_atr("EURUSD", 10000.0, 0.001) == 0.0
    with patch("monika.domain.risk.position_sizing.resolve_instrument_spec_sync", return_value=zero_val_spec):
        assert sp_nocap.calculate_by_atr("EURUSD", 10000.0, 0.001) == 0.0

    # calculate_lot_size: default PositionSizer wiring, avg_atr precedence over atr, exact _invalid fields, entry/sl=1.0 boundary
    sentinel_mt5 = object()
    inv_objs: list[SizingResult] = []
    calc_calls: list[tuple[PositionSizer, dict[str, Any]]] = []

    async def _cap_cws(self_s: PositionSizer, **kw: Any) -> SizingResult:
        calc_calls.append((self_s, kw))
        return _make_valid_sizing(symbol=kw["symbol"])

    with (
        patch(
            "monika.domain.risk.position_sizing.sizing_result_to_dict",
            side_effect=lambda r: (inv_objs.append(r), {"is_valid": r.is_valid})[1],
        ),
        patch.object(PositionSizer, "calculate_with_session", new=_cap_cws),
    ):
        await calculate_lot_size("EURUSD", 1.1, 1.09, risk_pct=1.7, direction="buy", avg_atr=0.0, atr=0.005)
        await calculate_lot_size(
            "EURUSD",
            1.1,
            1.09,
            risk_pct=1.7,
            direction=None,
            avg_atr=0.002,
            atr=0.005,
            settings={"trading": {"risk": {"risk_percent_per_trade": 2.0}}},
            mt5_client=sentinel_mt5,
        )
        await calculate_lot_size("EURUSD", 1.0, 0.5, direction=None, mt5_client=sentinel_mt5)
        await calculate_lot_size("EURUSD", 0.5, 1.0, direction=None, mt5_client=sentinel_mt5)
        await calculate_lot_size("EURUSD", 0.0, 1.0, direction=None, mt5_client=sentinel_mt5)
        await calculate_lot_size("EURUSD", 1.0, 0.0, direction=None, mt5_client=sentinel_mt5)
    assert inv_objs[0].symbol == "EURUSD"
    assert inv_objs[0].entry_price == 1.1
    assert inv_objs[0].stop_loss == 1.09
    assert inv_objs[0].risk_percent == 1.7
    assert inv_objs[0].direction == "buy"
    assert calc_calls[0][0]._mt5 is sentinel_mt5
    assert calc_calls[0][0].risk_percent == 2.0
    assert calc_calls[0][1]["avg_atr"] == 0.002
    assert calc_calls[1][1]["direction"] == "buy"
    assert calc_calls[2][1]["direction"] == "sell"
    assert inv_objs[4].account_equity == 0.0
    assert inv_objs[5].account_equity == 0.0
