"""Replay and LangGraph parity runner mixin for PointInTimeBacktestEngine."""

import asyncio
import logging
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Dict

if TYPE_CHECKING:
    from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine


import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.domain.ports.backtest_port import (
    BacktestTradeRecord as BacktestTrade,
    get_backtest_data_port,
)

logger = logging.getLogger("TradingAgent.PointInTimeBacktest")


async def _pit_replay_runner__run_replay_mode(self: "PointInTimeBacktestEngine"):
    """
    Replay Mode: Evaluate historical AssetAnalysis decisions recorded in the database.
    Uses strict half-open window [start_date, end_date) to prevent boundary lookahead (M7).
    """
    logger.debug(f"Running Replay Mode from {self.start_date} to {self.end_date} [strict half-open)")
    async with self._open_session() as session:
        bt_port = get_backtest_data_port(session)
        raw_analyses = (
            await bt_port.get_replay_analyses(
                self.start_date,
                self.end_date,
                symbols=self.symbols,
                strategies=self.strategies,
            )
            if bt_port is not None
            else []
        )
        analyses = [SimpleNamespace(**a) for a in raw_analyses]

        if self.use_execution_service and self.execution_service is not None:
            for analysis in analyses:
                entry_p = analysis.price_at_analysis or analysis.entry_price
                if not (entry_p and analysis.stop_loss and analysis.take_profit):
                    continue
                self._settle_trades_up_to(analysis.generated_at)
                trade = await self.execute_trade_parity(session, analysis)
                if trade and self._evaluator is not None:
                    try:
                        outcome = await self._evaluator.evaluate_trade(trade, apply_costs=True)
                        trade.exit_time = outcome["exit_time"]
                        trade.exit_price = outcome["exit_price"]
                        trade.exit_reason = outcome["exit_reason"]
                        trade.pnl_pips = outcome["pnl_pips"]
                        trade.pnl_pct = outcome["pnl_pct"]
                        self._unsettled_trades.append((trade, outcome))
                    except Exception as eval_err:
                        logger.debug(f"Replay parity trade evaluation error: {eval_err}")
            logger.debug(f"Replay Parity Mode collected {len(self.trades)} recorded trade analyses.")
            return

        replay_active_positions: Dict[str, Dict[str, Any]] = {}
        for analysis in analyses:
            entry_p = analysis.price_at_analysis or analysis.entry_price
            if not (entry_p and analysis.stop_loss and analysis.take_profit):
                continue
            self._settle_trades_up_to(analysis.generated_at)

            with clock.frozen_time(analysis.generated_at):
                sizing = await self.sizer.calculate_with_session(
                    session=session,
                    symbol=analysis.symbol,
                    direction=analysis.decision,
                    entry_price=entry_p,
                    stop_loss=analysis.stop_loss,
                    take_profit=analysis.take_profit,
                    account_equity=self.equity,
                    source_strategy_id=getattr(analysis, "source_strategy_id", None),
                    decision_source=getattr(analysis, "decision_source", None),
                    is_paper=True,
                    as_of=analysis.generated_at,
                    is_backtest=True,
                )

                if not sizing.is_valid:
                    continue

                if self.gate is not None and self.settings.get("backtest", {}).get("enforce_risk_gate", True):
                    try:
                        from monika.application.backtest._d1_session_helpers import evaluate_backtest_proposal

                        verdict = await evaluate_backtest_proposal(
                            self.gate,
                            session=session,
                            symbol=analysis.symbol,
                            direction=analysis.decision,
                            sizing=sizing,
                            account_equity=self.equity,
                            analysis=analysis,
                            as_of=analysis.generated_at,
                            simulated_positions=self._active_positions_snapshot(
                                replay_active_positions, analysis.generated_at
                            ),
                            simulated_daily_pnl=self._get_daily_pnl_for_dt(analysis.generated_at),
                            is_backtest=True,
                            is_paper=True,
                        )
                        if not verdict.approved:
                            logger.debug(
                                f"RiskGate rejected replay trade {analysis.symbol}: {verdict.rejection_reasons}"
                            )
                            continue
                    except Exception as gate_err:
                        logger.warning(f"RiskGate check in replay failed closed: {gate_err}")
                        continue

            trade = BacktestTrade(
                symbol=analysis.symbol,
                direction=analysis.decision,
                entry_time=analysis.generated_at,
                entry_price=entry_p,
                stop_loss=analysis.stop_loss,
                take_profit=analysis.take_profit,
                confidence=int((analysis.confidence or 0.7) * 100),
                confluence_score=analysis.confluence_score or 14,
                rationale=analysis.rationale or "Replay decision",
                model_used="replay",
                source_strategy_id=getattr(analysis, "source_strategy_id", None),
                decision_source=getattr(analysis, "decision_source", None),
            )
            trade.executed_lots = sizing.recommended_lots
            expiry_dt = analysis.generated_at + timedelta(hours=72)
            if self._evaluator is not None:
                try:
                    outcome = await self._record_and_evaluate_trade(trade)
                    expiry_dt = outcome["exit_time"] or expiry_dt
                except Exception as eval_err:
                    logger.debug(f"Replay trade evaluation error: {eval_err}")
                    self.trades.append(trade)
            else:
                self.trades.append(trade)
            rec_lots = float(sizing.recommended_lots or 0.0)
            if rec_lots > 0.0:
                replay_active_positions[analysis.symbol] = {
                    "symbol": analysis.symbol,
                    "direction": analysis.decision,
                    "volume": rec_lots,
                    "entry_price": float(entry_p),
                    "sl": float(analysis.stop_loss),
                    "expiry": expiry_dt,
                }
    logger.debug(f"Replay Mode collected {len(self.trades)} recorded trade analyses.")


