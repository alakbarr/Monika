"""
Point-in-Time Backtest Engine with Real Pipeline Parity and Zero Lookahead Bias.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from sqlalchemy import func, select

import monika.core.primitives.clock as clock
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.report_generator import ReportGenerator
from monika.domain.risk.position_sizing import PositionSizer
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import (
    AssetAnalysis,
    BacktestRun,
    BacktestTrade,
    PriceOHLCV,
    TechnicalIndicator,
)

logger = logging.getLogger("TradingAgent.PointInTimeBacktest")


BacktestMode = Literal["full", "replay", "langgraph_parity", "graph"]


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
        self._unsettled_trades: List[tuple[BacktestTrade, Dict[str, Any]]] = []
        self._simulated_daily_pnl: Dict[Any, float] = {}
        self.equity_curve: List[Dict[str, Any]] = [{"timestamp": start_date, "equity": initial_equity}]
        self.run_record = None
        self.sizer = PositionSizer(self.settings)
        try:
            from monika.domain.risk.risk_gate import RiskGate

            self.gate = RiskGate(settings=self.settings, mt5_client=None)
        except Exception:
            self.gate = None

        # Phase 3: Research-to-Live Parity Engine via SimulatedBrokerAdapter and ExecutionService
        if broker_adapter is not None:
            self.broker_adapter = broker_adapter
        else:
            try:
                from monika.infrastructure.brokers.broker_adapter import SimulatedBrokerAdapter

                self.broker_adapter = SimulatedBrokerAdapter(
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
                from monika.application.execution.execution_service import ExecutionService

                self.execution_service = ExecutionService(
                    settings=self.settings,
                    dry_run=True,
                    broker_adapter=self.broker_adapter,
                )
            except Exception as svc_err:
                logger.debug(f"ExecutionService in backtest init fallback: {svc_err}")
                self.execution_service = None

        if use_execution_service is not None:
            self.use_execution_service = use_execution_service
        else:
            self.use_execution_service = self.settings.get("backtest", {}).get("use_execution_service", False)

    async def execute_trade_parity(
        self,
        session: Any,
        analysis: AssetAnalysis,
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
            from monika.infrastructure.brokers.broker_adapter import _get_pip_size

            pip_size = _get_pip_size(analysis.symbol)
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

    async def _record_and_evaluate_trade(self, trade: BacktestTrade) -> Dict[str, Any]:
        """Evaluates trade outcome against H1 bars and registers it for dynamic settlement."""
        if self._evaluator is None:
            self._evaluator = OutcomeEvaluator(settings=self.settings)
        outcome = await self._evaluator.evaluate_trade(trade, apply_costs=True)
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
        outcome = await evaluator.evaluate_trade(trade, apply_costs=True)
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
            session.add(self.run_record)
            await session.commit()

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

        # Resolve any remaining trades that were not settled/evaluated inline
        for trade in self.trades:
            if trade.exit_time is None:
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
            session.add(self.run_record)
            for t in self.trades:
                t.run_id = self.run_record.id
                session.add(t)
            await session.commit()

        generator.print_summary()
        return self.run_record

    async def _run_full_mode(self):
        """
        Step-by-step point-in-time simulation adhering strictly to clock abstraction
        and database temporal limits (WHERE timestamp <= as_of_time).
        """
        logger.debug(f"Running Full Mode (Point-in-Time Pipeline) from {self.start_date} to {self.end_date}")
        symbols = self.symbols or self.settings.get("trading", {}).get(
            "asset_universe", ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "XAUUSD", "BTCUSD"]
        )

        from monika.application.analysis.calculators.confluence_calculator import calculate_confluence
        from monika.application.analysis.calculators.daily_range_calculator import compute_daily_range_context
        from monika.application.analysis.calculators.regime_classifier import classify_market_regime
        from monika.application.analysis.calculators.unified_threshold_calculator import (
            compute_unified_confluence_threshold,
        )

        current_time = self.start_date
        active_positions: Dict[str, Dict[str, Any]] = {}

        async with get_session() as session:
            while current_time <= self.end_date:
                self._settle_trades_up_to(current_time)
                with clock.frozen_time(current_time):
                    for symbol in symbols:
                        # Check if symbol already has an active position in simulation
                        if symbol in active_positions and active_positions[symbol]["expiry"] > current_time:
                            continue

                        # Point-in-time price query (Zero Lookahead: completed bars before current_time)
                        # For an H1 bar, timestamp is the open time; it closes 1 hour later.
                        # Bar must be fully completed at current_time to avoid lookahead bias.
                        bar_cutoff = current_time - timedelta(hours=1)
                        latest_bar = (
                            await session.execute(
                                select(PriceOHLCV)
                                .where(PriceOHLCV.symbol == symbol)
                                .where(PriceOHLCV.timeframe == "H1")
                                .where(PriceOHLCV.timestamp <= bar_cutoff)
                                .order_by(PriceOHLCV.timestamp.desc())
                                .limit(1)
                            )
                        ).scalar_one_or_none()

                        if not latest_bar:
                            continue

                        # Check staleness: if latest bar is > 4 hours older than current_time, skip
                        bar_ts = (
                            latest_bar.timestamp.replace(tzinfo=timezone.utc)
                            if latest_bar.timestamp.tzinfo is None
                            else latest_bar.timestamp
                        )
                        if (current_time - bar_ts).total_seconds() > 14400:
                            continue

                        # 1. Confluence calculation as of current_time (Zero Lookahead)
                        try:
                            conf_res = await calculate_confluence(
                                session=session,
                                symbol=symbol,
                                entry_price=latest_bar.close,
                                settings=self.settings,
                                as_of=current_time,
                            )
                            buy_score = conf_res.get("buy_potential_score", 0)
                            sell_score = conf_res.get("sell_potential_score", 0)
                            dom_dir = conf_res.get("dominant_direction")
                            if dom_dir is None:
                                dom_dir = (
                                    "buy"
                                    if buy_score >= sell_score + 2
                                    else ("sell" if sell_score >= buy_score + 2 else "neutral")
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

                        # 2. Unified threshold requirement as of current_time
                        try:
                            req_threshold, _ = await compute_unified_confluence_threshold(
                                session, symbol, self.settings, as_of=current_time, is_backtest=True
                            )
                        except Exception:
                            req_threshold = 7

                        # 3. Market regime filter as of current_time
                        try:
                            regime_data = await classify_market_regime(
                                session, symbol, self.settings, as_of=current_time
                            )
                            if regime_data.get("regime") == "VOLATILE_CHOP" or regime_data.get(
                                "volatility_chop", {}
                            ).get("chop_block"):
                                continue
                        except Exception:
                            pass

                        if confluence_score >= req_threshold:
                            from monika.application.backtest.outcome_evaluator import DEFAULT_FRICTION_PROFILE
                            from monika.domain.risk.instruments.instruments import DEFAULT_INSTRUMENTS

                            spec = DEFAULT_INSTRUMENTS.get(symbol)
                            if spec:
                                pip_sz = getattr(spec, "pip_size", 0.0001)
                            elif "XAU" in symbol or "JPY" in symbol:
                                pip_sz = 0.01
                            elif "BTC" in symbol:
                                pip_sz = 1.0
                            else:
                                pip_sz = 0.0001

                            sym_prof = DEFAULT_FRICTION_PROFILE.get(symbol, {"spread_pips": 1.5, "slippage_pips": 0.5})
                            spread_cost = sym_prof.get("spread_pips", 1.5) * pip_sz
                            slip_cost = sym_prof.get("slippage_pips", 0.5) * pip_sz

                            # Query execution bar (Zero-lookahead: next bar open beginning at or after current_time)
                            next_bar = (
                                await session.execute(
                                    select(PriceOHLCV)
                                    .where(PriceOHLCV.symbol == symbol)
                                    .where(PriceOHLCV.timeframe == "H1")
                                    .where(PriceOHLCV.timestamp >= current_time)
                                    .order_by(PriceOHLCV.timestamp.asc())
                                    .limit(1)
                                )
                            ).scalar_one_or_none()

                            if not next_bar:
                                # Fail-closed: require next bar for point-in-time execution
                                continue

                            entry_price = float(next_bar.open)

                            # Harmonize SL/TP with Decision A3 (target_sl_max_distance / 0.75 * ADR + 1.8x R:R)
                            adr_ctx = await compute_daily_range_context(
                                session, symbol, self.settings, as_of=current_time
                            )
                            sl_dist = 0.0
                            if adr_ctx and "error" not in adr_ctx:
                                if adr_ctx.get("target_sl_max_distance"):
                                    sl_dist = float(adr_ctx["target_sl_max_distance"])
                                elif adr_ctx.get("adr", 0.0) > 0:
                                    sl_adr_pct = float(
                                        self.settings.get("trading", {})
                                        .get("risk", {})
                                        .get("intraday_max_sl_adr_pct", 0.75)
                                    )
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

                            # Position sizing simulation with point-in-time session
                            sizing = await self.sizer.calculate_with_session(
                                session=session,
                                symbol=symbol,
                                direction=direction,
                                entry_price=entry_price,
                                stop_loss=stop_loss,
                                take_profit=take_profit,
                                account_equity=self.equity,
                                is_paper=True,
                                as_of=current_time,
                                is_backtest=True,
                            )

                            if not sizing.is_valid or sizing.recommended_lots <= 0:
                                continue

                            # 4. RiskGate validation (enabled by default for backtest parity)
                            if self.gate is not None and self.settings.get("backtest", {}).get(
                                "enforce_risk_gate", True
                            ):
                                try:
                                    from types import SimpleNamespace

                                    sim_analysis = SimpleNamespace(
                                        symbol=symbol,
                                        decision=direction,
                                        confluence_score=confluence_score,
                                        confidence=0.80,
                                        priced_in_score=3,
                                        decision_source="point_in_time_pipeline",
                                        entry_price=entry_price,
                                        stop_loss=stop_loss,
                                        take_profit=take_profit,
                                    )
                                    verdict = await self.gate.check(
                                        session=session,
                                        symbol=symbol,
                                        direction=direction,
                                        sizing=sizing,
                                        account_equity=self.equity,
                                        analysis=sim_analysis,
                                        as_of=current_time,
                                        simulated_positions=self._active_positions_snapshot(
                                            active_positions, current_time
                                        ),
                                        simulated_daily_pnl=self._get_daily_pnl_for_dt(current_time),
                                        simulated_equity=self.equity,
                                        is_backtest=True,
                                    )
                                    if not verdict.approved:
                                        logger.debug(
                                            f"RiskGate rejected backtest trade {symbol}: {verdict.rejection_reasons}"
                                        )
                                        continue
                                except Exception as gate_err:
                                    logger.warning(f"RiskGate check in backtest failed closed: {gate_err}")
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
                            active_positions[symbol] = {
                                "symbol": symbol,
                                "direction": direction,
                                "volume": float(sizing.recommended_lots or 0.1),
                                "entry_price": float(entry_price),
                                "sl": float(stop_loss),
                                "expiry": expiry_dt,
                            }

                current_time += timedelta(hours=self.step_hours)

        logger.debug(f"Full Mode generated {len(self.trades)} point-in-time trades across {len(symbols)} symbols.")

    async def get_point_in_time_data(
        self,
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

        # Use hasattr to check for timestamp or generated_at or release_date
        ts_col = (
            getattr(model_cls, "timestamp", None)
            or getattr(model_cls, "generated_at", None)
            or getattr(model_cls, "release_date", None)
        )
        if ts_col is None:
            return []

        stmt = select(model_cls).where(ts_col >= start_win).where(ts_col < effective_cutoff)
        if symbol and hasattr(model_cls, "symbol"):
            stmt = stmt.where(model_cls.symbol == symbol)
        stmt = stmt.order_by(ts_col.desc())
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def _run_replay_mode(self):
        """
        Replay Mode: Evaluate historical AssetAnalysis decisions recorded in the database.
        Uses strict half-open window [start_date, end_date) to prevent boundary lookahead (M7).
        """
        logger.debug(f"Running Replay Mode from {self.start_date} to {self.end_date} [strict half-open)")
        async with get_session() as session:
            stmt = (
                select(AssetAnalysis)
                .where(AssetAnalysis.generated_at >= self.start_date)
                .where(AssetAnalysis.generated_at < self.end_date)
                .where(AssetAnalysis.decision.in_(["buy", "sell"]))
            )
            if self.symbols:
                stmt = stmt.where(AssetAnalysis.symbol.in_(self.symbols))
            if self.strategies:
                from sqlalchemy import or_

                stmt = stmt.where(
                    or_(
                        AssetAnalysis.source_strategy_id.in_(self.strategies),
                        AssetAnalysis.decision_source.in_(self.strategies),
                    )
                )
            stmt = stmt.order_by(AssetAnalysis.generated_at)
            analyses = (await session.execute(stmt)).scalars().all()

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
                        is_paper=True,
                        as_of=analysis.generated_at,
                        is_backtest=True,
                    )

                    if not sizing.is_valid:
                        continue

                    if self.gate is not None and self.settings.get("backtest", {}).get("enforce_risk_gate", True):
                        try:
                            verdict = await self.gate.check(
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
                                simulated_equity=self.equity,
                                is_backtest=True,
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
                replay_active_positions[analysis.symbol] = {
                    "symbol": analysis.symbol,
                    "direction": analysis.decision,
                    "volume": float(sizing.recommended_lots or 0.1),
                    "entry_price": float(entry_p),
                    "sl": float(analysis.stop_loss),
                    "expiry": expiry_dt,
                }
        logger.debug(f"Replay Mode collected {len(self.trades)} recorded trade analyses.")

    async def _run_langgraph_parity_mode(self):
        """
        LangGraph Parity Mode: Replays the actual production LangGraph StateGraph step-by-step
        through historical timeline with as_of temporal context, achieving 100% production code parity.
        """
        logger.debug(f"Running LangGraph Parity Mode from {self.start_date} to {self.end_date}")
        from monika.application.graph.workflow import build_trading_graph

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

        async with get_session() as session:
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
                                        is_paper=True,
                                        as_of=current_time,
                                    )
                                    if sizing.is_valid:
                                        # Enforce RiskGate point-in-time validation in simulation (default True)
                                        if self.gate is not None and self.settings.get("backtest", {}).get(
                                            "enforce_risk_gate", True
                                        ):
                                            try:
                                                from types import SimpleNamespace

                                                lg_analysis = SimpleNamespace(
                                                    symbol=sym,
                                                    decision=direction,
                                                    confluence_score=int(res.get("confluence_score", 14)),
                                                    confidence=conf / 100.0 if conf > 1.0 else conf,
                                                    priced_in_score=int(res.get("priced_in_score", 3)),
                                                    decision_source="langgraph_parity",
                                                    entry_price=entry_p,
                                                    stop_loss=sl_p,
                                                    take_profit=tp_p,
                                                )
                                                gate_verdict = await self.gate.check(
                                                    session=session,
                                                    symbol=sym,
                                                    direction=direction,
                                                    sizing=sizing,
                                                    account_equity=self.equity,
                                                    analysis=lg_analysis,
                                                    as_of=current_time,
                                                    simulated_daily_pnl=self._get_daily_pnl_for_dt(current_time),
                                                    simulated_equity=self.equity,
                                                    is_backtest=True,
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

    # Backward compatibility alias
    run_simulation = run
