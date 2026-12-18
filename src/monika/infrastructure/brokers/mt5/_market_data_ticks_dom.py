# ==============================================================================
# File: infrastructure/brokers/mt5/_market_data_ticks_dom.py
# ==============================================================================

"""OHLCV batch sync, live quote, margin calculation, sub-second tick poller, and DOM helpers for MT5MarketDataComponent."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import functools
import inspect
import logging
import threading
import time
from typing import Any, Optional

import numpy as np
import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession


async def copy_rates_range(
    client: Any,
    symbol: str,
    timeframe: str,
    date_from: Any,
    date_to: Any,
    chunk_days: int = 7,
) -> Optional[pd.DataFrame]:
    """Ambil bar OHLCV dalam rentang tanggal tertentu dari MT5 dengan micro-chunking (C-3)."""
    from datetime import timedelta

    from monika.infrastructure.brokers.mt5 import market_data as _md

    if not await client.ensure_connected():
        return None
    tf_const = client._resolve_timeframe(timeframe)
    if tf_const is None:
        _md.logger.error(f"Unknown timeframe: {timeframe}")
        return None

    broker_offset = await client.get_broker_utc_offset_seconds()
    if not isinstance(broker_offset, (int, float)):
        broker_offset = 0
    dt_from_broker = date_from + timedelta(seconds=broker_offset) if isinstance(date_from, datetime) else date_from
    dt_to_broker = date_to + timedelta(seconds=broker_offset) if isinstance(date_to, datetime) else date_to

    is_datetime_range = isinstance(dt_from_broker, datetime) and isinstance(dt_to_broker, datetime)
    if is_datetime_range and (dt_to_broker - dt_from_broker) > timedelta(days=chunk_days):
        collected_rates = []
        curr_start = dt_from_broker
        while curr_start < dt_to_broker:
            curr_end = min(curr_start + timedelta(days=chunk_days), dt_to_broker)
            rates = await client._run(
                _md._copy_rates_range, symbol, tf_const, curr_start, curr_end, priority=_md.PRIORITY_BACKGROUND
            )
            if rates is not None and len(rates) > 0:
                collected_rates.append(rates)
            curr_start = curr_end
            await asyncio.sleep(0)

        if not collected_rates:
            _md.logger.warning(f"No OHLCV range data returned for {symbol}/{timeframe}")
            return None
        if all(isinstance(r, np.ndarray) and r.dtype.names is not None for r in collected_rates):
            cat = collected_rates[0] if len(collected_rates) == 1 else np.concatenate(collected_rates)
            _, uniq_idx = np.unique(cat["time"], return_index=True)
            df = pd.DataFrame(cat[uniq_idx])
        else:
            df = (
                pd.concat([pd.DataFrame(r) for r in collected_rates], ignore_index=True)
                .drop_duplicates(subset=["time"])
                .sort_values("time")
            )
    else:
        rates = await client._run(
            _md._copy_rates_range, symbol, tf_const, dt_from_broker, dt_to_broker, priority=_md.PRIORITY_BACKGROUND
        )
        if rates is None or len(rates) == 0:
            _md.logger.warning(f"No OHLCV range data returned for {symbol}/{timeframe}")
            return None
        df = pd.DataFrame(rates)

    df["time"] = pd.to_datetime(df["time"] - broker_offset, unit="s", utc=True)
    df = df.rename(columns={"tick_volume": "volume"})
    return pd.DataFrame(df[["time", "open", "high", "low", "close", "volume"]].copy())


async def fetch_and_save_all(
    client: Any,
    session: AsyncSession,
    symbols: list[str],
    timeframes: list[str],
    count: int = 500,
    counts_by_pair: Optional[dict[tuple[str, str], int]] = None,
) -> dict[str, int]:
    """Utilitas: Ambil dan simpan OHLCV untuk semua kombinasi simbol+timeframe."""
    from monika.infrastructure.brokers.mt5 import market_data as _md
    from monika.infrastructure.brokers.mt5.constants import _OHLCV_IPC_TIMEOUT_CTX

    results: dict[str, int] = {}
    failed_keys: set[str] = set()
    client._last_fetch_failed_keys = failed_keys

    for symbol in symbols:
        for tf in timeframes:
            key = f"{symbol}/{tf}"
            pair_count = counts_by_pair.get((symbol, tf), count) if counts_by_pair else count
            tok = _OHLCV_IPC_TIMEOUT_CTX.set(18.0 if pair_count <= 300 else None)
            try:
                df = await client.get_ohlcv(symbol, tf, pair_count)
                if df is not None:
                    n = await client.save_ohlcv(session, symbol, tf, df)
                    results[key] = n
                else:
                    failed_keys.add(key)
                    results[key] = 0
            except Exception as e:
                failed_keys.add(key)
                _md.logger.error(f"Failed to fetch/save {key}: {e}")
                try:
                    await session.rollback()
                    from monika.infrastructure.database.safe_ops import _safe_expunge_all

                    await _safe_expunge_all(session)
                except Exception as exc:
                    logging.getLogger(__name__).debug("Tick DOM backfill session rollback skipped: %s", exc)
                results[key] = 0
            finally:
                _OHLCV_IPC_TIMEOUT_CTX.reset(tok)
    total_bars = sum(results.values())
    _md.logger.info(f"OHLCV data sync complete: {len(results)} pairs ({total_bars} bars saved/updated)")
    return results


async def get_current_price(client: Any, symbol: str) -> Optional[dict[str, Any]]:
    """Ambil harga bid/ask terkini untuk suatu simbol."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if not await client.ensure_connected():
        return None
    tick = await client._run(_md._get_last_tick, symbol)
    if tick is None:
        return None
    broker_offset = int(client._broker_utc_offset_seconds or 0)
    if broker_offset == 0 and isinstance(getattr(client, "settings", None), dict):
        mt5_cfg = client.settings.get("trading", {}).get("mt5", {}) or client.settings.get("mt5", {})
        if isinstance(mt5_cfg, dict) and mt5_cfg.get("broker_utc_offset_hours") is not None:
            try:
                broker_offset = await client.get_broker_utc_offset_seconds()
            except Exception:
                broker_offset = 0
    return {
        "symbol": symbol,
        "bid": tick.bid,
        "ask": tick.ask,
        "last": tick.last,
        "time": datetime.fromtimestamp(tick.time - broker_offset, tz=timezone.utc),
        "fetched_at": time.time(),
    }


