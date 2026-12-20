from __future__ import annotations

import json
import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any, Optional, Sequence

from monika.core.container import get_container
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort

logger = logging.getLogger("TradingAgent.NewsClassificationTracker")

IMPACT_CURRENCY_SYMBOL_MAP = {
    "USD": "EURUSD",
    "EUR": "EURUSD",
    "GBP": "GBPUSD",
    "JPY": "USDJPY",
    "AUD": "AUDUSD",
    "CAD": "USDCAD",
    "CHF": "USDCHF",
    "NZD": "NZDUSD",
    "XAU": "XAUUSD",
    "XAG": "XAGUSD",
    "XTI": "XTIUSD",
    "BTC": "BTCUSD",
    "ETH": "ETHUSD",
}

IMPACT_CURRENCY_PROXY_CHAINS: dict[str, tuple[str, ...]] = {
    "USD": ("EURUSD", "US500", "XAUUSD", "US100", "US30"),
    "EUR": ("EURUSD", "EU50", "DE30", "EURJPY", "EURAUD", "EURCAD"),
    "GBP": ("GBPUSD", "UK100", "GBPJPY", "GBPAUD", "GBPCAD"),
    "JPY": ("USDJPY", "JP225", "EURJPY", "GBPJPY", "AUDJPY"),
    "AUD": ("AUDUSD", "AU200", "AUDJPY", "EURAUD", "AUDCAD"),
    "CAD": ("USDCAD", "CADJPY", "EURCAD", "GBPCAD", "AUDCAD"),
    "CHF": ("USDCHF", "CHFJPY", "GBPCHF", "AUDCHF"),
    "NZD": ("NZDUSD", "NZDJPY", "AUDNZD", "EURNZD", "GBPNZD"),
    "XAU": ("XAUUSD", "XAUEUR", "XAUGBP"),
    "XAG": ("XAGUSD", "XAGEUR"),
    "XTI": ("XTIUSD", "XBRUSD"),
    "BTC": ("BTCUSD", "ETHUSD"),
    "ETH": ("ETHUSD", "BTCUSD"),
}

IMPACT_MOVE_THRESHOLDS_PCT = {"BREAKING": 0.25, "HIGH": 0.15, "MEDIUM": 0.07}
IMPACT_ATR_2H_MULTIPLIERS = {"BREAKING": 1.25, "HIGH": 0.75, "MEDIUM": 0.35}
MAX_TRACKING_PUBLISH_LAG_MINUTES = 60.0
_SQRT_2 = math.sqrt(2.0)


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.core.container import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(ts: datetime) -> datetime:
    return ts.astimezone(UTC) if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def _is_crypto_proxy(symbol: str) -> bool:
    return symbol.upper().startswith(("BTC", "ETH"))


def _is_tradfi_weekend_closed(ts: datetime) -> bool:
    utc_ts = _ensure_utc(ts)
    wd = utc_ts.weekday()
    return (wd == 4 and utc_ts.hour >= 22) or wd == 5 or (wd == 6 and utc_ts.hour < 21)


def _get_configured_asset_universe(asset_universe: Optional[Sequence[str]]) -> set[str]:
    if asset_universe is not None:
        return {str(s).strip().upper() for s in asset_universe if str(s).strip()}
    settings = get_container().get("settings")
    if isinstance(settings, dict):
        trading = settings.get("trading")
        if isinstance(trading, dict):
            raw = trading.get("asset_universe")
            if isinstance(raw, (list, tuple, set)):
                return {str(s).strip().upper() for s in raw if str(s).strip()}
    return set()


