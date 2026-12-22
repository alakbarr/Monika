"""Exhaustive edge/boundary/failure branch coverage tests for Multi-Asset Core new modules (Gate 5)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.analysis.council._track1_decision_cascade import (
    _invoke_secondary_bounded,
    _resolve_client_model_name,
    _resolve_secondary_via_gateway,
    format_bounded_symbol_news,
    run_track1_decision_cascade,
)
from monika.application.analysis.prefetch.news_digest._classification_metadata import (
    apply_resolved_classification_item,
    attach_decision_classification_metadata,
    resolve_classifier_model_name,
)
from monika.application.backtest._london_gold_outcome import (
    evaluate_london_gold_bars,
    resolve_backtest_exit_config,
)
from monika.application.scheduler import _edge_calendar_and_expiry as edge_cal
from monika.application.scheduler.cppi_nav_sync import _fetch_live_balance_deals, refresh_cppi_nav_state
from monika.domain.entities.order import OrderStatus
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.risk._cppi_sizing_hook import (
    apply_readonly_cppi_sizing,
    build_sizing_result,
    resolve_session_risk_and_cppi,
)
from monika.infrastructure.brokers.mt5._order_ops_validation import validate_tick_and_market_spread
from monika.domain.risk._risk_gate_heat_wiring import (
    apply_heat_and_cppi_parameter_update,
    check_behavioral_quarantine,
)
from monika.domain.risk.cppi_governor import (
    DEAL_TYPE_BALANCE,
    advance_nav_state,
    compute_live_balance_flow_from_deals,
    evaluate_linear_cppi_multiplier,
)
from monika.domain.risk.evaluators._daily_heat_checks import check_daily_new_entry_heat
from monika.domain.risk.evaluators._drawdown_mtm_helpers import (
    compute_live_unrealized_mtm_pnl,
    compute_paper_unrealized_mtm_pnl,
)
from monika.domain.risk.evaluators._xau_exclusivity import (
    check_overlap_and_xau_exclusivity,
    check_xau_metals_exclusivity,
)
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.infrastructure.database.models import Order, Position, TradeOutcome
from monika.infrastructure.database.repositories._risk_daily_heat_query import (
    _estimate_risk_pct_from_levels,
    _validate_explicit_risk_pct,
    query_daily_new_entry_heat_pct,
)


class _GatewayStub:
    """Minimal ModelProviderGatewayPort-compatible stub for Track 1 secondary resolution tests."""

    def __init__(self, client_or_err: Any) -> None:
        self._client_or_err = client_or_err

    def resolve_client_for_role(self, task_role: str, settings: Any = None) -> Any:
        return None

    def resolve_client_with_fallback(self, task_role: str, settings: Any = None) -> Any:
        return None

    def create_client(self, provider: str, model: str, settings: Any = None) -> Any:
        if isinstance(self._client_or_err, Exception):
            raise self._client_or_err
        return self._client_or_err

    def get_model_capabilities(self, model: str, *, provider: str = "") -> Any:
        return None

    def list_candidate_models(self, settings: Any = None, *, tier: Any = None) -> list[str]:
        return []

    async def generate_structured_with_repair(self, task_role: str, *args: Any, **kwargs: Any) -> Any:
        return None

    def resolve_voice_client_and_keys(self, settings: Any) -> dict[str, object]:
        return {}


@pytest.mark.asyncio
async def test_track1_cascade_and_classification_metadata_branches() -> None:
    # format_bounded_symbol_news: empty title skip, exact char truncation, budget exhaustion
    assert format_bounded_symbol_news([]) == []
    clipped = format_bounded_symbol_news(
        [
            {"title": "   ", "impact": "HIGH"},
            {"title": "A" * 20, "impact": "HIGH"},
            {"title": "B" * 20, "impact": ""},
            {"title": "C" * 20, "impact": "LOW"},
        ],
        max_items=5,
        max_chars=30,
    )
    assert len(clipped) == 2 and clipped[0].startswith("[HIGH]") and len(clipped[1]) == 2

    # _resolve_client_model_name fallback
    assert _resolve_client_model_name(SimpleNamespace(), fallback="fb-model") == "fb-model"

    # _resolve_secondary_via_gateway branches
    prim = SimpleNamespace(model="gemini-decision-2")
    assert _resolve_secondary_via_gateway(_GatewayStub(None), prim, "", {}) is None
    assert _resolve_secondary_via_gateway(_GatewayStub(None), prim, "gemini-decision-2", {}) is None
    assert _resolve_secondary_via_gateway(object(), prim, "opencode/jev-1.13-free", {}) is None
    sec_inst = SimpleNamespace(model="opencode/jev-1.13-free")
    gw_ok = _GatewayStub(sec_inst)
    assert isinstance(gw_ok, ModelProviderGatewayPort)
    assert _resolve_secondary_via_gateway(gw_ok, prim, "opencode/jev-1.13-free", {"llm": {}}) is sec_inst
    assert (
        _resolve_secondary_via_gateway(_GatewayStub(RuntimeError("nope")), prim, "opencode/jev-1.13-free", {}) is None
    )

    # _invoke_secondary_bounded exception & CancelledError
    sec_err = SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("boom")))
    assert await _invoke_secondary_bounded(sec_err, state={}, qs={}, timeout_secs=1.0) == (None, False)
    sec_cancel = SimpleNamespace(classify_json=AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await _invoke_secondary_bounded(sec_cancel, state={}, qs={}, timeout_secs=1.0)

    # run_track1_decision_cascade: should_probe False, missing primary, primary error/cancel, fast veto, missing keys
    assert (
        await run_track1_decision_cascade(
            candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
            settings={},
            model_gateway=gw_ok,
            macro_brief=None,
            telemetry=None,
            sizing_mode="shadow_telemetry",
            should_probe_fn=lambda _s, _r: False,
        )
        is None
    )
    assert (
        await run_track1_decision_cascade(
            candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
            settings={"llm": {"decision_ensemble": {"enabled": False}}},
            model_gateway=gw_ok,
            macro_brief=None,
            telemetry=None,
            sizing_mode="shadow_telemetry",
            primary_client=SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("p fail"))),
        )
        is None
    )
    with pytest.raises(asyncio.CancelledError):
        await run_track1_decision_cascade(
            candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
            settings={"llm": {"decision_ensemble": {"enabled": False}}},
            model_gateway=gw_ok,
            macro_brief=None,
            telemetry=None,
            sizing_mode="shadow_telemetry",
            primary_client=SimpleNamespace(classify_json=AsyncMock(side_effect=asyncio.CancelledError())),
        )

    # Selective mode: confident fast veto (no secondary triggered), plus secondary timeout in selective mode
    prim_veto = SimpleNamespace(
        model="gemini-decision-2",
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": 0.96,
                "has_earnings_shock_conflict": None,
                "has_systemic_crash_veto": 0.02,
                "needs_system2_debate": 0.05,
                "setup_quality": 0,
            }
        ),
    )
    veto_out = await run_track1_decision_cascade(
        candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        settings={"llm": {"decision_ensemble": {"enabled": True, "mode": "selective_uncertainty"}}},
        model_gateway=gw_ok,
        macro_brief=None,
        telemetry=None,
        sizing_mode="shadow_telemetry",
        primary_client=prim_veto,
        secondary_client=sec_err,
    )
    assert veto_out is not None and veto_out["status"] == "system1_fast_veto"

    # Selective mode with slow secondary inside uncertainty band -> timeout counter == 1
    async def _slow(**_kw: Any) -> dict[str, Any]:
        await asyncio.sleep(0.3)
        return {}

    prim_mid = SimpleNamespace(
        model="gemini-decision-2",
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": 0.15,
                "has_earnings_shock_conflict": 0.05,
                "has_systemic_crash_veto": 0.05,
                "needs_system2_debate": 0.10,
                "contains_prompt_manipulation": 0.05,
                "setup_quality": 2.8,
                "_score_spread_confidences": {"setup_quality": 0.85},
            }
        ),
    )
    mid_out = await run_track1_decision_cascade(
        candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        settings={
            "llm": {
                "decision_ensemble": {
                    "enabled": True,
                    "mode": "selective_uncertainty",
                    "secondary_timeout_seconds": 0.2,
                }
            }
        },
        model_gateway=gw_ok,
        macro_brief=None,
        telemetry=None,
        sizing_mode="soft_sizing",
        primary_client=prim_mid,
        secondary_client=SimpleNamespace(classify_json=AsyncMock(side_effect=_slow)),
    )
    assert mid_out is not None and mid_out["ensemble_telemetry"]["secondary_timeout_renormalized"] == 1
    assert mid_out["sizing_multiplier"] == pytest.approx(1.15)

    # _classification_metadata branches
    assert resolve_classifier_model_name(SimpleNamespace()) == "gemini-decision-2"
    n_none = SimpleNamespace(impact=None, metadata_json="{bad", currency_tags=None, sentiment=None, key_data_point=None)
    assert apply_resolved_classification_item(n_none, {"impact": "NONE"}, SimpleNamespace()) is False
    assert n_none.impact == "NONE"

    n_full = SimpleNamespace(impact=None, metadata_json="[1,2]", currency_tags="", sentiment=None, key_data_point=None)
    assert (
        apply_resolved_classification_item(
            n_full,
            {
                "impact": "HIGH",
                "confidence": "bad",
                "decision_model": "custom-dec",
                "surprise_magnitude": "large",
                "sentiments": [],
                "currencies": [],
                "key_data_point": "CPI +0.4%",
            },
            SimpleNamespace(),
        )
        is True
    )
    assert n_full.sentiment == "SURPRISE_LARGE"
    assert n_full.key_data_point == "CPI +0.4%"
    assert json.loads(n_full.metadata_json)["decision_model"] == "custom-dec"

    n_empty = SimpleNamespace(
        impact=None, metadata_json="{bad-json", currency_tags=None, sentiment=None, key_data_point=None
    )
    attach_decision_classification_metadata(n_empty, {"confidence": 0.7}, SimpleNamespace(model="m-x"))
    assert json.loads(n_empty.metadata_json)["decision_model"] == "m-x"
    n_no_sent = SimpleNamespace(
        impact=None, metadata_json=None, currency_tags=None, sentiment=None, key_data_point=None
    )
    assert apply_resolved_classification_item(n_no_sent, {"impact": "LOW"}, SimpleNamespace()) is True
    assert n_no_sent.sentiment is None


def test_london_gold_outcome_and_xau_exclusivity_branches() -> None:
    # Cover every strategy branch in resolve_backtest_exit_config
    cases = [
        ("connors_rsi2_equity", "", "AAPL", "quant_profile", None, None, None, "equity_sma5_d1", "D1", 336),
        ("equity_intraday_gap_fade", "", "AAPL", "quant_profile", None, None, None, "equity_intraday_eod", "M15", 12),
        ("asia_brk_metals", "", "XAUUSD", "quant_profile", None, None, None, "metals_m15_be65", "M15", 12),
        ("london_gold_breakout", "", "XAUUSD", "quant_profile", None, None, None, "london_gold_intraday", "M15", 14),
        ("metals_donchian_trend", "", "XAUUSD", "quant_profile", None, None, None, "metals_h4_ema20_trail", "H4", 192),
        ("cta_d1_trend", "", "XAUUSD", "quant_profile", None, None, None, "metals_h4_ema20_trail", "D1", 1440),
        (
            "macro_regime_council",
            "macro_regime_council",
            "EURUSD",
            "hybrid",
            None,
            None,
            None,
            "macro_council_fixed_horizon",
            "H1",
            96,
        ),
        ("ai_confluence", "point_in_time_pipeline", "EURUSD", "hybrid", None, None, None, "ai_r_ratchet", "M15", 72),
        ("other_strat", "", "EURUSD", "quant_profile", None, "H4", 48, None, "H4", 48),
        ("other_strat", "", "EURUSD", "quant_profile", "custom_mode", None, None, "custom_mode", "H1", 72),
    ]
    for sid, dsrc, sym, dmode, em, tf, mh, exp_em, exp_tf, exp_mh in cases:
        got_em, got_tf, got_mh = resolve_backtest_exit_config(
            strat_id=sid,
            dec_src=dsrc,
            symbol=sym,
            decision_mode=dmode,
            trading_cfg={},
            exit_mode=em,
            timeframe=tf,
            max_holding_hours=mh,
            default_max_holding_hours=72,
        )
        assert got_em == exp_em and got_tf == exp_tf
        if sid != "macro_regime_council":
            assert got_mh == exp_mh

    # evaluate_london_gold_bars: SELL SL, SELL TP, no-exit (returns None)
    ev = SimpleNamespace(_calculate_outcome=lambda tr, ts, px, rsn, **_kw: {"reason": rsn, "exit_price": px})
    t0 = datetime(2026, 11, 17, 7, 0, tzinfo=UTC)
    sell_trade = SimpleNamespace(direction="sell", stop_loss=2660.0, take_profit=2620.0)
    bar_open = SimpleNamespace(timestamp=t0 + timedelta(hours=1), high=2650.0, low=2640.0, close=2645.0)
    assert (
        evaluate_london_gold_bars(
            ev, trade=sell_trade, bars=[bar_open], trade_entry_time=t0, spread_pip=0.2, apply_costs=False, atr_pips=None
        )
        is None
    )
    bar_tp = SimpleNamespace(timestamp=t0 + timedelta(hours=2), high=2640.0, low=2618.0, close=2619.0)
    res_tp = evaluate_london_gold_bars(
        ev, trade=sell_trade, bars=[bar_tp], trade_entry_time=t0, spread_pip=0.2, apply_costs=False, atr_pips=None
    )
    assert res_tp is not None and res_tp["reason"] == "tp_hit"
    bar_sl = SimpleNamespace(timestamp=t0 + timedelta(hours=2), high=2660.5, low=2640.0, close=2655.0)
    res_sl = evaluate_london_gold_bars(
        ev, trade=sell_trade, bars=[bar_sl], trade_entry_time=t0, spread_pip=0.2, apply_costs=False, atr_pips=None
    )
    assert res_sl is not None and res_sl["reason"] == "sl_hit"

    # _xau_exclusivity branches
    assert check_xau_metals_exclusivity([], symbol="EURUSD", source_strategy_id="london_gold_breakout")[0] is True
    assert check_xau_metals_exclusivity([], symbol="XAUUSD", source_strategy_id="other_strat")[0] is True
    assert (
        check_xau_metals_exclusivity(
            [{"symbol": "EURUSD", "source_strategy_id": "metals_donchian_trend"}],
            symbol="XAUUSD",
            source_strategy_id="london_gold_breakout",
        )[0]
        is True
    )
    ok_ov, _ = check_overlap_and_xau_exclusivity(
        [{"symbol": "US500", "source_strategy_id": "index_ibs_pullback"}],
        symbol="US500",
        source_strategy_id="macro_regime_council",
        risk_cfg={"index_overlap_policy": "quant_priority_exclusive"},
    )
    assert ok_ov is False


@pytest.mark.asyncio
async def test_cppi_heat_wiring_mtm_and_daily_heat_branches(db_session: Any) -> None:
    # cppi_governor remaining branches: non-dict JSON, DEAL_TYPE_BALANCE non-int ticket / NaN profit / old ticket, extreme withdrawal
    assert compute_live_balance_flow_from_deals(
        [
            {"type": 0, "ticket": 10, "profit": 50.0},
            {"type": DEAL_TYPE_BALANCE, "ticket": "bad", "profit": 50.0},
            {"type": DEAL_TYPE_BALANCE, "ticket": 5, "profit": 50.0},
            {"type": DEAL_TYPE_BALANCE, "ticket": 15, "profit": float("nan")},
            SimpleNamespace(type=DEAL_TYPE_BALANCE, ticket=12, profit=100.0),
            SimpleNamespace(type=DEAL_TYPE_BALANCE, ticket=11, profit=25.0),
        ],
        last_balance_deal_ticket=10,
    ) == (Decimal("125.0"), 12)
    prev = {"units": "1", "hwm_nav": "10000", "last_nav": "10000", "last_balance_deal_ticket": 1}
    # Deposit > current_equity -> pre_flow_eq <= 0 falls back cleanly to prev_nav
    adv_d = advance_nav_state(prev, current_equity=1000.0, net_balance_flow_usd=20000.0, last_balance_deal_ticket=2)
    assert adv_d is not None and Decimal(adv_d["units"]) == Decimal("3.00000000")
    # Invalid equity/hwm in evaluate_linear_cppi_multiplier
    assert (
        evaluate_linear_cppi_multiplier(
            current_equity=float("nan"), hwm_equity=10000.0, utc_now=datetime(2026, 11, 17, 10, 0, tzinfo=UTC)
        ).reason
        == "invalid_equity_fail_closed"
    )

    # _cppi_sizing_hook backtest ceiling scaling + hard cap clamping + non-dict cppi_governor
    r1, c1, m1 = await apply_readonly_cppi_sizing(
        session=None,
        symbol="XAUUSD",
        account_equity=10000.0,
        risk_pct=1.0,
        risk_ceiling=1.2,
        risk_cfg={"cppi_governor": {"enabled": True}},
        settings_dict={},
        is_paper=True,
        is_backtest_run=True,
        cppi_multiplier_override=1.4,
    )
    assert r1 == pytest.approx(1.4) and c1 == pytest.approx(1.68) and m1 is not None
    r2, _c2, _m2 = await apply_readonly_cppi_sizing(
        session=None,
        symbol="XAUUSD",
        account_equity=10000.0,
        risk_pct=3.0,
        risk_ceiling=1.2,
        risk_cfg={"cppi_governor": {"enabled": True}},
        settings_dict={},
        is_paper=True,
        is_backtest_run=True,
        cppi_multiplier_override=1.4,
    )
    assert r2 == pytest.approx(1.68)

    # Live/paper risk_pct > hard_cap_pct clamp + repo=None branch
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=None):
        r3, _c3, _m3 = await apply_readonly_cppi_sizing(
            session=db_session,
            symbol="XAUUSD",
            account_equity=10000.0,
            risk_pct=3.2,
            risk_ceiling=None,
            risk_cfg={"cppi_governor": {"enabled": True, "max_boost_multiplier": 1.40}},
            settings_dict={"trading": {"timesfm": {"sizing": {"hard_single_trade_cap_pct": 3.50}}}},
            is_paper=True,
            is_backtest_run=False,
            as_of=datetime(2026, 11, 17, 10, 0, tzinfo=UTC),
        )
    assert r3 == pytest.approx(3.50)

    # cppi_nav_sync uncovered branches: mt5_client=None, non-callable history_deals_get, naive now_utc
    assert await _fetch_live_balance_deals(None, datetime.now(UTC), datetime.now(UTC)) == []
    assert await _fetch_live_balance_deals(SimpleNamespace(), datetime.now(UTC), datetime.now(UTC)) == []

    @asynccontextmanager
    async def _fake_tx(read_only: bool = False):
        yield db_session

    fake_store = SimpleNamespace(open_tx=_fake_tx, commit_tx=AsyncMock(), upsert_system_config=AsyncMock())
    fake_repo = SimpleNamespace(
        get_system_config_value=AsyncMock(return_value=None),
        get_account_equity_and_balance=AsyncMock(return_value=(10000.0, 10000.0)),
    )
    with (
        patch("monika.application.scheduler.cppi_nav_sync.resolve_port", return_value=fake_store),
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=fake_repo),
    ):
        st_out = await refresh_cppi_nav_state(is_paper=True, now_utc=datetime(2026, 11, 17, 10, 0))
    assert st_out is not None and st_out["hwm_nav"] == "10000.000000"

    # _risk_gate_heat_wiring branches
    gate_stub = SimpleNamespace(
        settings={"trading": {"risk": {"cppi_governor": {"enabled": True}}}},
        max_daily_new_entry_heat_pct=None,
        data_provider=lambda: None,
    )
    apply_heat_and_cppi_parameter_update(
        gate_stub, {"max_daily_new_entry_heat_pct": 6.5, "cppi_governor": {"dd_floor_pct": 12.0}}
    )
    assert gate_stub.max_daily_new_entry_heat_pct == 6.5
    gate_no_settings = SimpleNamespace(settings=None, max_daily_new_entry_heat_pct=None, data_provider=lambda: None)
    apply_heat_and_cppi_parameter_update(
        gate_no_settings, {"max_daily_new_entry_heat_pct": 5.0, "cppi_governor": {"enabled": False}}
    )
    assert gate_no_settings.max_daily_new_entry_heat_pct == 5.0

    # check_behavioral_quarantine: backtest/none, no provider, malformed row, bad json, missing cooldown, bad iso, active, expired
    assert (await check_behavioral_quarantine(gate_stub, None, is_backtest=False))[0] is True
    assert (await check_behavioral_quarantine(gate_stub, db_session, is_backtest=False))[0] is True
    now_naive = datetime(2026, 11, 17, 10, 0)
    for bad_rows in (
        ["not-a-dict"],
        [{"key": "q1", "value": "{bad-json"}],
        [{"key": "q1", "value": json.dumps({"alert_type": "tilt"})}],
        [{"key": "q1", "value": json.dumps({"cooldown_until": "not-a-date"})}],
        [{"key": "q1", "value": json.dumps({"cooldown_until": "2026-11-17T12:00:00"})}],
    ):
        g_q = SimpleNamespace(
            data_provider=lambda r=bad_rows: SimpleNamespace(list_user_preferences_by_prefix=AsyncMock(return_value=r))
        )
        assert (await check_behavioral_quarantine(g_q, db_session, as_of=now_naive))[0] is False
    g_exp = SimpleNamespace(
        data_provider=lambda: SimpleNamespace(
            list_user_preferences_by_prefix=AsyncMock(
                return_value=[{"key": "q1", "value": json.dumps({"cooldown_until": "2026-11-17T08:00:00Z"})}]
            )
        )
    )
    assert (await check_behavioral_quarantine(g_exp, db_session, as_of=now_naive))[0] is True

    # _daily_heat_checks invalid cap & non-finite projected heat
    ev_bad_cap = SimpleNamespace(
        _host=lambda: SimpleNamespace(max_daily_new_entry_heat_pct="bad", dry_run=True),
        _host_settings=lambda: {},
        _resolve_risk_provider=lambda _s: None,
    )
    sz_ok = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.01,
        sl_distance_pips=100.0,
        pip_value_per_lot=10.0,
        raw_lots=0.1,
        recommended_lots=0.1,
        rr_ratio=2.0,
        is_valid=True,
    )
    assert (await check_daily_new_entry_heat(ev_bad_cap, db_session, sz_ok))[0] is False
    ev_inf = SimpleNamespace(
        _host=lambda: SimpleNamespace(max_daily_new_entry_heat_pct=6.5, dry_run=True),
        _host_settings=lambda: {},
        _resolve_is_paper=lambda _p=None: True,
        _resolve_risk_provider=lambda _s: SimpleNamespace(get_daily_new_entry_heat_pct=AsyncMock(return_value=1e308)),
    )
    sz_big = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        account_equity=10000.0,
        risk_percent=1e308,
        risk_amount_usd=100.0,
        sl_distance_price=0.01,
        sl_distance_pips=100.0,
        pip_value_per_lot=10.0,
        raw_lots=0.1,
        recommended_lots=0.1,
        rr_ratio=2.0,
        is_valid=True,
    )
    assert (await check_daily_new_entry_heat(ev_inf, db_session, sz_big))[0] is False

    # _drawdown_mtm_helpers branches
    ok_p1, _, _ = await compute_paper_unrealized_mtm_pnl(
        open_papers=[
            {
                "id": 1,
                "symbol": "EURUSD",
                "direction": "buy",
                "entry_price": 1.1,
                "initial_stop_loss": 1.09,
                "initial_risk_pct": 1.0,
                "last_db_price": None,
            }
        ],
        eff_equity=10000.0,
        mt5_client=SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 1.105})),
        label="Daily",
    )
    assert ok_p1 is True
    for bad_mt5 in (
        SimpleNamespace(get_current_price=AsyncMock(return_value="bad")),
        SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 0.0})),
        SimpleNamespace(get_current_price=AsyncMock(side_effect=RuntimeError("mt5 err"))),
    ):
        assert (
            await compute_paper_unrealized_mtm_pnl(
                open_papers=[
                    {
                        "id": 1,
                        "symbol": "EURUSD",
                        "direction": "buy",
                        "entry_price": 1.1,
                        "initial_stop_loss": 1.09,
                        "initial_risk_pct": 1.0,
                        "last_db_price": None,
                    }
                ],
                eff_equity=10000.0,
                mt5_client=bad_mt5,
                label="Daily",
            )
        )[0] is False
    assert (
        await compute_paper_unrealized_mtm_pnl(
            open_papers=[
                {
                    "id": 1,
                    "symbol": "EURUSD",
                    "direction": "buy",
                    "entry_price": 1.1,
                    "initial_stop_loss": 1.1,
                    "initial_risk_pct": 1.0,
                    "last_db_price": 1.11,
                }
            ],
            eff_equity=10000.0,
            mt5_client=None,
            label="Daily",
        )
    )[0] is False
    assert (
        await compute_paper_unrealized_mtm_pnl(
            open_papers=[
                {
                    "id": 1,
                    "symbol": "EURUSD",
                    "direction": "buy",
                    "entry_price": 1.1,
                    "initial_stop_loss": 1.09,
                    "initial_risk_pct": 0.0,
                    "last_db_price": 1.11,
                }
            ],
            eff_equity=10000.0,
            mt5_client=None,
            label="Daily",
        )
    )[0] is False
    assert (
        await compute_paper_unrealized_mtm_pnl(
            open_papers=[
                {
                    "id": 1,
                    "symbol": "EURUSD",
                    "direction": "buy",
                    "entry_price": 1.1,
                    "initial_stop_loss": 1.09,
                    "initial_risk_pct": 1.0,
                    "last_db_price": float("inf"),
                }
            ],
            eff_equity=10000.0,
            mt5_client=None,
            label="Daily",
        )
    )[0] is False
    assert (
        await compute_live_unrealized_mtm_pnl(
            mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=None)),
            explicit_is_paper=False,
            label="Weekly",
        )
    )[0] is False
    assert (
        await compute_live_unrealized_mtm_pnl(
            mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[{"profit": float("nan")}])),
            explicit_is_paper=False,
            label="Weekly",
        )
    )[0] is False
    assert (
        await compute_live_unrealized_mtm_pnl(
            mt5_client=SimpleNamespace(get_open_positions=AsyncMock(side_effect=RuntimeError("err"))),
            explicit_is_paper=False,
            label="Weekly",
        )
    )[0] is False
    assert (await compute_live_unrealized_mtm_pnl(mt5_client=None, explicit_is_paper=None, label="Weekly"))[0] is True

    # _risk_daily_heat_query edge cases
    assert (
        _estimate_risk_pct_from_levels(
            symbol="EURUSD",
            entry_price=float("nan"),
            stop_loss=1.09,
            volume=0.1,
            equity=10000.0,
            fallback_risk_pct=1.0,
            row_tag="t",
        )
        is None
    )
    assert (
        _estimate_risk_pct_from_levels(
            symbol="EURUSD",
            entry_price=-1.0,
            stop_loss=1.09,
            volume=0.1,
            equity=10000.0,
            fallback_risk_pct=1.0,
            row_tag="t",
        )
        is None
    )
    assert (
        _estimate_risk_pct_from_levels(
            symbol="EURUSD",
            entry_price=1.1,
            stop_loss=1.1,
            volume=0.1,
            equity=10000.0,
            fallback_risk_pct=1.0,
            row_tag="t",
        )
        == 1.0
    )
    assert _validate_explicit_risk_pct("bad", 1.0, "t", "EURUSD") is None

    bad_repo = SimpleNamespace(settings={"trading": {"risk": {"risk_percent_per_trade": float("nan")}}})
    assert (
        await query_daily_new_entry_heat_pct(bad_repo, db_session, is_paper=True, today_start=datetime.now(UTC)) is None
    )

    now_q = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    ok_repo = SimpleNamespace(
        settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}},
        _query_account_equity_and_balance=AsyncMock(return_value=(10000.0, 10000.0)),
    )
    # Live TradeOutcome dedup + unlinked outcome + seen_order_id + seen_analysis_id + invalid order risk
    pos_live = Position(
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0900,
        tp=1.1200,
        status="open",
        is_paper=False,
        opened_at=now_q,
        order_id="ord-linked-pos",
        analysis_id=501,
    )
    db_session.add(pos_live)
    await db_session.flush()
    db_session.add_all(
        [
            TradeOutcome(symbol="EURUSD", direction="buy", opened_at=now_q, position_id=pos_live.id, analysis_id=501),
            TradeOutcome(symbol="GBPUSD", direction="buy", opened_at=now_q, position_id=None, analysis_id=501),
            TradeOutcome(symbol="USDJPY", direction="buy", opened_at=now_q, position_id=None, analysis_id=502),
            TradeOutcome(symbol="AUDUSD", direction="buy", opened_at=now_q, position_id=None, analysis_id=None),
            Order(
                id="ord-linked-pos",
                client_order_id="cid-linked-pos",
                symbol="EURUSD",
                direction="buy",
                order_type="market",
                requested_volume=0.1,
                requested_price=1.1,
                stop_loss=1.09,
                status=OrderStatus.SUBMITTED,
                is_paper=False,
                created_at=now_q,
                analysis_id=503,
            ),
            Order(
                id="ord-unique-1",
                client_order_id="cid-unique-1",
                symbol="GBPUSD",
                direction="buy",
                order_type="market",
                requested_volume=0.1,
                requested_price=1.25,
                stop_loss=1.24,
                status=OrderStatus.SUBMITTED,
                is_paper=False,
                created_at=now_q,
                analysis_id=504,
            ),
            Order(
                id="ord-seen-ana",
                client_order_id="cid-seen",
                symbol="USDCHF",
                direction="buy",
                order_type="market",
                requested_volume=0.1,
                requested_price=0.90,
                stop_loss=0.89,
                status=OrderStatus.SUBMITTED,
                is_paper=False,
                created_at=now_q,
                analysis_id=501,
            ),
        ]
    )
    await db_session.commit()
    live_heat = await query_daily_new_entry_heat_pct(
        ok_repo, db_session, is_paper=False, today_start=now_q - timedelta(hours=1)
    )
    assert live_heat is not None and live_heat > 0.0

    # Invalid paper position level -> returns None fail-closed
    db_session.add(
        Position(
            symbol="EURUSD",
            direction="buy",
            volume=-0.5,
            entry_price=1.1,
            sl=1.09,
            status="open",
            is_paper=True,
            opened_at=now_q,
        )
    )
    await db_session.commit()
    assert (
        await query_daily_new_entry_heat_pct(ok_repo, db_session, is_paper=True, today_start=now_q - timedelta(hours=1))
        is None
    )

    # Invalid order level on live -> returns None fail-closed
    db_session.add(
        Order(
            id="ord-bad-lvl",
            client_order_id="cid-bad",
            symbol="AUDUSD",
            direction="buy",
            order_type="market",
            requested_volume=-0.2,
            requested_price=0.65,
            stop_loss=0.64,
            status=OrderStatus.SUBMITTED,
            is_paper=False,
            created_at=now_q,
            analysis_id=None,
        )
    )
    await db_session.commit()
    assert (
        await query_daily_new_entry_heat_pct(
            ok_repo, db_session, is_paper=False, today_start=now_q - timedelta(hours=1)
        )
        is None
    )


@pytest.mark.asyncio
async def test_remaining_multi_asset_core_100pct_branches(db_session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Close every remaining branch across the 21 new Multi-Asset Core modules (Gate 5 100%)."""
    # 1. _track1_decision_cascade.py: always_on with secondary succeeding (no timeout)
    p_client = SimpleNamespace(
        model="gemini-decision-2",
        classify_json=AsyncMock(
            return_value={
                "corporate_poison": {"probability": 0.05},
                "earnings_shock": {"probability": 0.05},
                "systemic_crash": {"probability": 0.05},
                "manipulation_trap": {"probability": 0.10},
                "escalate_to_debate": {"probability": 0.10},
                "edge_quality": {"score": 2.9, "probs": {"3": 0.9, "2": 0.1}},
            }
        ),
    )
    s_client = SimpleNamespace(
        model="opencode/jev-1.13",
        classify_json=AsyncMock(
            return_value={
                "corporate_poison": {"probability": 0.06},
                "earnings_shock": {"probability": 0.06},
                "systemic_crash": {"probability": 0.06},
                "manipulation_trap": {"probability": 0.12},
                "escalate_to_debate": {"probability": 0.12},
            }
        ),
    )
    gw = _GatewayStub(s_client)
    t1_out = await run_track1_decision_cascade(
        candidate={
            "symbol": "NVDA",
            "strategy_id": "connors_rsi2_equity",
            "direction": "BUY",
            "entry_price": 120.0,
            "stop_loss": 115.0,
            "take_profit": 130.0,
            "rationale": "rsi2 pullback",
        },
        macro_brief=None,
        telemetry={"rsi2": 4.0},
        sizing_mode="shadow_telemetry",
        recent_symbol_news=[],
        settings={"llm": {"decision_ensemble": {"enabled": True, "mode": "always_on"}}},
        model_gateway=gw,
        primary_client=p_client,
        secondary_client=s_client,
    )
    assert t1_out is not None and t1_out["ensemble_telemetry"]["secondary_invoked"] is True
    assert t1_out["ensemble_telemetry"]["secondary_timeout_renormalized"] == 0

    # 2. cppi_governor.py: invalid numeric string, fallback > max clamp, & InvalidOperation arithmetic fail-closed
    bad_str = evaluate_linear_cppi_multiplier(
        current_equity="not-a-number",
        hwm_equity=10000.0,
        stale_mtm_fallback_multiplier=Decimal("2.00"),
        max_boost_multiplier=Decimal("1.40"),
        utc_now=datetime(2026, 11, 17, 10, 0, tzinfo=UTC),
    )
    assert bad_str.reason == "invalid_equity_fail_closed" and bad_str.multiplier == Decimal("1.40")
    arith_fb = evaluate_linear_cppi_multiplier(
        current_equity=Decimal("10000"),
        hwm_equity=Decimal("10000"),
        nav_units=Decimal("1e-25"),
        utc_now=datetime(2026, 11, 17, 10, 0, tzinfo=UTC),
    )
    assert arith_fb.reason == "arithmetic_fail_closed"

    # 3. _cppi_sizing_hook.py: remaining backtest/disabled/no-session/null-state/non-quant/emit_log=False branches
    r_bt_none, c_bt_none, m_bt_none = await apply_readonly_cppi_sizing(
        session=None,
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=1.0,
        risk_ceiling=None,
        risk_cfg={"cppi_governor": {"enabled": True}},
        settings_dict={},
        is_paper=True,
        is_backtest_run=True,
        cppi_multiplier_override=None,
    )
    assert r_bt_none == 1.0 and c_bt_none is None and m_bt_none is None
    r_bt_dn, c_bt_dn, _ = await apply_readonly_cppi_sizing(
        session=None,
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=1.0,
        risk_ceiling=1.2,
        risk_cfg={"cppi_governor": {"enabled": True}},
        settings_dict={},
        is_paper=True,
        is_backtest_run=True,
        cppi_multiplier_override=0.8,
    )
    assert r_bt_dn == pytest.approx(0.8) and c_bt_dn == pytest.approx(1.2)
    r_dis, c_dis, m_dis = await apply_readonly_cppi_sizing(
        session=None,
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=1.0,
        risk_ceiling=None,
        risk_cfg={"cppi_governor": {"enabled": False}},
        settings_dict={},
        is_paper=True,
        is_backtest_run=False,
    )
    assert r_dis == 1.0 and c_dis is None and m_dis is None
    r_nosess, _, m_nosess = await apply_readonly_cppi_sizing(
        session=None,
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=1.0,
        risk_ceiling=2.0,
        risk_cfg={"cppi_governor": {"enabled": True}},
        settings_dict={},
        is_paper=True,
        is_backtest_run=False,
        as_of=datetime(2026, 11, 17, 10, 0, tzinfo=UTC),
    )
    assert (
        r_nosess == pytest.approx(0.5) and m_nosess is not None and m_nosess["state_source"] == "no_session_fail_closed"
    )
    fake_empty_repo = SimpleNamespace(get_system_config_value=AsyncMock(return_value="not-json"))
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=fake_empty_repo):
        r_badstate, _, m_badstate = await apply_readonly_cppi_sizing(
            session=db_session,
            symbol="EURUSD",
            account_equity=10000.0,
            risk_pct=1.0,
            risk_ceiling=2.0,
            risk_cfg={"cppi_governor": {"enabled": True}},
            settings_dict={},
            is_paper=True,
            is_backtest_run=False,
            as_of=datetime(2026, 11, 17, 10, 0, tzinfo=UTC),
        )
    assert (
        r_badstate == pytest.approx(1.4) and m_badstate is not None and m_badstate["state_source"] == "equity_bootstrap"
    )

    # resolve_session_risk_and_cppi with deterministic_quant=False (real PositionSizer, zero private patch) + build_sizing_result(emit_log=False)
    real_sizer = PositionSizer(settings={"trading": {"risk": {"cppi_governor": {"enabled": False}}}})
    r_dyn, c_dyn, s_app, s_mult, _ = await resolve_session_risk_and_cppi(
        sizer=real_sizer,
        session=None,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        account_equity=10000.0,
        risk_pct=1.0,
        base_risk_pct=1.0,
        risk_ceiling=2.0,
        risk_cfg={"cppi_governor": {"enabled": False}},
        settings_dict={"trading": {"risk": {"cppi_governor": {"enabled": False}}}},
        vix_level=None,
        as_of=datetime(2026, 11, 17, 10, 0, tzinfo=UTC),
        is_paper=True,
        is_backtest_run=True,
        enforce_ceiling=True,
        deterministic_quant=False,
    )
    assert r_dyn > 0.0 and c_dyn == 2.0 and isinstance(s_app, bool) and s_mult > 0.0
    built_silent = build_sizing_result(
        result_cls=SizingResult,
        p1=("EURUSD", "buy", 1.1, 1.09, 1.12, 10000.0, 1.0, 100.0),
        p2=(0.01, 100.0, 10.0, 0.1, 0.1, 2.0),
        is_valid=True,
        rejections=[],
        spec=SimpleNamespace(),
        streak_applied=False,
        streak_scale_mult=1.0,
        cppi_meta=None,
        emit_log=False,
        is_backtest_run=False,
    )
    assert built_silent.is_valid is True

    # 4. _daily_heat_checks.py: unconfigured cap -> (True, 'daily_new_entry_heat_unconfigured')
    ev_unconf = SimpleNamespace(
        _host=lambda: SimpleNamespace(max_daily_new_entry_heat_pct=None, dry_run=True),
        _host_settings=lambda: {"trading": {"risk": {}}},
        _resolve_risk_provider=lambda _s: None,
    )
    sz_sample = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.01,
        sl_distance_pips=100.0,
        pip_value_per_lot=10.0,
        raw_lots=0.1,
        recommended_lots=0.1,
        rr_ratio=2.0,
        is_valid=True,
    )
    ok_u, msg_u = await check_daily_new_entry_heat(ev_unconf, db_session, sz_sample)
    assert ok_u is True and msg_u == "daily_new_entry_heat_unconfigured"

    # 5. _drawdown_mtm_helpers.py: valid MT5 profit, non-finite MT5 profit & live no-open-DB-positions shortcut
    ok_live, val_live, _ = await compute_live_unrealized_mtm_pnl(
        mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[{"profit": 42.5}])),
        explicit_is_paper=False,
        label="Daily",
    )
    assert ok_live is True and val_live == pytest.approx(42.5)
    ok_nan, _, _ = await compute_live_unrealized_mtm_pnl(
        mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[{"profit": float("nan")}])),
        explicit_is_paper=False,
        label="Daily",
    )
    assert ok_nan is False
    ok_zero, val_zero, _ = await compute_live_unrealized_mtm_pnl(
        mt5_client=None,
        explicit_is_paper=False,
        label="Daily",
        allow_zero_when_no_open_db_positions=True,
        open_live_positions_count=0,
    )
    assert ok_zero is True and val_zero == 0.0

    # 6. _xau_exclusivity.py: XAUUSD held by ai_confluence blocks Quant metals sleeve (bidirectional)
    ok_xau, msg_xau = check_xau_metals_exclusivity(
        [{"symbol": "XAUUSD", "source_strategy_id": "ai_confluence"}],
        symbol="XAUUSD",
        source_strategy_id="london_gold_breakout",
    )
    assert ok_xau is False and "Exclusive XAUUSD" in msg_xau
    ok_xau_other, msg_xau_other = check_xau_metals_exclusivity(
        [{"symbol": "XAUUSD", "source_strategy_id": "legacy_unmapped"}],
        symbol="XAUUSD",
        source_strategy_id="london_gold_breakout",
    )
    assert ok_xau_other is True and msg_xau_other == "xau_exclusivity_ok"

    # 7. _order_ops_validation.py: max_spread_multiplier on unlisted exotic symbol
    spread_err = validate_tick_and_market_spread(
        tick=SimpleNamespace(bid=1.00000, ask=1.00500),
        info=SimpleNamespace(point=0.00001),
        symbol="EXOTICUSD",
        resolved_symbol="EXOTICUSD",
        order_type="market",
        max_spread_points=None,
        max_spread_multiplier=2.0,
    )
    assert spread_err is not None and spread_err["success"] is False

    # 8. _edge_calendar_and_expiry.py: remaining blackout & run_penta_calendar_and_cognitive_audit branches
    now_t = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)
    assert (
        await edge_cal.check_deterministic_calendar_blackout(
            db_session, symbol="EURUSD", strategy_id="ai_confluence", now_utc=now_t
        )
    ) == (False, "")
    calm_port = SimpleNamespace(
        get_economic_calendar=AsyncMock(return_value=[{"event_name": "Minor Housing Index"}]),
        get_latest_fundamental_brief=AsyncMock(return_value={"regime": "neutral"}),
    )
    assert (
        await edge_cal.check_deterministic_calendar_blackout(
            db_session, symbol="XAUUSD", strategy_id="london_gold_breakout", now_utc=now_t, macro_port=calm_port
        )
    ) == (False, "")
    cancel_port = SimpleNamespace(get_economic_calendar=AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await edge_cal.check_deterministic_calendar_blackout(
            db_session, symbol="XAUUSD", strategy_id="london_gold_breakout", now_utc=now_t, macro_port=cancel_port
        )

    sig_non = SimpleNamespace(strategy_id="ai_confluence", symbol="EURUSD", direction="buy", rationale="x", meta={})
    runner_stub = SimpleNamespace(settings={"analysis": {"cognitive_auditor": {"enabled": True}}}, model_gateway=None)
    vals_stub = {"entry_price": 2650.0, "stop_loss": 2630.0, "take_profit": 2690.0}
    assert (
        await edge_cal.run_penta_calendar_and_cognitive_audit(
            runner_stub,
            db_session,
            sig=sig_non,
            vals=vals_stub,
            sig_meta={},
            now_utc=now_t,
            penta_sleeves={"london_gold_breakout", "connors_rsi2_equity"},
        )
    ) == (False, None)

    # Blocked by calendar blackout (macro_port=None -> fail-closed)
    monkeypatch.setattr(edge_cal, "get_macro_data_port", lambda _s: None)
    sig_gold = SimpleNamespace(
        strategy_id="london_gold_breakout", symbol="XAUUSD", direction="buy", rationale="brk", meta={}
    )
    blk1, meta1 = await edge_cal.run_penta_calendar_and_cognitive_audit(
        runner_stub,
        db_session,
        sig=sig_gold,
        vals=vals_stub,
        sig_meta={},
        now_utc=now_t,
        penta_sleeves={"london_gold_breakout", "connors_rsi2_equity"},
    )
    assert blk1 is True and meta1 is None

    # Calendar passes, cognitive auditor disabled
    monkeypatch.setattr(edge_cal, "get_macro_data_port", lambda _s: calm_port)
    blk2, meta2 = await edge_cal.run_penta_calendar_and_cognitive_audit(
        runner_stub,
        db_session,
        sig=sig_gold,
        vals=vals_stub,
        sig_meta={},
        now_utc=now_t,
        penta_sleeves={"london_gold_breakout", "connors_rsi2_equity"},
        cognitive_auditor_cfg={"enabled": False},
    )
    assert blk2 is False and meta2 is None

    # Track 2 multimodal: OHLCV bars loaded (some rows, empty, error) + macro_brief ok + audit approves
    async def _ohlcv_side_effect(_sym: str, tf: str, **_kw: Any) -> list[dict[str, Any]]:
        if tf == "D1":
            return [{"close": 2650.0}]
        if tf == "H4":
            return []
        raise RuntimeError("ohlcv fail")

    ana_t2 = SimpleNamespace(get_ohlcv_bars=AsyncMock(side_effect=_ohlcv_side_effect))
    monkeypatch.setattr(edge_cal, "get_analysis_data_port", lambda _s: ana_t2)
    with (
        patch("monika.core.container.resolve_port", side_effect=RuntimeError("no gw")),
        patch(
            "monika.application.analysis.council.cognitive_strategy_auditor.audit_edge_candidate",
            new=AsyncMock(return_value={"status": "ok", "approved": True, "track": "track2_multimodal"}),
        ),
    ):
        blk3, meta3 = await edge_cal.run_penta_calendar_and_cognitive_audit(
            runner_stub,
            db_session,
            sig=sig_gold,
            vals=vals_stub,
            sig_meta={},
            now_utc=now_t,
            penta_sleeves={"london_gold_breakout", "connors_rsi2_equity"},
        )
    assert blk3 is False and meta3 is not None and meta3["approved"] is True

    # Track 1 decision: macro_brief raises + news raises + resolve_port succeeds + audit vetoes
    err_macro_port = SimpleNamespace(
        get_economic_calendar=AsyncMock(return_value=[]),
        get_latest_fundamental_brief=AsyncMock(side_effect=RuntimeError("brief err")),
    )
    monkeypatch.setattr(edge_cal, "get_macro_data_port", lambda _s: err_macro_port)
    ana_t1_err = SimpleNamespace(get_recent_symbol_news=AsyncMock(side_effect=RuntimeError("news err")))
    monkeypatch.setattr(edge_cal, "get_analysis_data_port", lambda _s: ana_t1_err)
    sig_eq = SimpleNamespace(
        strategy_id="connors_rsi2_equity", symbol="NVDA", direction="buy", rationale="rsi2", meta={}
    )
    with (
        patch("monika.core.container.resolve_port", return_value=gw),
        patch(
            "monika.application.analysis.council.cognitive_strategy_auditor.audit_edge_candidate",
            new=AsyncMock(
                return_value={"status": "veto", "approved": False, "track": "track1_decision", "rationale": "bad news"}
            ),
        ),
    ):
        blk4, meta4 = await edge_cal.run_penta_calendar_and_cognitive_audit(
            runner_stub,
            db_session,
            sig=sig_eq,
            vals=vals_stub,
            sig_meta={},
            now_utc=now_t,
            penta_sleeves={"london_gold_breakout", "connors_rsi2_equity"},
        )
    assert blk4 is True and meta4 is not None and meta4["approved"] is False

    # Track 1 decision with ana_port=None + runner.model_gateway provided + news ok path
    ana_t1_ok = SimpleNamespace(get_recent_symbol_news=AsyncMock(return_value=[{"title": "NVDA upbeat"}]))
    monkeypatch.setattr(edge_cal, "get_analysis_data_port", lambda _s: ana_t1_ok)
    runner_with_gw = SimpleNamespace(settings={"analysis": {}}, model_gateway=gw)
    with patch(
        "monika.application.analysis.council.cognitive_strategy_auditor.audit_edge_candidate",
        new=AsyncMock(return_value={"status": "ok", "approved": True, "track": "track1_decision"}),
    ):
        blk5, _ = await edge_cal.run_penta_calendar_and_cognitive_audit(
            runner_with_gw,
            db_session,
            sig=sig_eq,
            vals=vals_stub,
            sig_meta={},
            now_utc=now_t,
            penta_sleeves={"london_gold_breakout", "connors_rsi2_equity"},
        )
    assert blk5 is False
    monkeypatch.setattr(edge_cal, "get_analysis_data_port", lambda _s: None)
    monkeypatch.setattr(edge_cal, "get_macro_data_port", lambda _s: None)
    sig_fx = SimpleNamespace(
        strategy_id="fx_carry_momentum", symbol="EURUSD", direction="buy", rationale="carry", meta={}
    )
    with patch(
        "monika.application.analysis.council.cognitive_strategy_auditor.audit_edge_candidate",
        new=AsyncMock(return_value={"status": "ok", "approved": True, "track": "track1_decision"}),
    ):
        blk6, _ = await edge_cal.run_penta_calendar_and_cognitive_audit(
            runner_with_gw,
            db_session,
            sig=sig_fx,
            vals=vals_stub,
            sig_meta={},
            now_utc=now_t,
            penta_sleeves={"london_gold_breakout", "connors_rsi2_equity", "fx_carry_momentum"},
        )
    assert blk6 is False
