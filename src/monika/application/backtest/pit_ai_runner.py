"""AI confluence step mixin for PointInTimeBacktestEngine."""

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine


import monika.core.primitives.clock as clock
from monika.application.backtest._d1_session_helpers import evaluate_backtest_proposal
from monika.core.config.risk_defaults import (
    DEFAULT_ALLOW_HEDGING,
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
)
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.domain.ports.backtest_port import (
    BacktestTradeRecord as BacktestTrade,
    get_backtest_data_port,
)
from monika.domain.risk.evaluators.dual_track import (
    TRACK_AI,
    count_track_entries,
    evaluate_track_limit,
    is_hybrid_mode,
)
from monika.domain.risk.position_sizing import PositionSizer

logger = logging.getLogger("TradingAgent.PointInTimeBacktest")

_HYBRID_AI_BUDGET_DEFAULTS: Dict[str, float | int] = {
    "ai_council_max_concurrent": 4,
    "ai_daily_new_entry_heat_pct": 2.0,
    "ai_max_daily_trades": 5,
    "ai_council_risk_percent_per_trade": 0.90,
}


def _effective_ai_risk_cfg(cfg_settings: Dict[str, Any]) -> Dict[str, Any]:
    raw = (cfg_settings.get("trading") or {}).get("risk") or {}
    if not is_hybrid_mode(cfg_settings):
        return dict(raw)
    out = dict(raw)
    for k, v in _HYBRID_AI_BUDGET_DEFAULTS.items():
        if out.get(k) is None:
            out[k] = v
    return out


def _ai_daily_budget_store(engine: Any) -> Dict[Any, tuple[int, float]]:
    store = engine.__dict__.get("_pit_ai_daily_budget")
    if not isinstance(store, dict):
        store = {}
        engine.__dict__["_pit_ai_daily_budget"] = store
    return store


def _check_ai_track_admission(
    cfg_settings: Dict[str, Any],
    ai_risk_cfg: Dict[str, Any],
    open_snap: List[Dict[str, Any]],
    daily_store: Dict[Any, tuple[int, float]],
    day_key: Any,
    proposed_risk_pct: float,
) -> bool:
    if not is_hybrid_mode(cfg_settings):
        return True
    ai_open = count_track_entries(open_snap, TRACK_AI)
    ok_c, _ = evaluate_track_limit(ai_risk_cfg, TRACK_AI, "concurrent", ai_open, 1)
    if not ok_c:
        return False
    used_t, used_h = daily_store.get(day_key, (0, 0.0))
    ok_t, _ = evaluate_track_limit(ai_risk_cfg, TRACK_AI, "trades", used_t, 1)
    if not ok_t:
        return False
    ok_h, _ = evaluate_track_limit(ai_risk_cfg, TRACK_AI, "heat", used_h, proposed_risk_pct)
    return ok_h


def _record_ai_daily_entry(daily_store: Dict[Any, tuple[int, float]], day_key: Any, risk_pct: float) -> None:
    prev_t, prev_h = daily_store.get(day_key, (0, 0.0))
    daily_store[day_key] = (prev_t + 1, prev_h + risk_pct)


async def _gate_ai_confluence_entry(
    engine: "PointInTimeBacktestEngine",
    *,
    session: Any,
    cfg_gate: Any,
    cfg_settings: Dict[str, Any],
    symbol: str,
    direction: str,
    confluence_score: int,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    sizing: Any,
    current_time: datetime,
    open_snap: List[Dict[str, Any]],
) -> bool:
    if cfg_gate is None or not cfg_settings.get("backtest", {}).get("enforce_risk_gate", True):
        return True
    try:
        sim_analysis = SimpleNamespace(
            symbol=symbol,
            decision=direction,
            confluence_score=confluence_score,
            confidence=0.80,
            priced_in_score=3,
            decision_source="point_in_time_pipeline",
            source_strategy_id=AI_DISCRETIONARY_SLOT,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
        )
        verdict = await evaluate_backtest_proposal(
            cfg_gate,
            session=session,
            symbol=symbol,
            direction=direction,
            sizing=sizing,
            account_equity=engine.equity,
            analysis=sim_analysis,
            as_of=current_time,
            simulated_positions=open_snap,
            simulated_daily_pnl=engine._get_daily_pnl_for_dt(current_time),
            is_backtest=True,
            is_paper=True,
        )
        if not verdict.approved:
            logger.debug(f"RiskGate rejected backtest trade {symbol}: {verdict.rejection_reasons}")
            return False
        return True
    except Exception as gate_err:
        logger.warning(f"RiskGate check in backtest failed closed: {gate_err}")
        return False