async def calc_margin(
    client: Any,
    symbol: str,
    lot: float,
    action: str = "buy",
    price: Optional[float] = None,
) -> dict[str, Any]:
    """Calculates margin requirement using MT5 order_calc_margin with equity/commodity-safe fallback."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    clean_sym = symbol.strip().upper()
    margin = None
    if await client.ensure_connected():
        try:
            from .constants import _resolve_broker_symbol

            use_isolated = bool(getattr(client, "_uses_process_isolation", lambda: False)())
            broker_sym = None if use_isolated else _resolve_broker_symbol(clean_sym)

            margin, calc_px = await client._run(
                functools.partial(_md._calc_margin_sync, clean_sym, action, float(lot), price, broker_sym),
                priority=_md.PRIORITY_STANDARD,
            )
            if calc_px and (price is None or price <= 0):
                price = calc_px
        except Exception as e:
            _md.logger.debug(f"[{clean_sym}] MT5 order_calc_margin failed: {e}")

    if margin is None:
        from monika.domain.market.instrument_identity import is_equity_cfd_symbol
        from monika.domain.risk.position_sizing import get_instrument_spec

        spec = get_instrument_spec(clean_sym)
        if spec is None:
            _md.logger.warning(f"[{clean_sym}] Margin calculation failed-closed: unknown instrument specification")
            return {
                "symbol": clean_sym,
                "lot_size": lot,
                "action": action.upper(),
                "price": price,
                "required_margin_usd": None,
                "currency": "USD",
                "error": f"Unknown instrument specification: {clean_sym}",
            }
        contract = spec.contract_size
        if price is None or float(price) <= 0.0:
            _md.logger.warning(f"[{clean_sym}] Margin calculation failed-closed: live price unavailable")
            return {
                "symbol": clean_sym,
                "lot_size": lot,
                "action": action.upper(),
                "price": price,
                "required_margin_usd": None,
                "currency": "USD",
                "error": f"Live price unavailable for margin calculation on {clean_sym}",
            }
        notional = float(lot) * contract * float(price)
        if is_equity_cfd_symbol(clean_sym):
            trading_cfg = client.settings.get("trading", {}) if isinstance(client.settings, dict) else {}
            raw_rate = trading_cfg.get("equity_cfd_margin_rate")
            raw_eq_lev = trading_cfg.get("equity_cfd_leverage")
            if raw_rate is not None and float(raw_rate) > 0.0:
                margin = round(notional * float(raw_rate), 2)
            elif raw_eq_lev is not None and float(raw_eq_lev) >= 1.0:
                margin = round(notional / float(raw_eq_lev), 2)
            else:
                _md.logger.warning(
                    f"[{clean_sym}] Equity CFD margin calculation failed-closed: MT5 order_calc_margin unavailable and no explicit margin_rate configured"
                )
                return {
                    "symbol": clean_sym,
                    "lot_size": lot,
                    "action": action.upper(),
                    "price": price,
                    "required_margin_usd": None,
                    "currency": "USD",
                    "error": f"Live MT5 margin calculation unavailable for equity CFD {clean_sym}",
                }
        else:
            leverage = float(client.settings.get("trading", {}).get("default_leverage", 100.0))
            margin = round(notional / max(leverage, 1.0), 2)

    return {
        "symbol": clean_sym,
        "lot_size": lot,
        "action": action.upper(),
        "price": price,
        "required_margin_usd": margin,
        "currency": "USD",
    }


def start_tick_poller(
    client: Any,
    symbols: Optional[list[str]] = None,
    interval_seconds: Optional[float] = None,
    event_bus: Optional[Any] = None,
    loop: Optional[asyncio.AbstractEventLoop] = None,
) -> None:
    """Start sub-second micro-batch tick poller thread (MEDIUM-5)."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if client._tick_poller_thread and client._tick_poller_thread.is_alive():
        _md.logger.debug("[MT5Client] Tick poller thread is already running.")
        return

    if interval_seconds is not None:
        client._poller_interval = max(0.05, min(interval_seconds, 2.0))

    target_symbols = symbols or client.settings.get("trading", {}).get(
        "asset_universe",
        ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "BTCUSD", "XTIUSD", "XBRUSD"],
    )

    if event_bus is None:
        try:
            from monika.core.primitives.event_bus import get_event_bus

            event_bus = get_event_bus()
        except Exception:
            event_bus = None

    target_loop = loop
    if target_loop is None:
        try:
            target_loop = asyncio.get_running_loop()
        except RuntimeError:
            target_loop = None

    client._tick_poller_stop_event = threading.Event()
    client._tick_poller_thread = threading.Thread(
        target=client._tick_poller_worker,
        args=(target_symbols, client._poller_interval, event_bus, target_loop),
        name="MT5TickPoller",
        daemon=True,
    )
    client._tick_poller_thread.start()
    _md.logger.info(
        f"[MT5Client] Sub-second tick poller started (interval={client._poller_interval}s, symbols={len(target_symbols)})"
    )


