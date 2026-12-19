# ==============================================================================
# File: risk/risk_gate.py
# ==============================================================================

"""
Risk Gate — Thin coordinator composing injected pre-execution risk evaluators.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from monika.domain.market.currency_utils import SYMBOL_CURRENCIES, get_symbol_currencies
from monika.domain.market.session_info import get_daily_risk_cutoff, get_trading_day_start
from monika.domain.risk import defaults as _rd
from monika.domain.risk.entry_evaluator import (
    evaluate_exit_verdict,
    evaluate_slave_limits,
    run_entry_evaluation,
)
from monika.domain.risk.evaluators import (
    RiskExecutionChecks,
    RiskIntelligenceChecks,
    RiskMarketChecks,
    RiskPortfolioChecks,
)
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.domain.risk.proposal_evaluator import evaluate_trade_proposal
from monika.domain.risk.risk_state_manager import (
    RiskVerdict,
    apply_parameter_update,
    build_current_scorecard,
    clear_edge_pause,
    clear_expired_override,
    fetch_current_risk_state,
    pause_trading_state,
    record_verdict_log,
    resume_trading_state,
    sync_override_from_db,
    update_risk_state_pnl,
)

logger = logging.getLogger(__name__)


class RiskGate:
    """
    Risk Gate — Layer validasi pra-eksekusi. Sistem yang memutuskan, bukan AI.
    Mengkoordinasikan evaluasi aturan risiko deterministik via 4 evaluator terinjeksi.
    """

    def __init__(
        self,
        settings: dict,
        mt5_client: Any = None,
        flash_crash_detector: Any = None,
        data_provider: Any | None = None,
        modular_risk_registry: Any | None = None,
        collaborators: Any | None = None,
        is_kill_switch_active: Any | None = None,
        clear_kill_switch_callback: Any | None = None,
        position_sizer: Any | None = None,
        execution_checks: RiskExecutionChecks | None = None,
        portfolio_checks: RiskPortfolioChecks | None = None,
        market_checks: RiskMarketChecks | None = None,
        intelligence_checks: RiskIntelligenceChecks | None = None,
    ):
        if collaborators is not None:
            if data_provider is None and getattr(collaborators, "data_provider", None) is not None:
                data_provider = collaborators.data_provider
            if mt5_client is None and getattr(collaborators, "broker_client", None) is not None:
                mt5_client = collaborators.broker_client
        trading_cfg = (settings.get("trading") or {}) if isinstance(settings, dict) else {}
        risk_cfg = (trading_cfg.get("risk") or settings.get("risk") or {}) if isinstance(settings, dict) else {}

        self.settings = settings
        self.max_daily_drawdown_pct: float = float(
            risk_cfg.get("max_daily_drawdown_percent", _rd.DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT)
        )
        raw_weekly = risk_cfg.get("max_weekly_drawdown_percent")
        if raw_weekly is None:
            raw_weekly = risk_cfg.get("max_weekly_drawdown_pct", _rd.DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT)
        self.max_weekly_drawdown_pct: float = float(
            raw_weekly if raw_weekly is not None else _rd.DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT
        )
        self.max_portfolio_heat_pct: float = float(
            risk_cfg.get("max_portfolio_heat_pct", _rd.DEFAULT_MAX_PORTFOLIO_HEAT_PCT)
        )
        self.max_concurrent: int = int(risk_cfg.get("max_concurrent_positions", _rd.DEFAULT_MAX_CONCURRENT_POSITIONS))
        self.max_daily_trades: int = int(risk_cfg.get("max_daily_trades", _rd.DEFAULT_MAX_DAILY_TRADES))
        self.us_equity_max_concurrent: int = int(
            risk_cfg.get("us_equity_max_concurrent", _rd.DEFAULT_US_EQUITY_MAX_CONCURRENT)
        )
        self.metals_max_concurrent: int = int(risk_cfg.get("metals_max_concurrent", _rd.DEFAULT_METALS_MAX_CONCURRENT))
        self.metals_risk_multiplier: float = float(
            risk_cfg.get("metals_risk_multiplier", _rd.DEFAULT_METALS_RISK_MULTIPLIER)
        )
        self.slot_decay_weights: list[float] = list(risk_cfg.get("slot_decay_weights", []) or [])
        self.correlation_limit: int = int(risk_cfg.get("correlation_limit", _rd.DEFAULT_CORRELATION_LIMIT))
        self.news_window_minutes: int = int(risk_cfg.get("news_window_minutes", _rd.DEFAULT_NEWS_WINDOW_MINUTES))
        self.max_risk_pct: float = _rd.resolve_risk_pct_per_trade(risk_cfg)
        self._risk_override_baseline: dict[str, Any] = {}
        self._risk_override_expires_at: float | None = None
        self._override_lock, self._override_generation = threading.RLock(), 0
        self._pending_auto_unpause: dict[str, Any] | None = None
        self._mt5 = mt5_client
        self.flash_crash_detector = flash_crash_detector
        self._data_provider = data_provider
        self._collaborators = collaborators
        self._kill_switch_callback = is_kill_switch_active
        self._clear_kill_switch_callback = clear_kill_switch_callback
        self._sizer = position_sizer

        from monika.domain.risk.correlation_matrix import DynamicCorrelationMatrix
        from monika.domain.risk.risk_rule_plugin import ModularRiskRegistry

        self.dynamic_correlation_matrix = DynamicCorrelationMatrix(
            rolling_days=int(risk_cfg.get("correlation_rolling_days", _rd.DEFAULT_CORRELATION_ROLLING_DAYS)),
            correlation_threshold=float(risk_cfg.get("correlation_threshold", _rd.DEFAULT_CORRELATION_THRESHOLD)),
        )
        self.correlation_matrix = self.dynamic_correlation_matrix
        self.modular_risk_registry = (
            modular_risk_registry if modular_risk_registry is not None else ModularRiskRegistry.get_instance()
        )

        self.execution_checks = execution_checks if execution_checks is not None else RiskExecutionChecks(context=self)
        self.portfolio_checks = portfolio_checks if portfolio_checks is not None else RiskPortfolioChecks(context=self)
        self.market_checks = market_checks if market_checks is not None else RiskMarketChecks(context=self)
        self.intelligence_checks = (
            intelligence_checks if intelligence_checks is not None else RiskIntelligenceChecks(context=self)
        )
        for ev in (self.execution_checks, self.portfolio_checks, self.market_checks, self.intelligence_checks):
            if hasattr(ev, "bind_context"):
                ev.bind_context(self)

    def data_provider(self) -> Any:
        """Lazy-load default RiskDataProvider via domain port when not explicitly injected."""
        if self._data_provider is None:
            from monika.domain.ports import get_default_risk_data_provider

            self._data_provider = get_default_risk_data_provider(settings=self.settings)
        return self._data_provider

    def update_parameters(self, new_risk_cfg: dict) -> None:
        apply_parameter_update(self, new_risk_cfg)

    def clear_expired_override_if_needed(self, now_ts: float | None = None) -> bool:
        return clear_expired_override(self, now_ts=now_ts)

    async def sync_risk_override_from_db(self, session: Any) -> None:
        await sync_override_from_db(self, session)

    async def evaluate(
        self,
        session: Any,
        symbol: str,
        direction: str,
        sizing: SizingResult,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        simulated_positions: list | None = None,
        simulated_equity: float | None = None,
        simulated_daily_pnl: float | None = None,
        is_backtest: bool = False,
        pair_group_id: str | None = None,
        is_paper: bool | None = None,
    ) -> RiskVerdict:
        """Validate all pre-execution risk rules (strictly read-only across checks)."""
        eff_session = session
        current_task = asyncio.current_task()
        active_task = (
            eff_session.__dict__.get("_risk_eval_task")
            if (eff_session is not None and hasattr(eff_session, "__dict__"))
            else None
        )
        if isinstance(active_task, asyncio.Task) and active_task is not current_task:
            eff_session = None

        is_top_level_task = False
        if eff_session is not None and not isinstance(active_task, asyncio.Task) and hasattr(eff_session, "__dict__"):
            try:
                eff_session.__dict__["_risk_eval_task"] = current_task
                is_top_level_task = True
            except (AttributeError, TypeError) as exc:
                logger.debug("Unable to cache _risk_eval_task on session: %s", exc)

        try:
            self._pending_auto_unpause = None
            return await self._evaluate_internal(
                session=eff_session,
                symbol=symbol,
                direction=direction,
                sizing=sizing,
                account_equity=account_equity,
                analysis=analysis,
                as_of=as_of,
                simulated_positions=simulated_positions,
                simulated_equity=simulated_equity,
                simulated_daily_pnl=simulated_daily_pnl,
                is_backtest=is_backtest,
                pair_group_id=pair_group_id,
                is_paper=is_paper,
            )
        finally:
            if is_top_level_task and eff_session is not None and hasattr(eff_session, "__dict__"):
                eff_session.__dict__.pop("_risk_eval_task", None)

    async def _evaluate_internal(
        self,
        session: Any,
        symbol: str,
        direction: str,
        sizing: SizingResult,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        simulated_positions: list | None = None,
        simulated_equity: float | None = None,
        simulated_daily_pnl: float | None = None,
        is_backtest: bool = False,
        pair_group_id: str | None = None,
        is_paper: bool | None = None,
    ) -> RiskVerdict:
        return await run_entry_evaluation(
            self,
            session=session,
            symbol=symbol,
            direction=direction,
            sizing=sizing,
            account_equity=account_equity,
            analysis=analysis,
            as_of=as_of,
            simulated_positions=simulated_positions,
            simulated_equity=simulated_equity,
            simulated_daily_pnl=simulated_daily_pnl,
            is_backtest=is_backtest,
            pair_group_id=pair_group_id,
            is_paper=is_paper,
        )

    async def evaluate_proposal(
        self,
        session: Any,
        proposal: Any,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> RiskVerdict:
        """Financial Fortress entrypoint validating an immutable TradeProposal."""
        eff_session = session
        current_task = asyncio.current_task()
        active_task = (
            eff_session.__dict__.get("_risk_eval_task")
            if (eff_session is not None and hasattr(eff_session, "__dict__"))
            else None
        )
        if isinstance(active_task, asyncio.Task) and active_task is not current_task:
            eff_session = None

        is_top_level_task = False
        if eff_session is not None and not isinstance(active_task, asyncio.Task) and hasattr(eff_session, "__dict__"):
            try:
                eff_session.__dict__["_risk_eval_task"] = current_task
                is_top_level_task = True
            except (AttributeError, TypeError) as exc:
                logger.debug("Unable to cache _risk_eval_task on session: %s", exc)

        try:
            return await self._evaluate_proposal_internal(
                session=eff_session,
                proposal=proposal,
                account_equity=account_equity,
                analysis=analysis,
                as_of=as_of,
                is_backtest=is_backtest,
                is_paper=is_paper,
            )
        finally:
            if is_top_level_task and eff_session is not None and hasattr(eff_session, "__dict__"):
                eff_session.__dict__.pop("_risk_eval_task", None)

    async def _evaluate_proposal_internal(
        self,
        session: Any,
        proposal: Any,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> RiskVerdict:
        return await evaluate_trade_proposal(
            self,
            session=session,
            proposal=proposal,
            account_equity=account_equity,
            analysis=analysis,
            as_of=as_of,
            is_backtest=is_backtest,
            is_paper=is_paper,
        )

    def evaluate_exit(self, symbol: str, close_lots: float, open_position_volume: float) -> RiskVerdict:
        return evaluate_exit_verdict(symbol, close_lots, open_position_volume)

    async def check_slave_limits(
        self, account_id: str, symbol: str, volume: float, slave_info: dict[str, Any] | None = None
    ) -> tuple[bool, str]:
        return await evaluate_slave_limits(self, account_id, symbol, volume, slave_info=slave_info)

    # Evaluator delegations (preserving RiskGate caller & test inspection API)
    def _get_sizer(self) -> PositionSizer:
        return self.portfolio_checks._get_sizer()

    def _resolve_risk_provider(self, session: Any = None) -> Any:
        return self.execution_checks._resolve_risk_provider(session)

    def _resolve_is_paper(self, is_paper: bool | None = None) -> bool:
        return self.execution_checks._resolve_is_paper(is_paper)

    def _resolve_paper_initial_balance(self) -> float:
        return self.portfolio_checks._resolve_paper_initial_balance()

    def _is_hedging_allowed(self) -> bool:
        return self.execution_checks._is_hedging_allowed()

    async def _check_consecutive_losses(
        self,
        session: Any,
        symbol: str,
        is_backtest: bool = False,
        proposed_sizing: Any = None,
        is_paper: bool | None = None,
        source_strategy_id: str | None = None,
    ) -> tuple[bool, str]:
        return await self.execution_checks.check_consecutive_losses(
            session,
            symbol,
            is_backtest=is_backtest,
            proposed_sizing=proposed_sizing,
            is_paper=is_paper,
            source_strategy_id=source_strategy_id,
        )

    async def _check_not_paused(self, session: Any, is_backtest: bool = False) -> tuple[bool, str]:
        return await self.execution_checks.check_not_paused(session, is_backtest=is_backtest)

    async def _check_daily_trade_count(
        self, session: Any, is_backtest: bool = False, is_paper: bool | None = None
    ) -> tuple[bool, str]:
        return await self.execution_checks.check_daily_trade_count(session, is_backtest=is_backtest, is_paper=is_paper)

    async def _check_sizing_valid(self, sizing: SizingResult) -> tuple[bool, str]:
        return await self.execution_checks.check_sizing_valid(sizing)

    async def _check_lot_size(self, sizing: SizingResult) -> tuple[bool, str]:
        return await self.execution_checks.check_lot_size(sizing)

    async def _check_min_rr_ratio(self, sizing: SizingResult, analysis: Any | None = None) -> tuple[bool, str]:
        return await self.execution_checks.check_min_rr_ratio(sizing, analysis=analysis)

    async def _check_max_spread(
        self,
        session: Any,
        symbol: str,
        is_backtest: bool = False,
        is_paper: bool | None = None,
        sizing: SizingResult | None = None,
        analysis: Any | None = None,
    ) -> tuple[bool, str]:
        return await self.execution_checks.check_max_spread(
            session,
            symbol,
            is_backtest=is_backtest,
            is_paper=is_paper,
            sizing=sizing,
            analysis=analysis,
        )

    async def _check_max_positions(
        self,
        session: Any,
        simulated_positions: list | None = None,
        is_paper: bool | None = None,
        symbol: str | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
        exclude_order_id: str | None = None,
    ) -> tuple[bool, str]:
        return await self.execution_checks.check_max_positions(
            session,
            simulated_positions=simulated_positions,
            is_paper=is_paper,
            symbol=symbol,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            exclude_order_id=exclude_order_id,
        )

    async def _check_no_duplicate(
        self,
        session: Any,
        symbol: str,
        simulated_positions: list | None = None,
        pair_group_id: str | None = None,
        is_paper: bool | None = None,
        direction: str | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
        exclude_order_id: str | None = None,
        allow_manual_pending: bool = False,
    ) -> tuple[bool, str]:
        return await self.execution_checks.check_no_duplicate(
            session,
            symbol,
            simulated_positions=simulated_positions,
            pair_group_id=pair_group_id,
            is_paper=is_paper,
            direction=direction,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            exclude_order_id=exclude_order_id,
            allow_manual_pending=allow_manual_pending,
        )

    async def _check_post_loss_cooldown(
        self,
        session: Any,
        symbol: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
        source_strategy_id: str | None = None,
    ) -> tuple[bool, str]:
        return await self.execution_checks.check_post_loss_cooldown(
            session,
            symbol,
            as_of=as_of,
            is_backtest=is_backtest,
            is_paper=is_paper,
            source_strategy_id=source_strategy_id,
        )

    async def _check_restricted_asset(self, symbol: str) -> tuple[bool, str]:
        return await self.execution_checks.check_restricted_asset(symbol)

    async def _check_strategy_factor_exposure(
        self, session: Any, analysis: Any, simulated_positions: list | None = None, is_paper: bool | None = None
    ) -> tuple[bool, str]:
        return await self.portfolio_checks.check_strategy_factor_exposure(
            session, analysis, simulated_positions=simulated_positions, is_paper=is_paper
        )

    async def _check_weekly_drawdown(
        self, session: Any, equity: float | None = None, is_backtest: bool = False, is_paper: bool | None = None
    ) -> tuple[bool, str]:
        return await self.portfolio_checks.check_weekly_drawdown(
            session, equity=equity, is_backtest=is_backtest, is_paper=is_paper
        )

    async def _check_daily_drawdown(
        self,
        session: Any,
        equity: float | None = None,
        simulated_daily_pnl: float | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        return await self.portfolio_checks.check_daily_drawdown(
            session, equity=equity, simulated_daily_pnl=simulated_daily_pnl, is_backtest=is_backtest, is_paper=is_paper
        )

    async def check_correlation_exposure(
        self,
        session: Any,
        symbol: str,
        direction: str,
        simulated_positions: list | None = None,
        as_of: datetime | None = None,
        open_positions: list | None = None,
        volume: float | None = None,
        is_paper: bool | None = None,
        sizing: SizingResult | None = None,
        account_equity: float | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
        exclude_order_id: Any | None = None,
    ) -> tuple[bool, str]:
        return await self.portfolio_checks.check_correlation_exposure(
            session,
            symbol,
            direction,
            simulated_positions=simulated_positions,
            as_of=as_of,
            open_positions=open_positions,
            volume=volume,
            is_paper=is_paper,
            sizing=sizing,
            account_equity=account_equity,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            exclude_order_id=exclude_order_id,
        )

    async def _check_correlation(
        self,
        session: Any,
        symbol: str,
        direction: str,
        simulated_positions: list | None = None,
        as_of: datetime | None = None,
        volume: float | None = None,
        is_paper: bool | None = None,
        sizing: SizingResult | None = None,
        account_equity: float | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
        exclude_order_id: Any | None = None,
    ) -> tuple[bool, str]:
        return await self.portfolio_checks.check_correlation(
            session,
            symbol,
            direction,
            simulated_positions=simulated_positions,
            as_of=as_of,
            volume=volume,
            is_paper=is_paper,
            sizing=sizing,
            account_equity=account_equity,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            exclude_order_id=exclude_order_id,
        )

    async def _get_dynamic_correlation(
        self, session: Any, symbol1: str, symbol2: str, as_of: datetime | None = None
    ) -> tuple[float, float]:
        return await self.portfolio_checks.get_dynamic_correlation(session, symbol1, symbol2, as_of=as_of)

    async def _check_total_portfolio_heat(
        self,
        session: Any,
        proposed_sizing: SizingResult,
        equity: float | None = None,
        simulated_positions: list | None = None,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        return await self.portfolio_checks.check_total_portfolio_heat(
            session, proposed_sizing, equity=equity, simulated_positions=simulated_positions, is_paper=is_paper
        )

    async def _check_copula_tail_risk(
        self,
        session: Any,
        symbol: str,
        simulated_positions: list | None = None,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        return await self.portfolio_checks.check_copula_tail_risk(
            session,
            symbol,
            simulated_positions=simulated_positions,
            as_of=as_of,
            is_backtest=is_backtest,
            is_paper=is_paper,
        )

    async def _check_data_freshness(
        self, session: Any, symbol: str, as_of: datetime | None = None, is_backtest: bool = False
    ) -> tuple[bool, str]:
        return await self.market_checks.check_data_freshness(session, symbol, as_of=as_of, is_backtest=is_backtest)

    async def _check_flash_crash_cooldown(self, symbol: str, is_backtest: bool = False) -> tuple[bool, str]:
        return await self.market_checks.check_flash_crash_cooldown(symbol, is_backtest=is_backtest)

    async def _check_vix_threshold(
        self,
        session: Any,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        symbol: str | None = None,
    ) -> tuple[bool, str]:
        return await self.market_checks.check_vix_threshold(
            session, as_of=as_of, is_backtest=is_backtest, symbol=symbol
        )

    async def assess_weekend_gap_risk(
        self, session: Any, symbol: str, as_of: datetime | None = None
    ) -> tuple[bool, str]:
        return await self.market_checks.assess_weekend_gap_risk(session, symbol, as_of=as_of)

    async def _check_rollover_window(self, symbol: str, as_of: datetime | None = None) -> tuple[bool, str]:
        return await self.market_checks.check_rollover_window(symbol, as_of=as_of)

    async def _check_news_window(
        self, session: Any, symbol: str, as_of: datetime | None = None, is_backtest: bool = False, is_paper: bool = True
    ) -> tuple[bool, str]:
        return await self.market_checks.check_news_window(
            session, symbol, as_of=as_of, is_backtest=is_backtest, is_paper=is_paper
        )

    async def _check_schmitt_regime(
        self,
        session: Any,
        symbol: str,
        simulated_positions: list | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
    ) -> tuple[bool, str]:
        return await self.market_checks.check_schmitt_regime(
            session,
            symbol,
            simulated_positions=simulated_positions,
            is_backtest=is_backtest,
            is_paper=is_paper,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
        )

    async def _check_macro_regime(
        self,
        session: Any,
        symbol: str,
        direction: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        proposal: Any = None,
    ) -> tuple[bool, str]:
        return await self.market_checks.check_macro_regime(
            session, symbol, direction, as_of=as_of, is_backtest=is_backtest, proposal=proposal
        )

    async def _check_vpin_toxicity(
        self,
        session: Any,
        symbol: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool = False,
    ) -> tuple[bool, str]:
        return await self.market_checks.check_vpin_toxicity(
            session, symbol, as_of=as_of, is_backtest=is_backtest, is_paper=is_paper
        )

    async def _check_adv_liquidity(
        self, session: Any, symbol: str, sizing: SizingResult, as_of: datetime | None = None, is_backtest: bool = False
    ) -> tuple[bool, str]:
        return await self.market_checks.check_adv_liquidity(
            session, symbol, sizing, as_of=as_of, is_backtest=is_backtest
        )

    async def _check_timesfm_expectancy(
        self,
        session: Any,
        symbol: str,
        direction: str,
        sizing: SizingResult,
        is_backtest: bool = False,
        proposal: Any | None = None,
    ) -> tuple[bool, str]:
        return await self.intelligence_checks.check_timesfm_expectancy(
            session, symbol, direction, sizing, is_backtest=is_backtest, proposal=proposal
        )

    async def _check_analysis_quality_scores(
        self, analysis: Any, session: Any | None = None, as_of: Any | None = None
    ) -> tuple[bool, str]:
        return await self.intelligence_checks.check_analysis_quality_scores(analysis, session=session, as_of=as_of)

    async def _check_edge_status_not_paused(self, session: Any, is_backtest: bool = False) -> tuple[bool, str]:
        return await self.intelligence_checks.check_edge_status_not_paused(session, is_backtest=is_backtest)

    async def _check_behavioral_quarantine(
        self, session: Any, *, as_of: Any | None = None, is_backtest: bool = False
    ) -> tuple[bool, str]:
        if is_backtest or session is None:
            return True, "OK"
        provider = self.data_provider()
        if provider is None or not hasattr(provider, "list_user_preferences_by_prefix"):
            return True, "OK"
        rows = await provider.list_user_preferences_by_prefix("quarantine_", tx=session)
        now_utc = as_of if isinstance(as_of, datetime) else datetime.now(timezone.utc)
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        for row in rows or []:
            if not isinstance(row, dict):
                return False, "Malformed behavioral quarantine preference (fail-closed)"
            raw_val = row.get("value")
            try:
                val = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
            except TypeError, ValueError, json.JSONDecodeError:
                return False, "Malformed behavioral quarantine preference (fail-closed)"
            if not isinstance(val, dict) or not val.get("cooldown_until"):
                return False, "Malformed behavioral quarantine preference (fail-closed)"
            try:
                dt = datetime.fromisoformat(str(val["cooldown_until"]).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            except TypeError, ValueError:
                return False, "Malformed behavioral quarantine preference (fail-closed)"
            if now_utc < dt:
                alert_type = val.get("alert_type") or row.get("key") or "quarantine"
                return False, f"Behavioral quarantine active ({alert_type}) until {dt.isoformat()}"
        return True, "OK"

    async def _check_evidence_gate(
        self, session: Any, symbol: str, analysis: Any | None = None, is_backtest: bool = False
    ) -> tuple[bool, str]:
        return await self.intelligence_checks.check_evidence_gate(
            session, symbol, analysis=analysis, is_backtest=is_backtest
        )

    async def _check_bounded_mandate(
        self,
        session: Any,
        symbol: str,
        sizing: Any,
        as_of: Any | None = None,
        simulated_positions: list[Any] | None = None,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        return await self.intelligence_checks.check_bounded_mandate(
            session, symbol, sizing, as_of=as_of, simulated_positions=simulated_positions, is_paper=is_paper
        )

    # Backward compatibility aliases
    check = evaluate
    check_proposal = evaluate_proposal
    _check_weekend_gap_risk = assess_weekend_gap_risk

    async def _get_risk_state(self, session: Any) -> Any | None:
        repo = self.data_provider()
        if repo is None:
            return None
        return await repo.get_latest_risk_state(session=session)

    async def _log_verdict(
        self, session: Any, symbol: str, direction: str, sizing: SizingResult, verdict: RiskVerdict
    ) -> None:
        await record_verdict_log(self, session, symbol, direction, sizing, verdict)

    async def update_risk_state(self, session: Any, pnl_delta: float, equity: float | None = None) -> None:
        await update_risk_state_pnl(self, session, pnl_delta, equity=equity)

    async def pause_trading(self, session: Any, reason: str, duration_hours: float | None = None) -> None:
        await pause_trading_state(self, session, reason, duration_hours=duration_hours)

    async def clear_edge_status_pause(self, session: Any) -> None:
        await clear_edge_pause(self, session)

    async def is_trading_paused(self, session: Any, is_backtest: bool = False) -> bool:
        ok, _ = await self._check_not_paused(session, is_backtest=is_backtest)
        return not ok

    async def resume_trading(
        self, session: Any, *, allow_clear_emergency: bool = False, clear_disk_flag: bool = False
    ) -> None:
        await resume_trading_state(
            self, session, allow_clear_emergency=allow_clear_emergency, clear_disk_flag=clear_disk_flag
        )

    async def get_current_scorecard(
        self, session: Any, symbol: str = "EURUSD", equity: float | None = None
    ) -> dict[str, Any]:
        return await build_current_scorecard(self, session, symbol=symbol, equity=equity)

    async def get_current_risk_state(self, session: Any | None = None) -> dict:
        return await get_current_risk_state(session=session, settings=self.settings)


async def get_current_risk_state(session: Any | None = None, settings: dict | None = None) -> dict:
    """Return portfolio risk & drawdown status snapshot via RiskRepositoryPort."""
    return await fetch_current_risk_state(session=session, settings=settings)


__all__ = [
    "Decimal",
    "RiskGate",
    "RiskVerdict",
    "SYMBOL_CURRENCIES",
    "SizingResult",
    "get_current_risk_state",
    "get_daily_risk_cutoff",
    "get_symbol_currencies",
    "get_trading_day_start",
]