def _tag_sizing_identity(sizing: Any, sid: str, dec_src: str) -> None:
    meta = getattr(sizing, "metadata", None)
    if isinstance(meta, dict):
        meta["source_strategy_id"] = sid
        meta["decision_source"] = dec_src


async def _pit_ai_runner__run_ai_confluence_step(
    self: "PointInTimeBacktestEngine",
    session: Any,
    symbols: List[str],
    current_time: datetime,
    active_positions: Dict[str, Dict[str, Any]],
    *,
    eff_settings: Optional[Dict[str, Any]] = None,
    eff_sizer: Optional[PositionSizer] = None,
    eff_gate: Optional[Any] = None,
) -> None:
    from monika.application.analysis.calculators.confluence_calculator import calculate_confluence
    from monika.application.analysis.calculators.daily_range_calculator import compute_daily_range_context
    from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime
    from monika.application.analysis.calculators.unified_threshold_calculator import (
        compute_unified_confluence_threshold,
    )
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol, symbol_query_aliases

    cfg_settings = eff_settings if eff_settings is not None else self.settings
    cfg_sizer = eff_sizer if eff_sizer is not None else self.sizer
    cfg_gate = eff_gate if eff_gate is not None else self.gate
    ai_trading_cfg = cfg_settings.get("trading", {}) if isinstance(cfg_settings, dict) else {}
    ai_risk_cfg = ai_trading_cfg.get("risk", {}) if isinstance(ai_trading_cfg, dict) else {}
    ai_engine = str(ai_trading_cfg.get("ai_engine") or "").strip().lower()
    if ai_engine == "macro_regime_council":
        await _run_macro_council_pit_step(
            self,
            session=session,
            symbols=symbols,
            current_time=current_time,
            active_positions=active_positions,
            cfg_settings=cfg_settings,
            cfg_sizer=cfg_sizer,
            cfg_gate=cfg_gate,
        )
        return
    allow_hedging = bool(ai_trading_cfg.get("allow_hedging", DEFAULT_ALLOW_HEDGING))
    ai_risk_cfg = _effective_ai_risk_cfg(cfg_settings)
    metals_cap = int(ai_risk_cfg.get("metals_max_concurrent", 3) or 3)
    ai_daily_store = _ai_daily_budget_store(self)
    ai_day_key = current_time.date()
    hybrid_ai_risk = (
        float(ai_risk_cfg["ai_council_risk_percent_per_trade"])
        if is_hybrid_mode(cfg_settings) and ai_risk_cfg.get("ai_council_risk_percent_per_trade") is not None
        else None
    )

    for symbol in symbols:
        ai_pos_key = f"{symbol}:{AI_DISCRETIONARY_SLOT}"
        if ai_pos_key in active_positions and active_positions[ai_pos_key].get("expiry", current_time) > current_time:
            continue
        if symbol in ("XAUUSD", "XAGUSD"):
            open_met = sum(
                1
                for v in active_positions.values()
                if v.get("symbol") in ("XAUUSD", "XAGUSD") and v.get("expiry", current_time) > current_time
            )
            if open_met >= metals_cap:
                continue

        is_eq = is_equity_cfd_symbol(symbol)
        tf_query = "D1" if is_eq else "H1"
        bar_cutoff = current_time - (timedelta(days=1) if is_eq else timedelta(hours=1))
        max_stale_secs = 96 * 3600 if is_eq else 14400
        sym_aliases = symbol_query_aliases(symbol)
        bt_port = get_backtest_data_port(session)
        raw_latest = (
            await bt_port.get_ohlcv_bars(sym_aliases, tf_query, end_date=bar_cutoff, limit=1, ascending=False)
            if bt_port is not None
            else []
        )
        latest_bar = SimpleNamespace(**raw_latest[0]) if raw_latest else None

        if not latest_bar:
            continue

        bar_ts = (
            latest_bar.timestamp.replace(tzinfo=timezone.utc)
            if latest_bar.timestamp.tzinfo is None
            else latest_bar.timestamp
        )
        if (current_time - bar_ts).total_seconds() > max_stale_secs:
            continue

        try:
            conf_res = await calculate_confluence(
                session=session,
                symbol=symbol,
                entry_price=latest_bar.close,
                settings=cfg_settings,
                as_of=current_time,
            )
            buy_score = conf_res.get("buy_potential_score", 0)
            sell_score = conf_res.get("sell_potential_score", 0)
            dom_dir = conf_res.get("dominant_direction")
            if dom_dir is None:
                dom_dir = (
                    "buy" if buy_score >= sell_score + 2 else ("sell" if sell_score >= buy_score + 2 else "neutral")
                )
            dom_dir_norm = str(dom_dir).lower()
            if dom_dir_norm == "buy":
                direction = "buy"
                confluence_score = buy_score
            elif dom_dir_norm == "sell":
                direction = "sell"
                confluence_score = sell_score
            else:
                direction = "neutral"
                confluence_score = max(buy_score, sell_score)
        except Exception as e:
            logger.debug(f"Point-in-time confluence calc failed for {symbol}: {e}")
            confluence_score = 0
            direction = "neutral"

        if direction not in ("buy", "sell"):
            continue

        try:
            req_threshold, _ = await compute_unified_confluence_threshold(
                session,
                symbol,
                cfg_settings,
                as_of=current_time,
                is_backtest=True,
                source_strategy_id=AI_DISCRETIONARY_SLOT,
            )
        except Exception:
            req_threshold = int(ai_trading_cfg.get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE))

        if not allow_hedging and any(
            v.get("symbol") == symbol
            and v.get("expiry", current_time) > current_time
            and str(v.get("direction") or "").lower() != direction
            for v in active_positions.values()
        ):
            continue

        try:
            regime_data = await classify_market_regime(session, symbol, cfg_settings, as_of=current_time)
            if regime_data.get("regime") == "VOLATILE_CHOP" or regime_data.get("volatility_chop", {}).get("chop_block"):
                continue
        except Exception as exc:
            logger.debug("PIT AI regime prescreen skipped for %s: %s", symbol, exc)

        if confluence_score < req_threshold:
            continue

        raw_next = (
            await bt_port.get_ohlcv_bars(sym_aliases, tf_query, start_date=current_time, limit=1, ascending=True)
            if bt_port is not None
            else []
        )
        next_bar = SimpleNamespace(**raw_next[0]) if raw_next else None
        if not next_bar:
            continue

        entry_price = float(next_bar.open)
        adr_ctx = await compute_daily_range_context(session, symbol, cfg_settings, as_of=current_time)
        sl_dist = 0.0
        if adr_ctx and "error" not in adr_ctx:
            if adr_ctx.get("target_sl_max_distance"):
                sl_dist = float(adr_ctx["target_sl_max_distance"])
            elif adr_ctx.get("adr", 0.0) > 0:
                sl_adr_pct = float(cfg_settings.get("trading", {}).get("risk", {}).get("intraday_max_sl_adr_pct", 0.75))
                sl_dist = float(adr_ctx["adr"]) * sl_adr_pct
        if sl_dist <= 0:
            sl_dist = entry_price * 0.0075
        tp_dist = round(sl_dist * 1.8, 6)

        if direction == "buy":
            stop_loss = entry_price - sl_dist
            take_profit = entry_price + tp_dist
        else:
            stop_loss = entry_price + sl_dist
            take_profit = entry_price - tp_dist

        sizing = await cfg_sizer.calculate_with_session(
            session=session,
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            account_equity=self.equity,
            risk_percent_override=hybrid_ai_risk,
            source_strategy_id=AI_DISCRETIONARY_SLOT,
            decision_source="point_in_time_pipeline",
            is_ai_discretionary=True,
            is_paper=True,
            as_of=current_time,
            is_backtest=True,
        )
        if not sizing.is_valid or sizing.recommended_lots <= 0:
            continue
        _tag_sizing_identity(sizing, AI_DISCRETIONARY_SLOT, "point_in_time_pipeline")
        ai_risk_pct = float(getattr(sizing, "risk_percent", 0.0) or 0.0)
        open_snap = self._active_positions_snapshot(active_positions, current_time)
        if not _check_ai_track_admission(cfg_settings, ai_risk_cfg, open_snap, ai_daily_store, ai_day_key, ai_risk_pct):
            continue

        if not await _gate_ai_confluence_entry(
            self,
            session=session,
            cfg_gate=cfg_gate,
            cfg_settings=cfg_settings,
            symbol=symbol,
            direction=direction,
            confluence_score=confluence_score,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            sizing=sizing,
            current_time=current_time,
            open_snap=open_snap,
        ):
            continue

        trade = BacktestTrade(
            symbol=symbol,
            direction=direction,
            entry_time=current_time,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            confidence=80,
            confluence_score=confluence_score,
            rationale=f"Point-in-time confluence={confluence_score} (req={req_threshold})",
            model_used="point_in_time_pipeline",
            source_strategy_id=AI_DISCRETIONARY_SLOT,
            decision_source="point_in_time_pipeline",
        )
        trade.executed_lots = sizing.recommended_lots
        expiry_dt = current_time + timedelta(hours=72)
        if self._evaluator is not None:
            try:
                outcome = await self._record_and_evaluate_trade(trade)
                expiry_dt = outcome["exit_time"] or expiry_dt
            except Exception as eval_err:
                logger.debug(f"Inline trade evaluation error: {eval_err}")
                self.trades.append(trade)
        else:
            self.trades.append(trade)
        _record_ai_daily_entry(ai_daily_store, ai_day_key, ai_risk_pct)
        active_positions[f"{symbol}:{AI_DISCRETIONARY_SLOT}"] = {
            "symbol": symbol,
            "source_strategy_id": AI_DISCRETIONARY_SLOT,
            "decision_source": "point_in_time_pipeline",
            "direction": direction,
            "volume": float(sizing.recommended_lots or 0.1),
            "entry_price": float(entry_price),
            "sl": float(stop_loss),
            "expiry": expiry_dt,
        }


