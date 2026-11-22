# ==============================================================================
# File: scripts/heal_kill_switch_state.py
# ==============================================================================

"""
Healing script to resolve persistent kill switch latch and close dangling positions.
"""

import argparse
import asyncio
import logging
import os
import sys

# Add project root to sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import monika.core.primitives.clock as clock
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import ActivityLog, PaperTradeRecord, Position, RiskState, SystemConfig
from sqlalchemy import select

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("HealKillSwitch")


async def heal(dry_run: bool = True):
    if dry_run:
        logger.warning(
            "[DRY-RUN MODE] Previewing changes without committing to database. "
            "Pass --confirm to apply changes to database."
        )
    else:
        logger.warning("[EXECUTE MODE] Applying changes to database with explicit --confirm flag.")
    logger.info("Starting Kill Switch and Position Data Healing...")
    now = clock.now()
    async with get_session() as session:
        # 1. Close open positions
        open_positions = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()

        closed_pos_count = 0
        if open_positions:
            logger.warning(
                f"[SAFETY NOTICE] Found {len(open_positions)} open positions in DB. "
                "Marking DB positions closed does NOT close floating tickets on MT5 terminal. "
                "Verify MT5 broker orders manually if live trading."
            )
        for pos in open_positions:
            logger.info(f"Closing lingering open position #{pos.id} ({pos.symbol} {pos.direction})")
            pos.status = "closed"
            pos.closed_at = now
            pos.exit_reason = "data_healing"
            closed_pos_count += 1

        # 2. Close any open paper trade records
        open_papers = (
            (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open"))).scalars().all()
        )
        for paper in open_papers:
            logger.info(f"Closing lingering paper trade #{paper.id} ({paper.symbol})")
            paper.status = "closed"
            paper.closed_at = now
            paper.exit_reason = "data_healing"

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

        # 5. Check and clear physical disk kill switch flag
        from monika.core.paths import DATA_DIR

        disk_flag = DATA_DIR / "kill_switch.flag"
        if disk_flag.exists():
            if dry_run:
                logger.info(f"[DRY-RUN] Found disk kill switch flag at {disk_flag}. Would remove it with --confirm.")
            else:
                try:
                    disk_flag.unlink(missing_ok=True)
                    logger.info(f"Removed disk kill switch flag at {disk_flag}")
                except Exception as flag_err:
                    logger.error(f"Failed removing disk kill switch flag: {flag_err}")

        # 6. Log audit trail
        session.add(
            ActivityLog(
                category="system",
                description=f"Data healing executed: closed {closed_pos_count} lingering positions, cleared kill_switch latch and pause flags.",
                actor="heal_script",
            )
        )

        if dry_run:
            logger.info(
                f"[DRY-RUN COMPLETE] Would close {closed_pos_count} positions and reset kill switch. "
                "No changes committed. Pass --confirm to apply."
            )
        else:
            await session.commit()
            logger.info(
                f"Data healing completed successfully. {closed_pos_count} positions closed, kill switch latch cleared."
            )


def main():
    parser = argparse.ArgumentParser(description="Heal kill switch latch and linger positions in Monika.")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Explicitly confirm applying healing changes to the database. Default is preview (dry-run).",
    )
    args = parser.parse_args()
    asyncio.run(heal(dry_run=not args.confirm))


if __name__ == "__main__":
    main()