def stop_tick_poller(client: Any) -> None:
    """Stop sub-second micro-batch tick poller thread."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if client._tick_poller_stop_event is not None:
        client._tick_poller_stop_event.set()
    if client._tick_poller_thread and client._tick_poller_thread.is_alive():
        client._tick_poller_thread.join(timeout=1.0)
    client._tick_poller_thread = None
    client._tick_poller_stop_event = None
    _md.logger.info("[MT5Client] Sub-second tick poller stopped.")


def fetch_ticks_sync(client: Any, symbols: list[str]) -> list[tuple[str, Any]]:
    """Fetch latest ticks synchronously for a list of symbols."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    _ = client
    results: list[tuple[str, Any]] = []
    for symbol in symbols:
        try:
            tick = _md._get_last_tick(symbol)
            if tick is not None:
                results.append((symbol, tick))
        except Exception as sym_err:
            _md.logger.debug(f"[MT5TickPoller] Error sampling {symbol}: {sym_err}")
    return results


async def poll_ticks(client: Any, symbols: list[str], chunk_size: int = 48) -> list[tuple[str, Any]]:
    """Fetch latest ticks asynchronously in bounded chunks (<= 48) through the serialized worker queue."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if not symbols:
        return []
    collected: list[tuple[str, Any]] = []
    step = max(1, min(int(chunk_size), 48))
    for start in range(0, len(symbols), step):
        chunk = symbols[start : start + step]
        res = await client._run(client._fetch_ticks_sync, chunk, priority=_md.PRIORITY_NORMAL, timeout=5.0)
        if isinstance(res, list):
            collected.extend(res)
    return collected


def tick_poller_worker(
    client: Any,
    symbols: list[str],
    interval_seconds: float,
    event_bus: Optional[Any],
    loop: Optional[asyncio.AbstractEventLoop],
) -> None:
    """Worker loop executing on a dedicated thread for sub-second tick polling."""
    from monika.core.primitives.event_bus import TickPriceEvent
    from monika.infrastructure.brokers.mt5 import market_data as _md

    stop_event = client._tick_poller_stop_event
    last_broker_ts_by_symbol: dict[str, float] = {}

    while stop_event and not stop_event.is_set():
        try:
            if client._connected:
                pw = getattr(client, "_process_worker", None)
                if pw is not None and getattr(pw, "circuit_open", False):
                    stop_event.wait(interval_seconds)
                    continue
                if loop and loop.is_running():
                    fut = asyncio.run_coroutine_threadsafe(client._poll_ticks(symbols), loop)
                    try:
                        ticks = fut.result(timeout=5.5)
                    except Exception:
                        fut.cancel()
                        raise
                else:
                    ticks = client._fetch_ticks_sync(symbols)
                broker_offset = int(getattr(client, "_broker_utc_offset_seconds", 0) or 0)
                now_ts = time.time()
                for symbol, tick in ticks:
                    try:
                        bid = float(getattr(tick, "bid", 0.0) or 0.0)
                        ask = float(getattr(tick, "ask", 0.0) or 0.0)
                        last = float(getattr(tick, "last", 0.0) or 0.0)
                        if bid <= 0 and ask <= 0:
                            continue
                        raw_ts = getattr(tick, "time", None)
                        broker_ts: Optional[float] = None
                        if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) and raw_ts > 0:
                            broker_ts = float(raw_ts) - broker_offset
                            if (now_ts - broker_ts) > 259200.0:
                                _md.logger.debug(
                                    "[MT5TickPoller] Dropping stale tick for %s (age=%.0fs)",
                                    symbol,
                                    now_ts - broker_ts,
                                )
                                continue
                            prev_ts = last_broker_ts_by_symbol.get(symbol)
                            if prev_ts is not None and broker_ts < prev_ts:
                                _md.logger.debug("[MT5TickPoller] Dropping regressed tick timestamp for %s", symbol)
                                continue
                            last_broker_ts_by_symbol[symbol] = broker_ts
                        prev = client._last_ticks.get(symbol)
                        if prev is None or prev[0] != bid or prev[1] != ask:
                            client._last_ticks[symbol] = (bid, ask)
                            spread = round(ask - bid, 5) if ask > bid else 0.0
                            if broker_ts is not None:
                                evt = TickPriceEvent(
                                    symbol=symbol,
                                    bid=bid,
                                    ask=ask,
                                    last=last,
                                    spread=spread,
                                    timestamp=datetime.fromtimestamp(broker_ts, tz=timezone.utc),
                                )
                            else:
                                evt = TickPriceEvent(
                                    symbol=symbol,
                                    bid=bid,
                                    ask=ask,
                                    last=last,
                                    spread=spread,
                                )
                            if event_bus:
                                if loop and loop.is_running():
                                    event_bus.publish_threadsafe(evt, loop=loop)
                                else:
                                    try:
                                        subs = event_bus.get_subscribers(type(evt))
                                        for s in subs:
                                            if not inspect.iscoroutinefunction(s.handler):
                                                s.handler(evt)
                                    except Exception as exc:
                                        logging.getLogger(__name__).debug(
                                            "Non-fatal sync tick event subscriber error: %s", exc
                                        )
                    except Exception as sym_err:
                        _md.logger.debug(f"[MT5TickPoller] Error processing tick for {symbol}: {sym_err}")
        except Exception as loop_err:
            _md.logger.debug(f"[MT5TickPoller] Poller iteration error: {loop_err}")

        stop_event.wait(interval_seconds)


async def calculate_dom_vwap(client: Any, symbol: str, direction: str, volume: float) -> dict[str, Any]:
    """Calculates L2 DOM ladder walk VWAP and expected slippage for orders."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if not await client.ensure_connected():
        return {"has_dom": False, "vwap": None, "slippage_pts": 0.0, "filled_pct": 1.0}
    return await client._run(_md._calculate_dom_vwap, symbol, direction, volume, priority=_md.PRIORITY_NORMAL)


