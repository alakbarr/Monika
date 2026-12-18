"""Clean-shutdown flag inspection and atomic shutdown snapshot persistence."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from typing import Any, Sequence

from monika.core.paths import atomic_write_text, get_data_dir

logger = logging.getLogger("TradingAgent.Main")


def consume_clean_shutdown_flag() -> None:
    """Inspect and clear `clean_shutdown.flag` written by the previous graceful stop."""
    try:
        cs_flag = get_data_dir() / "clean_shutdown.flag"
        if cs_flag.exists():
            prev_ts = cs_flag.read_text(encoding="utf-8").strip()
            cs_flag.unlink(missing_ok=True)
            logger.info(f"[Lifecycle] Previous shutdown was clean (at {prev_ts}).")
        else:
            logger.info("[Lifecycle] No clean_shutdown.flag found — running crash-safe boot recovery.")
    except Exception as cs_err:
        logger.debug(f"[Lifecycle] clean_shutdown.flag check skipped: {cs_err}")


async def write_shutdown_snapshot(open_positions: Sequence[Any], telegram_bot: Any = None) -> None:
    """Persist open broker positions atomically to `last_shutdown_snapshot.json` and warn via Telegram."""
    snapshot_dir = get_data_dir()
    snapshot = {
        "shutdown_at": datetime.now(timezone.utc).isoformat(),
        "open_positions": [
            {
                "ticket": p.ticket,
                "symbol": p.symbol,
                "direction": p.direction,
                "entry": p.entry_price,
                "sl": p.sl,
                "tp": p.tp,
            }
            for p in open_positions
        ],
    }

    def _write() -> None:
        atomic_write_text(snapshot_dir / "last_shutdown_snapshot.json", json.dumps(snapshot, indent=2))

    await asyncio.to_thread(_write)
    logger.info(f"Shutdown snapshot saved: {len(open_positions)} open positions")
    if open_positions and telegram_bot is not None:
        pos_summary = "\n".join(
            f"• {p.symbol} {p.direction.upper()} {p.volume}L @ {p.entry_price} (SL:{p.sl})" for p in open_positions
        )
        await telegram_bot.send_notification(
            f"[PERINGATAN] *Agent SHUTDOWN dengan posisi terbuka:*\n{pos_summary}\n\n"
            f"EA Dead-Man's Switch akan memproteksi posisi ini.\n"
            f"MT5 terminal JANGAN ditutup!"
        )


async def finalize_http_and_telegram(tg_task: Any) -> None:
    """Close shared HTTP pools and cancel the background Telegram polling task."""
    try:
        from monika.core.container import resolve_port
        from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort

        await resolve_port("orchestrator_store", OrchestratorStorePort).close_http_client_pools()
        logger.info("  [OK] HTTP connection pool closed")
    except Exception as http_err:
        logger.warning(f"  [WARN] HTTP client pool close error: {http_err}")

    if tg_task and not tg_task.done():
        tg_task.cancel()
        try:
            await asyncio.wait_for(tg_task, timeout=5.0)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling() > 0:
                raise
            logger.debug("Telegram shutdown task cancelled cleanly.")
        except asyncio.TimeoutError as exc:
            logger.debug(f"Telegram shutdown wait timed out: {exc}")
