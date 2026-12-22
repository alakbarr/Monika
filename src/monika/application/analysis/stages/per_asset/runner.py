# ==============================================================================
# File: analysis/stages/per_asset/runner.py
# Description: Modular facade orchestrator for Stage 2 Per-Asset analysis
# ==============================================================================

import asyncio
import logging
from datetime import datetime
from typing import Any, Callable, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.stages.per_asset.bundle_dto import Stage2Bundle as Stage2Bundle
from monika.application.analysis.stages.per_asset.context_builder import (
    ContextBuilder,
    ContextBuilderComponent,
)
from monika.application.analysis.stages.per_asset.pipeline import PerAssetPipeline
from monika.application.analysis.stages.per_asset.runner_mixins import (
    BatchOrchestratorComponent,
    PostProcessVerificationComponent,
    PrescreenComponent,
    RecoveryComponent,
    SingleAssetAnalysisComponent,
)
from monika.application.analysis.stages.per_asset.specialist_pipeline import (
    SpecialistPipeline,
    SpecialistPipelineComponent,
)
from monika.application.analysis.stages.per_asset.verifiers import (
    VerifierService,
    VerifiersComponent,
)
from monika.domain.ports.runtime_ports import create_llm_client as create_client
from monika.domain.ports.runtime_ports import get_client_for_task

logger = logging.getLogger("TradingAgent.PerAssetStage")


def _get_asyncio():
    return asyncio


def _get_clock():
    return clock


class PerAssetRunner(
    ContextBuilderComponent,
    SpecialistPipelineComponent,
    VerifiersComponent,
    PrescreenComponent,
    RecoveryComponent,
    PostProcessVerificationComponent,
    SingleAssetAnalysisComponent,
    BatchOrchestratorComponent,
):
    """Eksekutor utama Tahap 2 yang mengorkestrasi analisis seluruh aset."""

    def __init__(self, settings: dict, mt5_client: Optional[object] = None) -> None:
        """
        Args:
            settings: Dictionary pengaturan lengkap.
            mt5_client: Optional MT5 client instance for preflight quote checks and execution.
        """
        self.settings = settings
        self.mt5_client = mt5_client
        # Composition over Inheritance (H-1)
        self.context_builder = ContextBuilder(settings)
        self.specialist_pipeline = SpecialistPipeline(settings, runner=self)
        self.verifiers = VerifierService(settings, runner=self)

        from monika.core.config.settings import get_analysis_config

        self._specialist_weights_cache: dict[str, Any] = {"weights": None, "ts": None}
        analysis_cfg = get_analysis_config(settings)

        # Batas turn tool dikurangi karena data sudah dibundel (pre-bundled)
        self.stage2_max_tool_turns: int = int(analysis_cfg.get("stage2_max_tool_turns", 15))
        self.stage2_max_tool_turns_fallback: int = int(analysis_cfg.get("stage2_max_tool_turns_fallback", 30))

        self.primary_client = get_client_for_task("stage2_per_asset_primary", settings)
        self.session_trigger_client = get_client_for_task("stage2_session_trigger", settings)

        try:
            self.secondary_client = get_client_for_task("stage2_per_asset_secondary", settings)
        except Exception:
            self.secondary_client = self.primary_client

        # Optional lightweight LLM pre-screener (provider-agnostic via stage2_prescreen role)
        prescreen_task = settings.get("llm", {}).get("task_roles", {}).get("stage2_prescreen", {})
        prescreen_model = prescreen_task.get("primary", "")
        try:
            self._prescreen_client = get_client_for_task("stage2_prescreen", settings) if prescreen_model else None
        except Exception:
            self._prescreen_client = None
        trading_cfg = settings.get("trading", {})
        self.asset_universe: list[str] = trading_cfg.get("asset_universe", ["XAUUSD", "EURUSD"])
        self.always_open_assets = set(trading_cfg.get("24_7_assets", ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD"]))
        self.run_parallel: bool = trading_cfg.get("parallel_asset_analysis", False)

        self._last_analysis_time: dict[str, datetime] = {}
        self._min_reanalysis_minutes: int = int(trading_cfg.get("schedule", {}).get("min_reanalysis_minutes", 30))
        self.consent_callback: Optional[Callable[..., Any]] = None
        self.is_fallback_always_approved: Optional[Callable[[], bool]] = None
        self.pipeline = PerAssetPipeline(self)


__all__ = [
    "PerAssetRunner",
    "_get_asyncio",
    "_get_clock",
    "create_client",
    "get_client_for_task",
]
