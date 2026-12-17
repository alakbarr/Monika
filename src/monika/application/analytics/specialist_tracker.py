import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from monika.core.analytics.trade_metrics import is_trade_win
from monika.core.container import get_container
from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort

logger = logging.getLogger("TradingAgent.SpecialistTracker")


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


async def compute_specialist_reliability(
    session: object,
    days_back: int = 45,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    repo = _resolve_store(store)
    since = datetime.now(UTC) - timedelta(days=days_back)
    rows = await repo.list_closed_trades_with_analysis(
        closed_since=since,
        exit_reasons=MARKET_OUTCOME_EXIT_REASONS,
        require_specialist_biases=True,
        inner_join=True,
        tx=session,
    )

    stats: dict[str, dict[str, int]] = {
        "technical": {"correct": 0, "total": 0},
        "sentiment": {"correct": 0, "total": 0},
        "macro": {"correct": 0, "total": 0},
    }
    for row in rows:
        if not row.specialist_biases_json:
            continue
        try:
            data = json.loads(row.specialist_biases_json)
            biases = data.get("biases", {})
        except Exception as exc:
            logger.debug("Skipping invalid specialist biases JSON: %s", exc)
            continue
        was_win = is_trade_win(row.trade)
        final_direction = row.decision
        for spec_name, bias in biases.items():
            if spec_name not in stats or bias not in ("bullish", "bearish"):
                continue
            agreed = (bias == "bullish" and final_direction == "buy") or (
                bias == "bearish" and final_direction == "sell"
            )
            stats[spec_name]["total"] += 1
            if (agreed and was_win) or (not agreed and not was_win):
                stats[spec_name]["correct"] += 1

    out: dict[str, Any] = {}
    for spec_name, d in stats.items():
        if d["total"] >= 8:
            acc = d["correct"] / d["total"]
            weight_base = acc * 1.4
            chronically_unreliable = d["total"] >= 20 and acc < 0.40
            if d["total"] >= 15 and acc < 0.45:
                weight_base *= 0.5
            if chronically_unreliable:
                weight_base = min(weight_base, 0.15)
            ceiling = 1.3 if (d["total"] >= 15 and acc >= 0.65) else 1.0
            out[spec_name] = {
                "accuracy_pct": round(acc * 100, 1),
                "total": d["total"],
                "trust_weight": max(0.05 if chronically_unreliable else 0.1, min(ceiling, weight_base)),
                "chronically_unreliable": chronically_unreliable,
            }
    return {"days_analyzed": days_back, "specialists": out, "generated_at": datetime.now(UTC).isoformat()}


async def check_specialist_model_quality(
    session: object,
    settings: dict[str, Any],
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Human-in-the-loop recommendation to upgrade specialist models with persistently low accuracy."""
    reliability = await compute_specialist_reliability(session, days_back=60, store=store)
    specialists = reliability.get("specialists", {})
    alerts: list[str] = []
    for name, data in specialists.items():
        if data["total"] >= 20 and data["accuracy_pct"] < 45.0:
            role = f"specialist_{name}"
            model_name = settings.get("llm", {}).get("task_roles", {}).get(role, {}).get("primary", "unknown")
            alerts.append(
                f"Specialist '{name}' (model={model_name}) akurasi={data['accuracy_pct']}% "
                f"dari {data['total']} trades — di bawah ambang 45%. Pertimbangkan upgrade "
                f"llm.task_roles.{role}.primary ke model lebih kuat."
            )
    return {"alerts": alerts, "specialists": specialists}
