import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from monika.core.analytics.trade_metrics import is_trade_win
from monika.core.container import get_container
from monika.core.primitives.clock import clock, ensure_utc
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort

logger = logging.getLogger("TradingAgent.TradeAutopsy")
MAX_AUTOPSY_ROWS = 200


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


async def _prune_excess_autopsies(
    session: object,
    max_rows: int = MAX_AUTOPSY_ROWS,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> None:
    """Keep autopsy_* SystemConfig rows bounded to max_rows most recent entries."""
    try:
        await _resolve_store(store).prune_configs_by_prefix("autopsy_", keep_latest=max_rows, tx=session)
    except Exception as exc:
        logger.debug(f"[AUTOPSY] Pruning skipped (non-fatal): {exc}")


async def run_trade_autopsy(
    session: object,
    trade: Any,
    *,
    commit: bool = True,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Analyze why a trade succeeded or failed and persist bounded autopsy patterns."""
    if not getattr(trade, "analysis_id", None):
        return {}

    repo = _resolve_store(store)
    opened_utc = ensure_utc(getattr(trade, "opened_at", None))
    opened_ref = opened_utc or getattr(trade, "opened_at", None) or datetime.now(UTC)

    ctx = await repo.get_autopsy_context(int(trade.analysis_id), opened_at=opened_ref, tx=session)
    if ctx is None:
        return {}

    patterns: list[dict[str, str]] = []
    was_loss = not is_trade_win(trade)

    if ctx.vix_close_at_entry is not None and ctx.vix_close_at_entry > 22 and was_loss:
        patterns.append(
            {
                "pattern": "HIGH_VIX_LOSS",
                "detail": f"VIX was {ctx.vix_close_at_entry:.1f} at entry → loss. Consider blocking entries when VIX > 22.",
                "severity": "high",
            }
        )

    brief_gen_utc = ensure_utc(ctx.brief_generated_at) if ctx.brief_generated_at else None
    if brief_gen_utc is not None and opened_utc is not None:
        brief_age_at_entry = (opened_utc - brief_gen_utc).total_seconds() / 3600
        if brief_age_at_entry > 4.0 and was_loss:
            patterns.append(
                {
                    "pattern": "STALE_BRIEF_LOSS",
                    "detail": f"Brief was {brief_age_at_entry:.1f}h old at trade entry → loss.",
                    "severity": "medium",
                }
            )

    holding_hours = getattr(trade, "holding_hours", None)
    if holding_hours and holding_hours < 2.0 and was_loss:
        patterns.append(
            {
                "pattern": "QUICK_SL_HIT",
                "detail": f"SL hit in {holding_hours:.1f}h. Possible stop hunt or SL too tight.",
                "severity": "high",
            }
        )

    if opened_utc is not None:
        hour = opened_utc.hour
        if 21 <= hour <= 23 and was_loss:
            patterns.append(
                {
                    "pattern": "OFF_PEAK_LOSS",
                    "detail": f"Trade entered during off-peak hours ({hour}:00 UTC) → loss.",
                    "severity": "medium",
                }
            )

    if ctx.confluence_factors_json:
        from monika.core.risk.quant_scorecard import extract_confluence_factors

        factors = extract_confluence_factors(ctx.confluence_factors_json)
        if factors:
            await _update_factor_failure_stats(session, factors, str(trade.symbol), was_loss=was_loss, store=repo)

    if patterns:
        key = f"autopsy_{trade.symbol}_{trade.id}"
        await repo.upsert_config_value(
            key,
            json.dumps(
                {
                    "trade_id": trade.id,
                    "patterns": patterns,
                    "outcome": trade.exit_reason,
                    "pnl_pct": trade.pnl_pct,
                    "analyzed_at": (ensure_utc(clock.now()) or datetime.now(UTC)).isoformat(),
                }
            ),
            commit=False,
            tx=session,
        )
        await _prune_excess_autopsies(session, max_rows=MAX_AUTOPSY_ROWS, store=repo)
        if commit:
            await repo.commit_tx(session)

        logger.info(f"[AUTOPSY] {trade.symbol} {trade.exit_reason}: {len(patterns)} patterns detected")

    return {"patterns": patterns, "trade_id": trade.id}


async def _update_factor_failure_stats(
    session: object,
    factors: list[Any],
    symbol: str,
    was_loss: bool = True,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> None:
    """Track which confluence factors consistently appear in winning vs losing trades."""
    repo = _resolve_store(store)
    key = "factor_failure_stats"
    raw_val = await repo.get_config_value(key, tx=session)

    stats: dict[str, dict[str, int]] = {}
    if raw_val:
        try:
            stats = json.loads(raw_val)
        except Exception as exc:
            logger.debug("Corrupt trade autopsy stats JSON skipped: %s", exc)

    for factor in factors:
        composite_key = f"{symbol}_{factor}"
        bucket = stats.setdefault(composite_key, {"failures": 0, "total": 0})
        bucket["total"] += 1
        if was_loss:
            bucket["failures"] += 1

    await repo.upsert_config_value(key, json.dumps(stats), commit=False, tx=session)


async def summarize_recent_patterns(
    session: object,
    hours_back: int = 24,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Summarize recent failure patterns from trade autopsy records."""
    repo = _resolve_store(store)
    since = (ensure_utc(clock.now()) or datetime.now(UTC)) - timedelta(hours=hours_back)
    has_critical = False
    patterns_found: list[str] = []

    try:
        recent_autopsies = await repo.list_configs_by_prefix("autopsy_", order_by_updated=True, limit=50, tx=session)
        for _key, raw_val in recent_autopsies:
            try:
                data = json.loads(raw_val)
                analyzed_at_str = data.get("analyzed_at", "")
                if not analyzed_at_str:
                    continue
                analyzed_at = ensure_utc(datetime.fromisoformat(analyzed_at_str))
                if analyzed_at is None or analyzed_at < since:
                    continue
                for p in data.get("patterns", []):
                    if p.get("severity") == "high":
                        has_critical = True
                        patterns_found.append(f"{p.get('pattern', 'UNKNOWN')}: {p.get('detail', '')[:100]}")
            except Exception as exc:
                logger.debug("Skipping malformed trade autopsy record: %s", exc)
                continue
    except Exception as e:
        logger.debug(f"summarize_recent_patterns failed (non-fatal): {e}")

    return {
        "has_critical_patterns": has_critical,
        "pattern_count": len(patterns_found),
        "summary": "; ".join(patterns_found[:3]) if patterns_found else "No critical patterns detected",
    }


# ==============================================================================
# E6: Behavioral Diagnostics (Disposition Effect & Overtrading Drag)
# ==============================================================================


@dataclass(frozen=True, slots=True)
class BehavioralDiagnosis:
    total_trades: int
    win_rate: float
    net_pnl: float
    profit_factor: float
    disposition_ratio: float
    disposition_severity: str  # "LOW" | "MODERATE" | "SEVERE"
    overtrading_drag_pct: float  # % equity/R-drag on hyperactive days vs calm days
    overtrading_severity: str
    chasing_momentum_pct: float
    chasing_severity: str
    price_anchoring_score: float
    price_anchoring_severity: str
    overall_discipline_score: float
    primary_vulnerability: str
    actionable_remedies: list[str]


def _extract_trade_pnl(t: Any) -> float:
    for attr in ("pnl_usd", "pnl", "realized_pnl"):
        val = getattr(t, attr, None)
        if val is not None:
            return float(val)
    return 0.0


def _extract_trade_open_time(t: Any) -> Optional[datetime]:
    for attr in ("open_time", "opened_at", "entry_time"):
        val = getattr(t, attr, None)
        if isinstance(val, datetime):
            return val
    return None


def _extract_trade_holding_seconds(t: Any) -> float:
    hs = getattr(t, "holding_seconds", None)
    if hs is not None:
        return float(hs)
    open_dt = _extract_trade_open_time(t)
    close_dt = getattr(t, "close_time", None) or getattr(t, "closed_at", None) or getattr(t, "exit_time", None)
    if isinstance(open_dt, datetime) and isinstance(close_dt, datetime):
        return max(0.0, (close_dt - open_dt).total_seconds())
    return 0.0


def calculate_disposition_effect(trades: list[Any]) -> tuple[float, str]:
    """Calculate ratio of average holding duration: losing trades vs winning trades."""
    winners = [
        _extract_trade_holding_seconds(t)
        for t in trades
        if _extract_trade_pnl(t) > 0 and _extract_trade_holding_seconds(t) > 0
    ]
    losers = [
        _extract_trade_holding_seconds(t)
        for t in trades
        if _extract_trade_pnl(t) < 0 and _extract_trade_holding_seconds(t) > 0
    ]
    if not winners or not losers:
        return 1.0, "LOW"
    avg_win_hold = sum(winners) / len(winners)
    avg_loss_hold = sum(losers) / len(losers)
    ratio = round(avg_loss_hold / max(avg_win_hold, 1.0), 2)
    if ratio >= 2.0:
        severity = "SEVERE"
    elif ratio >= 1.4:
        severity = "MODERATE"
    else:
        severity = "LOW"
    return ratio, severity


def calculate_overtrading_drag(trades: list[Any], initial_equity: float = 10000.0) -> tuple[float, str]:
    """Compare daily % equity PnL on high-activity days (>= 75th percentile) vs calm days."""
    from collections import defaultdict

    eq = float(initial_equity) if initial_equity and initial_equity > 0 else 10000.0
    daily_trades: dict[str, list[Any]] = defaultdict(list)
    for t in trades:
        dt = _extract_trade_open_time(t)
        if dt is not None:
            daily_trades[dt.strftime("%Y-%m-%d")].append(t)

    if len(daily_trades) < 3:
        return 0.0, "LOW"

    counts = sorted(len(day_list) for day_list in daily_trades.values())
    p75_idx = int(0.75 * (len(counts) - 1))
    p75 = float(counts[p75_idx])

    busy_days_pct: list[float] = []
    calm_days_pct: list[float] = []
    for day_list in daily_trades.values():
        day_pct = (sum(_extract_trade_pnl(t) for t in day_list) / eq) * 100.0
        if len(day_list) >= p75 and len(day_list) > 2:
            busy_days_pct.append(day_pct)
        else:
            calm_days_pct.append(day_pct)

    if not busy_days_pct or not calm_days_pct:
        return 0.0, "LOW"

    avg_busy = sum(busy_days_pct) / len(busy_days_pct)
    avg_calm = sum(calm_days_pct) / len(calm_days_pct)
    drag_pct = round(avg_busy - avg_calm, 3)

    if drag_pct < -2.0:
        severity = "SEVERE"
    elif drag_pct < -0.5:
        severity = "MODERATE"
    else:
        severity = "LOW"
    return drag_pct, severity


def calculate_price_anchoring(trades: list[Any]) -> tuple[float, str]:
    """Measure clustering around round psychological price levels using InstrumentIdentity pip_size."""
    from monika.domain.market.instrument_identity import resolve_instrument_identity

    if not trades:
        return 0.0, "LOW"
    round_count = 0
    for t in trades:
        p = float(getattr(t, "open_price", None) or getattr(t, "entry_price", 0.0) or 0.0)
        if p <= 0.0:
            continue
        sym = str(getattr(t, "symbol", "EURUSD") or "EURUSD").upper()
        spec = resolve_instrument_identity(sym)
        pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)
        pips = int(round(p / pip_size))
        if pips % 50 == 0:
            round_count += 1

    ratio = round(round_count / len(trades), 2)
    severity = "SEVERE" if ratio >= 0.45 else ("MODERATE" if ratio >= 0.30 else "LOW")
    return ratio, severity


def diagnose_behavioral_biases(trades: list[Any], initial_equity: float = 10000.0) -> BehavioralDiagnosis:
    """Diagnose cognitive biases directly from PaperTradeRecord, Position, or BrokerTrade records."""
    if not trades:
        return BehavioralDiagnosis(
            total_trades=0,
            win_rate=0.0,
            net_pnl=0.0,
            profit_factor=0.0,
            disposition_ratio=1.0,
            disposition_severity="LOW",
            overtrading_drag_pct=0.0,
            overtrading_severity="LOW",
            chasing_momentum_pct=0.0,
            chasing_severity="LOW",
            price_anchoring_score=0.0,
            price_anchoring_severity="LOW",
            overall_discipline_score=100.0,
            primary_vulnerability="No trade history provided.",
            actionable_remedies=[],
        )

    total_trades = len(trades)
    pnls = [_extract_trade_pnl(t) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    net_pnl = round(sum(pnls), 2)
    win_rate = round(len(wins) / total_trades, 3)
    gross_profit = sum(wins) if wins else 0.0
    gross_loss = abs(sum(losses)) if losses else 0.0
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else 0.0

    disp_ratio, disp_sev = calculate_disposition_effect(trades)
    drag_pct, drag_sev = calculate_overtrading_drag(trades, initial_equity=initial_equity)
    anch_score, anch_sev = calculate_price_anchoring(trades)

    impulsive_losses = [t for t in trades if _extract_trade_pnl(t) < 0 and 0 < _extract_trade_holding_seconds(t) <= 300]
    chasing_pct = round(len(impulsive_losses) / total_trades, 2)
    chasing_sev = "SEVERE" if chasing_pct >= 0.25 else ("MODERATE" if chasing_pct >= 0.12 else "LOW")

    score = 100.0
    score -= 30.0 if disp_sev == "SEVERE" else (15.0 if disp_sev == "MODERATE" else 0.0)
    score -= 25.0 if drag_sev == "SEVERE" else (10.0 if drag_sev == "MODERATE" else 0.0)
    score -= 25.0 if chasing_sev == "SEVERE" else (10.0 if chasing_sev == "MODERATE" else 0.0)
    score -= 15.0 if anch_sev == "SEVERE" else 0.0
    discipline_score = max(10.0, min(100.0, round(score, 1)))

    vulnerabilities: list[str] = []
    remedies: list[str] = []
    if disp_sev in ("SEVERE", "MODERATE"):
        vulnerabilities.append("Disposition Effect (Cut winners early, held losers too long)")
        remedies.append("Automate Stop-Loss trailing via Intraday ADR Snapping; never widen SL on floating drawdown.")
    if drag_sev in ("SEVERE", "MODERATE"):
        vulnerabilities.append("Overtrading Drag (High activity days degrade cumulative equity)")
        remedies.append("Enforce Max Daily Orders cap in RiskGate (max 3-5 trades/day per instrument).")
    if chasing_sev in ("SEVERE", "MODERATE"):
        vulnerabilities.append("Impulsive Momentum Chasing (Entering at bar climax)")
        remedies.append("Require limit orders resting at unmitigated OrderBlock / FVG discount zones.")

    return BehavioralDiagnosis(
        total_trades=total_trades,
        win_rate=win_rate,
        net_pnl=net_pnl,
        profit_factor=profit_factor,
        disposition_ratio=disp_ratio,
        disposition_severity=disp_sev,
        overtrading_drag_pct=drag_pct,
        overtrading_severity=drag_sev,
        chasing_momentum_pct=chasing_pct,
        chasing_severity=chasing_sev,
        price_anchoring_score=anch_score,
        price_anchoring_severity=anch_sev,
        overall_discipline_score=discipline_score,
        primary_vulnerability=vulnerabilities[0] if vulnerabilities else "Minimal systemic cognitive bias detected.",
        actionable_remedies=remedies,
    )


def extract_shadow_rules_from_trades(
    trades: list[Any],
    min_cluster_trades: int = 5,
) -> list[Any]:
    """Extract unsupervised operator ShadowRule specifications from historical BrokerTrade records."""
    from monika.application.analysis.journal.journal_parser import BrokerTrade
    from monika.application.analysis.journal.shadow_extractor import ShadowRuleExtractor

    broker_trades = [t for t in (trades or []) if isinstance(t, BrokerTrade)]
    return ShadowRuleExtractor.extract_rules(broker_trades, min_cluster_trades=min_cluster_trades)