async def _pit_ai_runner__run_full_mode(self: "PointInTimeBacktestEngine"):
    """
    Step-by-step point-in-time simulation adhering strictly to clock abstraction
    and database temporal limits (WHERE timestamp <= as_of_time).
    """
    trading_cfg = self.settings.get("trading", {})
    decision_mode = str(trading_cfg.get("decision_mode") or "ai_only").strip().lower()
    profile_name = str(trading_cfg.get("strategy_profile") or "ai_only").strip().lower()

    if decision_mode in ("quant_profile", "hybrid") or profile_name != "ai_only":
        await self._run_quant_profile_full_mode(decision_mode)
        return

    logger.debug(f"Running Full Mode (Point-in-Time Pipeline) from {self.start_date} to {self.end_date}")
    symbols = self.symbols or trading_cfg.get(
        "asset_universe", ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "XAUUSD", "BTCUSD"]
    )

    current_time = self.start_date
    active_positions: Dict[str, Dict[str, Any]] = {}
    self.__dict__["_pit_ai_daily_budget"] = {}

    async with self._open_session() as session:
        while current_time <= self.end_date:
            self._settle_trades_up_to(current_time)
            with clock.frozen_time(current_time):
                await self._run_ai_confluence_step(session, symbols, current_time, active_positions)

            current_time += timedelta(hours=self.step_hours)

    logger.debug(f"Full Mode generated {len(self.trades)} point-in-time trades across {len(symbols)} symbols.")


