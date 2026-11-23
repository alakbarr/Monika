"""
IMP-10: Temporal Relationship Tracking untuk Multi-Hop Queries.
Lightweight knowledge graph alternative untuk memvalidasi konsistensi
timestamp antar data sources dalam analysis chain.
"""

from __future__ import annotations

import contextlib
import logging
from datetime import UTC, datetime
from typing import Any, Optional

from monika.core.primitives.clock import clock, ensure_utc
from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort

logger = logging.getLogger("TradingAgent.DataTemporalValidator")


def _savepoint(session: Any) -> Any:
    """Use nested SAVEPOINT when supported so read failures never abort caller transactions."""
    begin_nested = getattr(session, "begin_nested", None)
    if callable(begin_nested):
        ctx = begin_nested()
        if hasattr(ctx, "__aenter__"):
            return ctx
    return contextlib.nullcontext()


def _resolve_store(store: Optional[CalibrationValidationStorePort] = None) -> CalibrationValidationStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("calibration_validation_store", CalibrationValidationStorePort, store)


class DataTemporalValidator:
    """
    Validates temporal consistency across data sources.
    Lightweight alternative to full Knowledge Graph.
    Ensures that all data used in an analysis chain is temporally coherent.
    """

    @staticmethod
    async def check_data_freshness_chain(
        session: Any,
        symbol: str,
        as_of: datetime | None = None,
        *,
        store: Optional[CalibrationValidationStorePort] = None,
    ) -> dict[str, Any]:
        """
        Check apakah semua data yang digunakan dalam analysis chain
        memiliki temporal consistency.

        Returns dict dengan gap analysis dan recommendations.
        """
        repo = _resolve_store(store)
        now = ensure_utc(as_of) or clock.now()
        gaps: list[str] = []

        chain = await repo.get_temporal_freshness_chain_timestamps(symbol, as_of=now, tx=session)
        h4_ts = chain.h4_ohlcv
        cot_ts = chain.cot
        brief_ts = chain.fundamental_brief
        vix_ts = chain.vix

        timestamps: dict[str, Any] = {
            "h4_ohlcv": h4_ts,
            "cot": cot_ts,
            "fundamental_brief": brief_ts,
            "vix": vix_ts,
        }

        # Use H4 as reference
        reference = h4_ts
        if not reference:
            return {
                "coherent": False,
                "gaps": ["No H4 OHLCV data found — cannot validate temporal coherence"],
                "timestamps": {
                    k: v.isoformat() if hasattr(v, "isoformat") else str(v) if v else None
                    for k, v in timestamps.items()
                },
                "reference_h4_age_hours": None,
            }

        # Ensure reference is timezone-aware
        if hasattr(reference, "tzinfo") and reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)

        h4_age_hours = (now - reference).total_seconds() / 3600.0

        # COT: acceptable if < 14 days from H4 reference
        if cot_ts:
            cot_aware = (
                cot_ts
                if (isinstance(cot_ts, datetime) and cot_ts.tzinfo)
                else (datetime(cot_ts.year, cot_ts.month, cot_ts.day, tzinfo=UTC) if hasattr(cot_ts, "year") else None)
            )
            if cot_aware:
                cot_age_days = (reference - cot_aware).total_seconds() / 86400.0
                if cot_age_days > 14:
                    gaps.append(
                        f"COT data {cot_age_days:.0f} days before H4 data — institutional positioning may be stale"
                    )

        # Fundamental brief: should be fresher than 2x H4 age
        if brief_ts:
            brief_aware = (
                brief_ts if (hasattr(brief_ts, "tzinfo") and brief_ts.tzinfo) else brief_ts.replace(tzinfo=UTC)
            )
            brief_age_hours = (now - brief_aware).total_seconds() / 3600.0
            if brief_age_hours > max(h4_age_hours * 2, 6.0):
                gaps.append(
                    f"Fundamental brief ({brief_age_hours:.1f}h old) is much older than H4 data "
                    f"({h4_age_hours:.1f}h) — macro context may not reflect current market"
                )

        # H4 data staleness check (aware of forex weekend vs crypto 24/7)
        from monika.application.validation.data_validator import is_crypto_symbol, is_forex_market_closed

        is_crypto = is_crypto_symbol(symbol)
        is_forex_weekend = is_forex_market_closed(now)

        if not is_crypto and is_forex_weekend:
            if h4_age_hours > 60:
                gaps.append(f"H4 OHLCV is {h4_age_hours:.1f}h old over weekend — data feed may be stale")
        else:
            if h4_age_hours > 5:
                gaps.append(f"H4 OHLCV is {h4_age_hours:.1f}h old — MT5 may be disconnected or data feed stale")

        return {
            "coherent": len(gaps) == 0,
            "gaps": gaps,
            "timestamps": {
                k: v.isoformat() if hasattr(v, "isoformat") else str(v) if v else None for k, v in timestamps.items()
            },
            "reference_h4_age_hours": h4_age_hours,
        }

    @staticmethod
    async def validate_and_warn(
        session: Any,
        symbol: str,
        as_of: datetime | None = None,
        *,
        store: Optional[CalibrationValidationStorePort] = None,
    ) -> str:
        """
        Convenience method: run check and return warning string for bundle injection.
        Returns empty string if coherent, warning text if gaps found.
        """
        try:
            result = await DataTemporalValidator.check_data_freshness_chain(session, symbol, as_of=as_of, store=store)
            if not result["coherent"]:
                warning_lines = ["[PERINGATAN] TEMPORAL DATA COHERENCE WARNINGS:"]
                for gap in result["gaps"]:
                    warning_lines.append(f"  - {gap}")
                warning_lines.append("Consider these gaps when weighting your confluence factors.")
                return "\n".join(warning_lines)
        except Exception as e:
            logger.debug(f"Temporal validation failed (non-fatal): {e}")
        return ""
