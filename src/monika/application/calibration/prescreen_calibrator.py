import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from monika.domain.ports.calibration_validation_store_port import (
    CalibrationValidationStorePort,
    ResolvedPrescreenSkipRecord,
)

logger = logging.getLogger("TradingAgent.PrescreenCalibrator")


def _resolve_store(store: Optional[CalibrationValidationStorePort] = None) -> CalibrationValidationStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("calibration_validation_store", CalibrationValidationStorePort, store)


async def resolve_pending_prescreen_logs(
    session: Any,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
) -> int:
    repo = _resolve_store(store)
    cutoff = datetime.now(UTC) - timedelta(hours=4)
    return await repo.resolve_pending_prescreen_logs(cutoff=cutoff, limit=200, tx=session)


async def compute_prescreen_skip_quality(
    session: Any,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
) -> dict[str, Any]:
    repo = _resolve_store(store)
    skips = await repo.list_resolved_prescreen_skips(limit=300, tx=session)
    if len(skips) < 20:
        return {"status": "insufficient_data", "count": len(skips)}

    def _source(reason: str) -> str:
        return "local_heuristic" if (reason or "").startswith("Quick local check") else "llm_prescreen"

    buckets: dict[str, list[ResolvedPrescreenSkipRecord]] = {"local_heuristic": [], "llm_prescreen": []}
    for log in skips:
        buckets[_source(log.reason)].append(log)

    out: dict[str, Any] = {"status": "analyzed", "total_skips_checked": len(skips)}
    atr_cache: dict[str, float] = {}

    for source, logs in buckets.items():
        if len(logs) < 10:
            out[source] = {"insufficient_data": True, "count": len(logs)}
            continue
        big_moves = 0
        for log in logs:
            if not log.price_at_check or log.price_at_check <= 0:
                continue
            move_pct = abs(log.price_4h_after - log.price_at_check) / log.price_at_check * 100.0

            if log.symbol not in atr_cache:
                atr_cache[log.symbol] = await repo.get_symbol_atr_pct(log.symbol, tx=session)

            threshold = atr_cache[log.symbol] * 0.75  # 75% of H4 ATR is considered a big move
            if move_pct > threshold:
                big_moves += 1
        false_skip_rate = round(big_moves / len(logs) * 100.0, 1)
        out[source] = {
            "count": len(logs),
            "false_skip_rate_pct": false_skip_rate,
            "recommendation": (
                f"{source} false-skip rate {false_skip_rate}% is high — consider disabling/loosening."
                if false_skip_rate > 35
                else f"{source} skip quality acceptable."
            ),
        }
    all_false = [
        float(v["false_skip_rate_pct"]) for v in out.values() if isinstance(v, dict) and "false_skip_rate_pct" in v
    ]
    out["false_skip_rate"] = round(sum(all_false) / len(all_false), 1) if all_false else 0.0
    return out
