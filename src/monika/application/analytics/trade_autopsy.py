import json
import logging
from datetime import UTC, datetime, timedelta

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
            pass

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
            pass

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
