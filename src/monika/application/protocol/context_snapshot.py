from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Optional

from monika.application.bootstrap import resolve_port
from monika.domain.ports.protocol_store_port import ProtocolStorePort

logger = logging.getLogger("TradingAgent.ContextSnapshot")


async def compute_context_snapshot_id(
    session: Any,
    *,
    store: Optional[ProtocolStorePort] = None,
) -> tuple[str, dict[str, Any]]:
    """Compute deterministic snapshot ID from current context state via ProtocolStorePort."""
    repo = resolve_port("protocol_store", ProtocolStorePort, store)
    components: dict[str, Any] = {}

    brief = await repo.get_latest_brief(tx=session)
    if brief:
        components["brief_id"] = brief.brief_id
        components["brief_ts"] = brief.generated_at.isoformat() if brief.generated_at else None
        if brief.structured_json:
            try:
                structured = json.loads(brief.structured_json)
                components["currency_bias"] = structured.get("currency_bias", {})
                components["risk_sentiment"] = structured.get("risk_sentiment", "mixed")
            except Exception as exc:
                logger.debug("Macro brief structured_json parse skipped: %s", exc)

    vix = await repo.get_latest_vix_sample(tx=session)
    if vix is not None:
        vix_close, vix_date = vix
        if vix_close < 15:
            vix_regime = "low"
        elif vix_close < 20:
            vix_regime = "moderate"
        elif vix_close < 28:
            vix_regime = "elevated"
        else:
            vix_regime = "high"
        components["vix_regime"] = vix_regime
        from datetime import date as _date

        if isinstance(vix_date, (datetime, _date)):
            components["vix_date"] = vix_date.strftime("%Y-%m-%d")
        else:
            components["vix_date"] = None

    dxy_closes = await repo.list_recent_dxy_closes(limit=3, tx=session)
    if len(dxy_closes) >= 2:
        dxy_trend = "up" if dxy_closes[0] > dxy_closes[-1] else "down"
        components["dxy_trend"] = dxy_trend

    snapshot_str = json.dumps(components, sort_keys=True)
    snapshot_id = hashlib.sha256(snapshot_str.encode()).hexdigest()[:16]
    return snapshot_id, components


async def detect_context_version_split(
    session: Any,
    cycle_start: datetime,
    *,
    store: Optional[ProtocolStorePort] = None,
) -> Optional[str]:
    """Detect whether multiple context snapshot versions were used within a single cycle."""
    repo = resolve_port("protocol_store", ProtocolStorePort, store)
    snapshot_list = await repo.list_analysis_snapshot_ids_since(cycle_start=cycle_start, tx=session)
    if len(snapshot_list) < 2:
        return None

    snapshot_ids = set(snapshot_list)
    if len(snapshot_ids) > 1:
        return (
            f"CONTEXT VERSION SPLIT DETECTED: {len(snapshot_list)} analyses in this cycle used "
            f"{len(snapshot_ids)} different context versions: {snapshot_ids}. "
            f"This means Stage 1 re-ran mid-cycle. Results from different versions may contradict."
        )

    return None
