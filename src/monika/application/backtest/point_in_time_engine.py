"""
Point-in-Time Backtest Engine with Real Pipeline Parity and Zero Lookahead Bias.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

import monika.core.primitives.clock as clock
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.report_generator import ReportGenerator
from monika.core.risk.quant_scorecard import is_ai_discretionary_source
from monika.core.risk.sleeve_policy import get_sleeve_policy
from monika.core.risk.trailing_math import AI_R_RATCHET_MODE
from monika.domain.ports.backtest_port import (
    BacktestRunRecord as BacktestRun,
    BacktestTradeRecord as BacktestTrade,
    get_backtest_data_port,
)
from monika.domain.ports.runtime_ports import (
    create_simulated_broker_adapter,
    get_db_session_scope as get_session,
    get_pip_size,
)

logger = logging.getLogger("TradingAgent.PointInTimeBacktest")


BacktestMode = Literal["full", "replay", "langgraph_parity", "graph"]


from monika.application.backtest.pit_ai_runner import (
    _pit_ai_runner__run_ai_confluence_step,
    _pit_ai_runner__run_full_mode,
    _pit_ai_runner_get_point_in_time_data,
)
from monika.application.backtest.pit_quant_runner import (
    _pit_quant_runner__effective_quant_settings,
    _pit_quant_runner__resolve_quant_universe,
    _pit_quant_runner__preload_quant_candle_series,
    _pit_quant_runner_build_aligned_market_matrix,
    _pit_quant_runner__build_quant_checkpoints,
    _pit_quant_runner__run_quant_profile_full_mode,
)
from monika.application.backtest.pit_replay_runner import (
    _pit_replay_runner__run_replay_mode,
    _pit_replay_runner__run_langgraph_parity_mode,
)


class PointInTimeBacktestEngine:
    def __init__(
        self,
        start_date: datetime,
        end_date: datetime,
        settings: Optional[dict] = None,
        mode: BacktestMode = "replay",
        step_hours: int = 6,
        initial_equity: float = 10000.0,
        broker_adapter: Optional[Any] = None,
        execution_service: Optional[Any] = None,
        use_execution_service: Optional[bool] = None,
        symbols: Optional[List[str]] = None,
        strategies: Optional[List[str]] = None,
        position_sizer: Optional[Any] = None,
        risk_gate: Optional[Any] = None,
    ):
        if start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=timezone.utc)
        if end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=timezone.utc)
        if start_date >= end_date:
            raise ValueError(f"start_date ({start_date}) must be earlier than end_date ({end_date})")

        self.start_date = start_date
        self.end_date = end_date
        self.settings = settings or {}
        self.mode = mode
        self.step_hours = step_hours
        self.initial_equity = initial_equity
        self.equity = initial_equity
        self.symbols = [s.upper() for s in symbols] if symbols else None
        self.strategies = strategies
        self.trades: List[BacktestTrade] = []
        self._evaluator: Optional[OutcomeEvaluator] = None
        self._active_decision_mode: str = ""
        self._unsettled_trades: List[tuple[BacktestTrade, Dict[str, Any]]] = []
        self._simulated_daily_pnl: Dict[Any, float] = {}
        self.equity_curve: List[Dict[str, Any]] = [{"timestamp": start_date, "equity": initial_equity}]
        from monika.core.container import (
            resolve_shared_execution_service,
            resolve_shared_position_sizer,
            resolve_shared_risk_gate,
        )

        self.run_record = None
        self.sizer = (
            position_sizer
            if position_sizer is not None
            else resolve_shared_position_sizer(settings=self.settings, mt5_client=None)
        )
        enforce_risk_gate = bool(self.settings.get("backtest", {}).get("enforce_risk_gate", True))
        try:
            self.gate = (
                risk_gate
                if risk_gate is not None
                else resolve_shared_risk_gate(settings=self.settings, mt5_client=None)
            )
        except Exception as gate_err:
            if enforce_risk_gate:
                raise RuntimeError(
                    f"PointInTimeBacktestEngine fail-closed: RiskGate initialization failed: {gate_err}"
                ) from gate_err
            self.gate = None

        # Phase 3: Research-to-Live Parity Engine via SimulatedBrokerAdapter and ExecutionService
        if broker_adapter is not None:
            self.broker_adapter = broker_adapter
        else:
            try:
                self.broker_adapter = create_simulated_broker_adapter(
                    initial_balance=initial_equity,
                    settings=self.settings,
                )
            except Exception as adapter_err:
                logger.debug(f"SimulatedBrokerAdapter init fallback: {adapter_err}")
                self.broker_adapter = None

        if execution_service is not None:
            self.execution_service = execution_service
        else:
            try:
                self.execution_service = resolve_shared_execution_service(
                    settings=self.settings,
                    mt5_client=None,
                    dry_run=True,
                    broker_adapter=self.broker_adapter,
                    risk_gate=self.gate,
                    position_sizer=self.sizer,
                )
            except Exception as svc_err:
                logger.debug(f"ExecutionService in backtest init fallback: {svc_err}")
                self.execution_service = None

        if use_execution_service is not None:
            self.use_execution_service = use_execution_service
        else:
            self.use_execution_service = self.settings.get("backtest", {}).get("use_execution_service", False)

    def _open_session(self) -> Any:
        """Open a persistence transaction via this module's `get_session` seam (patchable in tests)."""
        return get_session()

    async def execute_trade_parity(
        self,
        session: Any,
        analysis: Any,
    ) -> Optional[BacktestTrade]:
        """
        Execute an AssetAnalysis through the full live ExecutionService pipeline
        with SimulatedBrokerAdapter, achieving 100% research-to-live parity.
        """
        if self.execution_service is None:
            return None

        entry_price = analysis.price_at_analysis or analysis.entry_price

        # Synchronize broker tick
        if entry_price and self.broker_adapter is not None and hasattr(self.broker_adapter, "set_tick"):
            pip_size = get_pip_size(analysis.symbol)
            spread_pips = getattr(self.broker_adapter, "symbol_spread_pips", {}).get(
                analysis.symbol, getattr(self.broker_adapter, "default_spread_pips", 1.5)
            )
            half_spread = (spread_pips * pip_size) / 2.0
            self.broker_adapter.set_tick(
                analysis.symbol,
                bid=entry_price - half_spread,
                ask=entry_price + half_spread,
                timestamp=analysis.generated_at,
            )

        from contextlib import nullcontext

        freeze_ctx = clock.frozen_time(analysis.generated_at) if analysis.generated_at else nullcontext()

        with freeze_ctx:
            exec_res = await self.execution_service.execute_analysis(
                session=session,
                analysis=analysis,
                account_equity=self.equity,
            )

        if not exec_res.executed or not exec_res.risk_approved:
            logger.debug(f"[ParityEngine] Trade blocked or unexecuted: {exec_res.summary()}")
            return None

        trade = BacktestTrade(
            symbol=analysis.symbol,
            direction=analysis.decision,
            entry_time=analysis.generated_at or clock.now(),
            entry_price=exec_res.executed_price or entry_price,
            stop_loss=analysis.stop_loss,
            take_profit=analysis.take_profit,
            confidence=int((analysis.confidence or 0.7) * 100),
            confluence_score=analysis.confluence_score or 7,
            rationale=analysis.rationale or f"Parity execution: {exec_res.summary()}",
            model_used="simulated_parity",
        )
        trade.executed_lots = exec_res.executed_lots or (exec_res.sizing.recommended_lots if exec_res.sizing else 0.1)
        self.trades.append(trade)
        return trade

    @staticmethod
    def _evaluation_kwargs_for_trade(trade: BacktestTrade, *, decision_mode: str = "") -> Dict[str, Any]:
        pit_exit = getattr(trade, "__dict__", {}).get("_pit_exit_mode")
        if isinstance(pit_exit, str) and pit_exit in ("equity_sma5_d1", "d1_atr_trail", "equity_intraday_eod"):
            if pit_exit == "equity_intraday_eod":
                return {"timeframe": "M15", "exit_mode": "equity_intraday_eod", "max_holding_hours": 12}
            pit_hold = int(getattr(trade, "__dict__", {}).get("_pit_max_hold_hours") or 24 * 15)
            return {"timeframe": "D1", "exit_mode": pit_exit, "max_holding_hours": pit_hold}
        sid = str(getattr(trade, "source_strategy_id", "") or "").lower()
        dec_src = str(getattr(trade, "decision_source", "") or "").lower()
        pol = get_sleeve_policy(sid)
        if sid in ("connors_rsi2_equity", "equity_gap_fade_bear_short") and pol is not None:
            return {"timeframe": "D1", "exit_mode": pol.exit_mode, "max_holding_hours": 24 * 14}
        if sid == "equity_intraday_gap_fade" and pol is not None:
            return {"timeframe": "M15", "exit_mode": pol.exit_mode, "max_holding_hours": 12}
        if sid == "index_ibs_pullback" and pol is not None:
            return {"timeframe": "D1", "exit_mode": pol.exit_mode, "max_holding_hours": 24 * 12}
        if sid in ("fx_yield_carry_jpy", "crypto_asymmetric_trend") and pol is not None:
            return {"timeframe": "D1", "exit_mode": pol.exit_mode, "max_holding_hours": 24 * 50}
        if sid == "asia_brk_metals":
            return {"timeframe": "M15", "exit_mode": "metals_m15_be65", "max_holding_hours": 12}
        if sid in ("metals_donchian_trend", "crypto_donchian_h4"):
            return {"timeframe": "H4", "exit_mode": "metals_h4_ema20_trail", "max_holding_hours": 192}
        if sid == "cta_d1_trend":
            return {"timeframe": "D1", "exit_mode": "metals_h4_ema20_trail", "max_holding_hours": 24 * 60}
        if sid == "london_gold_breakout" and pol is not None:
            return {"timeframe": "M15", "exit_mode": pol.exit_mode, "max_holding_hours": 14}
        if decision_mode == "hybrid" and is_ai_discretionary_source(sid or None, dec_src or None):
            return {"timeframe": "M15", "exit_mode": AI_R_RATCHET_MODE, "max_holding_hours": 72}
        return {}

    async def _record_and_evaluate_trade(self, trade: BacktestTrade) -> Dict[str, Any]:
        """Evaluates trade outcome against OHLCV bars and registers it for dynamic settlement."""
        if self._evaluator is None:
            self._evaluator = OutcomeEvaluator(settings=self.settings)
        raw_eval_settings = getattr(self._evaluator, "__dict__", {}).get("settings") if self._evaluator else None
        eval_settings = raw_eval_settings if isinstance(raw_eval_settings, dict) else self.settings
        eff_dm = str(
            getattr(self, "_active_decision_mode", "")
            or ((eval_settings or {}).get("trading") or {}).get("decision_mode", "")
        ).lower()
        eval_kwargs = self._evaluation_kwargs_for_trade(trade, decision_mode=eff_dm)
        if getattr(trade, "entry_equity", None) is None and self.equity > 0:
            setattr(trade, "entry_equity", float(self.equity))
        outcome = await self._evaluator.evaluate_trade(trade, apply_costs=True, **eval_kwargs)
        trade.exit_time = outcome["exit_time"]
        trade.exit_price = outcome["exit_price"]
        trade.exit_reason = outcome["exit_reason"]
        trade.pnl_pips = outcome["pnl_pips"]
        trade.pnl_pct = outcome["pnl_pct"]
        self._unsettled_trades.append((trade, outcome))
        self.trades.append(trade)
        return outcome

    def _settle_trades_up_to(self, as_of: datetime) -> None:
        """Settle any trades that exited at or before as_of, crediting their PnL to self.equity."""
        still_unsettled = []
        as_of_tz = as_of if as_of.tzinfo else as_of.replace(tzinfo=timezone.utc)
        for trade, outcome in self._unsettled_trades:
            exit_time = trade.exit_time or self.end_date
            exit_tz = exit_time if exit_time.tzinfo else exit_time.replace(tzinfo=timezone.utc)
            if exit_tz <= as_of_tz:
                pnl_usd = outcome.get("pnl_usd")
                if pnl_usd is None:
                    pnl_pct = trade.pnl_pct or 0.0
                    pnl_usd = (float(pnl_pct) / 100.0) * self.equity
                self.equity = max(0.0, self.equity + pnl_usd)
                day_key = exit_tz.date()
                self._simulated_daily_pnl[day_key] = self._simulated_daily_pnl.get(day_key, 0.0) + float(pnl_usd)
                self.equity_curve.append(
                    {
                        "timestamp": exit_time,
                        "equity": round(self.equity, 2),
                        "trade_pnl_usd": pnl_usd,
                    }
                )
            else:
                still_unsettled.append((trade, outcome))
        self._unsettled_trades = still_unsettled

    async def _resolve_trade(self, trade: BacktestTrade, evaluator: OutcomeEvaluator) -> float:
        """Evaluate a single trade outcome and update equity. Returns dollar PnL."""
        eval_kwargs = self._evaluation_kwargs_for_trade(
            trade,
            decision_mode=str(getattr(self, "_active_decision_mode", "") or "").lower(),
        )
        if getattr(trade, "entry_equity", None) is None and self.equity > 0:
            setattr(trade, "entry_equity", float(self.equity))
        outcome = await evaluator.evaluate_trade(trade, apply_costs=True, **eval_kwargs)
        trade.exit_time = outcome["exit_time"]
        trade.exit_price = outcome["exit_price"]
        trade.exit_reason = outcome["exit_reason"]
        trade.pnl_pips = outcome["pnl_pips"]
        trade.pnl_pct = outcome["pnl_pct"]

        pnl_usd = outcome.get("pnl_usd")
        if pnl_usd is None:
            pnl_pct = trade.pnl_pct
            pnl_usd = (float(pnl_pct) / 100.0) * self.equity if pnl_pct is not None else 0.0
        self.equity = max(0.0, self.equity + pnl_usd)
        exit_ts = trade.exit_time or self.end_date
        exit_tz = exit_ts if exit_ts.tzinfo else exit_ts.replace(tzinfo=timezone.utc)
        self._simulated_daily_pnl[exit_tz.date()] = self._simulated_daily_pnl.get(exit_tz.date(), 0.0) + float(pnl_usd)
        self.equity_curve.append(
            {
                "timestamp": exit_ts,
                "equity": round(self.equity, 2),
                "trade_pnl_usd": pnl_usd,
            }
        )
        return pnl_usd

    def _get_daily_pnl_for_dt(self, as_of: datetime) -> float:
        as_of_tz = as_of if as_of.tzinfo else as_of.replace(tzinfo=timezone.utc)
        return float(self._simulated_daily_pnl.get(as_of_tz.date(), 0.0))

    def _active_positions_snapshot(
        self, active_pos_details: Dict[str, Dict[str, Any]], as_of: datetime
    ) -> List[Dict[str, Any]]:
        return [dict(pos) for pos in active_pos_details.values() if pos.get("expiry") and pos["expiry"] > as_of]

    async def run(self):
        """Main backtest execution routine."""
        async with get_session() as session:
            self.run_record = BacktestRun(
                mode=self.mode,
                start_date=self.start_date,
                end_date=self.end_date,
                step_hours=self.step_hours,
                initial_equity=self.initial_equity,
                settings_snapshot=self.settings,
            )
            bt_port = get_backtest_data_port(session)
            if bt_port is not None:
                await bt_port.create_backtest_run(self.run_record)

        # Create evaluator upfront so mode methods can resolve trades inline
        self._evaluator = OutcomeEvaluator(settings=self.settings)
        async with get_session() as session:
            try:
                await self._evaluator.calibrate_from_db(session, as_of=self.start_date)
            except Exception as e:
                logger.debug(f"Automated DB calibration in backtest skipped (fallback to defaults): {e}")

        if self.mode in ("langgraph_parity", "graph"):
            await self._run_langgraph_parity_mode()
        elif self.mode == "full":
            await self._run_full_mode()
        else:
            await self._run_replay_mode()

        # Settle all trades up to the end of time
        self._settle_trades_up_to(datetime.max.replace(tzinfo=timezone.utc))

        # Resolve any remaining trades that were not settled/evaluated inline in chronological order
        unresolved = [t for t in self.trades if t.exit_time is None]
        unresolved.sort(key=lambda t: t.entry_time or datetime.min.replace(tzinfo=timezone.utc))
        for trade in unresolved:
            await self._resolve_trade(trade, self._evaluator)

        # Ensure equity curve is strictly chronological
        self.equity_curve.sort(key=lambda x: x["timestamp"])

        # Generate comprehensive institutional report
        generator = ReportGenerator(
            run=self.run_record,
            trades=self.trades,
            equity_curve=self.equity_curve,
            start_date=self.start_date,
            end_date=self.end_date,
        )
        generator.calculate_metrics()
        self.run_record.final_equity = self.equity

        async with get_session() as session:
            bt_port = get_backtest_data_port(session)
            if bt_port is not None:
                await bt_port.save_backtest_run_and_trades(self.run_record, self.trades)

        generator.print_summary()
        return self.run_record

    # Backward compatibility alias
    run_simulation = run

    def _effective_quant_settings(self, *args: Any, **kwargs: Any) -> Any:
        return _pit_quant_runner__effective_quant_settings(self, *args, **kwargs)

    def _resolve_quant_universe(self, *args: Any, **kwargs: Any) -> Any:
        return _pit_quant_runner__resolve_quant_universe(self, *args, **kwargs)

    async def _preload_quant_candle_series(self, *args: Any, **kwargs: Any) -> Any:
        return await _pit_quant_runner__preload_quant_candle_series(self, *args, **kwargs)

    async def build_aligned_market_matrix(self, *args: Any, **kwargs: Any) -> Any:
        return await _pit_quant_runner_build_aligned_market_matrix(self, *args, **kwargs)

    def _build_quant_checkpoints(self, *args: Any, **kwargs: Any) -> Any:
        return _pit_quant_runner__build_quant_checkpoints(self, *args, **kwargs)

    async def _run_quant_profile_full_mode(self, *args: Any, **kwargs: Any) -> Any:
        return await _pit_quant_runner__run_quant_profile_full_mode(self, *args, **kwargs)

    async def _run_ai_confluence_step(self, *args: Any, **kwargs: Any) -> Any:
        return await _pit_ai_runner__run_ai_confluence_step(self, *args, **kwargs)

    async def _run_full_mode(self, *args: Any, **kwargs: Any) -> Any:
        return await _pit_ai_runner__run_full_mode(self, *args, **kwargs)

    async def get_point_in_time_data(self, *args: Any, **kwargs: Any) -> Any:
        return await _pit_ai_runner_get_point_in_time_data(self, *args, **kwargs)

    async def _run_replay_mode(self, *args: Any, **kwargs: Any) -> Any:
        return await _pit_replay_runner__run_replay_mode(self, *args, **kwargs)

    async def _run_langgraph_parity_mode(self, *args: Any, **kwargs: Any) -> Any:
        return await _pit_replay_runner__run_langgraph_parity_mode(self, *args, **kwargs)
