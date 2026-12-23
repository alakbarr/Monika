# ==============================================================================
# File: infrastructure/adapters/sandbox_storage_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #7 (SandboxAndStoragePort)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from monika.domain.ports.sandbox_port import ContainerSandboxPort
from monika.domain.ports.sandbox_storage_port import (
    AuditChainIntegrity,
    JournalWriteResult,
    NeuralForecastSummary,
    SandboxAndStoragePort,
    SpillArtifactRecord,
)
from monika.infrastructure.sandboxes.docker_backend import DockerTerminalBackend
from monika.infrastructure.storage.crypto_audit_ledger import CryptographicAuditLedger
from monika.infrastructure.storage.journal_helper import record_trade_to_workspace
from monika.infrastructure.storage.spill_store import SpillStore, get_spill_store

check_timesfm_sidecar_health: Any = None
generate_statistical_quantiles: Any = None


def _resolve_timesfm_health_checker() -> Any:
    if check_timesfm_sidecar_health is not None:
        return check_timesfm_sidecar_health
    from monika.infrastructure.ml.timesfm.sidecar import check_timesfm_sidecar_health as _checker

    return _checker


def _resolve_statistical_quantiles_fn() -> Any:
    if generate_statistical_quantiles is not None:
        return generate_statistical_quantiles
    from monika.infrastructure.ml.timesfm.quantiles import generate_statistical_quantiles as _fn

    return _fn


class InfrastructureSandboxStorageAdapter(SandboxAndStoragePort):
    """Concrete typed SandboxAndStoragePort wrapping Docker sandbox, SpillStore, Journal, AuditLedger, and TimesFM."""

    def __init__(
        self,
        *,
        spill_store: Optional[SpillStore] = None,
        audit_ledger: Optional[CryptographicAuditLedger] = None,
    ) -> None:
        self._spill_store = spill_store
        self._audit_ledger = audit_ledger

    def _get_spill_store(self) -> SpillStore:
        if self._spill_store is None:
            self._spill_store = get_spill_store()
        return self._spill_store

    def _get_audit_ledger(self) -> CryptographicAuditLedger:
        if self._audit_ledger is None:
            self._audit_ledger = CryptographicAuditLedger()
        return self._audit_ledger

    def create_container_sandbox(
        self,
        *,
        image: Optional[str] = None,
        workspace_root: Optional[Path] = None,
    ) -> ContainerSandboxPort:
        _ = workspace_root
        return DockerTerminalBackend(image=image or "python:3.11-slim")

    def save_spill_text(
        self,
        session_id: str,
        tool_name: str,
        content: str,
    ) -> SpillArtifactRecord:
        ref = self._get_spill_store().save_text(session_id=session_id, tool_name=tool_name, content=content)
        return SpillArtifactRecord(
            artifact_id=str(ref.locator),
            path=str(ref.locator),
            preview=str(ref.retrieval_hint),
            byte_size=int(ref.bytes_total),
        )

    def load_spill_text(self, artifact_id_or_path: str) -> Optional[str]:
        loaded = self._get_spill_store().load_artifact(artifact_id_or_path)
        if loaded is None:
            return None
        return loaded if isinstance(loaded, str) else str(loaded)

    def cleanup_expired_spills(self, *, max_age_seconds: int = 86400) -> int:
        return int(self._get_spill_store().cleanup_expired(max_age_seconds=max_age_seconds))

    def record_trade_journal(
        self,
        trade_data: Mapping[str, object],
        *,
        settings: Optional[Mapping[str, object]] = None,
    ) -> JournalWriteResult:
        res = record_trade_to_workspace(
            dict(settings) if settings is not None else None,
            dict(trade_data),
        )
        err = res.get("error")
        md_path = res.get("markdown_path") or res.get("md_path")
        xl_path = res.get("spreadsheet_path") or res.get("excel_path")
        return JournalWriteResult(
            succeeded=err is None and bool(res.get("success", True)),
            markdown_path=str(md_path) if md_path is not None else None,
            spreadsheet_path=str(xl_path) if xl_path is not None else None,
            error=str(err) if err is not None else None,
        )

    async def append_audit_record(
        self,
        action: str,
        payload: Mapping[str, object],
    ) -> str:
        rec = await self._get_audit_ledger().append_async(action, dict(payload))
        return str(rec.record_hash)

    def verify_audit_chain(self) -> AuditChainIntegrity:
        ledger = self._get_audit_ledger()
        valid, detail = ledger.verify_chain_integrity()
        records = ledger.read_all()
        return AuditChainIntegrity(valid=bool(valid), detail=str(detail), entry_count=len(records))

    def is_neural_forecast_sidecar_healthy(self, *, timeout_seconds: float = 1.0) -> bool:
        return bool(_resolve_timesfm_health_checker()(timeout=timeout_seconds))

    async def compute_neural_forecast(
        self,
        symbol: str,
        timeframe: str,
        values: Sequence[float],
        *,
        horizon: int = 12,
        allow_statistical_fallback: bool = True,
    ) -> NeuralForecastSummary:
        series = [float(v) for v in values]
        if len(series) < 4:
            return NeuralForecastSummary(
                available=False,
                symbol=symbol,
                timeframe=timeframe,
                error="insufficient_series_length",
            )
        raw_q: Any = None
        if len(series) >= 10 and self.is_neural_forecast_sidecar_healthy(timeout_seconds=0.5):
            import numpy as np

            from monika.infrastructure.ml.timesfm.sidecar import predict_via_sidecar_http

            raw_q = await predict_via_sidecar_http(
                "http://127.0.0.1:8002",
                5.0,
                np.asarray(series, dtype=np.float64),
                horizon,
            )
        if not isinstance(raw_q, dict):
            if not allow_statistical_fallback:
                return NeuralForecastSummary(
                    available=False,
                    symbol=symbol,
                    timeframe=timeframe,
                    error="sidecar_unavailable",
                )
            import pandas as pd

            target_df = pd.DataFrame({"close": series})
            raw_q = _resolve_statistical_quantiles_fn()(
                target_df=target_df,
                covariates=None,
                horizon_steps=horizon,
                symbol=symbol,
            )
        quantiles: dict[str, tuple[float, ...]] = {}
        point: tuple[float, ...] = ()
        if isinstance(raw_q, dict):
            for k, arr in raw_q.items():
                if isinstance(arr, (list, tuple)):
                    t_vals = tuple(float(x) for x in arr)
                    quantiles[str(k)] = t_vals
                    if str(k) in ("p50", "q50", "0.5", "point"):
                        point = t_vals
        return NeuralForecastSummary(
            available=bool(quantiles),
            symbol=symbol,
            timeframe=timeframe,
            point_forecast=point,
            quantiles=quantiles,
        )


__all__ = ["InfrastructureSandboxStorageAdapter"]
