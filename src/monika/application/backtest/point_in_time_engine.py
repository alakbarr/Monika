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
from monika.core.config.risk_defaults import (
    DEFAULT_ALLOW_HEDGING,
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
)
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT, is_ai_discretionary_source
from monika.core.risk.trailing_math import AI_R_RATCHET_MODE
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
        self._active_decision_mode: str = ""
        self._unsettled_trades: List[tuple[BacktestTrade, Dict[str, Any]]] = []
        self._simulated_daily_pnl: Dict[Any, float] = {}
        self.equity_curve: List[Dict[str, Any]] = [{"timestamp": start_date, "equity": initial_equity}]
        self.run_record = None
        self.sizer = PositionSizer(self.settings)
        enforce_risk_gate = bool(self.settings.get("backtest", {}).get("enforce_risk_gate", True))
        try:
            from monika.domain.risk.risk_gate import RiskGate

            self.gate = RiskGate(settings=self.settings, mt5_client=None)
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

    @staticmethod
    def _evaluation_kwargs_for_trade(trade: BacktestTrade, *, decision_mode: str = "") -> Dict[str, Any]:
        sid = str(getattr(trade, "source_strategy_id", "") or "").lower()
        dec_src = str(getattr(trade, "decision_source", "") or "").lower()
        if sid == "connors_rsi2_equity":
            return {"timeframe": "D1", "exit_mode": "equity_sma5_d1", "max_holding_hours": 24 * 14}
        if sid == "asia_brk_metals":
            return {"timeframe": "M15", "exit_mode": "metals_m15_be65", "max_holding_hours": 12}
        if sid == "metals_donchian_trend":
            return {"timeframe": "H4", "exit_mode": "metals_h4_ema20_trail", "max_holding_hours": 192}
        if sid == "london_gold_breakout":
            return {"timeframe": "H1", "exit_mode": None, "max_holding_hours": 28}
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
            session.add(self.run_record)
            for t in self.trades:
                t.run_id = self.run_record.id
                session.add(t)
            await session.commit()

        generator.print_summary()
        return self.run_record

    def _effective_quant_settings(self) -> Dict[str, Any]:
        import copy

        from monika.core.config.strategy_profiles import (
            KNOWN_BUILTIN_STRATEGY_IDS,
            STRATEGY_PROFILES,
            StrategyProfileService,
        )

        eff = copy.deepcopy(self.settings)
        trading = dict(eff.get("trading") or {})
        raw_profile = str(trading.get("strategy_profile") or "ai_only").strip()
        try:
            profile_name = StrategyProfileService.resolve_profile_id(raw_profile)
        except ValueError:
            profile_name = raw_profile.lower()
        if profile_name in STRATEGY_PROFILES:
            patch = StrategyProfileService.build_settings_patch(profile_name)
            base_trading = copy.deepcopy(patch.get("trading") or {})
            base_risk = dict(base_trading.get("risk") or {})
            base_risk.update(dict(trading.get("risk") or {}))
            base_es = dict(base_trading.get("edge_strategy") or {})
            user_es = dict(trading.get("edge_strategy") or {})
            known_set = set(KNOWN_BUILTIN_STRATEGY_IDS)
            for uk, uv in user_es.items():
                if uk != "strategies" and uk not in known_set:
                    base_es[uk] = copy.deepcopy(uv)
            merged_strats = dict(base_es.get("strategies") or {})
            for sid, scfg in dict(user_es.get("strategies") or {}).items():
                cur_s = dict(merged_strats.get(sid) or {})
                if isinstance(scfg, dict):
                    cur_s.update(scfg)
                merged_strats[sid] = cur_s
            merged_trading = {**base_trading, **trading}
            merged_trading["strategy_profile"] = profile_name
            merged_trading["risk"] = base_risk
            base_es["strategies"] = merged_strats
            merged_trading["edge_strategy"] = base_es
            eff["trading"] = merged_trading
        return eff

    def _resolve_quant_universe(self, eff_settings: Dict[str, Any]) -> List[str]:
        if self.symbols:
            return list(dict.fromkeys(s.upper() for s in self.symbols))
        trading_cfg = eff_settings.get("trading", {})
        symbols = [str(s).upper() for s in (trading_cfg.get("asset_universe") or [])]
        strats_cfg = trading_cfg.get("edge_strategy", {}).get("strategies", {})
        if strats_cfg.get("connors_rsi2_equity", {}).get("enabled"):
            explicit_qu = trading_cfg.get("quant_universe")
            if isinstance(explicit_qu, list) and explicit_qu:
                symbols.extend(str(s).upper() for s in explicit_qu)
            else:
                from monika.application.analysis.strategies.connors_rsi2_equity import _load_equity_universe_symbols

                symbols.extend(sorted(_load_equity_universe_symbols()))
        return list(dict.fromkeys(symbols))

    async def _preload_quant_candle_series(
        self, session: Any, eq_symbols: List[str], metals_symbols: List[str]
    ) -> None:
        """Preload chronological PriceOHLCV slices once into session.info for O(log N) bisect lookup."""
        if not hasattr(session, "info") or not isinstance(session.info, dict):
            return
        from monika.application.analysis.strategies.base_strategy import CandleDict

        series_cache: Dict[tuple[str, str], tuple[list[datetime], tuple[Any, ...]]] = session.info.setdefault(
            "candle_series_cache", {}
        )
        tf_targets: list[tuple[list[str], str]] = []
        d1_syms = list(dict.fromkeys([*eq_symbols, *metals_symbols, "US500"]))
        if d1_syms:
            tf_targets.append((d1_syms, "D1"))
        if metals_symbols:
            met_unique = list(dict.fromkeys(metals_symbols))
            tf_targets.append((met_unique, "M15"))
            tf_targets.append((met_unique, "H1"))
            tf_targets.append((met_unique, "H4"))

        for sym_group, tf in tf_targets:
            for offset in range(0, len(sym_group), 200):
                chunk = sym_group[offset : offset + 200]
                stmt = (
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol.in_(chunk), PriceOHLCV.timeframe == tf)
                    .where(PriceOHLCV.timestamp <= self.end_date)
                    .order_by(PriceOHLCV.symbol.asc(), PriceOHLCV.timestamp.asc())
                )
                rows = (await session.execute(stmt)).scalars().all()
                grouped: Dict[str, tuple[list[datetime], list[Any]]] = {s: ([], []) for s in chunk}
                for row in rows:
                    bucket = grouped.setdefault(row.symbol, ([], []))
                    ts = row.timestamp
                    ts_utc = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
                    bucket[0].append(ts_utc)
                    bucket[1].append(
                        CandleDict(
                            {
                                "timestamp": ts_utc.isoformat(),
                                "open": float(row.open),
                                "high": float(row.high),
                                "low": float(row.low),
                                "close": float(row.close),
                                "volume": float(row.volume or 0.0),
                            }
                        )
                    )
                for sym_key, (ts_list, c_list) in grouped.items():
                    series_cache[(sym_key, tf)] = (ts_list, tuple(c_list))
                    if len(ts_list) >= 2:
                        from monika.application.backtest.price_series import CanonicalPriceLoader

                        loader = CanonicalPriceLoader(self.settings)
                        gap_count, gap_ratio = loader.count_gaps(ts_list, symbol=sym_key, timeframe=tf)
                        if gap_count > 0:
                            session.info.setdefault("price_series_gaps", {})[(sym_key, tf)] = (
                                gap_count,
                                round(gap_ratio, 4),
                            )

    async def build_aligned_market_matrix(
        self,
        session: Any,
        symbols: List[str],
        timeframe: str = "D1",
        limit_per_symbol: int = 1000,
        as_of: Optional[datetime] = None,
    ) -> Any:
        """Build a zero-lookahead AlignedMarketMatrix using MatrixAlignmentEngine."""
        from monika.application.backtest.matrix_alignment import MatrixAlignmentEngine

        return await MatrixAlignmentEngine.load_and_align_from_db(
            session=session,
            symbols=symbols,
            timeframe=timeframe,
            limit_per_symbol=limit_per_symbol,
            as_of=as_of or self.end_date,
        )

    def _build_quant_checkpoints(
        self, enabled_ids: set[str], include_ai_steps: bool
    ) -> List[tuple[datetime, bool, bool, bool]]:
        from datetime import date as _date
        from zoneinfo import ZoneInfo

        from monika.application.validation.data_validator import _is_nyse_holiday

        ny_tz = ZoneInfo("America/New_York")
        marks: Dict[datetime, list[bool]] = {}

        def _mark(dt: datetime, eq: bool = False, met: bool = False, ai: bool = False) -> None:
            if dt < self.start_date or dt > self.end_date:
                return
            flags = marks.setdefault(dt, [False, False, False])
            flags[0] = flags[0] or eq
            flags[1] = flags[1] or met
            flags[2] = flags[2] or ai

        cur_day: _date = self.start_date.date()
        end_day: _date = self.end_date.date()
        while cur_day <= end_day:
            if cur_day.weekday() < 5:
                if "connors_rsi2_equity" in enabled_ids and not _is_nyse_holiday(cur_day):
                    eq_open = datetime(cur_day.year, cur_day.month, cur_day.day, 9, 35, tzinfo=ny_tz).astimezone(
                        timezone.utc
                    )
                    _mark(eq_open, eq=True)
                if "asia_brk_metals" in enabled_ids:
                    for h in range(6, 12):
                        for m in (0, 15, 30, 45):
                            _mark(
                                datetime(cur_day.year, cur_day.month, cur_day.day, h, m, tzinfo=timezone.utc), met=True
                            )
                if "metals_donchian_trend" in enabled_ids:
                    for h in (0, 4, 8, 12, 16):
                        _mark(datetime(cur_day.year, cur_day.month, cur_day.day, h, 0, tzinfo=timezone.utc), met=True)
                if "london_gold_breakout" in enabled_ids:
                    for h in (6, 7, 8, 9):
                        _mark(datetime(cur_day.year, cur_day.month, cur_day.day, h, 0, tzinfo=timezone.utc), met=True)
                if enabled_ids - {
                    "connors_rsi2_equity",
                    "asia_brk_metals",
                    "metals_donchian_trend",
                    "london_gold_breakout",
                }:
                    for h in range(24):
                        _mark(datetime(cur_day.year, cur_day.month, cur_day.day, h, 0, tzinfo=timezone.utc), met=True)
            cur_day += timedelta(days=1)

        if include_ai_steps:
            t_cur = self.start_date
            step_td = timedelta(hours=max(1, self.step_hours))
            while t_cur <= self.end_date:
                _mark(t_cur, ai=True)
                t_cur += step_td

        return [(dt, flags[0], flags[1], flags[2]) for dt, flags in sorted(marks.items(), key=lambda kv: kv[0])]

    async def _run_quant_profile_full_mode(self, decision_mode: str) -> None:
        from types import SimpleNamespace

        import monika.application.analysis.strategies  # noqa: F401 - populate StrategyRegistry
        from monika.application.analysis.strategies.base_strategy import QUARANTINED_STRATEGY_IDS
        from monika.application.analysis.strategies.registry import StrategyRegistry
        from monika.domain.market.instrument_identity import is_equity_cfd_symbol

        eff_settings = self._effective_quant_settings()
        eff_trading = eff_settings.get("trading", {})
        raw_dm = (self.settings.get("trading") or {}).get("decision_mode")
        decision_mode = str(raw_dm or eff_trading.get("decision_mode") or decision_mode).strip().lower()
        self._active_decision_mode = decision_mode
        if self._evaluator is not None:
            self._evaluator.settings = eff_settings
        risk_cfg = eff_trading.get("risk", {})
        strats_cfg = eff_trading.get("edge_strategy", {}).get("strategies", {})
        all_symbols = self._resolve_quant_universe(eff_settings)
        eq_symbols = [s for s in all_symbols if is_equity_cfd_symbol(s)]
        metals_symbols = [s for s in all_symbols if s in ("XAUUSD", "XAGUSD")]
        ai_symbols = [s for s in all_symbols if not is_equity_cfd_symbol(s) and s != "US500"]

        enabled_ids: set[str] = {
            sid
            for sid, scfg in strats_cfg.items()
            if isinstance(scfg, dict) and scfg.get("enabled", False) and sid not in QUARANTINED_STRATEGY_IDS
        }
        if self.strategies:
            allowed_sids = {s.lower() for s in self.strategies}
            enabled_ids = {s for s in enabled_ids if s.lower() in allowed_sids}

        strat_instances: Dict[str, Any] = {}
        for sid in sorted(enabled_ids):
            cls_obj = StrategyRegistry.get_strategy(sid)
            if cls_obj is not None:
                strat_instances[sid] = cls_obj(eff_settings)

        eff_sizer = PositionSizer(eff_settings)
        enforce_gate = bool(eff_settings.get("backtest", {}).get("enforce_risk_gate", True))
        eff_gate = None
        if enforce_gate:
            try:
                from monika.domain.risk.risk_gate import RiskGate

                eff_gate = RiskGate(settings=eff_settings, mt5_client=None)
            except Exception:
                eff_gate = self.gate

        base_risk_pct = float(risk_cfg.get("risk_percent_per_trade", eff_sizer.risk_percent))
        eq_cap = int(risk_cfg.get("us_equity_max_concurrent", 12))
        metals_cap = int(risk_cfg.get("metals_max_concurrent", 2))
        total_cap = int(risk_cfg.get("max_concurrent_positions", 14))
        slot_weights = [float(w) for w in (risk_cfg.get("slot_decay_weights") or [])]
        metals_mult = float(risk_cfg.get("metals_risk_multiplier", 1.5))

        checkpoints = self._build_quant_checkpoints(enabled_ids, include_ai_steps=(decision_mode == "hybrid"))
        active_positions: Dict[str, Dict[str, Any]] = {}

        async with get_session() as session:
            await self._preload_quant_candle_series(session, eq_symbols, metals_symbols)
            for current_time, run_eq, run_met, run_ai in checkpoints:
                self._settle_trades_up_to(current_time)
                # Drop expired active positions cleanly
                active_positions = {
                    k: v
                    for k, v in active_positions.items()
                    if isinstance((exp := v.get("expiry")), datetime)
                    and (exp.replace(tzinfo=timezone.utc) if exp.tzinfo is None else exp) > current_time
                }

                with clock.frozen_time(current_time):
                    candidates: list[tuple[str, str]] = []
                    if run_eq and "connors_rsi2_equity" in strat_instances:
                        for sym in eq_symbols:
                            candidates.append(("connors_rsi2_equity", sym))
                    if run_met:
                        for sid, strat_obj in strat_instances.items():
                            if sid == "connors_rsi2_equity":
                                continue
                            app_syms = getattr(strat_obj, "applicable_symbols", None) or ()
                            target_syms = (
                                [s for s in metals_symbols if s in app_syms] if app_syms else list(metals_symbols)
                            )
                            for sym in target_syms:
                                candidates.append((sid, sym))

                    for sid, symbol in candidates:
                        pos_key = f"{symbol}:{sid}"
                        if pos_key in active_positions:
                            continue

                        open_total = len(active_positions)
                        if open_total >= total_cap:
                            break
                        is_eq = is_equity_cfd_symbol(symbol)
                        open_eq = sum(1 for v in active_positions.values() if is_equity_cfd_symbol(v["symbol"]))
                        open_met = sum(1 for v in active_positions.values() if v["symbol"] in ("XAUUSD", "XAGUSD"))
                        if is_eq and open_eq >= eq_cap:
                            continue
                        if not is_eq and open_met >= metals_cap:
                            continue

                        strat_obj = strat_instances[sid]
                        if hasattr(strat_obj, "is_enabled") and not strat_obj.is_enabled(symbol):
                            continue

                        try:
                            sig = await strat_obj.evaluate(
                                session=session,
                                symbol=symbol,
                                settings=eff_settings,
                                as_of=current_time,
                            )
                        except Exception as eval_err:
                            logger.debug(f"[QuantFullMode] {sid}/{symbol} @ {current_time} eval error: {eval_err}")
                            continue

                        if not sig or not sig.valid or sig.direction not in ("buy", "sell"):
                            continue
                        if sig.stop_loss is None or sig.take_profit is None:
                            continue

                        compat_regimes = getattr(strat_obj, "compatible_regimes", None)
                        if compat_regimes and "ALL" not in compat_regimes:
                            try:
                                from monika.application.analysis.calculators.technical_regime_calculator import (
                                    classify_market_regime,
                                )

                                reg_info = await classify_market_regime(
                                    session, symbol, eff_settings, as_of=current_time
                                )
                                reg_name = str((reg_info or {}).get("regime") or "")
                                if reg_name:
                                    if isinstance(sig.meta, dict) and not sig.meta.get("regime"):
                                        sig.meta["regime"] = reg_name
                                    if hasattr(
                                        strat_obj, "is_regime_compatible"
                                    ) and not strat_obj.is_regime_compatible(reg_name):
                                        continue
                            except Exception:
                                pass

                        entry_price = float(sig.entry_price or 0.0)
                        if entry_price <= 0.0:
                            continue
                        stop_loss = float(sig.stop_loss)
                        take_profit = float(sig.take_profit)

                        if sid == "connors_rsi2_equity" and slot_weights:
                            slot_mult = slot_weights[min(open_eq, len(slot_weights) - 1)]
                        elif symbol in ("XAUUSD", "XAGUSD"):
                            slot_mult = metals_mult
                        else:
                            slot_mult = 1.0

                        sizing = await eff_sizer.calculate_with_session(
                            session=session,
                            symbol=symbol,
                            direction=sig.direction,
                            entry_price=entry_price,
                            stop_loss=stop_loss,
                            take_profit=take_profit,
                            account_equity=self.equity,
                            risk_percent_override=base_risk_pct,
                            deterministic_quant=True,
                            slot_decay_multiplier=slot_mult,
                            enforce_risk_ceiling=True,
                            strategy_id=sid,
                            source_strategy_id=sid,
                            decision_source="quant",
                            is_paper=True,
                            as_of=current_time,
                            is_backtest=True,
                        )
                        if not sizing.is_valid or sizing.recommended_lots <= 0:
                            continue

                        quant_decision_source = (
                            "quant_profile" if decision_mode == "quant_profile" else f"quant_{decision_mode}"
                        )
                        if eff_gate is not None:
                            try:
                                from monika.core.risk.quant_scorecard import (
                                    attach_quant_scorecard,
                                    build_quant_scorecard,
                                )

                                sim_analysis = SimpleNamespace(
                                    symbol=symbol,
                                    decision=sig.direction,
                                    confluence_score=int(max(7, round(float(sig.confidence or 0.75) * 10))),
                                    confidence=float(sig.confidence or 0.75),
                                    priced_in_score=3,
                                    decision_source=quant_decision_source,
                                    source_strategy_id=sid,
                                    factor_family=getattr(sig, "factor_family", ""),
                                    entry_price=entry_price,
                                    stop_loss=stop_loss,
                                    take_profit=take_profit,
                                    meta=sig.meta,
                                )
                                scorecard = build_quant_scorecard(
                                    strategy_id=sid,
                                    direction=sig.direction,
                                    confidence=float(sig.confidence or 0.75),
                                    entry_price=entry_price,
                                    stop_loss=stop_loss,
                                    take_profit=take_profit,
                                    regime=str((sig.meta or {}).get("regime") or "UNKNOWN"),
                                    evidence_status=StrategyRegistry.get_tier(sid).value,
                                )
                                attach_quant_scorecard(sim_analysis, scorecard)
                                verdict = await eff_gate.check(
                                    session=session,
                                    symbol=symbol,
                                    direction=sig.direction,
                                    sizing=sizing,
                                    account_equity=self.equity,
                                    analysis=sim_analysis,
                                    as_of=current_time,
                                    simulated_positions=self._active_positions_snapshot(active_positions, current_time),
                                    simulated_daily_pnl=self._get_daily_pnl_for_dt(current_time),
                                    simulated_equity=self.equity,
                                    is_backtest=True,
                                )
                                if not verdict.approved:
                                    logger.debug(
                                        f"RiskGate rejected quant backtest {sid}/{symbol}: {verdict.rejection_reasons}"
                                    )
                                    continue
                            except Exception as gate_err:
                                logger.warning(f"RiskGate check in quant backtest failed closed: {gate_err}")
                                continue

                        trade = BacktestTrade(
                            symbol=symbol,
                            direction=sig.direction,
                            entry_time=current_time,
                            entry_price=entry_price,
                            stop_loss=stop_loss,
                            take_profit=take_profit,
                            confidence=float(sig.confidence or 0.75) * 100.0,
                            confluence_score=int(max(7, round(float(sig.confidence or 0.75) * 10))),
                            rationale=sig.rationale or f"Quant strategy {sid}",
                            model_used=f"quant:{sid}",
                            source_strategy_id=sid,
                            decision_source=quant_decision_source,
                        )
                        trade.executed_lots = sizing.recommended_lots
                        max_h = (float(sig.max_hold_minutes) / 60.0) if sig.max_hold_minutes else 72.0
                        expiry_dt = current_time + timedelta(hours=max_h)
                        if self._evaluator is not None:
                            try:
                                outcome = await self._record_and_evaluate_trade(trade)
                                expiry_dt = outcome["exit_time"] or expiry_dt
                            except Exception as eval_err:
                                logger.debug(f"Inline quant trade evaluation error: {eval_err}")
                                self.trades.append(trade)
                        else:
                            self.trades.append(trade)

                        active_positions[pos_key] = {
                            "symbol": symbol,
                            "direction": sig.direction,
                            "volume": float(sizing.recommended_lots or 0.1),
                            "entry_price": float(entry_price),
                            "sl": float(stop_loss),
                            "source_strategy_id": sid,
                            "slot_decay_eligible": sid == "connors_rsi2_equity",
                            "expiry": expiry_dt,
                        }

                    if run_ai and ai_symbols:
                        await self._run_ai_confluence_step(
                            session,
                            ai_symbols,
                            current_time,
                            active_positions,
                            eff_settings=eff_settings,
                            eff_sizer=eff_sizer,
                            eff_gate=eff_gate,
                        )

        logger.debug(
            f"Quant/Hybrid Full Mode ({decision_mode}) generated {len(self.trades)} trades across {len(all_symbols)} symbols."
        )

    async def _run_ai_confluence_step(
        self,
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
        cfg_gate = eff_gate if eff_settings is not None else self.gate
        ai_trading_cfg = cfg_settings.get("trading", {}) if isinstance(cfg_settings, dict) else {}
        ai_risk_cfg = ai_trading_cfg.get("risk", {}) if isinstance(ai_trading_cfg, dict) else {}
        allow_hedging = bool(ai_trading_cfg.get("allow_hedging", DEFAULT_ALLOW_HEDGING))
        metals_cap = int(ai_risk_cfg.get("metals_max_concurrent", 3) or 3)

        for symbol in symbols:
            ai_pos_key = f"{symbol}:{AI_DISCRETIONARY_SLOT}"
            if (
                ai_pos_key in active_positions
                and active_positions[ai_pos_key].get("expiry", current_time) > current_time
            ):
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
            sym_filter = PriceOHLCV.symbol.in_(sym_aliases) if len(sym_aliases) > 1 else (PriceOHLCV.symbol == symbol)

            latest_bar = (
                await session.execute(
                    select(PriceOHLCV)
                    .where(sym_filter)
                    .where(PriceOHLCV.timeframe == tf_query)
                    .where(PriceOHLCV.timestamp <= bar_cutoff)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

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
                req_threshold = int(
                    ai_trading_cfg.get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE)
                )

            if not allow_hedging and any(
                v.get("symbol") == symbol
                and v.get("expiry", current_time) > current_time
                and str(v.get("direction") or "").lower() != direction
                for v in active_positions.values()
            ):
                continue

            try:
                regime_data = await classify_market_regime(session, symbol, cfg_settings, as_of=current_time)
                if regime_data.get("regime") == "VOLATILE_CHOP" or regime_data.get("volatility_chop", {}).get(
                    "chop_block"
                ):
                    continue
            except Exception:
                pass

            if confluence_score < req_threshold:
                continue

            next_bar = (
                await session.execute(
                    select(PriceOHLCV)
                    .where(sym_filter)
                    .where(PriceOHLCV.timeframe == tf_query)
                    .where(PriceOHLCV.timestamp >= current_time)
                    .order_by(PriceOHLCV.timestamp.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if not next_bar:
                continue

            entry_price = float(next_bar.open)
            adr_ctx = await compute_daily_range_context(session, symbol, cfg_settings, as_of=current_time)
            sl_dist = 0.0
            if adr_ctx and "error" not in adr_ctx:
                if adr_ctx.get("target_sl_max_distance"):
                    sl_dist = float(adr_ctx["target_sl_max_distance"])
                elif adr_ctx.get("adr", 0.0) > 0:
                    sl_adr_pct = float(
                        cfg_settings.get("trading", {}).get("risk", {}).get("intraday_max_sl_adr_pct", 0.75)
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

            sizing = await cfg_sizer.calculate_with_session(
                session=session,
                symbol=symbol,
                direction=direction,
                entry_price=entry_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                account_equity=self.equity,
                source_strategy_id=AI_DISCRETIONARY_SLOT,
                decision_source="point_in_time_pipeline",
                is_ai_discretionary=True,
                is_paper=True,
                as_of=current_time,
                is_backtest=True,
            )
            if not sizing.is_valid or sizing.recommended_lots <= 0:
                continue

            if cfg_gate is not None and cfg_settings.get("backtest", {}).get("enforce_risk_gate", True):
                try:
                    from types import SimpleNamespace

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
                    verdict = await cfg_gate.check(
                        session=session,
                        symbol=symbol,
                        direction=direction,
                        sizing=sizing,
                        account_equity=self.equity,
                        analysis=sim_analysis,
                        as_of=current_time,
                        simulated_positions=self._active_positions_snapshot(active_positions, current_time),
                        simulated_daily_pnl=self._get_daily_pnl_for_dt(current_time),
                        simulated_equity=self.equity,
                        is_backtest=True,
                    )
                    if not verdict.approved:
                        logger.debug(f"RiskGate rejected backtest trade {symbol}: {verdict.rejection_reasons}")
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
            active_positions[f"{symbol}:{AI_DISCRETIONARY_SLOT}"] = {
                "symbol": symbol,
                "source_strategy_id": AI_DISCRETIONARY_SLOT,
                "direction": direction,
                "volume": float(sizing.recommended_lots or 0.1),
                "entry_price": float(entry_price),
                "sl": float(stop_loss),
                "expiry": expiry_dt,
            }

    async def _run_full_mode(self):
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

        async with get_session() as session:
            while current_time <= self.end_date:
                self._settle_trades_up_to(current_time)
                with clock.frozen_time(current_time):
                    await self._run_ai_confluence_step(session, symbols, current_time, active_positions)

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
                                                sim_positions = [
                                                    {
                                                        "symbol": t.symbol,
                                                        "direction": t.direction,
                                                        "volume": float(getattr(t, "executed_lots", 0.0) or 0.0),
                                                        "risk_usd": float(getattr(t, "risk_usd", 0.0) or 0.0),
                                                    }
                                                    for t, _ in self._unsettled_trades
                                                ]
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
                                                    simulated_positions=sim_positions,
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