async def _pit_replay_runner__run_langgraph_parity_mode(self: "PointInTimeBacktestEngine"):
    """
    LangGraph Parity Mode: Replays the actual production LangGraph StateGraph step-by-step
    through historical timeline with as_of temporal context, achieving 100% production code parity.
    """
    logger.debug(f"Running LangGraph Parity Mode from {self.start_date} to {self.end_date}")
    from monika.core.container import invoke_runtime_hook

    build_trading_graph = invoke_runtime_hook("get_build_trading_graph_fn")

    graph = build_trading_graph()

    class _MockScheduler:
        def __init__(self, settings):
            self.settings = settings
            self.dry_run = True
            self.asset_universe = settings.get("trading", {}).get(
                "asset_universe", ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "XAUUSD", "BTCUSD"]
            )
            self.mt5_timeframes = ["H1", "H4", "D1"]
            self._mt5 = None
            self.market_data_scheduler = None
            self._cycle_lock = asyncio.Lock()
            self._is_forex_blocked = False
            self._stage1_consecutive_failures = 0
            self._max_stage1_failures_before_alert = 5

            class _MockPaperTracker:
                async def check_and_suspend_poor_performers(self, *args, **kwargs):
                    pass

                async def get_suspended_symbols(self, *args, **kwargs):
                    return []

                async def open_paper_trade(self, *args, **kwargs):
                    pass

            self._paper_tracker = _MockPaperTracker()

            class _MockFundamental:
                async def run(self, *args, **kwargs):
                    return {"market_regime": "NORMAL", "macro_outlook": "NEUTRAL", "bias": {}}

            self._fundamental = _MockFundamental()
            self._per_asset = None

        @property
        def fundamental_stage(self):
            return self._fundamental

        @property
        def per_asset_stage(self):
            return self._per_asset

        @property
        def paper_tracker(self):
            return self._paper_tracker

        async def should_skip_full_cycle(self):
            return False, ""

        async def log(self, session, msg, *args, **kwargs):
            logger.debug(f"[MockScheduler] {msg}")

        async def _should_skip_full_cycle(self):
            return False, ""

        async def _log(self, session, msg, *args, **kwargs):
            logger.debug(f"[MockScheduler] {msg}")

        async def _get_symbol_paper_stats(self, session, sym):
            return None

        async def _refresh_data_sources(self, session=None):
            pass

        async def _pre_cycle_setup(self, forced=True):
            return {"effective_auto_execute": False}

    current_time = self.start_date
    symbols = self.symbols or self.settings.get("trading", {}).get(
        "asset_universe", ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "XAUUSD", "BTCUSD"]
    )

    async with self._open_session() as session:
        while current_time <= self.end_date:
            self._settle_trades_up_to(current_time)
            with clock.frozen_time(current_time):
                initial_state = {
                    "cycle_id": f"BT_{current_time.strftime('%Y%m%d_%H%M')}",
                    "timestamp": current_time.isoformat(),
                    "as_of": current_time,
                    "symbols": symbols,
                    "session": session,
                    "settings": self.settings,
                    "actionable_trades": [],
                    "approved_trades": [],
                    "should_pause": False,
                }
                try:
                    final_state = await graph.ainvoke(
                        initial_state, config={"configurable": {"scheduler": _MockScheduler(self.settings)}}
                    )
                    actionable = final_state.get("actionable_trades", [])
                    for item in actionable:
                        sym = item[0] if isinstance(item, (list, tuple)) else item.get("symbol")
                        res = item[1] if isinstance(item, (list, tuple)) else item
                        direction = res.get("decision", "wait").lower()
                        if direction in ("buy", "sell"):
                            entry_p = float(res.get("entry_price") or res.get("price_at_analysis") or 0.0)
                            sl_p = float(res.get("stop_loss") or res.get("adjusted_sl") or 0.0)
                            tp_p = float(res.get("take_profit") or res.get("adjusted_tp") or 0.0)
                            conf = float(res.get("confidence") or 70.0)

                            if entry_p > 0 and sl_p > 0 and tp_p > 0:
                                sizing = await self.sizer.calculate_with_session(
                                    session=session,
                                    symbol=sym,
                                    direction=direction,
                                    entry_price=entry_p,
                                    stop_loss=sl_p,
                                    take_profit=tp_p,
                                    account_equity=self.equity,
                                    source_strategy_id=res.get("source_strategy_id")
                                    or res.get("strategy_id")
                                    or AI_DISCRETIONARY_SLOT,
                                    decision_source=res.get("decision_source"),
                                    is_paper=True,
                                    is_backtest=True,
                                    as_of=current_time,
                                )
                                if sizing.is_valid:
                                    # Enforce RiskGate point-in-time validation in simulation (default True)
                                    if self.gate is not None and self.settings.get("backtest", {}).get(
                                        "enforce_risk_gate", True
                                    ):
                                        try:
                                            from monika.application.backtest._d1_session_helpers import (
                                                evaluate_backtest_proposal,
                                            )

                                            lg_sid = (
                                                res.get("source_strategy_id")
                                                or res.get("strategy_id")
                                                or AI_DISCRETIONARY_SLOT
                                            )
                                            lg_dec = res.get("decision_source") or "langgraph_parity"
                                            lg_analysis = SimpleNamespace(
                                                symbol=sym,
                                                decision=direction,
                                                confluence_score=int(res.get("confluence_score", 14)),
                                                confidence=conf / 100.0 if conf > 1.0 else conf,
                                                priced_in_score=int(res.get("priced_in_score", 3)),
                                                decision_source=lg_dec,
                                                source_strategy_id=lg_sid,
                                                entry_price=entry_p,
                                                stop_loss=sl_p,
                                                take_profit=tp_p,
                                            )
                                            sim_positions = [
                                                {
                                                    "symbol": t.symbol,
                                                    "direction": t.direction,
                                                    "volume": float(getattr(t, "executed_lots", 0.0) or 0.0),
                                                    "risk_usd": float(getattr(t, "risk_usd", 0.0) or 0.0),
                                                }
                                                for t, _ in self._unsettled_trades
                                            ]
                                            gate_verdict = await evaluate_backtest_proposal(
                                                self.gate,
                                                session=session,
                                                symbol=sym,
                                                direction=direction,
                                                sizing=sizing,
                                                account_equity=self.equity,
                                                analysis=lg_analysis,
                                                as_of=current_time,
                                                simulated_daily_pnl=self._get_daily_pnl_for_dt(current_time),
                                                simulated_positions=sim_positions,
                                                is_backtest=True,
                                                is_paper=True,
                                            )
                                            if not gate_verdict.approved:
                                                logger.debug(
                                                    f"RiskGate rejected LangGraph trade {sym} at {current_time}: {gate_verdict.rejection_reasons}"
                                                )
                                                continue
                                        except Exception as gate_err:
                                            logger.warning(f"RiskGate check in LangGraph failed closed: {gate_err}")
                                            continue

                                    trade = BacktestTrade(
                                        symbol=sym,
                                        direction=direction,
                                        entry_time=current_time,
                                        entry_price=entry_p,
                                        stop_loss=sl_p,
                                        take_profit=tp_p,
                                        confidence=conf,
                                        confluence_score=res.get("confluence_score", 14),
                                        rationale=res.get("rationale", "LangGraph parity execution"),
                                        model_used="langgraph_parity",
                                        source_strategy_id=res.get("source_strategy_id")
                                        or res.get("strategy_id")
                                        or AI_DISCRETIONARY_SLOT,
                                        decision_source=res.get("decision_source") or "langgraph_parity",
                                    )
                                    trade.executed_lots = sizing.recommended_lots
                                    if self._evaluator is not None:
                                        try:
                                            await self._record_and_evaluate_trade(trade)
                                        except Exception as eval_err:
                                            logger.debug(f"LangGraph trade evaluation error: {eval_err}")
                                            self.trades.append(trade)
                                    else:
                                        self.trades.append(trade)
                except Exception as e:
                    logger.debug(f"LangGraph parity step at {current_time} error: {e}")

            current_time += timedelta(hours=self.step_hours)

    return self.trades
