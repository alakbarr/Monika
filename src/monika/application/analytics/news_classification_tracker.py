from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from monika.core.container import get_container
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort

logger = logging.getLogger("TradingAgent.NewsClassificationTracker")

IMPACT_CURRENCY_SYMBOL_MAP = {
    "USD": "EURUSD",
    "EUR": "EURUSD",
    "GBP": "GBPUSD",
    "JPY": "USDJPY",
    "AUD": "AUDUSD",
    "XAU": "XAUUSD",
    "XTI": "XTIUSD",
    "BTC": "BTCUSD",
}
IMPACT_MOVE_THRESHOLDS_PCT = {"BREAKING": 0.20, "HIGH": 0.12, "MEDIUM": 0.06}


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


async def snapshot_classification_for_tracking(
    session: object,
    news_item: Any,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> None:
    impact = getattr(news_item, "impact", None)
    if impact not in ("BREAKING", "HIGH", "MEDIUM"):
        return
    tags = (getattr(news_item, "currency_tags", None) or "").split(",")
    symbol = None
    for tag in tags:
        symbol = IMPACT_CURRENCY_SYMBOL_MAP.get(tag.strip().upper())
        if symbol:
            break
    if not symbol:
        return
    repo = _resolve_store(store)
    last_close = await repo.get_latest_symbol_close(symbol, tx=session)
    if last_close is None:
        return
    try:
        await repo.record_news_classification_outcome(
            news_item_id=int(news_item.id),
            symbol_checked=symbol,
            classified_impact=str(impact),
            classified_at=datetime.now(UTC),
            price_at_classification=float(last_close),
            tx=session,
        )
    except Exception as e:
        logger.debug(f"Outcome snapshot failed (non-fatal): {e}")


async def _get_dynamic_move_threshold_pct(
    session: object,
    symbol: str,
    impact_tier: str,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> float:
    repo = _resolve_store(store)
    bar_close = await repo.get_latest_symbol_close(symbol, timeframe="H4", tx=session)
    atr_row = await repo.get_latest_h4_atr_json(symbol, tx=session)

    atr_val: Optional[float] = None
    if atr_row:
        try:
            data = json.loads(atr_row)
            raw = data.get("atr", data.get("value", 0)) if isinstance(data, dict) else float(data)
            atr_val = float(raw) if raw is not None else None
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    static_thresholds = {"BREAKING": 0.20, "HIGH": 0.12, "MEDIUM": 0.06}
    if not bar_close or not atr_val:
        return static_thresholds.get(impact_tier, 0.10)

    atr_pct = (atr_val / bar_close) * 100.0
    multipliers = {"BREAKING": 1.5, "HIGH": 0.8, "MEDIUM": 0.4}
    return atr_pct * multipliers.get(impact_tier, 0.5)


async def resolve_pending_news_outcomes(
    session: object,
    min_age_hours: float = 2.0,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> int:
    repo = _resolve_store(store)
    cutoff = datetime.now(UTC) - timedelta(hours=min_age_hours)
    pending = await repo.list_pending_news_outcomes(classified_before=cutoff, limit=200, tx=session)
    resolved = 0
    for rec in pending:
        bar_close = await repo.get_news_window_bar_close(
            rec.symbol_checked,
            start_time=rec.classified_at + timedelta(hours=1, minutes=30),
            end_time=rec.classified_at + timedelta(hours=2, minutes=30),
            tx=session,
        )
        if bar_close is None or not rec.price_at_classification:
            continue
        move_pct = abs(bar_close - rec.price_at_classification) / rec.price_at_classification * 100.0
        threshold = await _get_dynamic_move_threshold_pct(
            session, rec.symbol_checked, rec.classified_impact, store=repo
        )
        await repo.resolve_news_outcome(
            rec.outcome_id,
            price_2h_after=bar_close,
            move_pct_2h=round(move_pct, 4),
            outcome_matched=move_pct >= threshold,
            checked_at=datetime.now(UTC),
            tx=session,
        )
        resolved += 1
    if resolved:
        await repo.commit_tx(session)
    return resolved


async def compute_and_apply_tier_calibration(
    session: object,
    days_back: int = 21,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    repo = _resolve_store(store)
    since = datetime.now(UTC) - timedelta(days=days_back)
    rows = await repo.list_resolved_news_outcomes(classified_since=since, tx=session)
    if len(rows) < 15:
        return {"status": "insufficient_data", "count": len(rows)}

    by_impact: dict[str, dict[str, Any]] = {}
    for r in rows:
        b = by_impact.setdefault(r.classified_impact, {"matched": 0, "total": 0, "avg_move": 0.0})
        b["total"] += 1
        b["avg_move"] += r.move_pct_2h or 0.0
        if r.outcome_matched_classification:
            b["matched"] += 1
    for b in by_impact.values():
        b["match_rate_pct"] = round(b["matched"] / b["total"] * 100, 1) if b["total"] else 0.0
        b["avg_move"] = round(b["avg_move"] / b["total"], 4) if b["total"] else 0.0

    breaking_match = by_impact.get("BREAKING", {}).get("match_rate_pct", 100)
    over_classification_suspected = breaking_match < 40 and by_impact.get("BREAKING", {}).get("total", 0) >= 8

    calibration: dict[str, Any] = {
        "status": "analyzed",
        "days_back": days_back,
        "by_impact": by_impact,
        "over_classification_suspected": over_classification_suspected,
        "recommendation": "Tinjau kriteria BREAKING" if over_classification_suspected else "OK",
        "generated_at": datetime.now(UTC).isoformat(),
    }

    directives: list[str] = []
    for tier, min_samples, threshold_pct in (("HIGH", 12, 35), ("MEDIUM", 15, 30)):
        data = by_impact.get(tier, {})
        total = data.get("total", 0)
        if total >= min_samples:
            match_rate = data.get("match_rate_pct", 100)
            if match_rate < threshold_pct:
                directives.append(
                    f"{tier} classification hanya {match_rate:.0f}% terkonfirmasi pergerakan "
                    f"harga riil dari {total} sampel — cenderung OVER-classified. Naikkan bar "
                    f"untuk {tier}, lebih sering gunakan tier di bawahnya bila ragu."
                )

    payload = json.dumps({"directives": directives, "computed_at": datetime.now(UTC).isoformat()})
    await repo.upsert_config_value("news_tier_calibration_directives", payload, commit=True, tx=session)
    return {"directives": directives, **calibration}


async def compute_news_classification_calibration(
    session: object,
    days_back: int = 21,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    return await compute_and_apply_tier_calibration(session, days_back=days_back, store=store)
