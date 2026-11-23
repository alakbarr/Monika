from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from monika.application.bootstrap import resolve_port
from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS
from monika.domain.ports.protocol_store_port import ProtocolStorePort

logger = logging.getLogger("TradingAgent.CoherenceFlagTracker")


async def compute_coherence_override_impact(
    session: Any,
    days_back: int = 30,
    *,
    store: Optional[ProtocolStorePort] = None,
) -> dict[str, Any]:
    """Compare win rate of trades whose rationale contains '[SYSTEM COHERENCE FLAG' vs aligned trades."""
    since = datetime.now(timezone.utc) - timedelta(days=days_back)
    repo = resolve_port("protocol_store", ProtocolStorePort, store)
    records = await repo.list_coherence_override_trades(
        since=since,
        exit_reasons=list(MARKET_OUTCOME_EXIT_REASONS),
        tx=session,
    )
    if not records:
        return {"insufficient_data": True}

    flagged: list[Optional[float]] = []
    clean: list[Optional[float]] = []
    for pnl_pct, rationale in records:
        if "SYSTEM COHERENCE FLAG" in rationale:
            flagged.append(pnl_pct)
        else:
            clean.append(pnl_pct)

    def _stats(lst: list[Optional[float]]) -> dict[str, Any]:
        if not lst:
            return {"total": 0, "win_rate": 0.0}
        wins = sum(1 for pnl in lst if (pnl or 0.0) > 0)
        return {"total": len(lst), "win_rate": round(wins / len(lst) * 100, 1)}

    return {
        "days_analyzed": days_back,
        "technical_override_macro": _stats(flagged),
        "macro_aligned": _stats(clean),
        "recommendation": (
            "Technical-override-macro terbukti UNDERPERFORM — pertimbangkan menaikkan bar untuk override."
            if flagged and clean and _stats(flagged)["win_rate"] < _stats(clean)["win_rate"] - 8
            else "Belum ada sinyal jelas / override performa sebanding."
        ),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