def timeframe_to_mt5(client: Any, timeframe: str) -> int:
    """Map timeframe string to MT5 timeframe integer constant."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    _ = client
    tf_map = _md._build_timeframe_map()
    return tf_map.get(timeframe.upper(), 16385)


def resolve_timeframe(client: Any, tf_str: str) -> Optional[int]:
    """Ubah string timeframe (mis: H1) menjadi konstanta MT5."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if not client._timeframe_map:
        try:
            client._timeframe_map = _md._build_timeframe_map()
        except Exception as e:
            _md.logger.warning(f"Failed to build MT5 timeframe map: {e}")
            return None
    return client._timeframe_map.get(tf_str.upper())


async def market_book_add(client: Any, symbol: str) -> bool:
    """Subscribe to Level 2 Market Depth (DOM) for symbol."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if not await client.ensure_connected():
        return False
    return await client._run(_md._market_book_add, symbol, timeout=3.0)


async def market_book_get(client: Any, symbol: str) -> Any:
    """Fetch Level 2 Market Depth (DOM) snapshot for symbol."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if not await client.ensure_connected():
        return None
    return await client._run(_md._market_book_get, symbol, timeout=3.0)


async def market_book_release(client: Any, symbol: str) -> bool:
    """Unsubscribe from Level 2 Market Depth (DOM) for symbol."""
    from monika.infrastructure.brokers.mt5 import market_data as _md

    if not client._connected:
        return False
    return await client._run(_md._market_book_release, symbol, timeout=3.0)
