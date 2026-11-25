# ==============================================================================
# File: scripts/sync_deep_history_mt5.py
# Deep Historical Multi-Timeframe Data Synchronization from MT5
# ==============================================================================

"""
Deep historical data synchronizer for Monika.
Pulls up to 2.5 years of real market tick data across M15, H1, H4, and D1
directly from the active MT5 terminal and bulk-upserts into PostgreSQL.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = (
    Path(__file__).resolve().parents[2]
    if Path(__file__).resolve().parent.name == "ops"
    else Path(__file__).resolve().parent.parent
)
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import MetaTrader5 as mt5
import pandas as pd
from sqlalchemy.dialects.postgresql import insert

from monika.core.config.settings import load_settings
from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import PriceOHLCV
from monika.interfaces.cli.platform_compat import ensure_utf8_streams

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("SyncDeepHistory")

SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "XTIUSD", "XBRUSD", "BTCUSD"]
TF_SPECS = [
    ("D1", mt5.TIMEFRAME_D1, 1500),
    ("H4", mt5.TIMEFRAME_H4, 4500),
    ("H1", mt5.TIMEFRAME_H1, 15000),
    ("M15", mt5.TIMEFRAME_M15, 60000),
]
BATCH_SIZE = 1500


async def upsert_candles(session, records: list[dict[str, Any]]) -> int:
    if not records:
        return 0

    stmt = insert(PriceOHLCV).values(records)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_price_sym_tf_ts",
        set_={
            "open": stmt.excluded.open,
            "high": stmt.excluded.high,
            "low": stmt.excluded.low,
            "close": stmt.excluded.close,
            "volume": stmt.excluded.volume,
            "canonical_timestamp": stmt.excluded.canonical_timestamp,
        },
    )
    res = await session.execute(stmt)
    await session.commit()
    return len(records)


async def sync_symbol_tf(symbol: str, tf_str: str, tf_const: int, count: int, *, confirm: bool = False) -> int:
    t0 = time.time()
    rates = mt5.copy_rates_from_pos(symbol, tf_const, 0, count)
    if rates is None or len(rates) == 0:
        logger.warning(f"[{symbol} {tf_str}] No data returned from MT5")
        return 0

    n_bars = len(rates)
    if not confirm:
        logger.info(f"[{symbol} {tf_str}] DRY-RUN: Fetched {n_bars} bars from MT5 (pass --confirm to upsert).")
        return n_bars
    logger.info(f"[{symbol} {tf_str}] Fetched {n_bars} bars from MT5. Preparing records...")

    # Vectorized conversion using pandas — subtract active broker UTC offset before UTC conversion
    df = pd.DataFrame(rates)
    offset_sec = BrokerTimeResolver.resolve_offset_seconds(load_settings())
    dts = pd.to_datetime(df["time"] - offset_sec, unit="s", utc=True)
    opens = df["open"].values
    highs = df["high"].values
    lows = df["low"].values
    closes = df["close"].values
    volumes = df["tick_volume"].values.astype(float)

    records: list[dict[str, Any]] = []
    for i in range(n_bars):
        ts_dt = dts[i].to_pydatetime()
        canonical_ts = BrokerTimeResolver.to_canonical_bar_timestamp(ts_dt, tf_str, offset_seconds=offset_sec)
        records.append(
            {
                "symbol": symbol,
                "timeframe": tf_str,
                "timestamp": ts_dt,
                "canonical_timestamp": canonical_ts,
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "volume": float(volumes[i]),
            }
        )

    # Bulk insert in chunks
    total_saved = 0
    async with get_session() as session:
        for b_idx in range(0, len(records), BATCH_SIZE):
            chunk = records[b_idx : b_idx + BATCH_SIZE]
            saved = await upsert_candles(session, chunk)
            total_saved += saved

    elapsed = time.time() - t0
    logger.info(f"[{symbol} {tf_str}] Upserted {total_saved} bars in {elapsed:.2f}s")
    return total_saved


async def main():
    ensure_utf8_streams()
    parser = argparse.ArgumentParser(description="Deep historical multi-timeframe data sync from MT5.")
    parser.add_argument(
        "--dry-run", action="store_true", default=True, help="Preview bar counts without writing to DB."
    )
    parser.add_argument("--confirm", action="store_true", default=False, help="Execute PostgreSQL bulk upserts.")
    args = parser.parse_args()

    if not mt5.initialize():
        logger.error(f"Failed to initialize MT5: {mt5.last_error()}")
        sys.exit(1)

    mode_str = "CONFIRM WRITE" if args.confirm else "DRY-RUN PREVIEW"
    logger.info(f"MT5 initialized successfully. Starting deep history synchronization ({mode_str})...")
    start_total = time.time()
    grand_total = 0

    try:
        for symbol in SYMBOLS:
            for tf_str, tf_const, count in TF_SPECS:
                saved = await sync_symbol_tf(symbol, tf_str, tf_const, count, confirm=args.confirm)
                grand_total += saved
    finally:
        mt5.shutdown()

    total_time = time.time() - start_total
    logger.info(
        f"Deep synchronization finished! Total bars ({mode_str}): {grand_total} across {len(SYMBOLS)} symbols in {total_time:.2f}s"
    )


if __name__ == "__main__":
    asyncio.run(main())
