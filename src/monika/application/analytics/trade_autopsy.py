import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives.clock import clock, ensure_utc
from monika.infrastructure.database.models import AssetAnalysis, PaperTradeRecord, SystemConfig

logger = logging.getLogger("TradingAgent.TradeAutopsy")
MAX_AUTOPSY_ROWS = 200


async def _prune_excess_autopsies(session: AsyncSession, max_rows: int = MAX_AUTOPSY_ROWS) -> None:
    """Keep autopsy_* SystemConfig rows bounded to max_rows most recent entries."""
    try:
        stale_keys = (
            (
                await session.execute(
                    select(SystemConfig.key)
                    .where(SystemConfig.key.like("autopsy_%"))
                    .order_by(SystemConfig.updated_at.desc(), SystemConfig.key.desc())
                    .offset(max_rows)
                )
            )
            .scalars()
            .all()
        )
        valid_keys = [k for k in stale_keys if isinstance(k, str) and k.startswith("autopsy_")]
        if valid_keys:
            await session.execute(delete(SystemConfig).where(SystemConfig.key.in_(valid_keys)))
    except Exception as exc:
        logger.debug(f"[AUTOPSY] Pruning skipped (non-fatal): {exc}")


async def run_trade_autopsy(session: AsyncSession, trade: PaperTradeRecord, *, commit: bool = True) -> dict:
    """
    Analyze why a trade succeeded or failed.
    Returns dict with patterns detected.
    """
    if not trade.analysis_id:
        return {}

    analysis = (
        await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == trade.analysis_id))
    ).scalar_one_or_none()

    if not analysis:
        return {}

    patterns = []
    from monika.application.analytics.edge_tracker import is_trade_win

    was_loss = not is_trade_win(trade)

    opened_utc = ensure_utc(trade.opened_at)

    # Pattern 1: Was trade entered during high-VIX?
    from monika.infrastructure.database.models import VIXData

    vix_at_entry = (
        await session.execute(
            select(VIXData)
            .where(VIXData.date <= (opened_utc or trade.opened_at))
            .order_by(VIXData.date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    if vix_at_entry and vix_at_entry.close > 22 and was_loss:
        patterns.append(
            {
                "pattern": "HIGH_VIX_LOSS",
                "detail": f"VIX was {vix_at_entry.close:.1f} at entry → loss. Consider blocking entries when VIX > 22.",
                "severity": "high",
            }
        )

    # Pattern 2: Was brief close to expiry?
    from monika.infrastructure.database.models import FundamentalBrief

    if analysis.brief_id:
        brief = await session.get(FundamentalBrief, analysis.brief_id)
        brief_gen_utc = ensure_utc(brief.generated_at) if brief else None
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

    # Pattern 3: Short holding time on loss (stop hunted?)
    if trade.holding_hours and trade.holding_hours < 2.0 and was_loss:
        patterns.append(
            {
                "pattern": "QUICK_SL_HIT",
                "detail": f"SL hit in {trade.holding_hours:.1f}h. Possible stop hunt or SL too tight.",
                "severity": "high",
            }
        )

    # Pattern 4: Session at entry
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

    # Pattern 5: Confluence factors tracking across trades
    if analysis.confluence_factors_json:
        try:
            factors = json.loads(analysis.confluence_factors_json)
            # Track which factors were present in trades with win/loss attribution
            await _update_factor_failure_stats(session, factors, trade.symbol, was_loss=was_loss)
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    if patterns:
        # Save patterns to SystemConfig with bounded max-200 retention
        key = f"autopsy_{trade.symbol}_{trade.id}"
        await SystemConfig.upsert(
            session,
            key=key,
            value=json.dumps(
                {
                    "trade_id": trade.id,
                    "patterns": patterns,
                    "outcome": trade.exit_reason,
                    "pnl_pct": trade.pnl_pct,
                    "analyzed_at": (ensure_utc(clock.now()) or datetime.now(UTC)).isoformat(),
                }
            ),
        )
        await session.flush()
        await _prune_excess_autopsies(session, max_rows=MAX_AUTOPSY_ROWS)
        if commit:
            await session.commit()

        logger.info(f"[AUTOPSY] {trade.symbol} {trade.exit_reason}: {len(patterns)} patterns detected")

    return {"patterns": patterns, "trade_id": trade.id}


async def _update_factor_failure_stats(session: AsyncSession, factors: list, symbol: str, was_loss: bool = True):
    """Track which confluence factors consistently appear in winning vs losing trades."""
    key = "factor_failure_stats"
    cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()

    stats = {}
    if cfg and cfg.value:
        try:
            stats = json.loads(cfg.value)
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    for factor in factors:
        composite_key = f"{symbol}_{factor}"
        if composite_key not in stats:
            stats[composite_key] = {"failures": 0, "total": 0}
        stats[composite_key]["total"] += 1
        if was_loss:
            stats[composite_key]["failures"] += 1

    if cfg:
        cfg.value = json.dumps(stats)
    else:
        session.add(SystemConfig(key=key, value=json.dumps(stats)))


async def summarize_recent_patterns(session: AsyncSession, hours_back: int = 24) -> dict:
    """
    Summarize recent failure patterns from trade autopsy records.
    Returns dict with has_critical_patterns bool and summary string.
    """
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import select

    from monika.infrastructure.database.models import SystemConfig

    since = (ensure_utc(clock.now()) or datetime.now(UTC)) - timedelta(hours=hours_back)
    has_critical = False
    patterns_found = []

    try:
        # Fetch recent autopsy records
        recent_autopsies = (
            (
                await session.execute(
                    select(SystemConfig)
                    .where(SystemConfig.key.like("autopsy_%"))
                    .order_by(SystemConfig.updated_at.desc())
                    .limit(50)
                )
            )
            .scalars()
            .all()
        )

        for cfg in recent_autopsies:
            if not cfg.value:
                continue
            try:
                data = json.loads(cfg.value)
                analyzed_at_str = data.get("analyzed_at", "")
                if not analyzed_at_str:
                    continue
                analyzed_at = ensure_utc(datetime.fromisoformat(analyzed_at_str))
                if analyzed_at is None or analyzed_at < since:
                    continue

                patterns = data.get("patterns", [])
                for p in patterns:
                    if p.get("severity") == "high":
                        has_critical = True
                        patterns_found.append(f"{p.get('pattern', 'UNKNOWN')}: {p.get('detail', '')[:100]}")
            except Exception:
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
