import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from monika.core.analytics.trade_metrics import is_trade_win
from monika.core.container import get_container
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort

logger = logging.getLogger("TradingAgent.AdversarialOutcomeTracker")


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


async def compute_adversarial_check_correlation(
    session: object,
    days_back: int = 60,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Check whether adversarial_check verdicts correlate with closed paper trade outcomes."""
    repo = _resolve_store(store)
    since = datetime.now(UTC) - timedelta(days=days_back)
    rows = await repo.list_configs_by_prefix("adversarial_outcome_", tx=session)

    flagged_wins, flagged_total, clean_wins, clean_total = 0, 0, 0, 0
    for _key, raw_val in rows:
        try:
            data = json.loads(raw_val)
            analysis_id = data.get("analysis_id")
            if analysis_id is None:
                continue
            trade = await repo.get_closed_trade_by_analysis_id(int(analysis_id), closed_since=since, tx=session)
            if not trade:
                continue
            win = is_trade_win(trade)
            if data.get("recommend_block") or data.get("hard_block"):
                flagged_total += 1
                flagged_wins += int(win)
            else:
                clean_total += 1
                clean_wins += int(win)
        except Exception as exc:
            logger.debug("Skipping unparseable adversarial outcome row: %s", exc)
            continue

    if flagged_total < 5 or clean_total < 5:
        return {"status": "insufficient_data"}
    flagged_wr = flagged_wins / flagged_total * 100
    clean_wr = clean_wins / clean_total * 100
    return {
        "status": "analyzed",
        "flagged_win_rate": round(flagged_wr, 1),
        "flagged_total": flagged_total,
        "clean_win_rate": round(clean_wr, 1),
        "clean_total": clean_total,
        "is_predictive": clean_wr > flagged_wr + 5,
        "recommendation": (
            "Adversarial check PREDICTIVE — pertahankan alert_on_extreme_only=True atau perketat."
            if clean_wr > flagged_wr + 5
            else "Adversarial check belum terbukti predictive — tinjau ulang system prompt / deterministic flags."
        ),
    }
