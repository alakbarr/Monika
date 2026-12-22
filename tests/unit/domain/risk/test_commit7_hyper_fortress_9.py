"""Unit tests for Commit 7: CPPI/VIX3M/JPY-caps, US equity exclusivity, and E8/E5/E3 engines."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.analytics._paper_d1_atr_exit import apply_d1_atr_trail_paper_exit
from monika.application.analysis.council._track1_decision_cascade import build_track1_decision_questions
from monika.application.analysis.council.cognitive_strategy_auditor import _enforce_e8_track1_fail_closed
from monika.application.analysis.strategies.base_strategy import CandleDict
from monika.application.analysis.strategies.connors_rsi2_equity import _resolve_live_open_quote
from monika.application.analysis.strategies.crypto_asymmetric_trend import CryptoAsymmetricTrendStrategy
from monika.application.analysis.strategies.equity_gap_fade_bear_short import EquityGapFadeBearShortStrategy
from monika.application.analysis.strategies.fx_yield_carry_jpy import FxYieldCarryJpyStrategy
from monika.application.backtest._london_gold_outcome import (
    evaluate_d1_atr_trail_bars,
    resolve_backtest_exit_config,
)
from monika.application.backtest.pit_quant_runner import (
    _dedupe_equity_signals,
    _pit_group_of,
)
from monika.application.scheduler._edge_strategy_evaluators import arbitrate_and_route_candidates
from monika.application.scheduler._trailing_stop_exit_helpers import eval_d1_atr_trail
from monika.application.scheduler.cppi_nav_sync import _fetch_live_balance_deals, _resolve_deals_since
from monika.application.scheduler.edge_strategy_runner import _is_slot_blocked_by_active
from monika.core.config._schemas_cppi import SelectiveVixShieldConfig
from monika.domain.risk._cppi_sizing_hook import apply_readonly_cppi_sizing
from monika.domain.risk.cppi_governor import evaluate_linear_cppi_multiplier
from monika.domain.risk.evaluators._council_risk_helpers import (
    check_per_leg_position_cap,
    classify_engine_leg,
    resolve_currency_concentration_limits,
)
from monika.domain.risk.evaluators._xau_exclusivity import (
    check_overlap_and_xau_exclusivity,
    check_us_equity_opposite_exclusivity,
)
from monika.domain.risk.portfolio_correlation_gate import (
    _get_jpy_directional_delta,
    check_single_proposal_concentration,
    filter_correlated_proposals,
)
from monika.domain.risk.selective_vix_shield import (
    evaluate_selective_vix_shield,
    extract_selective_vix_shield_config,
    is_strategy_vix_shielded,
)
from monika.infrastructure.brokers.mt5 import order_ops
from monika.infrastructure.database.models import MacroLiquidityCreditMetric, VIXData
from monika.infrastructure.database.repositories._vix_term_structure_query import query_vix_term_structure


def test_selective_vix_shield_and_schema() -> None:
    cfg_model = SelectiveVixShieldConfig(enabled=True)
    cfg = extract_selective_vix_shield_config({"selective_vix_shield": cfg_model})
    assert cfg is not None and cfg["enabled"] is True
    assert is_strategy_vix_shielded("connors_rsi2_equity", {"enabled": True}) is True
    assert is_strategy_vix_shielded("connors_rsi2_equity", {"enabled": False}) is False
    assert is_strategy_vix_shielded("equity_gap_fade_bear_short", cfg) is False
    assert evaluate_selective_vix_shield(
        strategy_id="equity_gap_fade_bear_short", vix=40.0, vix3m=25.0, trading_days_age=1, cfg=cfg
    ) == (1.0, "shield_exempt")
    assert evaluate_selective_vix_shield(
        strategy_id="connors_rsi2_equity", vix=20.0, vix3m=22.0, trading_days_age=1, cfg=cfg
    ) == (1.0, "vix_contango_ok")
    assert evaluate_selective_vix_shield(
        strategy_id="connors_rsi2_equity", vix=21.0, vix3m=20.0, trading_days_age=1, cfg=cfg
    ) == (0.75, "vix_mild_backwardation")
    assert evaluate_selective_vix_shield(
        strategy_id="connors_rsi2_equity", vix=24.0, vix3m=20.0, trading_days_age=1, cfg=cfg
    ) == (0.45, "vix_severe_backwardation")
    assert evaluate_selective_vix_shield(
        strategy_id="connors_rsi2_equity", vix=18.0, vix3m=20.0, trading_days_age=5, cfg=cfg
    ) == (0.75, "vix3m_stale_defensive")


@pytest.mark.asyncio
async def test_vix_term_structure_query_3day_weekend_and_asymmetric_gap(db_session: AsyncSession) -> None:
    fri = datetime(2026, 2, 13, 21, 0, tzinfo=timezone.utc)  # Fri before Presidents' Day (Mon 2026-02-16)
    tue = datetime(2026, 2, 17, 14, 30, tzinfo=timezone.utc)
    assert await query_vix_term_structure(db_session, as_of=tue) == (None, None, None)

    db_session.add(VIXData(date=fri, close=18.5))
    db_session.add(
        MacroLiquidityCreditMetric(metric_type="YAHOO_VIX3M", country="US", record_date=fri, value=20.0, unit="INDEX")
    )
    await db_session.flush()
    vix_v, vix3m_v, age = await query_vix_term_structure(db_session, as_of=tue)
    assert (vix_v, vix3m_v, age) == (18.5, 20.0, 1)

    old_d = datetime(2026, 2, 2, 21, 0, tzinfo=timezone.utc)
    await db_session.delete((await db_session.get(MacroLiquidityCreditMetric, 1)))
    await db_session.flush()
    db_session.add(
        MacroLiquidityCreditMetric(metric_type="YAHOO_VIX3M", country="US", record_date=old_d, value=20.0, unit="INDEX")
    )
    await db_session.flush()
    assert await query_vix_term_structure(db_session, as_of=tue) == (None, None, None)


@pytest.mark.asyncio
async def test_cppi_friday_exempt_live_fail_closed_and_nav_sync_sentinel() -> None:
    fri_dt = datetime(2026, 6, 5, 18, 0, tzinfo=timezone.utc)
    d_fx = evaluate_linear_cppi_multiplier(current_equity=10000, hwm_equity=10000, utc_now=fri_dt)
    d_cry = evaluate_linear_cppi_multiplier(
        current_equity=10000, hwm_equity=10000, utc_now=fri_dt, exempt_friday_cap=True
    )
    assert d_fx.friday_capped is True and float(d_fx.multiplier) == 1.0
    assert d_cry.friday_capped is False and float(d_cry.multiplier) == 1.4

    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    assert await _fetch_live_balance_deals(None, now - timedelta(days=1), now) == []
    assert await _fetch_live_balance_deals(SimpleNamespace(), now - timedelta(days=1), now) == []
    assert (
        await _fetch_live_balance_deals(
            SimpleNamespace(history_deals_get=lambda *_a: None), now - timedelta(days=1), now
        )
        is None
    )
    assert (
        await _fetch_live_balance_deals(
            SimpleNamespace(history_deals_get=lambda *_a: (_ for _ in ()).throw(RuntimeError("boom"))),
            now - timedelta(days=1),
            now,
        )
        is None
    )
    assert _resolve_deals_since({"updated_at": "bad"}, now) == now - timedelta(days=30)
    assert _resolve_deals_since({"updated_at": "2099-01-01T00:00:00"}, now) == now - timedelta(days=2)

    fake_repo = MagicMock()
    fake_repo.get_system_config_value = AsyncMock(return_value=None)
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=fake_repo):
        rp, _, meta = await apply_readonly_cppi_sizing(
            session=object(),
            symbol="EURUSD",
            account_equity=10000.0,
            risk_pct=1.0,
            risk_ceiling=1.5,
            risk_cfg={"cppi_governor": {"enabled": True, "stale_mtm_fallback_multiplier": 0.5}},
            settings_dict={},
            is_paper=False,
            is_backtest_run=False,
            as_of=datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc),
        )
    assert rp == pytest.approx(0.5)
    assert meta is not None and meta["state_source"] == "live_missing_nav_fail_closed"


@pytest.mark.asyncio
async def test_jpy_usd_cross_leg_concentration_and_us_equity_exclusivity() -> None:
    assert _get_jpy_directional_delta("USDJPY", "buy") == -1
    assert _get_jpy_directional_delta("EURJPY", "sell") == 1
    assert _get_jpy_directional_delta("EURUSD", "buy") == 0
    assert classify_engine_leg("equity_gap_fade_bear_short") == "us_equity"
    assert classify_engine_leg("fx_yield_carry_jpy") == "fx_carry"
    assert classify_engine_leg("crypto_asymmetric_trend") == "trend_crypto"
    assert resolve_currency_concentration_limits({"max_usd_exposure": 3, "max_jpy_exposure": 2}, 20.0) == (3, 2)

    ok_cap, _ = check_per_leg_position_cap(
        [{"symbol": "EURJPY", "source_strategy_id": "fx_yield_carry_jpy"}],
        source_strategy_id="fx_yield_carry_jpy",
        risk_cfg={"group_position_limits": {"FX_CROSSES": 1}},
    )
    assert ok_cap is False

    open_jpy = [
        {"symbol": "USDJPY", "direction": "buy", "source_strategy_id": "fx_yield_carry_jpy"},
        {"symbol": "EURJPY", "direction": "buy", "source_strategy_id": "ai_macro_council"},
    ]
    ok_j, msg_j = check_single_proposal_concentration(
        "GBPJPY", "buy", open_jpy, max_usd_exposure=3, max_jpy_exposure=2, source_strategy_id="fx_yield_carry_jpy"
    )
    assert ok_j is False and "JPY" in msg_j

    kept, rej = await filter_correlated_proposals(
        None,
        [("GBPJPY", {"decision": "buy", "confidence": 0.9, "source_strategy_id": "fx_yield_carry_jpy"})],
        max_usd_exposure=3,
        max_jpy_exposure=2,
        settings={"trading": {"risk": {"max_jpy_exposure": 2}}},
    )
    assert len(kept) == 1 and rej == []

    # US equity opposite-direction exclusivity across all 4 seams
    open_long = [{"symbol": "#AAPL", "source_strategy_id": "connors_rsi2_equity"}]
    ok_ex, _ = check_us_equity_opposite_exclusivity(
        open_long, symbol="#AAPL", source_strategy_id="equity_gap_fade_bear_short"
    )
    assert ok_ex is False
    ok_ov, _ = check_overlap_and_xau_exclusivity(
        open_long, symbol="#AAPL", source_strategy_id="equity_gap_fade_bear_short"
    )
    assert ok_ov is False
    assert _is_slot_blocked_by_active("equity_gap_fade_bear_short", {"connors_rsi2_equity"}) is True
    assert _is_slot_blocked_by_active("connors_rsi2_equity", {"equity_gap_fade_bear_short"}) is True

    runner = SimpleNamespace(settings={}, model_gateway=None)
    sig_l = SimpleNamespace(strategy_id="connors_rsi2_equity", direction="buy", confidence=0.8, meta={})
    sig_s = SimpleNamespace(strategy_id="equity_gap_fade_bear_short", direction="sell", confidence=0.8, meta={})
    await arbitrate_and_route_candidates(runner, AsyncMock(), "#AAPL", [sig_l, sig_s], 0.0, None)

    ded = _dedupe_equity_signals(
        [(0.9, 0.8, "#AAPL", "connors_rsi2_equity", sig_l), (0.8, 0.7, "#AAPL", "equity_gap_fade_bear_short", sig_s)],
        {},
    )
    assert ded == []
    assert _pit_group_of("USDJPY", "fx_yield_carry_jpy") == "FX_CROSSES"
    assert _pit_group_of("SOLUSD", "crypto_asymmetric_trend") == "CRYPTO"


@pytest.mark.asyncio
async def test_e8_e5_e3_strategies_track1_cutoff_and_mt5_guards() -> None:
    # Live sell quote fails closed when ask == bid
    _, _, gen_bad = _resolve_live_open_quote(
        "#AAPL",
        eff_settings={"_live_ticks": {"#AAPL": {"bid": 100.0, "ask": 100.0}}},
        trading_cfg={},
        today_bar=None,
        prev_close=98.0,
        direction="sell",
    )
    assert gen_bad is False
    px_ok, spr_ok, gen_ok = _resolve_live_open_quote(
        "#AAPL",
        eff_settings={"_live_ticks": {"#AAPL": {"bid": 100.0, "ask": 100.05}}},
        trading_cfg={},
        today_bar=None,
        prev_close=98.0,
        direction="sell",
    )
    assert (px_ok, round(spr_ok, 4), gen_ok) == (100.0, 0.05, True)

    qs = build_track1_decision_questions("#AAPL", "equity_gap_fade_bear_short", direction="sell")
    assert "has_short_squeeze_catalyst" in qs

    # E8 pre-audit cutoff veto and no-gateway veto
    late_et = datetime(2026, 6, 1, 13, 39, tzinfo=timezone.utc)  # 09:39 EDT
    v_late = await _enforce_e8_track1_fail_closed(
        candidate={"symbol": "#AAPL", "strategy_id": "equity_gap_fade_bear_short"},
        settings={},
        model_gateway=MagicMock(),
        macro_brief=None,
        telemetry=None,
        sizing_mode="shadow_telemetry",
        recent_symbol_news=None,
        manifest={},
        as_of=late_et,
    )
    assert v_late["approved"] is False and v_late["status"] == "e8_track1_fail_closed_veto"

    on_time_et = datetime(2026, 6, 1, 13, 35, tzinfo=timezone.utc)
    v_nogw = await _enforce_e8_track1_fail_closed(
        candidate={"symbol": "#AAPL", "strategy_id": "equity_gap_fade_bear_short"},
        settings={},
        model_gateway=None,
        macro_brief=None,
        telemetry=None,
        sizing_mode="shadow_telemetry",
        recent_symbol_news=None,
        manifest={},
        as_of=on_time_et,
    )
    assert v_nogw["approved"] is False and v_nogw["status"] == "e8_track1_fail_closed_veto"

    # E8 PIT evaluation valid bearish gap-up
    e8 = EquityGapFadeBearShortStrategy({})
    base_d1 = [
        CandleDict(
            timestamp=datetime(2025, 8, 1, 0, 0, tzinfo=timezone.utc) + timedelta(days=i),
            open=100.0 - i * 0.2,
            high=103.0 - i * 0.2,
            low=97.0 - i * 0.2,
            close=99.0 - i * 0.2,
            volume=1_000_000.0,
        )
        for i in range(210)
    ]
    prev_c = float(base_d1[-1].close)
    today_bar = CandleDict(
        timestamp=datetime(2026, 6, 1, 13, 30, tzinfo=timezone.utc),
        open=prev_c + 7.0,
        high=prev_c + 8.0,
        low=prev_c + 5.0,
        close=prev_c + 6.0,
        volume=100_000.0,
    )
    spx_d1 = [
        CandleDict(
            timestamp=datetime(2026, 4, 15, 0, 0, tzinfo=timezone.utc) + timedelta(days=i),
            open=5000.0,
            high=5025.0,
            low=4975.0,
            close=5000.0,
            volume=1000.0,
        )
        for i in range(30)
    ]
    spx_today = CandleDict(
        timestamp=datetime(2026, 6, 1, 13, 30, tzinfo=timezone.utc),
        open=5000.0,
        high=5010.0,
        low=4990.0,
        close=5000.0,
        volume=1000.0,
    )

    async def _e8_bars(_sess: object, sym: str, *_a: object, **_k: object) -> list[CandleDict]:
        return [*spx_d1, spx_today] if sym == "US500" else [*base_d1, today_bar]

    vix_e8 = [{"date": "2026-06-01", "close": 22.0}, {"date": "2026-05-29", "close": 22.0}]
    with (
        patch.object(e8, "get_historical_candles", _e8_bars),
        patch(
            "monika.application.analysis.strategies.equity_gap_fade_bear_short.get_macro_data_port",
            return_value=SimpleNamespace(get_vix_series=AsyncMock(return_value=vix_e8)),
        ),
    ):
        sig_e8 = await e8.evaluate(None, "#AAPL", {}, as_of=on_time_et)
    assert sig_e8.valid is True and sig_e8.direction == "sell"
    assert "mean_reversion" not in sig_e8.tags and "trend" not in sig_e8.tags

    # E5 descending datetime -> ascending date dedup
    e5 = FxYieldCarryJpyStrategy({})
    now_e5 = datetime(2026, 6, 1, 0, 10, tzinfo=timezone.utc)
    fake_yields = [
        {"date": now_e5 - timedelta(days=1 + i), "tenor": "10Y", "yield_percent": 4.8 - i * 0.02} for i in range(55)
    ]
    vix_calm = [{"date": now_e5 - timedelta(days=i), "close": 16.0} for i in range(8)]
    fake_macro = SimpleNamespace(
        get_treasury_yields=AsyncMock(return_value=fake_yields),
        get_vix_series=AsyncMock(return_value=vix_calm),
    )
    fx_bars = [
        CandleDict(
            timestamp=now_e5 - timedelta(days=75 - i),
            open=140.0 + i * 0.3,
            high=141.0 + i * 0.3,
            low=139.0 + i * 0.3,
            close=140.5 + i * 0.3,
            volume=1000.0,
        )
        for i in range(75)
    ]
    with patch(
        "monika.application.analysis.strategies.fx_yield_carry_jpy.get_macro_data_port", return_value=fake_macro
    ):
        with patch.object(e5, "get_historical_candles", AsyncMock(return_value=fx_bars)):
            sig_e5 = await e5.evaluate(None, "USDJPY", {}, as_of=now_e5)
    assert sig_e5.valid is True and sig_e5.direction == "buy"
    assert sig_e5.meta["trailing_override"]["exempt_news_close"] is True

    # E3 crypto pip-converted friction guard
    e3 = CryptoAsymmetricTrendStrategy({})
    cry_bars = [
        CandleDict(
            timestamp=now_e5 - timedelta(days=210 - i),
            open=100.0 + i * 1.5 + (i % 5) * 0.4,
            high=103.0 + i * 1.5 + (i % 5) * 0.4,
            low=98.0 + i * 1.5 + (i % 5) * 0.4,
            close=101.0 + i * 1.5 + (i % 5) * 0.4,
            volume=5000.0,
        )
        for i in range(210)
    ]
    dxy_e3 = [{"date": now_e5 - timedelta(days=i), "close": 100.0} for i in range(55)]
    macro_e3 = SimpleNamespace(
        get_vix_series=AsyncMock(return_value=vix_calm),
        get_latest_dxy=AsyncMock(return_value=dxy_e3),
    )
    with (
        patch.object(e3, "get_historical_candles", AsyncMock(return_value=cry_bars)),
        patch(
            "monika.application.analysis.strategies.crypto_asymmetric_trend.get_macro_data_port",
            return_value=macro_e3,
        ),
    ):
        sig_e3 = await e3.evaluate(None, "SOLUSD", {}, as_of=now_e5)
    assert sig_e3.valid is True and sig_e3.direction == "buy"
    assert sig_e3.meta["trailing_override"]["max_hold_calendar_days"] == 45

    # MT5 equity shortability & margin guards (mocking external MetaTrader5 module boundary)
    import sys

    fake_mt5 = SimpleNamespace(
        TRADE_ACTION_DEAL=1,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        ORDER_TIME_GTC=0,
        SYMBOL_TRADE_MODE_SHORTONLY=2,
        SYMBOL_TRADE_MODE_FULL=4,
        symbol_info=lambda _s: SimpleNamespace(
            volume_min=0.1,
            volume_max=10.0,
            volume_step=0.1,
            digits=2,
            point=0.01,
            trade_tick_size=0.01,
            trade_stops_level=0,
            trade_mode=1,  # LONGONLY
            filling_mode=1,
        ),
        symbol_info_tick=lambda _s: SimpleNamespace(bid=100.0, ask=100.05, last=100.0, time=1_700_000_000),
        order_calc_margin=lambda *_a: 50.0,
        symbol_select=lambda _s, _enable=True: True,
        symbols_get=lambda *a, **kw: (SimpleNamespace(name="#AAPL"),),
    )
    with patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
        res_long_only = order_ops._place_order("#AAPL", "sell", 0.1, None, 105.0, 95.0, "e8", "MARKET")
    assert res_long_only["error"] == "mt5_equity_long_only_short_blocked"

    fake_mt5_nomargin = SimpleNamespace(
        **{
            **fake_mt5.__dict__,
            "symbol_info": lambda _s: SimpleNamespace(
                volume_min=0.1,
                volume_max=10.0,
                volume_step=0.1,
                digits=2,
                point=0.01,
                trade_tick_size=0.01,
                trade_stops_level=0,
                trade_mode=4,
                filling_mode=1,
            ),
            "order_calc_margin": lambda *_a: None,
        }
    )
    with patch.dict(sys.modules, {"MetaTrader5": fake_mt5_nomargin}):
        res_nomargin = order_ops._place_order("#AAPL", "sell", 0.1, None, 105.0, 95.0, "e8", "MARKET")
    assert res_nomargin["error"] == "mt5_equity_short_margin_unavailable"


@pytest.mark.asyncio
async def test_d1_atr_trail_live_paper_and_backtest_parity() -> None:
    em, tf, hh = resolve_backtest_exit_config(
        strat_id="crypto_asymmetric_trend",
        dec_src="",
        symbol="BTCUSD",
        decision_mode="quant_profile",
        trading_cfg={},
        exit_mode=None,
        timeframe=None,
        max_holding_hours=None,
        default_max_holding_hours=72,
    )
    assert (em, tf, hh) == ("d1_atr_trail", "D1", 1200)

    bars = [
        SimpleNamespace(
            timestamp=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc) + timedelta(days=i),
            open=100.0 + i * 2.0,
            high=105.0 + i * 2.0,
            low=98.0 + i * 2.0,
            close=102.0 + i * 2.0,
        )
        for i in range(20)
    ]
    store = SimpleNamespace(list_recent_ohlcv_bars=AsyncMock(return_value=list(reversed(bars))))
    pos = SimpleNamespace(
        symbol="BTCUSD",
        direction="buy",
        entry_price=100.0,
        sl=80.0,
        opened_at=datetime(2026, 1, 10, 0, 0, tzinfo=timezone.utc),
    )
    handled, new_sl, reason, early = await eval_d1_atr_trail(
        SimpleNamespace(_close_position_with_paper_sync=AsyncMock(return_value=True)),
        AsyncMock(),
        store,
        pos,
        ["BTCUSD"],
        {"trail_mult": 2.5, "max_hold_calendar_days": 45},
        145.0,
        100.0,
        80.0,
        0.0,
        datetime(2026, 1, 21, 12, 0, tzinfo=timezone.utc),
    )
    assert handled is True and early is None and new_sl is not None and new_sl > 80.0 and "d1_atr_trail" in reason

    trailed: list[float] = []
    p_ev = SimpleNamespace(_bars_since_open=AsyncMock(return_value=bars))
    p_trade = SimpleNamespace(
        direction="buy",
        stop_loss=80.0,
        take_profit=250.0,
        opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
    )
    res_p, mod_p = await apply_d1_atr_trail_paper_exit(
        evaluator=p_ev,
        session=object(),
        trade=p_trade,
        override_cfg={"trail_mult": 2.5, "max_hold_calendar_days": 45},
        now=datetime(2026, 1, 21, 12, 0, tzinfo=timezone.utc),
        spread=0.0,
        trail_fn=lambda _t, sl: trailed.append(sl) or True,
        finalize_bar_close=AsyncMock(return_value={"closed": True}),
    )
    assert res_p is None and mod_p is True and trailed

    bt_ev = SimpleNamespace(_calculate_outcome=lambda _t, _ts, px, rsn, **_kw: {"exit_price": px, "exit_reason": rsn})
    bt_trade = SimpleNamespace(direction="buy", stop_loss=80.0, take_profit=250.0, entry_price=100.0)
    bt_out = evaluate_d1_atr_trail_bars(
        bt_ev,
        trade=bt_trade,
        bars=[
            SimpleNamespace(
                timestamp=datetime(2026, 2, 20, 0, 0, tzinfo=timezone.utc),
                open=140.0,
                high=142.0,
                low=138.0,
                close=141.0,
            )
        ],
        prior_bars=bars,
        trade_entry_time=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        spread_pip=0.0,
        apply_costs=False,
        atr_pips=None,
        strats_cfg={},
        strat_id="crypto_asymmetric_trend",
    )
    assert bt_out is not None and bt_out["exit_reason"] == "d1_atr_trail_max_hold"
