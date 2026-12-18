"""
Market data, ticks, OHLCV ingestion, DOM VWAP, and tick polling logic for MT5Client.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import time
from typing import Any, Optional

import numpy as np
import pandas as pd
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import PriceOHLCV

from ._market_data_ticks_dom import (
    calc_margin as _calc_margin_helper,
    calculate_dom_vwap as _calculate_dom_vwap_helper,
    copy_rates_range as _copy_rates_range_helper,
    fetch_and_save_all as _fetch_and_save_all_helper,
    fetch_ticks_sync as _fetch_ticks_sync_helper,
    get_current_price as _get_current_price_helper,
    market_book_add as _market_book_add_helper,
    market_book_get as _market_book_get_helper,
    market_book_release as _market_book_release_helper,
    poll_ticks as _poll_ticks_helper,
    resolve_timeframe as _resolve_timeframe_helper,
    start_tick_poller as _start_tick_poller_helper,
    stop_tick_poller as _stop_tick_poller_helper,
    tick_poller_worker as _tick_poller_worker_helper,
    timeframe_to_mt5 as _timeframe_to_mt5_helper,
)
from .base import MT5ClientBase
from .constants import (
    _OHLCV_IPC_TIMEOUT_CTX,
    MT5PreemptedError,
    MT5QueueExpiredError,
    PRIORITY_BACKGROUND,
    PRIORITY_NORMAL,
    PRIORITY_STANDARD,
    _build_timeframe_map,
    logger,
)
from .primitives import (
    _calculate_dom_vwap,
    _calc_margin_sync,
    _copy_rates_from_pos,
    _copy_rates_range,
    _copy_ticks_range,
    _fetch_ticks_sync_worker,
    _get_account_info,
    _get_all_tradable_symbols,
    _get_last_tick,
    _get_symbol_info,
    _get_terminal_info,
    _market_book_add,
    _market_book_get,
    _market_book_release,
    _probe_broker_ticks,
)

_EXPORTED_SEAMS = (
    timedelta,
    time,
    PRIORITY_NORMAL,
    _build_timeframe_map,
    _calculate_dom_vwap,
    _calc_margin_sync,
    _copy_rates_range,
    _fetch_ticks_sync_worker,
    _get_terminal_info,
    _market_book_add,
    _market_book_get,
    _market_book_release,
    _probe_broker_ticks,
)


class MT5MarketDataComponent(MT5ClientBase):
    """Mixin providing market quotes, rates caching, DOM book depth, and tick poller."""

    async def get_account_info(self) -> Optional[dict[str, Any]]:
        """Ambil info akun sebagai dict, atau None jika tidak terkoneksi."""
        if not await self.ensure_connected():
            return None
        info = await self._run(_get_account_info, priority=PRIORITY_STANDARD)
        if info is None:
            return None
        curr_str = str(getattr(info, "currency", "")).upper()
        server_str = str(getattr(info, "server", "")).lower()
        cfg_cent = False
        if hasattr(self, "settings") and isinstance(self.settings, dict):
            cfg_cent = bool(self.settings.get("trading", {}).get("risk", {}).get("is_cent_account", False))
        is_cent = cfg_cent or (curr_str in ("USC", "EUCC", "GBPC", "CENT", "GLD")) or ("cent" in server_str)
        norm_factor = 100.0 if is_cent else 1.0

        margin_mode_raw = getattr(info, "margin_mode", 2)
        margin_mode_str = "hedging" if margin_mode_raw == 2 else ("netting" if margin_mode_raw in (0, 1) else "hedging")

        term_info = getattr(self, "_cached_terminal_info", None)
        terminal_connected = bool(getattr(term_info, "connected", True)) if term_info is not None else True
        _, expected_acc, _, _ = self.get_current_gateway_params()
        logged_login = int(getattr(info, "login", 0) or 0)
        account_mismatch = bool(expected_acc > 0 and logged_login != expected_acc)

        return {
            "login": info.login,
            "balance": info.balance,
            "equity": info.equity,
            "margin": info.margin,
            "free_margin": info.margin_free,
            "margin_level": info.margin_level,
            "currency": info.currency,
            "leverage": info.leverage,
            "margin_mode": margin_mode_str,
            "allow_hedging": (margin_mode_str == "hedging"),
            "server": info.server,
            "trade_mode": getattr(info, "trade_mode", 0),
            "is_demo": getattr(info, "trade_mode", 0) == 0,
            "is_cent_account": is_cent,
            "terminal_connected": terminal_connected,
            "account_mismatch": account_mismatch,
            "normalized_balance": float(info.balance) / norm_factor,
            "normalized_equity": float(info.equity) / norm_factor,
        }

    async def get_terminal_info(self) -> Optional[Any]:
        """Ambil info status terminal MT5 secara terisolasi."""
        if not await self.ensure_connected():
            return None
        info = await self._run(_get_terminal_info, priority=PRIORITY_STANDARD, timeout=3.0)
        if info is not None:
            self._cached_terminal_info = info
        return info

    async def get_symbol_info(self, symbol: str) -> Optional[dict[str, Any]]:
        """Ambil metadata simbol sebagai dict, atau None jika simbol tidak ditemukan."""
        if not await self.ensure_connected():
            return None
        info = await self._run(_get_symbol_info, symbol, priority=PRIORITY_STANDARD)
        if info is None:
            return None
        return {
            "symbol": info.name,
            "digits": info.digits,
            "point": info.point,
            "tick_size": info.trade_tick_size,
            "tick_value": info.trade_tick_value,
            "trade_tick_size": info.trade_tick_size,
            "trade_tick_value": info.trade_tick_value,
            "contract_size": info.trade_contract_size,
            "trade_contract_size": info.trade_contract_size,
            "volume_min": info.volume_min,
            "volume_max": info.volume_max,
            "volume_step": info.volume_step,
            "bid": info.bid,
            "ask": info.ask,
            "spread": info.spread,
            "swap_long": getattr(info, "swap_long", 0.0),
            "swap_short": getattr(info, "swap_short", 0.0),
            "swap_mode": getattr(info, "swap_mode", 1),
            "margin_initial": getattr(info, "margin_initial", 0.0),
            "stops_level": getattr(info, "trade_stops_level", 0),
            "trade_stops_level": getattr(info, "trade_stops_level", 0),
        }

    async def get_all_tradable_symbols(self) -> list[dict[str, Any]]:
        """Discover all active tradable MT5 symbols from broker catalog."""
        if not await self.ensure_connected():
            return []
        rows = await self._run(_get_all_tradable_symbols, priority=PRIORITY_STANDARD)
        return list(rows) if rows else []

    async def get_spread(self, symbol: str) -> dict[str, Any]:
        """Ambil snapshot spread terkini untuk simbol yang diberikan."""
        sym_info = await self.get_symbol_info(symbol)
        if sym_info is not None:
            bid = float(sym_info.get("bid") or 0.0)
            ask = float(sym_info.get("ask") or 0.0)
            point = float(sym_info.get("point") or 0.00001)
            spread_pts = float(sym_info.get("spread") or 0.0)
            spread_cost = (ask - bid) if (ask > 0.0 and bid > 0.0 and ask >= bid) else (spread_pts * point)
            return {
                "symbol": symbol,
                "spread_points": sym_info.get("spread", 0),
                "spread": sym_info.get("spread", 0),
                "spread_cost": spread_cost,
                "bid": bid,
                "ask": ask,
                "point": point,
            }
        return {
            "symbol": symbol,
            "spread_points": 0,
            "spread": 0,
            "spread_cost": 0.0,
            "error": "Symbol not found or disconnected",
        }

    async def get_latest_tick(self, symbol: str) -> Any:
        """Ambil tick terbaru (bid, ask, last, spread, time) untuk simbol tertentu."""
        if not await self.ensure_connected():
            return None

        if hasattr(self, "_run"):
            return await self._run(_get_last_tick, symbol, priority=PRIORITY_STANDARD)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _get_last_tick, symbol)

    async def copy_ticks_range(
        self,
        symbol: str,
        date_from: datetime,
        date_to: datetime,
        flags: int = 1,
    ) -> list[dict[str, Any]]:
        """Ambil array ticks historis dalam rentang waktu tertentu dari MT5."""
        if not await self.ensure_connected():
            return []

        broker_offset = (
            await self.get_broker_utc_offset_seconds() if hasattr(self, "get_broker_utc_offset_seconds") else 0
        )
        if hasattr(self, "_run"):
            return await self._run(
                _copy_ticks_range,
                symbol,
                date_from,
                date_to,
                flags,
                broker_offset,
                priority=PRIORITY_STANDARD,
            )
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _copy_ticks_range, symbol, date_from, date_to, flags, broker_offset)

    async def get_broker_utc_offset_seconds(self) -> int:
        """
        Hitung selisih detik antara broker server time MT5 dan UTC.
        Menggunakan central process-wide BrokerTimeResolver (fail-closed jika tidak terkonfigurasi).
        """
        from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver

        has_cfg_offset = False
        if isinstance(getattr(self, "settings", None), dict):
            mt5_cfg = self.settings.get("trading", {}).get("mt5", {}) or self.settings.get("mt5", {})
            has_cfg_offset = isinstance(mt5_cfg, dict) and mt5_cfg.get("broker_utc_offset_hours") is not None

        if self._broker_utc_offset_seconds is not None and not has_cfg_offset:
            return self._broker_utc_offset_seconds

        fresh_cached = BrokerTimeResolver.get_cached_offset_if_fresh(self.settings)
        if fresh_cached is not None:
            self._broker_utc_offset_seconds = fresh_cached
            return fresh_cached

        if (
            getattr(self, "_process_worker", None) is not None
            and getattr(self, "_uses_process_isolation", lambda: False)()
        ):
            raw_ticks = await self._run(_probe_broker_ticks, priority=PRIORITY_STANDARD, timeout=5.0)
            ticks_list = raw_ticks if isinstance(raw_ticks, list) else []
            offset = int(BrokerTimeResolver.resolve_offset_from_ticks(ticks_list, self.settings))
        elif hasattr(self, "_run") and getattr(self, "_worker_task", None) is not None:
            raw_offset = await self._run(
                BrokerTimeResolver.resolve_offset_seconds, self.settings, priority=PRIORITY_STANDARD
            )
            offset = int(raw_offset)
        else:
            raw_offset = await asyncio.to_thread(BrokerTimeResolver.resolve_offset_seconds, self.settings)
            offset = int(raw_offset)
        self._broker_utc_offset_seconds = offset
        return offset

    async def _copy_rates_with_retry(
        self,
        symbol: str,
        tf_const: int,
        start_pos: int,
        batch_count: int,
        timeframe: str,
        timeout: Optional[float],
    ) -> Any:
        run_kwargs: dict[str, Any] = {"priority": PRIORITY_BACKGROUND}
        if timeout is not None:
            run_kwargs["timeout"] = timeout
        try:
            try:
                return await self._run(_copy_rates_from_pos, symbol, tf_const, start_pos, batch_count, **run_kwargs)
            except MT5PreemptedError:
                await asyncio.sleep(0.15)
                return await self._run(_copy_rates_from_pos, symbol, tf_const, start_pos, batch_count, **run_kwargs)
        except MT5QueueExpiredError, MT5PreemptedError:
            raise
        except TimeoutError:
            await asyncio.sleep(0.2)
            retry_count = min(batch_count, 52) if timeframe.upper() == "W1" else batch_count
            return await self._run(_copy_rates_from_pos, symbol, tf_const, start_pos, retry_count, **run_kwargs)

    def _log_missing_ohlcv_throttled(self, symbol: str, timeframe: str) -> None:
        """Throttle repeated empty-OHLCV warnings per (symbol, timeframe) to max once per 15m."""
        warn_cache = getattr(self, "_empty_ohlcv_warn_mono", None)
        if not isinstance(warn_cache, dict):
            warn_cache = {}
            self._empty_ohlcv_warn_mono = warn_cache
        key = (str(symbol).upper(), str(timeframe).upper())
        now_m = time.monotonic()
        last_m = warn_cache.get(key)
        if last_m is None or (now_m - last_m) >= 900.0:
            warn_cache[key] = now_m
            logger.warning(f"No OHLCV data returned for {symbol}/{timeframe}")
        else:
            logger.debug(f"No OHLCV data returned for {symbol}/{timeframe}")

    async def get_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        count: int = 500,
        chunk_size: int = 300,
        timeout: Optional[float] = None,
    ) -> Optional[pd.DataFrame]:
        """Ambil bar OHLCV dari terminal MT5 dengan micro-chunking kooperatif (C-3)."""
        if not await self.ensure_connected():
            return None

        tf_const = self._resolve_timeframe(timeframe)
        if tf_const is None:
            logger.error(f"Unknown timeframe: {timeframe}")
            return None

        eff_timeout = timeout if timeout is not None else _OHLCV_IPC_TIMEOUT_CTX.get()
        if count <= chunk_size:
            rates = await self._copy_rates_with_retry(symbol, tf_const, 0, count, timeframe, eff_timeout)
            if rates is None or len(rates) == 0:
                self._log_missing_ohlcv_throttled(symbol, timeframe)
                return None
            df = pd.DataFrame(rates)
        else:
            collected_rates = []
            fetched = 0
            while fetched < count:
                current_batch = min(chunk_size, count - fetched)
                rates = await self._copy_rates_with_retry(
                    symbol, tf_const, fetched, current_batch, timeframe, eff_timeout
                )
                if rates is None or len(rates) == 0:
                    break
                collected_rates.append(rates)
                fetched += len(rates)
                if len(rates) < current_batch:
                    break
                await asyncio.sleep(0)

            if not collected_rates:
                self._log_missing_ohlcv_throttled(symbol, timeframe)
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

        broker_offset = await self.get_broker_utc_offset_seconds()
        if not isinstance(broker_offset, (int, float)):
            broker_offset = 0
        df["time"] = pd.to_datetime(df["time"] - broker_offset, unit="s", utc=True)
        df = df.rename(columns={"tick_volume": "volume"})
        out_df = pd.DataFrame(df[["time", "open", "high", "low", "close", "volume"]].copy())
        logger.debug(f"Fetched {len(out_df)} bars for {symbol}/{timeframe}")
        return out_df

    async def copy_rates_range(
        self,
        symbol: str,
        timeframe: str,
        date_from: Any,
        date_to: Any,
        chunk_days: int = 7,
    ) -> Optional[pd.DataFrame]:
        """Ambil bar OHLCV dalam rentang tanggal tertentu dari MT5 dengan micro-chunking (C-3)."""
        return await _copy_rates_range_helper(self, symbol, timeframe, date_from, date_to, chunk_days=chunk_days)

    async def get_rates(self, symbol: str, timeframe: str = "H4", count: int = 100) -> Any:
        """Ambil bar harga terakhir untuk simbol dan timeframe tertentu."""
        df = await self.get_ohlcv(symbol, timeframe, count)
        if df is not None and not df.empty:
            return df.to_dict(orient="records")
        return []

    async def save_ohlcv(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str,
        df: Optional[pd.DataFrame],
    ) -> int:
        """Simpan DataFrame OHLCV ke tabel price_ohlcv (insert bar baru / update bar berjalan)."""
        if df is None or df.empty:
            return 0

        from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver

        broker_offset = await self.get_broker_utc_offset_seconds()
        saved = 0
        parsed_rows: list[tuple[datetime, datetime, float, float, float, float, float]] = []

        times = df["time"]
        if hasattr(times, "dt"):
            dt_series = times.dt.to_pydatetime()
        else:
            dt_series = list(times)

        opens = df["open"].to_numpy(dtype=np.float64)
        highs = df["high"].to_numpy(dtype=np.float64)
        lows = df["low"].to_numpy(dtype=np.float64)
        closes = df["close"].to_numpy(dtype=np.float64)
        vols = df["volume"].to_numpy(dtype=np.float64)

        for i, raw_ts in enumerate(dt_series):
            if isinstance(raw_ts, pd.Timestamp):
                ts_dt = raw_ts.to_pydatetime()
            else:
                ts_dt = raw_ts
            if ts_dt.tzinfo is None:
                ts_dt = ts_dt.replace(tzinfo=timezone.utc)

            canonical_ts = BrokerTimeResolver.to_canonical_bar_timestamp(
                ts_dt, timeframe, offset_seconds=broker_offset, settings=self.settings
            )
            parsed_rows.append(
                (
                    ts_dt,
                    canonical_ts,
                    float(opens[i]),
                    float(highs[i]),
                    float(lows[i]),
                    float(closes[i]),
                    float(vols[i]),
                )
            )

        existing_by_canonical: dict[datetime, Any] = {}
        existing_by_legacy_ts: dict[datetime, Any] = {}
        use_bulk_lookup = False

        if len(parsed_rows) > 1:
            min_ts = min(min(r[0] for r in parsed_rows), min(r[1] for r in parsed_rows))
            max_ts = max(max(r[0] for r in parsed_rows), max(r[1] for r in parsed_rows))
            bulk_res = await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == timeframe)
                .where(
                    or_(
                        and_(PriceOHLCV.canonical_timestamp >= min_ts, PriceOHLCV.canonical_timestamp <= max_ts),
                        and_(
                            PriceOHLCV.canonical_timestamp.is_(None),
                            PriceOHLCV.timestamp >= min_ts,
                            PriceOHLCV.timestamp <= max_ts,
                        ),
                    )
                )
            )
            scalars_obj = bulk_res.scalars() if hasattr(bulk_res, "scalars") else None
            bulk_rows = scalars_obj.all() if scalars_obj is not None and hasattr(scalars_obj, "all") else None
            if isinstance(bulk_rows, list):
                use_bulk_lookup = True
                for rec in bulk_rows:
                    c_ts = getattr(rec, "canonical_timestamp", None)
                    r_ts = getattr(rec, "timestamp", None)
                    if c_ts is not None:
                        existing_by_canonical[c_ts] = rec
                    elif r_ts is not None:
                        existing_by_legacy_ts[r_ts] = rec

        for ts_dt, canonical_ts, r_open, r_high, r_low, r_close, r_vol in parsed_rows:
            if use_bulk_lookup:
                existing_record = existing_by_canonical.get(canonical_ts) or existing_by_legacy_ts.get(ts_dt)
            else:
                exists = await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe == timeframe)
                    .where(
                        or_(
                            PriceOHLCV.canonical_timestamp == canonical_ts,
                            and_(PriceOHLCV.canonical_timestamp.is_(None), PriceOHLCV.timestamp == ts_dt),
                        )
                    )
                    .limit(1)
                )
                existing_record = exists.scalar_one_or_none()

            if existing_record is not None:
                if existing_record.canonical_timestamp is None:
                    existing_record.canonical_timestamp = canonical_ts
                if (
                    existing_record.close != r_close
                    or existing_record.high != r_high
                    or existing_record.low != r_low
                    or existing_record.open != r_open
                    or existing_record.volume != r_vol
                ):
                    existing_record.open = r_open
                    existing_record.high = r_high
                    existing_record.low = r_low
                    existing_record.close = r_close
                    existing_record.volume = r_vol
                    saved += 1
                continue

            record = PriceOHLCV(
                symbol=symbol,
                timeframe=timeframe,
                timestamp=ts_dt,
                canonical_timestamp=canonical_ts,
                open=r_open,
                high=r_high,
                low=r_low,
                close=r_close,
                volume=r_vol,
            )
            session.add(record)
            if use_bulk_lookup:
                existing_by_canonical[canonical_ts] = record
            saved += 1

        last_ts, _, l_open, l_high, l_low, l_close, l_vol = parsed_rows[-1]
        try:
            from monika.domain.market.candle_ring_buffer import RingBufferHub

            ring_buf = RingBufferHub.get_instance().get_buffer(symbol, timeframe)
            ring_buf.append_bulk(
                [
                    {
                        "canonical_timestamp": r[1] or r[0],
                        "open": r[2],
                        "high": r[3],
                        "low": r[4],
                        "close": r[5],
                        "volume": r[6],
                    }
                    for r in parsed_rows
                ],
                allow_deeper_reseed=True,
            )
        except Exception as ring_err:
            logger.debug(f"RingBufferHub update error: {ring_err}")

        try:
            from monika.core.primitives.event_bus import BarClosedEvent, get_event_bus

            get_event_bus().publish_nowait(
                BarClosedEvent(
                    symbol=symbol,
                    timeframe=timeframe,
                    timestamp=last_ts,
                    open=l_open,
                    high=l_high,
                    low=l_low,
                    close=l_close,
                    volume=l_vol,
                )
            )
        except Exception as bus_err:
            logger.debug(f"BarClosedEvent publish skip for {symbol}/{timeframe}: {bus_err}")

        if saved:
            from monika.infrastructure.database.safe_ops import safe_commit

            ok = await safe_commit(session, label=f"ohlcv_{symbol}_{timeframe}")
            if ok:
                logger.debug(f"Saved/Updated {saved} bars: {symbol}/{timeframe}")
            else:
                return 0

        return saved

    async def fetch_and_save_all(
        self,
        session: AsyncSession,
        symbols: list[str],
        timeframes: list[str],
        count: int = 500,
        counts_by_pair: Optional[dict[tuple[str, str], int]] = None,
    ) -> dict[str, int]:
        """Utilitas: Ambil dan simpan OHLCV untuk semua kombinasi simbol+timeframe."""
        return await _fetch_and_save_all_helper(
            self, session, symbols, timeframes, count=count, counts_by_pair=counts_by_pair
        )

    async def get_current_price(self, symbol: str) -> Optional[dict[str, Any]]:
        """Ambil harga bid/ask terkini untuk suatu simbol."""
        return await _get_current_price_helper(self, symbol)

    async def calc_margin(
        self,
        symbol: str,
        lot: float,
        action: str = "buy",
        price: Optional[float] = None,
    ) -> dict[str, Any]:
        """Calculates margin requirement using MT5 order_calc_margin with equity/commodity-safe fallback."""
        return await _calc_margin_helper(self, symbol, lot, action=action, price=price)

    def start_tick_poller(
        self,
        symbols: Optional[list[str]] = None,
        interval_seconds: Optional[float] = None,
        event_bus: Optional[Any] = None,
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        """Start sub-second micro-batch tick poller thread (MEDIUM-5)."""
        _start_tick_poller_helper(
            self,
            symbols=symbols,
            interval_seconds=interval_seconds,
            event_bus=event_bus,
            loop=loop,
        )

    def stop_tick_poller(self) -> None:
        """Stop sub-second micro-batch tick poller thread."""
        _stop_tick_poller_helper(self)

    def _fetch_ticks_sync(self, symbols: list[str]) -> list[tuple[str, Any]]:
        """Fetch latest ticks synchronously for a list of symbols."""
        return _fetch_ticks_sync_helper(self, symbols)

    async def _poll_ticks(self, symbols: list[str], chunk_size: int = 48) -> list[tuple[str, Any]]:
        """Fetch latest ticks asynchronously in bounded chunks (<= 48) through the serialized worker queue."""
        return await _poll_ticks_helper(self, symbols, chunk_size=chunk_size)

    def _tick_poller_worker(
        self,
        symbols: list[str],
        interval_seconds: float,
        event_bus: Optional[Any],
        loop: Optional[asyncio.AbstractEventLoop],
    ) -> None:
        """Worker loop executing on a dedicated thread for sub-second tick polling."""
        _tick_poller_worker_helper(self, symbols, interval_seconds, event_bus, loop)

    async def calculate_dom_vwap(self, symbol: str, direction: str, volume: float) -> dict[str, Any]:
        """Calculates L2 DOM ladder walk VWAP and expected slippage for orders."""
        return await _calculate_dom_vwap_helper(self, symbol, direction, volume)

    def _timeframe_to_mt5(self, timeframe: str) -> int:
        """Map timeframe string to MT5 timeframe integer constant."""
        return _timeframe_to_mt5_helper(self, timeframe)

    def _resolve_timeframe(self, tf_str: str) -> Optional[int]:
        """Ubah string timeframe (mis: H1) menjadi konstanta MT5."""
        return _resolve_timeframe_helper(self, tf_str)

    async def market_book_add(self, symbol: str) -> bool:
        """Subscribe to Level 2 Market Depth (DOM) for symbol."""
        return await _market_book_add_helper(self, symbol)

    async def market_book_get(self, symbol: str) -> Any:
        """Fetch Level 2 Market Depth (DOM) snapshot for symbol."""
        return await _market_book_get_helper(self, symbol)

    async def market_book_release(self, symbol: str) -> bool:
        """Unsubscribe from Level 2 Market Depth (DOM) for symbol."""
        return await _market_book_release_helper(self, symbol)


MT5MarketDataMixin = MT5MarketDataComponent
