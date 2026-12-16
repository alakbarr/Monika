# ==============================================================================
# File: scripts/heal_kill_switch_state.py
# ==============================================================================

"""
Healing script to resolve persistent kill switch latch, close dangling positions
with broker/OHLCV settlement accounting, and optionally backfill unreconciled rows.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import logging
import math
import os
import sys
from typing import Any, Optional

# Add project root to sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import monika.core.primitives.clock as clock
from monika.core.config.settings import get_paper_trading_config, load_settings
from monika.domain.market.instrument_identity import symbol_query_aliases
from monika.domain.risk.position_math import (
    compute_paper_position_pnl_usd,
    compute_risk_anchored_pnl_pct,
    summarize_mt5_close_deals,
)
from monika.domain.risk.position_sizing import get_instrument_spec
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import (
    ActivityLog,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    SystemConfig,
    TradeOutcome,
)
from sqlalchemy import select

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("HealKillSwitch")


async def _resolve_latest_ohlcv_close(session: Any, symbol: str, as_of: datetime) -> Optional[float]:
    """Fetch most recent positive close price <= as_of across symbol aliases."""
    aliases = list(symbol_query_aliases(symbol))
    stmt = (
        select(PriceOHLCV.close)
        .where(PriceOHLCV.symbol.in_(aliases), PriceOHLCV.timestamp <= as_of)
        .order_by(PriceOHLCV.timestamp.desc())
        .limit(1)
    )
    raw = await session.scalar(stmt)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        px = float(raw)
        return px if math.isfinite(px) and px > 0.0 else None
    except TypeError, ValueError:
        return None


def _compute_hours(opened_at: Any, closed_at: datetime) -> Optional[float]:
    if opened_at is None:
        return None
    o_utc = opened_at if opened_at.tzinfo is not None else opened_at.replace(tzinfo=timezone.utc)
    c_utc = closed_at if closed_at.tzinfo is not None else closed_at.replace(tzinfo=timezone.utc)
    return round(max(0.0, (c_utc - o_utc).total_seconds() / 3600.0), 2)


async def _settle_paper_trade(session: Any, paper: Any, close_ts: datetime) -> None:
    """Populate exit_price, pnl_pct, holding_hours, and accounting_status fail-closed."""
    entry_px = getattr(paper, "entry_price", None)
    if entry_px is None:
        return
    exit_px = getattr(paper, "exit_price", None)
    if exit_px is None:
        exit_px = await _resolve_latest_ohlcv_close(session, paper.symbol, close_ts)
    if exit_px is not None:
        paper.exit_price = exit_px
    init_sl = getattr(paper, "initial_stop_loss", None)
    if init_sl is None:
        init_sl = getattr(paper, "stop_loss", None)
    init_risk = getattr(paper, "initial_risk_pct", None)
    if init_risk is None:
        init_risk = getattr(paper, "risk_pct", None)
    pnl_pct = compute_risk_anchored_pnl_pct(
        getattr(paper, "direction", "buy"),
        entry_px,
        exit_px,
        init_sl,
        init_risk,
    )
    if pnl_pct is not None:
        paper.pnl_pct = pnl_pct
        paper.accounting_status = "ok"
    else:
        paper.accounting_status = "unreconciled_data_healing"
    hrs = _compute_hours(getattr(paper, "opened_at", None), close_ts)
    if hrs is not None:
        paper.holding_hours = hrs


async def _settle_position(
    session: Any,
    pos: Any,
    close_ts: datetime,
    *,
    mt5_client: Any,
    offline: bool,
    init_bal: float,
    paper_by_aid: dict[int, Any],
    dry_run: bool,
) -> None:
    """Resolve closed Position PnL and exit price from MT5 deals (live) or paper anchor."""
    ticket = getattr(pos, "mt5_ticket", None)
    is_paper = bool(getattr(pos, "is_paper", False))
    if not is_paper and ticket and not offline and mt5_client is not None:
        try:
            opened_at = getattr(pos, "opened_at", None)
            since = (opened_at - timedelta(days=1)) if opened_at is not None else None
            deals = await mt5_client.get_deal_history(
                ticket=ticket,
                symbol=getattr(pos, "symbol", None),
                date_from=since,
                date_to=close_ts + timedelta(hours=1),
            )
            prof, exit_px, _ = summarize_mt5_close_deals(deals)
            if prof is not None:
                pos.pnl = prof
                pos.accounting_status = "ok"
            else:
                pos.accounting_status = "unreconciled_data_healing"
            if exit_px is not None:
                pos.exit_price = exit_px
            if not dry_run and getattr(pos, "entry_price", None) is not None:
                session.add(
                    TradeOutcome(
                        analysis_id=getattr(pos, "analysis_id", None),
                        position_id=getattr(pos, "id", None),
                        symbol=pos.symbol,
                        direction=pos.direction,
                        entry_price=pos.entry_price,
                        exit_price=exit_px,
                        stop_loss=getattr(pos, "sl", None),
                        take_profit=getattr(pos, "tp", None),
                        pnl_usd=prof,
                        opened_at=opened_at,
                        closed_at=close_ts,
                        holding_hours=_compute_hours(opened_at, close_ts),
                        was_profitable=(prof > 0) if prof is not None else None,
                        exit_reason="data_healing",
                    )
                )
            return
        except Exception as mt5_err:
            logger.warning(f"MT5 deal lookup unavailable for ticket={ticket}: {mt5_err}")

    if is_paper and getattr(pos, "entry_price", None) is not None:
        aid = getattr(pos, "analysis_id", None)
        linked_pt = paper_by_aid.get(int(aid)) if aid is not None else None
        exit_px = getattr(linked_pt, "exit_price", None) or getattr(pos, "exit_price", None)
        if exit_px is None:
            exit_px = await _resolve_latest_ohlcv_close(session, pos.symbol, close_ts)
        if exit_px is not None:
            pos.exit_price = exit_px
        spec = get_instrument_spec(pos.symbol)
        usd_pnl = compute_paper_position_pnl_usd(
            direction=getattr(pos, "direction", "buy"),
            entry_price=pos.entry_price,
            exit_price=exit_px,
            volume=getattr(pos, "volume", None),
            pip_size=spec.pip_size if spec else None,
            pip_value_per_lot=spec.pip_value_per_lot if spec else None,
            pnl_pct=getattr(linked_pt, "pnl_pct", None),
            initial_balance=init_bal,
        )
        if usd_pnl is not None:
            pos.pnl = usd_pnl
            pos.accounting_status = "ok"
        else:
            pos.accounting_status = "unreconciled_data_healing"
        return

    if getattr(pos, "entry_price", None) is not None:
        pos.accounting_status = "unreconciled_data_healing"


def _build_mt5_client(offline: bool) -> Any:
    if offline:
        return None
    try:
        from monika.infrastructure.brokers.mt5.client import MT5Client

        return MT5Client(settings=load_settings() or {})
    except Exception:
        return None


async def heal(
    dry_run: bool = True,
    *,
    offline: bool = False,
    backfill_unreconciled: bool = False,
) -> None:
    if dry_run:
        logger.warning(
            "[DRY-RUN MODE] Previewing changes without committing to database. "
            "Pass --confirm to apply changes to database."
        )
    else:
        logger.warning("[EXECUTE MODE] Applying changes to database with explicit --confirm flag.")
    logger.info("Starting Kill Switch and Position Data Healing...")
    now = clock.now()
    settings = load_settings() or {}
    init_bal = float(get_paper_trading_config(settings).get("initial_balance", 10000.0))
    mt5_client = _build_mt5_client(offline)

    async with get_session() as session:
        # 1. Fetch open positions and open paper trades
        open_positions = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
        closed_pos_count = 0
        if open_positions:
            logger.warning(
                f"[SAFETY NOTICE] Found {len(open_positions)} open positions in DB. "
                "Marking DB positions closed does NOT close floating tickets on MT5 terminal. "
                "Verify MT5 broker orders manually if live trading."
            )

        # 2. Close any open paper trade records with price/PnL reconciliation when anchored
        open_papers = (
            (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open"))).scalars().all()
        )
        paper_by_aid: dict[int, Any] = {}
        for paper in open_papers:
            logger.info(f"Closing lingering paper trade #{paper.id} ({paper.symbol})")
            paper.status = "closed"
            paper.closed_at = now
            paper.exit_reason = "data_healing"
            await _settle_paper_trade(session, paper, now)
            aid = getattr(paper, "analysis_id", None)
            if aid is not None:
                paper_by_aid[int(aid)] = paper

        for pos in open_positions:
            logger.info(f"Closing lingering open position #{pos.id} ({pos.symbol} {pos.direction})")
            pos.status = "closed"
            pos.closed_at = now
            pos.exit_reason = "data_healing"
            await _settle_position(
                session,
                pos,
                now,
                mt5_client=mt5_client,
                offline=offline,
                init_bal=init_bal,
                paper_by_aid=paper_by_aid,
                dry_run=dry_run,
            )
            closed_pos_count += 1

        # 2b. Optional backfill for legacy unreconciled closed rows
        backfilled_count = 0
        if backfill_unreconciled:
            unrec_papers = (
                (
                    await session.execute(
                        select(PaperTradeRecord).where(
                            PaperTradeRecord.status == "closed",
                            PaperTradeRecord.pnl_pct.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            backfill_papers_by_aid: dict[int, Any] = {}
            for pt in unrec_papers:
                close_ts = getattr(pt, "closed_at", None) or now
                await _settle_paper_trade(session, pt, close_ts)
                aid = getattr(pt, "analysis_id", None)
                if aid is not None:
                    backfill_papers_by_aid[int(aid)] = pt
                backfilled_count += 1

            unrec_positions = (
                (await session.execute(select(Position).where(Position.status == "closed", Position.pnl.is_(None))))
                .scalars()
                .all()
            )
            for pos in unrec_positions:
                close_ts = getattr(pos, "closed_at", None) or now
                await _settle_position(
                    session,
                    pos,
                    close_ts,
                    mt5_client=mt5_client,
                    offline=offline,
                    init_bal=init_bal,
                    paper_by_aid=backfill_papers_by_aid,
                    dry_run=dry_run,
                )
                backfilled_count += 1
            logger.info(f"Unreconciled closed-record backfill processed {backfilled_count} row(s).")

        # 3. Clear SystemConfig kill_switch and pause flags
        latch_keys = (
            "kill_switch",
            "system_kill_switch",
            "manual_trading_paused",
            "trading_paused",
            "system_paused",
            "budget_pause",
        )
        for key in latch_keys:
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
            if cfg:
                logger.info(f"Resetting SystemConfig {key} from '{cfg.value}' to 'false'")
                cfg.value = "false"
            else:
                session.add(SystemConfig(key=key, value="false"))

        # 4. Clear RiskState trading_paused across all paused states
        recent_states = (
            (await session.execute(select(RiskState).where(RiskState.trading_paused.is_(True)))).scalars().all()
        )
        for st in recent_states:
            logger.info(f"Resetting RiskState ({st.date}) trading_paused to False")
            st.trading_paused = False
            st.reason = None

        # 5. Check and clear physical disk kill switch flag & ESTOP sentinel via KillSwitchCoordinator
        from monika.core.security.kill_switch import KillSwitchCoordinator

        local_snap = KillSwitchCoordinator.is_local_kill_active()
        if local_snap.is_active:
            if dry_run:
                logger.info(
                    f"[DRY-RUN] Found active local kill switch sentinel(s) "
                    f"(flag={local_snap.flag_path}, estop={local_snap.estop_active}). Would remove with --confirm."
                )
            else:
                disarm_res = KillSwitchCoordinator.disarm_local_sentinels()
                if disarm_res.success:
                    logger.info(f"Cleared local kill switch sentinel(s) at {local_snap.flag_path}")
                else:
                    logger.error(f"Failed clearing local kill switch sentinel(s): {disarm_res.error}")

        # 6. Log audit trail
        session.add(
            ActivityLog(
                category="system",
                description=(
                    f"Data healing executed: closed {closed_pos_count} lingering positions, "
                    f"backfilled {backfilled_count} unreconciled rows, cleared kill_switch latch and pause flags."
                ),
                actor="heal_script",
            )
        )

        if dry_run:
            logger.info(
                f"[DRY-RUN COMPLETE] Would close {closed_pos_count} positions (backfill={backfilled_count}) "
                "and reset kill switch. No changes committed. Pass --confirm to apply."
            )
        else:
            await session.commit()
            logger.info(
                f"Data healing completed successfully. {closed_pos_count} positions closed, "
                f"{backfilled_count} unreconciled rows processed, kill switch latch cleared."
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Heal kill switch latch and linger positions in Monika.")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Explicitly confirm applying healing changes to the database. Default is preview (dry-run).",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Skip live MT5 deal history queries during healing/backfill.",
    )
    parser.add_argument(
        "--backfill-unreconciled",
        action="store_true",
        help="Also reconcile legacy closed positions/paper trades missing PnL or exit price.",
    )
    args = parser.parse_args()
    asyncio.run(
        heal(
            dry_run=not args.confirm,
            offline=args.offline,
            backfill_unreconciled=args.backfill_unreconciled,
        )
    )


if __name__ == "__main__":
    main()
