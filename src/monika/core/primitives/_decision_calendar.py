"""Canonical economic calendar taxonomy & batched Decision Model classification helper (Core SSOT)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from typesafe_sdk import Choice

from monika.core.primitives._decision_batch import run_batched_decision_items

CALENDAR_CANONICAL_CRITERIA: dict[str, str] = {
    "US_INFLATION": "US inflation prints: CPI, Core CPI, PCE, Core PCE, PPI, or Michigan inflation expectations",
    "EU_INFLATION": "Eurozone/UK inflation: HICP, Eurozone/German/French CPI, UK CPI/RPI",
    "JP_INFLATION": "Japan inflation prints: Tokyo/National CPI or BoJ core inflation gauges",
    "US_LABOR": "US employment releases: NFP, Nonfarm Payrolls, Unemployment Rate, ADP, JOLTS, Initial Jobless Claims",
    "CB_RATE_DECISION": "Central bank rate decisions or official policy statements: FOMC, ECB, BoE MPC, BoJ, RBA, Bank of Canada, SNB, BI Rate",
    "CB_COMMUNICATION": "Central bank minutes, Chair/Governor speeches, monetary policy testimonies (Powell, Lagarde, Ueda, Bailey)",
    "GROWTH_PMI": "Major growth/activity gauges: GDP, ISM Manufacturing/Services, PMI, Retail Sales, Durable Goods",
    "ENERGY_INVENTORY": "Weekly oil/energy supply shocks: EIA Crude Oil Inventories, API Stockpiles, OPEC+ ministerial quotas",
    "LOW_NOISE": "Secondary speeches, bond bill auctions, minor housing permits, confidence noise, or non-market-moving releases",
}


async def classify_calendar_events_batch_with_decision_model(
    events: Sequence[Any],
    *,
    client: Any,
    timeout_seconds: float = 10.0,
) -> dict[int, str]:
    """Classify ambiguous economic calendar events into canonical 9-class taxons in one batched Decision pass."""
    if not events or not callable(getattr(client, "classify_json", None)):
        return {}

    def _build_q(k: int, ev: Any) -> dict[str, Any]:
        title = str(
            getattr(ev, "event_name", None)
            or getattr(ev, "name", None)
            or getattr(ev, "event", None)
            or (ev.get("event_name") if isinstance(ev, Mapping) else "")
            or ""
        )[:120]
        ccy = str(
            getattr(ev, "currency", None)
            or getattr(ev, "country", None)
            or (ev.get("currency") if isinstance(ev, Mapping) else "")
            or ""
        ).upper()
        return {
            f"i{k}_cat": Choice(
                instructions=f"Classify macro calendar event #{k} ({ccy}: {title}) into its canonical economic release family:",
                criteria=CALENDAR_CANONICAL_CRITERIA,
            )
        }

    def _build_state(chunk_evs: Sequence[Any]) -> dict[str, Any]:
        rows = []
        for idx, ev in enumerate(chunk_evs, start=1):
            rows.append(
                {
                    "index": idx,
                    "title": str(
                        getattr(ev, "event_name", None)
                        or getattr(ev, "name", None)
                        or (ev.get("event_name") if isinstance(ev, Mapping) else "")
                        or ""
                    )[:160],
                    "currency": str(
                        getattr(ev, "currency", None)
                        or getattr(ev, "country", None)
                        or (ev.get("currency") if isinstance(ev, Mapping) else "")
                        or ""
                    ).upper(),
                }
            )
        return {"events": rows}

    res = await run_batched_decision_items(
        items=list(events),
        client=client,
        build_item_questions=_build_q,
        build_batch_state=_build_state,
        task_role="news_classification",
        chunk_size=12,
        timeout_seconds=timeout_seconds,
    )
    out: dict[int, str] = {}
    for pos, sliced in enumerate(res.items):
        if not sliced:
            continue
        local_num = (pos % 12) + 1
        k = f"i{local_num}_cat"
        raw_val = sliced.get(k)
        if isinstance(raw_val, str) and raw_val.strip().upper() in CALENDAR_CANONICAL_CRITERIA:
            out[pos] = raw_val.strip().upper()
    return out


__all__ = [
    "CALENDAR_CANONICAL_CRITERIA",
    "classify_calendar_events_batch_with_decision_model",
]
