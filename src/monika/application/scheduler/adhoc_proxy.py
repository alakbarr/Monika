"""
Ad-Hoc Cycle Context for standalone/on-demand LangGraph execution.
Resolves all runtime dependencies from ServiceContainer (fail-closed, zero split-brain).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

logger = logging.getLogger("TradingAgent.Scheduler.AdHocContext")


class AdHocCycleContext:
    """Fail-closed execution context for ad-hoc single-asset LangGraph pipelines."""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        symbols: Optional[List[str]] = None,
        dry_run: bool = True,
        mt5_client: Optional[Any] = None,
        execution_service: Optional[Any] = None,
        risk_gate: Optional[Any] = None,
        container: Optional[Any] = None,
    ):
        self.settings = settings or {}
        self.asset_universe = list(symbols or [])
        self.mt5_timeframes = ["M15", "H1", "H4", "D1"]
        self.dry_run = resolve_paper_trading_enabled(self.settings, dry_run=dry_run)

        if container is None and (mt5_client is None or execution_service is None or risk_gate is None):
            from monika.application.bootstrap import bootstrap_application
            from monika.core.container import get_container

            existing_container = get_container()
            has_core = bool(
                existing_container
                and (
                    existing_container.has("execution_service")
                    or existing_container.has("risk_gate")
                    or existing_container.has("mt5_client")
                )
            )
            if has_core and bool(existing_container.get("dry_run", self.dry_run)) == self.dry_run:
                container = existing_container
            else:
                container = bootstrap_application(
                    settings=self.settings,
                    overrides={"dry_run": self.dry_run},
                )
        self.container = container

        self._mt5 = mt5_client if mt5_client is not None else (container.get("mt5_client") if container else None)
        self._risk_gate = risk_gate if risk_gate is not None else (container.get("risk_gate") if container else None)
        self._execution_service = (
            execution_service
            if execution_service is not None
            else (container.get("execution_service") if container else None)
        )

        self.macro_data_scheduler = None
        self._activity_log = None
        self._stage1_consecutive_failures = 0
        self._max_stage1_failures_before_alert = 3

        from monika.application.analysis.stages.fundamental_stage import FundamentalStage
        from monika.application.analysis.stages.per_asset import PerAssetStage
        from monika.application.analytics.paper_tracker import PaperTracker

        self._fundamental = FundamentalStage(self.settings)
        self._per_asset = PerAssetStage(self.settings, mt5_client=self._mt5)
        self._paper_tracker = PaperTracker(self.settings)

    @property
    def risk_gate(self) -> Any:
        return self._risk_gate

    @property
    def execution_service(self) -> Any:
        return self._execution_service

    def record_stage1_failure(self, exc: Optional[Exception] = None) -> None:
        self._stage1_consecutive_failures += 1
        logger.warning(
            "[AdHocContext] Stage 1 failure recorded (%d/%d): %s",
            self._stage1_consecutive_failures,
            self._max_stage1_failures_before_alert,
            exc,
        )

    @property
    def fundamental_stage(self) -> Any:
        return self._fundamental

    @property
    def per_asset_stage(self) -> Any:
        return self._per_asset

    @property
    def paper_tracker(self) -> Any:
        return self._paper_tracker

    @property
    def mt5(self) -> Optional[Any]:
        return self._mt5


AdHocSchedulerProxy = AdHocCycleContext

__all__ = ["AdHocCycleContext", "AdHocSchedulerProxy"]
