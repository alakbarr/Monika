# ==============================================================================
# File: application/execution/service/executors/analysis_executor.py
# ==============================================================================

"""
AssetAnalysis execution coordinator mixin.
Composes preflight validation and order submission passes into a unified pipeline.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Optional

from monika.application.bootstrap import resolve_port
from monika.application.execution.service.executors.analysis_preflight import AnalysisPreflightComponent
from monika.application.execution.service.executors.analysis_submission import AnalysisSubmissionComponent
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.domain.entities.order_status import OrderStatus
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
from monika.domain.risk.position_sizing import SizingResult

if TYPE_CHECKING:
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


class AnalysisOrderComponent(AnalysisPreflightComponent, AnalysisSubmissionComponent, _ExecutionServiceBase):
    """Mixin coordinating single AssetAnalysis execution lifecycle."""

    async def _transition_order_state(
        self,
        session: object,
        order: Any,
        new_status: OrderStatus,
        reason: Optional[str] = None,
        details: Optional[dict] = None,
        executed_price: Optional[float] = None,
        ticket: Optional[int] = None,
        slippage_pips: Optional[float] = None,
        filled_volume: Optional[float] = None,
    ) -> None:
        """
        Record order state transition in DB (Order + OrderEvent audit trail)
        and broadcast OrderStateChangedEvent on EventBus via OrderStateMachine.
        """
        from monika.application.execution.service.order_lifecycle_service import OrderLifecycleService

        await OrderLifecycleService.transition_order_state(
            session=session,
            order=order,
            new_status=new_status,
            reason=reason,
            details=details,
            executed_price=executed_price,
            ticket=ticket,
            slippage_pips=slippage_pips,
            filled_volume=filled_volume,
        )

    async def _restore_executed_ids_from_db(self):
        """Load recently executed analysis IDs from DB to prevent duplicate execution after restart."""
        from monika.application.execution.service.order_executor import _EXECUTED_ANALYSIS_IDS, get_session
        from monika.application.execution.service.reconciliation import ReconciliationHelper

        async with get_session() as session:
            await ReconciliationHelper.restore_executed_ids_from_db(
                session, _EXECUTED_ANALYSIS_IDS, is_paper=bool(getattr(self, "dry_run", True))
            )

    async def execute_analysis(
        self,
        session: object,
        analysis: Any,
        account_equity: Optional[float] = None,
        is_post_release: bool = False,
        **kwargs,
    ) -> ExecutionResult:
        """Memproses satu AssetAnalysis melalui pipeline eksekusi lengkap (hard-locked against interrupts)."""
        from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry

        with get_agent_interrupt_registry().critical_execution_guard("execute_analysis"):
            return await self._execute_analysis_impl(
                session,
                analysis,
                account_equity=account_equity,
                is_post_release=is_post_release,
                **kwargs,
            )

    async def _execute_analysis_impl(
        self,
        session: object,
        analysis: Any,
        account_equity: Optional[float] = None,
        is_post_release: bool = False,
        **kwargs,
    ) -> ExecutionResult:
        raw_settings = getattr(self, "settings", None)
        tranche_cfg = (
            (
                raw_settings.get("execution", {}).get("tranche_scaling")
                or raw_settings.get("trading", {}).get("execution", {}).get("tranche_scaling")
                or {}
            )
            if isinstance(raw_settings, dict)
            else {}
        )
        tranche_fn = getattr(self, "execute_tranche_order", None)
        if (
            isinstance(tranche_cfg, dict)
            and tranche_cfg.get("enabled") is True
            and not kwargs.get("skip_tranche")
            and getattr(analysis, "take_profit", None)
            and float(getattr(analysis, "take_profit", 0.0) or 0.0) > 0
            and callable(tranche_fn)
        ):
            import inspect
            import monika.core.primitives.clock as clock
            from monika.application.execution.service.order_executor import ExecutionResult

            ratios = tuple(tranche_cfg.get("ratios", (0.5, 0.5)))
            tranche_call = tranche_fn(
                session=session,
                analysis=analysis,
                tranche_ratios=(float(ratios[0]), float(ratios[1])) if len(ratios) == 2 else (0.5, 0.5),
                account_equity=account_equity,
            )
            tranche_res = await tranche_call if inspect.isawaitable(tranche_call) else tranche_call
            if isinstance(tranche_res, dict) and tranche_res.get("single_execution") and tranche_res.get("result"):
                return tranche_res["result"]
            tickets = tranche_res.get("tickets") or [] if isinstance(tranche_res, dict) else []
            lots_list = tranche_res.get("lots") or [] if isinstance(tranche_res, dict) else []
            ok = bool(isinstance(tranche_res, dict) and tranche_res.get("success"))
            tranche_dict = tranche_res if isinstance(tranche_res, dict) else {}
            return ExecutionResult(
                symbol=str(getattr(analysis, "symbol", "")),
                analysis_id=getattr(analysis, "id", None),
                decision=str(getattr(analysis, "decision", "hold") or "hold").lower(),
                sizing=None,
                risk_approved=ok,
                risk_checks_passed=["tranche_scaling"] if ok else [],
                risk_checks_failed=[] if ok else ["tranche_execution_failed"],
                risk_rejection_reasons=[] if ok else [str(tranche_dict.get("reason", "Tranche execution failed"))],
                executed=ok,
                mt5_ticket=tickets[0] if tickets else None,
                executed_price=getattr(analysis, "entry_price", None),
                executed_lots=sum(float(x) for x in lots_list) if lots_list else None,
                mt5_error=None if ok else str(tranche_dict.get("reason", "Tranche failed")),
                position_id=None,
                timestamp=clock.now(),
                elapsed_ms=0.0,
            )

        return await self._execute_analysis_internal(
            session, analysis, account_equity, is_post_release=is_post_release, **kwargs
        )

    async def _execute_analysis_internal(
        self,
        session: object,
        analysis: Any,
        account_equity: Optional[float] = None,
        is_post_release: bool = False,
        **kwargs,
    ) -> ExecutionResult:
        """Internal execution pipeline delegating to preflight validation and locked broker submission."""
        fail_res, ctx = await self._validate_analysis_preflight(
            session=session,
            analysis=analysis,
            account_equity=account_equity,
            is_post_release=is_post_release,
            **kwargs,
        )
        if fail_res is not None:
            return fail_res

        assert ctx is not None
        return await self._submit_and_record_order(
            session=session,
            analysis=analysis,
            ctx=ctx,
            **kwargs,
        )

    async def execute_by_analysis_id(
        self,
        analysis_id: int,
        account_equity: Optional[float] = None,
    ) -> ExecutionResult:
        """
        Muat AssetAnalysis berdasarkan ID dan jalankan eksekusi.
        Digunakan oleh ChatAgent saat user menyetujui proposed order dari DB.
        """
        from monika.application.execution.service.order_executor import get_session

        async with get_session() as session:
            store = resolve_port("execution_order_store", ExecutionOrderStorePort)
            analysis = await store.get_analysis_by_id(analysis_id, tx=session)
            if analysis is None:
                raise ValueError(f"AssetAnalysis id={analysis_id} not found")
            return await self.execute_analysis(session, analysis, account_equity)

    async def _save_position(
        self,
        session: object,
        analysis: Any,
        sizing: SizingResult,
        mt5_result: dict,
        pair_group_id: Optional[str] = None,
        auto_commit: bool = True,
        order_id: Optional[str] = None,
    ) -> Optional[int]:
        """Create a Position record in DB after successful broker order via ExecutionOrderStorePort."""
        store = resolve_port("execution_order_store", ExecutionOrderStorePort)
        t_json = getattr(analysis, "_trailing_override_json", None)
        if not t_json:
            t_meta = getattr(analysis, "_trade_meta", None)
            if isinstance(t_meta, dict):
                t_json = t_meta.get("trailing_override_json")
                if not t_json and isinstance(t_meta.get("trailing_override"), dict):
                    import json

                    t_json = json.dumps(t_meta["trailing_override"])
        return await store.save_executed_position(
            analysis=analysis,
            sizing=sizing,
            broker_result=mt5_result,
            dry_run=self.dry_run,
            pair_group_id=pair_group_id,
            auto_commit=auto_commit,
            order_id=order_id,
            trailing_override_json=str(t_json) if t_json else None,
            tx=session,
        )

    async def _log_result(
        self,
        session: object,
        result: ExecutionResult,
        analysis_id: Optional[int],
    ) -> None:
        """Write execution result to ActivityLog via ExecutionOrderStorePort."""
        store = resolve_port("execution_order_store", ExecutionOrderStorePort)
        await store.log_execution_result(
            summary_text=result.summary(),
            analysis_id=analysis_id,
            tx=session,
        )
        try:
            from monika.core.telemetry.metrics_exporter import metrics

            if result.executed:
                metrics.inc_counter("trades_executed_total", 1.0, labels={"symbol": result.symbol})
            elif not result.risk_approved:
                metrics.inc_counter("trades_risk_blocked_total", 1.0, labels={"symbol": result.symbol})
            else:
                metrics.inc_counter("trades_failed_total", 1.0, labels={"symbol": result.symbol})
            if result.elapsed_ms > 0:
                metrics.record_histogram("execution_latency_ms", float(result.elapsed_ms))
        except Exception as exc:
            logger.debug("[%s] Execution metrics update skipped: %s", result.symbol, exc)


AnalysisOrderMixin = AnalysisOrderComponent