def _resolve_candidate_symbols(currency_tags: str, active_universe: set[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for tag in currency_tags.split(","):
        chain = IMPACT_CURRENCY_PROXY_CHAINS.get(tag.strip().upper(), ())
        for sym in chain:
            if sym not in seen:
                seen.add(sym)
                ordered.append(sym)
    if not active_universe:
        return ordered
    in_universe = [sym for sym in ordered if sym in active_universe]
    fallback = [sym for sym in ordered if sym not in active_universe]
    return in_universe + fallback


def _parse_atr_json(atr_row: Optional[str]) -> Optional[float]:
    if not atr_row:
        return None
    raw: Any = None
    try:
        data = json.loads(atr_row)
        raw = data.get("atr", data.get("value", 0)) if isinstance(data, dict) else float(data)
        val = float(raw) if raw is not None else None
        if val is not None and math.isfinite(val) and val > 0:
            return val
    except Exception as exc:
        logger.debug("Invalid numeric market metric %r skipped: %s", raw, exc)
    return None


async def snapshot_classification_for_tracking(
    session: object,
    news_item: Any,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
    asset_universe: Optional[Sequence[str]] = None,
) -> None:
    impact = getattr(news_item, "impact", None)
    if impact not in ("BREAKING", "HIGH", "MEDIUM"):
        return

    now_utc = _utc_now()
    raw_published = getattr(news_item, "published_at", None)
    anchor_time = now_utc
    if isinstance(raw_published, datetime):
        pub_utc = _ensure_utc(raw_published)
        lag_minutes = (now_utc - pub_utc).total_seconds() / 60.0
        if lag_minutes > MAX_TRACKING_PUBLISH_LAG_MINUTES:
            return
        if lag_minutes >= 0:
            anchor_time = pub_utc

    raw_tags = getattr(news_item, "currency_tags", None) or ""
    active_universe = _get_configured_asset_universe(asset_universe)
    candidates = _resolve_candidate_symbols(str(raw_tags), active_universe)
    if not candidates:
        return

    repo = _resolve_store(store)
    symbol: Optional[str] = None
    last_close: Optional[float] = None
    for cand in candidates:
        price = await repo.get_latest_symbol_close(cand, tx=session)
        if price is not None and math.isfinite(price) and price > 0:
            symbol = cand
            last_close = float(price)
            break
    if symbol is None or last_close is None:
        return

    if not _is_crypto_proxy(symbol) and _is_tradfi_weekend_closed(anchor_time):
        return

    try:
        await repo.record_news_classification_outcome(
            news_item_id=int(news_item.id),
            symbol_checked=symbol,
            classified_impact=str(impact),
            classified_at=anchor_time,
            price_at_classification=last_close,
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
    atr_2h_pct: Optional[float] = None

    h1_atr = _parse_atr_json(await repo.get_latest_atr_json(symbol, timeframe="H1", tx=session))
    if h1_atr is not None:
        h1_close = await repo.get_latest_symbol_close(symbol, timeframe="H1", tx=session)
        if h1_close is not None and math.isfinite(h1_close) and h1_close > 0:
            atr_2h_pct = ((h1_atr * _SQRT_2) / h1_close) * 100.0

    if atr_2h_pct is None:
        h4_atr = _parse_atr_json(await repo.get_latest_h4_atr_json(symbol, tx=session))
        if h4_atr is not None:
            h4_close = await repo.get_latest_symbol_close(symbol, timeframe="H4", tx=session)
            if h4_close is not None and math.isfinite(h4_close) and h4_close > 0:
                atr_2h_pct = ((h4_atr / _SQRT_2) / h4_close) * 100.0

    if atr_2h_pct is None:
        return IMPACT_MOVE_THRESHOLDS_PCT.get(impact_tier, 0.12)

    return atr_2h_pct * IMPACT_ATR_2H_MULTIPLIERS.get(impact_tier, 0.50)


async def resolve_pending_news_outcomes(
    session: object,
    min_age_hours: float = 2.0,
    *,
    max_pending_age_hours: float = 48.0,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> int:
    repo = _resolve_store(store)
    now_utc = _utc_now()
    cutoff = now_utc - timedelta(hours=min_age_hours)
    expire_cutoff = now_utc - timedelta(hours=max_pending_age_hours)
    pending = await repo.list_pending_news_outcomes(classified_before=cutoff, limit=200, tx=session)
    resolved = 0
    expired = 0
    cal_recorded = False

    for rec in pending:
        classified_at = _ensure_utc(rec.classified_at)
        p0 = rec.price_at_classification
        if p0 is None or not math.isfinite(p0) or p0 <= 0:
            await repo.mark_news_outcome_unresolvable(rec.outcome_id, checked_at=now_utc, tx=session)
            expired += 1
            continue

        extrema = await repo.get_news_window_price_extrema(
            rec.symbol_checked,
            start_time=classified_at,
            end_time=classified_at + timedelta(hours=2, minutes=15),
            tx=session,
        )
        if extrema is not None:
            max_high, min_low, last_close = extrema
            max_abs_delta = max(abs(max_high - p0), abs(min_low - p0), abs(last_close - p0))
            move_pct = (max_abs_delta / p0) * 100.0
            price_after = last_close
        else:
            bar_close = await repo.get_news_window_bar_close(
                rec.symbol_checked,
                start_time=classified_at + timedelta(hours=1, minutes=30),
                end_time=classified_at + timedelta(hours=2, minutes=30),
                tx=session,
            )
            if bar_close is None:
                if classified_at <= expire_cutoff:
                    await repo.mark_news_outcome_unresolvable(rec.outcome_id, checked_at=now_utc, tx=session)
                    expired += 1
                continue
            move_pct = abs(bar_close - p0) / p0 * 100.0
            price_after = bar_close

        threshold = await _get_dynamic_move_threshold_pct(
            session, rec.symbol_checked, rec.classified_impact, store=repo
        )
        matched = move_pct >= threshold
        await repo.resolve_news_outcome(
            rec.outcome_id,
            price_2h_after=price_after,
            move_pct_2h=round(move_pct, 4),
            outcome_matched=matched,
            checked_at=now_utc,
            tx=session,
        )
        try:
            from monika.application.calibration.decision_calibrator import get_decision_calibrator
            from monika.core.primitives.decision_ensemble import get_rolling_brier_tracker

            raw_conf = getattr(rec, "confidence", None)
            if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool) and math.isfinite(float(raw_conf)):
                model_n = str(getattr(rec, "model_name", None) or "gemini-decision-2")
                p_obs = max(0.0, min(1.0, float(raw_conf)))
                y_obs = 1 if matched else 0
                cal = get_decision_calibrator()
                cal.record_observation(model_n, "news_classification", "impact", p_obs, y_obs)
                get_rolling_brier_tracker().record(model_n, "news_classification", p_obs, y_obs)
                cal_recorded = True
        except Exception as cal_exc:
            logger.debug("News outcome Decision calibrator observation skipped: %s", cal_exc)
        resolved += 1

    if resolved or expired:
        await repo.commit_tx(session)
    if cal_recorded:
        try:
            from monika.application.calibration.decision_calibrator import get_decision_calibrator

            cal = get_decision_calibrator()
            cal.refit_all_from_observations()
            await cal.save_to_store(session)
        except Exception as persist_exc:
            logger.debug("News outcome Decision calibrator persistence skipped: %s", persist_exc)
    return resolved


async def compute_and_apply_tier_calibration(
    session: object,
    days_back: int = 21,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    repo = _resolve_store(store)
    now_iso = _utc_now().isoformat()
    since = _utc_now() - timedelta(days=days_back)
    rows = await repo.list_resolved_news_outcomes(classified_since=since, tx=session)
    if len(rows) < 15:
        payload = json.dumps(
            {
                "directives": [],
                "computed_at": now_iso,
                "status": "insufficient_data",
                "sample_count": len(rows),
            }
        )
        await repo.upsert_config_value("news_tier_calibration_directives", payload, commit=True, tx=session)
        return {"status": "insufficient_data", "count": len(rows), "directives": []}

    by_impact: dict[str, dict[str, Any]] = {}
    for r in rows:
        b = by_impact.setdefault(r.classified_impact, {"matched": 0, "total": 0, "avg_move": 0.0})
        b["total"] += 1
        b["avg_move"] += r.move_pct_2h or 0.0
        if r.outcome_matched_classification:
            b["matched"] += 1

    for b in by_impact.values():
        b["match_rate_pct"] = round(b["matched"] / b["total"] * 100, 1)
        b["avg_move"] = round(b["avg_move"] / b["total"], 4)

    breaking_match = by_impact.get("BREAKING", {}).get("match_rate_pct", 100)
    over_classification_suspected = breaking_match < 40 and by_impact.get("BREAKING", {}).get("total", 0) >= 8

    calibration: dict[str, Any] = {
        "status": "analyzed",
        "days_back": days_back,
        "by_impact": by_impact,
        "over_classification_suspected": over_classification_suspected,
        "recommendation": "Review BREAKING classification criteria" if over_classification_suspected else "OK",
        "generated_at": now_iso,
    }

    directives: list[str] = []
    for tier, min_samples, threshold_pct in (("BREAKING", 8, 40), ("HIGH", 12, 35), ("MEDIUM", 15, 30)):
        data = by_impact.get(tier, {})
        total = data.get("total", 0)
        if total >= min_samples:
            match_rate = data.get("match_rate_pct", 100)
            if match_rate < threshold_pct:
                directives.append(
                    f"{tier} tier was confirmed by realized 2h price movement in only {match_rate:.0f}% "
                    f"of {total} evaluated headlines (over-classified). Raise the bar for {tier} and "
                    f"assign a lower tier when uncertain."
                )

    payload = json.dumps({"directives": directives, "computed_at": now_iso})
    await repo.upsert_config_value("news_tier_calibration_directives", payload, commit=True, tx=session)
    return {"directives": directives, **calibration}


async def compute_news_classification_calibration(
    session: object,
    days_back: int = 21,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    return await compute_and_apply_tier_calibration(session, days_back=days_back, store=store)