async def _pit_ai_runner_get_point_in_time_data(
    self: "PointInTimeBacktestEngine",
    session: Any,
    model_cls: Any,
    as_of: datetime,
    symbol: Optional[str] = None,
    vintage_date: Optional[datetime] = None,
    lookback_days: int = 30,
) -> List[Any]:
    """
    Query time series data with strict half-open window [as_of - lookback, as_of) (M7).
    Guarantees zero-lookahead bias and pins FRED/macro releases to vintage dates.
    """
    start_win = as_of - timedelta(days=lookback_days)
    effective_cutoff = min(as_of, vintage_date) if vintage_date else as_of

    bt_port = get_backtest_data_port(session)
    if bt_port is None:
        return []
    return await bt_port.query_point_in_time_records(model_cls, start_win, effective_cutoff, symbol=symbol)


async def _run_macro_council_pit_step(
    self: "PointInTimeBacktestEngine",
    *,
    session: Any,
    symbols: List[str],
    current_time: datetime,
    active_positions: Dict[str, Dict[str, Any]],
    cfg_settings: Dict[str, Any],
    cfg_sizer: PositionSizer,
    cfg_gate: Optional[Any],
) -> None:
    """Deterministic zero-lookahead Macro-Regime Council PIT step with CAP8 + quant_priority_exclusive."""
    import json as _json

    from monika.application.analysis.calculators.macro_regime_grounding import (
        TRACK_A_CRYPTO_SYMBOLS,
        TRACK_A_FX_MAJORS_SYMBOLS,
        TRACK_A_METALS_SYMBOLS,
        build_grounding_packet,
        evaluate_track_a_archetype_gate,
        normalize_track_a_archetype,
    )
    from monika.core.risk.quant_scorecard import (
        MACRO_COUNCIL_SCORECARD_KEY,
        MACRO_COUNCIL_SLOT,
        build_macro_council_scorecard,
        is_macro_council_source,
    )
    from monika.domain.ports.analysis_repository import get_analysis_data_port
    from monika.domain.ports.macro_data_port import get_macro_data_port
    from monika.domain.risk.evaluators._council_risk_helpers import check_index_overlap_policy

    analysis_port = get_analysis_data_port(session)
    macro_port = get_macro_data_port(session)
    if analysis_port is None or macro_port is None:
        return

    risk_cfg = _effective_ai_risk_cfg(cfg_settings)
    hybrid = is_hybrid_mode(cfg_settings)
    if hybrid and (current_time.weekday() >= 5 or current_time.hour != 0 or current_time.minute != 0):
        return
    raw_cap8 = risk_cfg.get("ai_council_max_concurrent")
    cap8 = int((4 if hybrid else 8) if raw_cap8 is None else raw_cap8)
    raw_base_risk = risk_cfg.get("ai_council_risk_percent_per_trade")
    base_risk = float((0.90 if hybrid else 0.40) if raw_base_risk is None else raw_base_risk)
    open_snap = self._active_positions_snapshot(active_positions, current_time)
    active_quant_sids = tuple(
        sorted(
            {
                str(p.get("source_strategy_id") or "").strip().lower()
                for p in open_snap
                if p.get("source_strategy_id")
                and not is_macro_council_source(p.get("source_strategy_id"), p.get("decision_source"))
            }
        )
    )
    london_gold_active = "london_gold_breakout" in active_quant_sids
    ai_daily_store = _ai_daily_budget_store(self)
    ai_day_key = current_time.date()
    open_council = sum(
        1 for p in open_snap if is_macro_council_source(p.get("source_strategy_id"), p.get("decision_source"))
    )
    avail = max(0, cap8 - open_council)
    if avail <= 0:
        return

    scan_symbols = (
        list(dict.fromkeys([*TRACK_A_FX_MAJORS_SYMBOLS, *TRACK_A_METALS_SYMBOLS, *TRACK_A_CRYPTO_SYMBOLS]))
        if hybrid
        else list(symbols)
    )
    candidates: list[dict[str, Any]] = []
    for sym in scan_symbols:
        if f"{sym}:{MACRO_COUNCIL_SLOT}" in active_positions:
            continue
        ov_ok, _ = check_index_overlap_policy(
            open_snap,
            symbol=sym,
            source_strategy_id=MACRO_COUNCIL_SLOT,
            decision_source=MACRO_COUNCIL_SLOT,
            risk_cfg=risk_cfg,
        )
        if not ov_ok:
            continue
        pkt = await build_grounding_packet(
            symbol=sym,
            decision_time_utc=current_time,
            analysis_data=analysis_port,
            macro_data=macro_port,
            settings=cfg_settings,
            london_gold_active=london_gold_active,
            active_quant_strategies=active_quant_sids,
        )
        if pkt is None or pkt.get("hard_veto"):
            continue
        if hybrid:
            norm_arch = normalize_track_a_archetype(str(pkt.get("archetype_id") or ""))
            ta_ok, _ = evaluate_track_a_archetype_gate(
                symbol=sym,
                archetype_id=norm_arch,
                london_gold_active=london_gold_active,
                active_quant_strategies=active_quant_sids,
            )
            if not ta_ok:
                continue
        candidates.append(pkt)

    candidates.sort(
        key=lambda g: (int(g["macro_tailwind_score"]) - int(g["macro_risk_score"]), float(g["p_cal"])),
        reverse=True,
    )
    for pkt in candidates[: min(4, avail)]:
        sym = str(pkt["symbol"])
        direction = str(pkt["direction"]).lower()
        net_score = int(pkt["macro_tailwind_score"]) - int(pkt["macro_risk_score"])
        tier, tier_mult = (
            ("HIGH", 1.0) if net_score >= 2 else (("STANDARD", 0.85) if net_score >= 0 else ("CAUTIOUS", 0.65))
        )
        sizing = await cfg_sizer.calculate_with_session(
            session=session,
            symbol=sym,
            direction=direction,
            entry_price=float(pkt["entry_price"]),
            stop_loss=float(pkt["stop_loss"]),
            take_profit=float(pkt["take_profit"]),
            account_equity=self.equity,
            risk_percent_override=base_risk,
            vix_level=pkt.get("vix_spot"),
            as_of=current_time,
            signal_risk_multiplier=tier_mult,
            enforce_risk_ceiling=True,
            source_strategy_id=MACRO_COUNCIL_SLOT,
            decision_source=MACRO_COUNCIL_SLOT,
            is_paper=True,
            is_backtest=True,
        )
        if not sizing.is_valid or sizing.recommended_lots <= 0:
            continue
        _tag_sizing_identity(sizing, MACRO_COUNCIL_SLOT, MACRO_COUNCIL_SLOT)
        mc_risk_pct = float(getattr(sizing, "risk_percent", 0.0) or 0.0)
        mc_open_snap = self._active_positions_snapshot(active_positions, current_time)
        if not _check_ai_track_admission(cfg_settings, risk_cfg, mc_open_snap, ai_daily_store, ai_day_key, mc_risk_pct):
            continue
        scorecard = build_macro_council_scorecard(
            asset_class=str(pkt["asset_class"]),
            archetype_id=str(pkt["archetype_id"]),
            direction=str(pkt["direction"]),
            judge_decision="EXECUTE",
            judge_tier=tier,
            judge_tier_mult=tier_mult,
            entry_price=float(pkt["entry_price"]),
            stop_loss=float(pkt["stop_loss"]),
            take_profit=float(pkt["take_profit"]),
            hard_veto=False,
            hallucination_count=0,
            score_drift=0,
            ev_positive=True,
            trailing_override=dict(pkt["trailing_override"]),
        )
        if cfg_gate is not None and cfg_settings.get("backtest", {}).get("enforce_risk_gate", True):
            sim_analysis = SimpleNamespace(
                symbol=sym,
                decision=direction,
                confidence=float(pkt["p_cal"]),
                decision_source=MACRO_COUNCIL_SLOT,
                source_strategy_id=MACRO_COUNCIL_SLOT,
                entry_price=float(pkt["entry_price"]),
                stop_loss=float(pkt["stop_loss"]),
                take_profit=float(pkt["take_profit"]),
                confluence_factors_json=_json.dumps({MACRO_COUNCIL_SCORECARD_KEY: scorecard}),
            )
            verdict = await evaluate_backtest_proposal(
                cfg_gate,
                session=session,
                symbol=sym,
                direction=direction,
                sizing=sizing,
                account_equity=self.equity,
                analysis=sim_analysis,
                as_of=current_time,
                simulated_positions=mc_open_snap,
                simulated_daily_pnl=self._get_daily_pnl_for_dt(current_time),
                is_backtest=True,
                is_paper=True,
            )
            if not verdict.approved:
                continue
        trade = BacktestTrade(
            symbol=sym,
            direction=direction,
            entry_time=current_time,
            entry_price=float(pkt["entry_price"]),
            stop_loss=float(pkt["stop_loss"]),
            take_profit=float(pkt["take_profit"]),
            confidence=round(float(pkt["p_cal"]) * 100.0, 2),
            confluence_score=max(1, int(pkt["macro_tailwind_score"])),
            rationale=f"MacroCouncil PIT {pkt['archetype_id']} ({tier})",
            model_used=MACRO_COUNCIL_SLOT,
            source_strategy_id=MACRO_COUNCIL_SLOT,
            decision_source=MACRO_COUNCIL_SLOT,
        )
        trade.executed_lots = sizing.recommended_lots
        if pkt.get("exit_mode"):
            trade.__dict__["_pit_exit_mode"] = str(pkt["exit_mode"])
            trade.__dict__["_pit_max_hold_hours"] = int(pkt.get("max_hold_hours") or 168)
            trade.__dict__["_pit_max_hold_days"] = int(pkt.get("max_hold_days") or 7)
        expiry_dt = current_time + timedelta(hours=int(pkt["max_hold_hours"]))
        if self._evaluator is not None:
            outcome = await self._record_and_evaluate_trade(trade)
            expiry_dt = outcome["exit_time"] or expiry_dt
        else:
            self.trades.append(trade)
        _record_ai_daily_entry(ai_daily_store, ai_day_key, mc_risk_pct)
        active_positions[f"{sym}:{MACRO_COUNCIL_SLOT}"] = {
            "symbol": sym,
            "source_strategy_id": MACRO_COUNCIL_SLOT,
            "decision_source": MACRO_COUNCIL_SLOT,
            "direction": direction,
            "volume": float(sizing.recommended_lots or 0.1),
            "entry_price": float(pkt["entry_price"]),
            "sl": float(pkt["stop_loss"]),
            "expiry": expiry_dt,
        }
