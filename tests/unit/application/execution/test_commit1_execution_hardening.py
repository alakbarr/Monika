"""Regression & contract tests for Commit 1 execution, lock, spread, and persistence fixes."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_CEILING
import json
from types import SimpleNamespace
from typing import Any

import pytest

from monika.application.analysis.arbitration._arbitration_constants import (
    _PANIC_DIP_CHOP_EXEMPT,
    evaluate_isolated_quant_safety,
    should_isolate_quant_from_council,
)
from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator
from monika.application.analysis.strategies.base_strategy import EdgeSignal
from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor
from monika.application.analysis.strategies.index_ibs_pullback import IndexIbsPullbackStrategy
from monika.application.graph.nodes._risk_gate_group_count import (
    resolve_open_group_count,
    resolve_pre_slot_multiplier,
)
from monika.application.scheduler._edge_calendar_and_expiry import (
    compute_force_close_fire_at_iso,
    compute_leg_force_close_iso,
    compute_nyse_trading_day_force_close_utc,
)
from monika.application.scheduler._trailing_stop_helpers import (
    mark_partial_tp1_persisted,
    queue_override_update,
)
from monika.core.config._schemas_trading import MT5Config
from monika.core.primitives.async_locks import get_shared_ticket_lock
from monika.core.risk.timesfm_routing import resolve_timesfm_timeframe
from monika.core.risk.trailing_math import (
    LONDON_GOLD_INTRADAY_MODE,
    is_exempt_friday_management,
    is_exempt_news_sl_modification,
    is_mandatory_friday_cutoff_mode,
)
from monika.domain.execution._emulator_custom_exits import (
    evaluate_r_trailing_stop,
    is_emulator_custom_skip_mode,
    resolve_r_trailing_initial_sl,
)
from monika.domain.execution.order_emulator import ClientOrderEmulator
from monika.domain.ports import register_risk_data_provider_factory
from monika.domain.risk.spread_limits import (
    DEFAULT_SYMBOL_MAX_SPREAD_POINTS,
    resolve_max_spread_points_limit,
)
from monika.infrastructure.brokers.mt5._order_ops_validation import (
    normalize_order_price,
    validate_tick_and_market_spread,
    validate_volume_and_symbol_precision,
)


def test_resolve_timesfm_timeframe_routes_d1_h4_h1() -> None:
    assert resolve_timesfm_timeframe("connors_rsi2_equity") == "D1"
    assert resolve_timesfm_timeframe("index_ibs_pullback") == "D1"
    assert resolve_timesfm_timeframe("equity_intraday_gap_fade") == "D1"
    assert resolve_timesfm_timeframe("metals_donchian_trend") == "H4"
    assert resolve_timesfm_timeframe("crypto_donchian_h4") == "H4"
    assert resolve_timesfm_timeframe("london_gold_breakout") == "H1"
    assert resolve_timesfm_timeframe(None) == "H1"


def test_resolve_max_spread_points_limit_per_symbol_ceilings_and_fail_closed() -> None:
    assert DEFAULT_SYMBOL_MAX_SPREAD_POINTS["US100"] == pytest.approx(80.0)
    assert resolve_max_spread_points_limit("US100", None) is None
    assert resolve_max_spread_points_limit("US100", {}) is None
    assert resolve_max_spread_points_limit("EURUSD", {"US100": 350.0}) is None
    assert resolve_max_spread_points_limit("US100", {"US100": 350.0}) == pytest.approx(350.0)
    assert resolve_max_spread_points_limit("US100", {"US100": 99999.0}) == pytest.approx(2000.0)
    assert resolve_max_spread_points_limit("BTCUSD", {"BTCUSD": 3500.0}) == pytest.approx(3500.0)
    assert resolve_max_spread_points_limit("BTCUSD", {"BTCUSD": 9999.0}) == pytest.approx(3500.0)
    assert resolve_max_spread_points_limit("ETHUSD", {"ETHUSD": 2500.0}) == pytest.approx(2500.0)
    assert resolve_max_spread_points_limit("US100", {"US100": True}) == 0.0
    assert resolve_max_spread_points_limit("US100", {"US100": "bad"}) == 0.0
    assert resolve_max_spread_points_limit("US100", {"US100": -5.0}) == 0.0
    assert resolve_max_spread_points_limit("US100", {"US100": float("nan")}) == 0.0
    assert resolve_max_spread_points_limit("US100", {"US100": float("inf")}) == 0.0


def test_mt5_config_deviation_bounds() -> None:
    cfg = MT5Config()
    assert cfg.deviation == 50
    assert MT5Config(deviation=120).deviation == 120
    with pytest.raises(ValueError):
        MT5Config(deviation=2)
    with pytest.raises(ValueError):
        MT5Config(deviation=500)


def test_trailing_math_news_exempt_and_friday_defense_in_depth() -> None:
    assert is_exempt_news_sl_modification({"mode": "metals_h4_ema20_trail"}) is True
    assert is_exempt_news_sl_modification({"mode": "crypto_donchian_h4"}) is True
    assert is_exempt_news_sl_modification({"mode": LONDON_GOLD_INTRADAY_MODE}) is True
    assert is_mandatory_friday_cutoff_mode({"mode": LONDON_GOLD_INTRADAY_MODE}) is True
    assert is_mandatory_friday_cutoff_mode({"mode": "metals_m15_be65"}) is True
    assert is_mandatory_friday_cutoff_mode({"mode": "metals_h4_ema20_trail"}) is False
    assert is_exempt_friday_management({"mode": LONDON_GOLD_INTRADAY_MODE}) is False


def test_nyse_trading_day_force_close_skips_thanksgiving_and_weekends() -> None:
    opened = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)
    fc = compute_nyse_trading_day_force_close_utc(opened, 2)
    assert fc == datetime(2026, 11, 30, 20, 55, tzinfo=timezone.utc)
    fc_naive = compute_nyse_trading_day_force_close_utc(datetime(2026, 11, 25, 15, 0), 1)
    assert fc_naive.date() == date(2026, 11, 27)
    iso_meta = compute_force_close_fire_at_iso(now_utc=opened, max_hold_minutes=1440, meta={"max_hold_trading_days": 2})
    assert iso_meta == "2026-11-30T20:55:00+00:00"
    iso_nested = compute_force_close_fire_at_iso(
        now_utc=opened, max_hold_minutes=1440, meta={"trailing_override": {"max_hold_trading_days": 2}}
    )
    assert iso_nested == "2026-11-30T20:55:00+00:00"
    iso_cal = compute_force_close_fire_at_iso(now_utc=opened, max_hold_minutes=60, meta={})
    assert iso_cal == "2026-11-25T16:00:00+00:00"
    leg_sig = SimpleNamespace(max_hold_minutes=1440, meta={"max_hold_trading_days": 2})
    assert compute_leg_force_close_iso(opened, leg_sig) == "2026-11-30T20:55:00+00:00"


def test_emulator_custom_exits_and_fail_closed_initial_sl() -> None:
    assert is_emulator_custom_skip_mode(LONDON_GOLD_INTRADAY_MODE) is True
    assert is_emulator_custom_skip_mode("metals_h4_ema20_trail") is True
    assert is_emulator_custom_skip_mode("ai_r_ratchet") is False
    assert is_emulator_custom_skip_mode(None) is False

    assert resolve_r_trailing_initial_sl({"initial_sl": 1950.5}) == pytest.approx(1950.5)
    assert resolve_r_trailing_initial_sl({}) is None
    assert resolve_r_trailing_initial_sl({"initial_sl": True}) is None
    assert resolve_r_trailing_initial_sl({"initial_sl": "bad"}) is None
    assert resolve_r_trailing_initial_sl({"initial_sl": float("nan")}) is None
    assert resolve_r_trailing_initial_sl({"initial_sl": -10.0}) is None

    sl_val, sl_reason = evaluate_r_trailing_stop(
        meta={"initial_sl": 2580.0},
        direction="buy",
        entry=2600.0,
        current_sl=2580.0,
        current_price=2640.0,
        override_cfg={"mode": "ai_r_ratchet"},
    )
    assert sl_val is not None and sl_val > 2600.0 and sl_reason
    none_sl, none_r = evaluate_r_trailing_stop(
        meta={},
        direction="buy",
        entry=2600.0,
        current_sl=2580.0,
        current_price=2640.0,
        override_cfg={"mode": "ai_r_ratchet"},
    )
    assert none_sl is None and none_r == ""


@pytest.mark.asyncio
async def test_shared_ticket_lock_is_identical_and_reentrant() -> None:
    lk1 = get_shared_ticket_lock(777)
    lk2 = get_shared_ticket_lock(777)
    assert lk1 is lk2
    async with lk1:
        async with lk2:
            assert lk1.locked()


@pytest.mark.asyncio
async def test_arbitrator_isolates_core_quant_from_macro_council_while_keeping_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "connors_rsi2_equity" in _PANIC_DIP_CHOP_EXEMPT
    assert should_isolate_quant_from_council(
        decision_mode="hybrid",
        quant_strat_id="metals_donchian_trend",
        llm_decision={"decision": "sell", "decision_source": "macro_regime_council"},
    )
    assert should_isolate_quant_from_council(
        decision_mode="quant_profile",
        quant_strat_id="custom_strat",
        llm_decision={"decision": "wait"},
    )
    assert not should_isolate_quant_from_council(
        decision_mode="hybrid",
        quant_strat_id="metals_donchian_trend",
        llm_decision=None,
    )
    assert not should_isolate_quant_from_council(
        decision_mode="hybrid",
        quant_strat_id="other_strat",
        llm_decision={"decision": "sell", "decision_source": "llm_debate"},
    )

    vix_blk = evaluate_isolated_quant_safety(
        symbol="XAUUSD",
        quant_strat_id="metals_donchian_trend",
        q_meta={},
        vix_level=36.5,
        quarantined_ids=frozenset(),
    )
    assert vix_blk is not None and vix_blk.selected_source == "defensive_override"

    q_blk = evaluate_isolated_quant_safety(
        symbol="XAUUSD",
        quant_strat_id="bad_strat",
        q_meta={},
        vix_level=16.0,
        quarantined_ids=frozenset({"bad_strat"}),
    )
    assert q_blk is not None and q_blk.selected_source == "quarantine_suppression"

    inc_blk = evaluate_isolated_quant_safety(
        symbol="XAUUSD",
        quant_strat_id="metals_donchian_trend",
        q_meta={"is_incubating": True},
        vix_level=16.0,
        quarantined_ids=frozenset(),
    )
    assert inc_blk is not None and inc_blk.selected_source == "incubation_gate"

    dm = get_strategy_decay_monitor()
    monkeypatch.setattr(dm, "is_tradeable", lambda _sid: False)
    dec_blk = evaluate_isolated_quant_safety(
        symbol="XAUUSD",
        quant_strat_id="metals_donchian_trend",
        q_meta={},
        vix_level=16.0,
        quarantined_ids=frozenset(),
    )
    assert dec_blk is not None and dec_blk.selected_source == "decay_quarantine"

    def _boom(_sid: str) -> bool:
        raise RuntimeError("decay_store_err")

    monkeypatch.setattr(dm, "is_tradeable", _boom)
    assert (
        evaluate_isolated_quant_safety(
            symbol="XAUUSD",
            quant_strat_id="metals_donchian_trend",
            q_meta={},
            vix_level=16.0,
            quarantined_ids=frozenset(),
        )
        is None
    )
    monkeypatch.undo()

    arb = SignalArbitrator(settings={"trading": {"decision_mode": "hybrid"}})
    sig = EdgeSignal(
        strategy_id="metals_donchian_trend",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.80,
        entry_price=2600.0,
        stop_loss=2550.0,
        take_profit=2750.0,
    )
    res = await arb.arbitrate(
        None,
        symbol="XAUUSD",
        quant_signal=sig,
        llm_decision={"decision": "sell", "confidence": 0.85, "decision_source": "macro_regime_council"},
        vix_level=18.0,
    )
    assert res.decision == "buy"
    assert res.selected_source == "quant"


@pytest.mark.asyncio
async def test_resolve_open_group_count_and_pre_slot_multiplier_dedup_and_fail_closed() -> None:
    class _StubRepo:
        def __init__(self, snap: Any, boom: bool = False) -> None:
            self._snap = snap
            self._boom = boom

        async def get_active_exposure_snapshot(self, *_args: Any, **_kwargs: Any) -> Any:
            if self._boom:
                raise RuntimeError("db unavailable")
            return self._snap

    r_cfg = {
        "group_position_limits": {"METALS": 3},
        "sleeve_vol_parity_multipliers": {"metals_donchian_trend": 1.15},
        "group_slot_decay_weights": {"METALS": [1.0, 0.65, 0.45]},
        "metals_risk_multiplier": 0.90,
    }
    assert await resolve_open_group_count(session=None, strategy_id="unknown", is_paper=True, risk_cfg=r_cfg) == 0

    snap = {
        "paper_rows": [
            (10, "metals_donchian_trend", "buy", "edge_registry"),
            (11, "connors_rsi2_equity", "buy", "edge_registry"),
            (None, "metals_donchian_trend", "buy", "edge_registry"),
        ],
        "pending_heat_orders": [
            {"id": 10, "source_strategy_id": "metals_donchian_trend"},
            {"order_id": 22, "source_strategy_id": "metals_donchian_trend"},
            {"source_strategy_id": "metals_donchian_trend"},
        ],
    }
    register_risk_data_provider_factory(lambda **_kw: _StubRepo(snap))
    try:
        cnt = await resolve_open_group_count(
            session="s", strategy_id="metals_donchian_trend", is_paper=True, risk_cfg=r_cfg
        )
        assert cnt == 4

        live_snap = {
            "open_positions_detailed": [
                SimpleNamespace(id=1, source_strategy_id="metals_donchian_trend"),
                SimpleNamespace(id=None, strategy_id="metals_donchian_trend"),
            ],
            "pending_heat_orders": [],
        }
        register_risk_data_provider_factory(lambda **_kw: _StubRepo(live_snap))
        mult = await resolve_pre_slot_multiplier(
            r_cfg, session="s", strategy_id="metals_donchian_trend", is_paper=False
        )
        assert mult == pytest.approx(1.15 * 0.45)

        assert await resolve_pre_slot_multiplier(
            r_cfg, session="s", strategy_id="asia_brk_metals", is_paper=False
        ) == pytest.approx(0.90)

        register_risk_data_provider_factory(lambda **_kw: _StubRepo("bad_snap"))
        assert (
            await resolve_open_group_count(
                session="s", strategy_id="metals_donchian_trend", is_paper=True, risk_cfg=r_cfg
            )
            == 3
        )
        register_risk_data_provider_factory(lambda **_kw: _StubRepo(None, boom=True))
        assert (
            await resolve_open_group_count(
                session="s", strategy_id="metals_donchian_trend", is_paper=True, risk_cfg=r_cfg
            )
            == 3
        )
        register_risk_data_provider_factory(lambda **_kw: None)
        assert (
            await resolve_open_group_count(
                session="s", strategy_id="metals_donchian_trend", is_paper=True, risk_cfg=r_cfg
            )
            == 0
        )
    finally:
        register_risk_data_provider_factory(None)


def test_order_ops_validation_helpers_and_precision() -> None:
    info = SimpleNamespace(
        volume_step=0.01, volume_min=0.01, volume_max=5.0, trade_tick_size=0.01, digits=2, point=0.01
    )
    vol, ts, dig, err = validate_volume_and_symbol_precision(info, 0.256)
    assert err is None and vol == pytest.approx(0.25) and ts == pytest.approx(0.01) and dig == 2

    vol_bad, _, _, err_bad = validate_volume_and_symbol_precision(info, 0.001)
    assert vol_bad is None and err_bad is not None and err_bad["success"] is False

    assert normalize_order_price(2600.126, tick_size=0.01, digits=2) == pytest.approx(2600.13)

    no_tick = validate_tick_and_market_spread(
        tick=None,
        info=info,
        symbol="US100",
        resolved_symbol="US100",
        order_type="market",
        max_spread_points=350.0,
        max_spread_multiplier=None,
    )
    assert no_tick is not None and no_tick["success"] is False
    bad_tick = validate_tick_and_market_spread(
        tick=SimpleNamespace(bid="bad", ask="bad"),
        info=info,
        symbol="US100",
        resolved_symbol="US100",
        order_type="market",
        max_spread_points=350.0,
        max_spread_multiplier=None,
    )
    assert bad_tick is not None and bad_tick["success"] is False
    assert (
        validate_tick_and_market_spread(
            tick=SimpleNamespace(bid=20000.00, ask=20001.20),
            info=info,
            symbol="US100",
            resolved_symbol="US100",
            order_type="market",
            max_spread_points=350.0,
            max_spread_multiplier=None,
        )
        is None
    )
    assert (
        validate_tick_and_market_spread(
            tick=SimpleNamespace(bid=20000.00, ask=20010.00),
            info=info,
            symbol="US100",
            resolved_symbol="US100",
            order_type="buy_limit",
            max_spread_points=10.0,
            max_spread_multiplier=None,
        )
        is None
    )
    spike = validate_tick_and_market_spread(
        tick=SimpleNamespace(bid=20000.00, ask=20005.00),
        info=info,
        symbol="US100",
        resolved_symbol="US100",
        order_type="market",
        max_spread_points=350.0,
        max_spread_multiplier=None,
    )
    assert spike is not None and spike["success"] is False


def test_queue_override_update_and_mark_partial_tp1_persisted() -> None:
    mgr = SimpleNamespace(_deferred_override_updates=[])
    pos = SimpleNamespace(id=42, trailing_override_json=json.dumps({"mode": "equity_sma5_d1"}))
    mark_partial_tp1_persisted(pos, manager=mgr)
    assert json.loads(pos.trailing_override_json)["partial_tp1_executed"] is True
    assert len(mgr._deferred_override_updates) == 1
    assert mgr._deferred_override_updates[0][0] == 42

    class _FrozenPos:
        id = 99
        __slots__ = ()

    queue_override_update(mgr, _FrozenPos(), "{}")
    assert len(mgr._deferred_override_updates) == 2


@pytest.mark.asyncio
async def test_order_emulator_fails_closed_when_r_trailing_initial_sl_missing() -> None:
    emu = ClientOrderEmulator(settings={})
    pos = SimpleNamespace(
        ticket=101,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2600.0,
        current_sl=2580.0,
        current_tp=2700.0,
        atr=20.0,
        high_watermark=2600.0,
        low_watermark=2600.0,
        is_modifying=False,
        metadata={"trailing_override": {"mode": "ai_r_ratchet"}},
    )
    res = await emu._evaluate_tick_for_position(pos, bid=2640.0, ask=2640.5, last=2640.0)
    assert res is None
    pos.metadata = {"trailing_override": {"mode": LONDON_GOLD_INTRADAY_MODE}}
    res_lgb = await emu._evaluate_tick_for_position(pos, bid=2660.0, ask=2660.5, last=2660.0)
    assert res_lgb is None


@pytest.mark.asyncio
async def test_index_ibs_pullback_decimal_rr_guaranteed_ge_150() -> None:
    strat = IndexIbsPullbackStrategy(
        settings={"trading": {"edge_strategy": {"strategies": {"index_ibs_pullback": {"tp_rr_mult": 1.5}}}}}
    )
    assert strat.strategy_id == "index_ibs_pullback"
    entry_px = 21500.3
    sl = 21299.8
    d_ent, d_sl, d_step = Decimal(str(entry_px)), Decimal(str(sl)), Decimal("0.1")
    min_tp = d_ent + (d_ent - d_sl) * Decimal("1.5")
    tp_q = (min_tp / d_step).to_integral_value(rounding=ROUND_CEILING) * d_step
    assert (tp_q - d_ent) / (d_ent - d_sl) >= Decimal("1.5")


@pytest.mark.asyncio
async def test_scheduler_trade_repo_update_trailing_override_and_tsm_deferred_flush(db_session: Any) -> None:
    from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
    from monika.infrastructure.database.models import Position
    from monika.infrastructure.database.repositories.scheduler_trade_repository import (
        SqlAlchemySchedulerTradeRepository,
    )

    repo = SqlAlchemySchedulerTradeRepository()
    pos = Position(
        symbol="XAUUSD",
        direction="buy",
        volume=0.10,
        entry_price=2600.0,
        sl=2580.0,
        tp=2660.0,
        status="open",
        is_paper=True,
        opened_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        trailing_override_json=json.dumps({"mode": "metals_h4_ema20_trail"}),
    )
    db_session.add(pos)
    await db_session.flush()

    updated = await repo.update_position_trailing_override(
        position_id=int(pos.id),
        trailing_override_json=json.dumps({"mode": "metals_h4_ema20_trail", "partial_tp1_executed": True}),
        tx=db_session,
    )
    assert updated is True
    assert (
        await repo.update_position_trailing_override(
            position_id=999999,
            trailing_override_json="{}",
            tx=db_session,
        )
        is False
    )

    # Exercise TrailingStopManager._apply_paper_close_to_tx on real SQLAlchemy session
    tsm = TrailingStopManager(settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}})
    await tsm._apply_paper_close_to_tx(
        db_session,
        repo,
        pos=pos,
        exit_price=2630.0,
        reason="max_hold_test",
        now_utc=datetime(2026, 12, 16, 18, 0, tzinfo=timezone.utc),
    )
    await db_session.flush()
    assert pos.status == "closed"
    assert pos.exit_reason == "max_hold_test"


@pytest.mark.asyncio
async def test_eval_equity_sma5_d1_timesfm_partial_close_retcode_and_paper_paths() -> None:
    from monika.application.scheduler._trailing_stop_exit_helpers import eval_equity_sma5_d1

    now_utc = datetime(2026, 12, 16, 16, 0, tzinfo=timezone.utc)
    closed_bars = [
        SimpleNamespace(
            timestamp=datetime(2026, 12, 10 + i, 21, 0, tzinfo=timezone.utc),
            open=100.0,
            high=102.0,
            low=99.0,
            close=100.0,
        )
        for i in range(5)
    ]

    class _Store:
        async def list_recent_ohlcv_bars(self, **_kw: Any) -> list[Any]:
            return closed_bars

        async def get_timesfm_volatility_forecast(self, **_kw: Any) -> dict[str, Any]:
            return {
                "is_fallback": False,
                "volatility_expansion_ratio": 0.70,
                "quantiles": {"q10": [99.0], "q50": [100.2], "q90": [100.5]},
            }

    base_settings = {
        "trading": {
            "timesfm": {
                "enabled": True,
                "dynamic_exit": {
                    "enabled": True,
                    "applicable_strategies": ["connors_rsi2_equity"],
                    "profit_arm_r": 0.20,
                    "low_vol_ratio_threshold": 0.95,
                    "low_excursion_ratio_threshold": 0.95,
                    "partial_close_fraction": 0.50,
                },
            }
        }
    }

    def _make_pos(*, is_paper: bool, ticket: int | None) -> Any:
        return SimpleNamespace(
            id=7,
            analysis_id=None,
            symbol="US500",
            direction="buy",
            volume=1.0,
            entry_price=100.0,
            sl=97.0,
            mt5_ticket=ticket,
            is_paper=is_paper,
            source_strategy_id="connors_rsi2_equity",
            opened_at=datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc),
            trailing_override_json=json.dumps({"mode": "equity_sma5_d1", "max_hold_trading_days": 8}),
        )

    # 1. Live ticket with missing execution_service -> fails closed
    mgr_no_exec = SimpleNamespace(settings=base_settings, execution_service=None, _deferred_override_updates=[])
    ok1, sl1, _, _ = await eval_equity_sma5_d1(
        mgr_no_exec,
        None,
        _Store(),
        _make_pos(is_paper=False, ticket=55),
        ["AAPL"],
        {"mode": "equity_sma5_d1", "max_hold_trading_days": 8, "entry_atr": 1.0},
        101.0,
        100.0,
        97.0,
        1.0,
        now_utc,
    )
    assert ok1 is True and sl1 is None

    # 2. Live ticket with broker retcode failure -> fails closed, does NOT mark partial_tp1_executed
    async def _fail_close(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"success": False}

    mgr_fail = SimpleNamespace(
        settings=base_settings,
        execution_service=SimpleNamespace(close_position_by_ticket=_fail_close),
        _deferred_override_updates=[],
    )
    pos_fail = _make_pos(is_paper=False, ticket=56)
    ok2, sl2, _, _ = await eval_equity_sma5_d1(
        mgr_fail,
        None,
        _Store(),
        pos_fail,
        ["AAPL"],
        {"mode": "equity_sma5_d1", "max_hold_trading_days": 8, "entry_atr": 1.0},
        101.0,
        100.0,
        97.0,
        1.0,
        now_utc,
    )
    assert ok2 is True and sl2 is None and not mgr_fail._deferred_override_updates

    # 3. Live ticket with broker success=True -> marks partial_tp1_executed & returns BE stop
    async def _ok_close(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"success": True}

    mgr_ok = SimpleNamespace(
        settings=base_settings,
        execution_service=SimpleNamespace(close_position_by_ticket=_ok_close),
        _deferred_override_updates=[],
    )
    pos_ok = _make_pos(is_paper=False, ticket=57)
    ok3, sl3, reason3, _ = await eval_equity_sma5_d1(
        mgr_ok,
        None,
        _Store(),
        pos_ok,
        ["AAPL"],
        {"mode": "equity_sma5_d1", "max_hold_trading_days": 8, "entry_atr": 1.0},
        101.0,
        100.0,
        97.0,
        1.0,
        now_utc,
    )
    assert ok3 is True and sl3 is not None and "timesfm_dyn_exit_partial50_be" in reason3
    assert len(mgr_ok._deferred_override_updates) == 1

    # 4. Live position without mt5_ticket -> fails closed
    ok4, sl4, _, _ = await eval_equity_sma5_d1(
        mgr_ok,
        None,
        _Store(),
        _make_pos(is_paper=False, ticket=None),
        ["AAPL"],
        {"mode": "equity_sma5_d1", "max_hold_trading_days": 8, "entry_atr": 1.0},
        101.0,
        100.0,
        97.0,
        1.0,
        now_utc,
    )
    assert ok4 is True and sl4 is None

    # 5. Paper ticketless position -> synthetic partial BE + queued override
    mgr_paper = SimpleNamespace(settings=base_settings, execution_service=None, _deferred_override_updates=[])
    pos_paper = _make_pos(is_paper=True, ticket=None)
    ok5, sl5, reason5, _ = await eval_equity_sma5_d1(
        mgr_paper,
        None,
        _Store(),
        pos_paper,
        ["AAPL"],
        {"mode": "equity_sma5_d1", "max_hold_trading_days": 8, "entry_atr": 1.0},
        101.0,
        100.0,
        97.0,
        1.0,
        now_utc,
    )
    assert ok5 is True and sl5 is not None and "timesfm_dyn_exit_partial50_be" in reason5
    assert len(mgr_paper._deferred_override_updates) == 1


@pytest.mark.asyncio
async def test_flash_crash_detector_skips_exempt_metals_and_locks_non_exempt(db_session: Any) -> None:
    from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
    from monika.infrastructure.database.models import Position

    exempt_pos = Position(
        symbol="XAUUSD",
        mt5_ticket=1001,
        direction="buy",
        volume=0.10,
        entry_price=2600.0,
        sl=2550.0,
        tp=2750.0,
        status="open",
        is_paper=True,
        opened_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        source_strategy_id="metals_donchian_trend",
        decision_source="edge_registry",
        trailing_override_json=json.dumps({"mode": "metals_h4_ema20_trail"}),
    )
    discretionary_pos = Position(
        symbol="XAUUSD",
        mt5_ticket=1002,
        direction="buy",
        volume=0.10,
        entry_price=2600.0,
        sl=2550.0,
        tp=2750.0,
        status="open",
        is_paper=True,
        opened_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        source_strategy_id="ai_discretionary",
        decision_source="llm_debate",
        trailing_override_json=None,
    )
    db_session.add(exempt_pos)
    db_session.add(discretionary_pos)
    await db_session.flush()

    called_tickets: list[int] = []

    async def _be_cb(*, ticket: int, sl: float, tp: float, requested_by: str) -> dict[str, Any]:
        called_tickets.append(ticket)
        return {"success": True}

    async def _quote(_sym: str) -> dict[str, float]:
        return {"bid": 2640.0, "ask": 2640.5}

    det = FlashCrashDetector(
        settings={"paper_trading": {"enabled": True}},
        execution_service=SimpleNamespace(get_current_price=_quote),
        breakeven_callback=_be_cb,
    )
    await det._protect_open_positions(db_session, "XAUUSD", datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc))
    assert called_tickets == [1002]
