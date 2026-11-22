"""
Market data, ticks, OHLCV ingestion, DOM VWAP, and tick polling logic for MT5Client.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import time
from typing import Any, Optional, cast

import numpy as np
import pandas as pd
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import PriceOHLCV

from .base import MT5MixinBase
from .constants import (
    PRIORITY_BACKGROUND,
    PRIORITY_NORMAL,
    PRIORITY_STANDARD,
    _build_timeframe_map,
    logger,
)
from .primitives import (
    _calculate_dom_vwap,
    _copy_rates_from_pos,
    _copy_rates_range,
    _copy_ticks_range,
    _get_account_info,
    _get_last_tick,
    _get_symbol_info,
    _market_book_add,
    _market_book_get,
    _market_book_release,
)


class MT5MarketDataMixin(MT5MixinBase):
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
            "normalized_balance": float(info.balance) / norm_factor,
            "normalized_equity": float(info.equity) / norm_factor,
        }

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

        if hasattr(self, "_run") and getattr(self, "_worker_task", None) is not None:
            raw_offset = await self._run(
                BrokerTimeResolver.resolve_offset_seconds, self.settings, priority=PRIORITY_STANDARD
            )
        else:
            raw_offset = await asyncio.to_thread(BrokerTimeResolver.resolve_offset_seconds, self.settings)
        offset = int(raw_offset)
        self._broker_utc_offset_seconds = offset
        return offset

    async def get_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        count: int = 500,
        chunk_size: int = 300,
    ) -> Optional[pd.DataFrame]:
        """
        Ambil bar OHLCV dari terminal MT5 dengan micro-chunking kooperatif (C-3).

        Untuk count > chunk_size, query dipecah menjadi batch-batch kecil dengan
        yielding (asyncio.sleep(0)) antar batch agar order PRIORITY_CRITICAL (0)
        di PriorityQueue dapat dieksekusi tanpa tertahan head-of-line blocking.
        """
        if not await self.ensure_connected():
            return None

        tf_const = self._resolve_timeframe(timeframe)
        if tf_const is None:
            logger.error(f"Unknown timeframe: {timeframe}")
            return None

        if count <= chunk_size:
            rates = await self._run(_copy_rates_from_pos, symbol, tf_const, 0, count, priority=PRIORITY_BACKGROUND)
            if rates is None or len(rates) == 0:
                logger.warning(f"No OHLCV data returned for {symbol}/{timeframe}")
                return None
            df = pd.DataFrame(rates)
        else:
            collected_dfs = []
            fetched = 0
            while fetched < count:
                current_batch = min(chunk_size, count - fetched)
                rates = await self._run(
                    _copy_rates_from_pos, symbol, tf_const, fetched, current_batch, priority=PRIORITY_BACKGROUND
                )
                if rates is None or len(rates) == 0:
                    break
                collected_dfs.append(pd.DataFrame(rates))
                fetched += len(rates)
                if len(rates) < current_batch:
                    break
                await asyncio.sleep(0)  # Cooperative time-slicing yield

            if not collected_dfs:
                logger.warning(f"No OHLCV data returned for {symbol}/{timeframe}")
                return None
            df = pd.concat(collected_dfs, ignore_index=True).drop_duplicates(subset=["time"]).sort_values("time")

        # MT5 'time' is Unix timestamp in broker server time — convert to true UTC
        broker_offset = await self.get_broker_utc_offset_seconds()
        if not isinstance(broker_offset, (int, float)):
            broker_offset = 0
        df["time"] = pd.to_datetime(df["time"] - broker_offset, unit="s", utc=True)
        df = df.rename(columns={"tick_volume": "volume"})
        df = df[["time", "open", "high", "low", "close", "volume"]].copy()
        logger.debug(f"Fetched {len(df)} bars for {symbol}/{timeframe}")
        return cast(pd.DataFrame, df)

    async def copy_rates_range(
        self,
        symbol: str,
        timeframe: str,
        date_from: Any,
        date_to: Any,
        chunk_days: int = 7,
    ) -> Optional[pd.DataFrame]:
        """
        Ambil bar OHLCV dalam rentang tanggal tertentu dari MT5 dengan micro-chunking (C-3).
        Query rentang panjang dipecah per chunk_days untuk mencegah lock-up worker thread.
        """
        if not await self.ensure_connected():
            return None
        tf_const = self._resolve_timeframe(timeframe)
        if tf_const is None:
            logger.error(f"Unknown timeframe: {timeframe}")
            return None

        broker_offset = await self.get_broker_utc_offset_seconds()
        if not isinstance(broker_offset, (int, float)):
            broker_offset = 0
        # Convert date_from / date_to from UTC to broker server time for MT5 API query
        dt_from_broker = date_from + timedelta(seconds=broker_offset) if isinstance(date_from, datetime) else date_from
        dt_to_broker = date_to + timedelta(seconds=broker_offset) if isinstance(date_to, datetime) else date_to

        # Check if date range can be chunked
        is_datetime_range = isinstance(dt_from_broker, datetime) and isinstance(dt_to_broker, datetime)
        if is_datetime_range and (dt_to_broker - dt_from_broker) > timedelta(days=chunk_days):
            collected_dfs = []
            curr_start = dt_from_broker
            while curr_start < dt_to_broker:
                curr_end = min(curr_start + timedelta(days=chunk_days), dt_to_broker)
                rates = await self._run(
                    _copy_rates_range, symbol, tf_const, curr_start, curr_end, priority=PRIORITY_BACKGROUND
                )
                if rates is not None and len(rates) > 0:
                    collected_dfs.append(pd.DataFrame(rates))
                curr_start = curr_end
                await asyncio.sleep(0)  # Cooperative time-slicing yield

            if not collected_dfs:
                logger.warning(f"No OHLCV range data returned for {symbol}/{timeframe}")
                return None
            df = pd.concat(collected_dfs, ignore_index=True).drop_duplicates(subset=["time"]).sort_values("time")
        else:
            rates = await self._run(
                _copy_rates_range, symbol, tf_const, dt_from_broker, dt_to_broker, priority=PRIORITY_BACKGROUND
            )
            if rates is None or len(rates) == 0:
                logger.warning(f"No OHLCV range data returned for {symbol}/{timeframe}")
                return None
            df = pd.DataFrame(rates)

        df["time"] = pd.to_datetime(df["time"] - broker_offset, unit="s", utc=True)
        df = df.rename(columns={"tick_volume": "volume"})
        df = df[["time", "open", "high", "low", "close", "volume"]].copy()
        return cast(pd.DataFrame, df)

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
                # Update bar yang sedang aktif jika nilai OHLCV berubah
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

        if parsed_rows:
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
                    ]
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
    ) -> dict[str, int]:
        """Utilitas: Ambil dan simpan OHLCV untuk semua kombinasi simbol+timeframe."""
        results: dict[str, int] = {}
        for symbol in symbols:
            for tf in timeframes:
                key = f"{symbol}/{tf}"
                try:
                    df = await self.get_ohlcv(symbol, tf, count)
                    if df is not None:
                        n = await self.save_ohlcv(session, symbol, tf, df)
                        results[key] = n
                    else:
                        results[key] = 0
                except Exception as e:
                    logger.error(f"Failed to fetch/save {key}: {e}")
                    try:
                        await session.rollback()
                        from monika.infrastructure.database.safe_ops import _safe_expunge_all

                        await _safe_expunge_all(session)
                    except Exception:
                        import logging as _logging

                        _logging.getLogger("monika.suppressed").debug("suppressed")
                    results[key] = 0
        total_bars = sum(results.values())
        logger.info(f"OHLCV data sync complete: {len(results)} pairs ({total_bars} bars saved/updated)")
        return results

    async def get_current_price(self, symbol: str) -> Optional[dict[str, Any]]:
        """Ambil harga bid/ask terkini untuk suatu simbol."""
        if not await self.ensure_connected():
            return None
        tick = await self._run(_get_last_tick, symbol)
        if tick is None:
            return None
        broker_offset = int(self._broker_utc_offset_seconds or 0)
        if broker_offset == 0 and isinstance(getattr(self, "settings", None), dict):
            mt5_cfg = self.settings.get("trading", {}).get("mt5", {}) or self.settings.get("mt5", {})
            if isinstance(mt5_cfg, dict) and mt5_cfg.get("broker_utc_offset_hours") is not None:
                try:
                    broker_offset = await self.get_broker_utc_offset_seconds()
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
        self,
        symbol: str,
        lot: float,
        action: str = "buy",
        price: Optional[float] = None,
    ) -> dict[str, Any]:
        """Calculates margin requirement using MT5 order_calc_margin with equity/commodity-safe fallback."""
        clean_sym = symbol.strip().upper()
        margin = None
        if await self.ensure_connected():
            try:
                from monika.domain.risk.position_sizing import get_instrument_spec as _get_spec

                from .constants import _resolve_broker_symbol

                broker_sym = _resolve_broker_symbol(clean_sym)

                def _calc_sync() -> tuple[Optional[float], Optional[float]]:
                    import MetaTrader5 as mt5

                    action_type = mt5.ORDER_TYPE_BUY if action.lower() == "buy" else mt5.ORDER_TYPE_SELL
                    px = price
                    if not px or px <= 0:
                        tk = mt5.symbol_info_tick(broker_sym)
                        if tk:
                            px = float(tk.ask if action.lower() == "buy" else tk.bid) or float(tk.last or 0.0)
                    if not px or px <= 0:
                        si = mt5.symbol_info(broker_sym)
                        if si:
                            px = float(
                                getattr(si, "ask", 0.0) or getattr(si, "bid", 0.0) or getattr(si, "last", 0.0) or 0.0
                            )
                    if not px or px <= 0:
                        d1 = mt5.copy_rates_from_pos(broker_sym, mt5.TIMEFRAME_D1, 0, 1)
                        if d1 is not None and len(d1) > 0:
                            px = float(d1[-1]["close"])
                    if px and px > 0:
                        val = mt5.order_calc_margin(action_type, broker_sym, float(lot), float(px))
                        if val is not None and float(val) >= 0.0:
                            return float(val), float(px)
                    return None, px

                margin, calc_px = await self._run(_calc_sync, priority=PRIORITY_STANDARD)
                if calc_px and (price is None or price <= 0):
                    price = calc_px
            except Exception as e:
                logger.debug(f"[{clean_sym}] MT5 order_calc_margin failed: {e}")

        if margin is None:
            from monika.domain.market.instrument_identity import is_equity_cfd_symbol
            from monika.domain.risk.position_sizing import get_instrument_spec

            spec = get_instrument_spec(clean_sym)
            if spec is None:
                logger.warning(f"[{clean_sym}] Margin calculation failed-closed: unknown instrument specification")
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
                logger.warning(f"[{clean_sym}] Margin calculation failed-closed: live price unavailable")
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
                trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
                raw_rate = trading_cfg.get("equity_cfd_margin_rate")
                raw_eq_lev = trading_cfg.get("equity_cfd_leverage")
                if raw_rate is not None and float(raw_rate) > 0.0:
                    margin = round(notional * float(raw_rate), 2)
                elif raw_eq_lev is not None and float(raw_eq_lev) >= 1.0:
                    margin = round(notional / float(raw_eq_lev), 2)
                else:
                    logger.warning(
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
                leverage = float(self.settings.get("trading", {}).get("default_leverage", 100.0))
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
        self,
        symbols: Optional[list[str]] = None,
        interval_seconds: Optional[float] = None,
        event_bus: Optional[Any] = None,
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        """
        Start sub-second micro-batch tick poller thread (MEDIUM-5).
        Runs at 250ms - 500ms interval on a separate worker thread.
        Publishes TickPriceEvent to EventBus only on Bid/Ask change (deduplication).
        """
        import threading

        if self._tick_poller_thread and self._tick_poller_thread.is_alive():
            logger.debug("[MT5Client] Tick poller thread is already running.")
            return

        if interval_seconds is not None:
            self._poller_interval = max(0.05, min(interval_seconds, 2.0))

        target_symbols = symbols or self.settings.get("trading", {}).get(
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

        self._tick_poller_stop_event = threading.Event()
        self._tick_poller_thread = threading.Thread(
            target=self._tick_poller_worker,
            args=(target_symbols, self._poller_interval, event_bus, target_loop),
            name="MT5TickPoller",
            daemon=True,
        )
        self._tick_poller_thread.start()
        logger.info(
            f"[MT5Client] Sub-second tick poller started (interval={self._poller_interval}s, symbols={len(target_symbols)})"
        )

    def stop_tick_poller(self) -> None:
        """Stop sub-second micro-batch tick poller thread."""
        if self._tick_poller_stop_event is not None:
            self._tick_poller_stop_event.set()
        if self._tick_poller_thread and self._tick_poller_thread.is_alive():
            self._tick_poller_thread.join(timeout=1.0)
        self._tick_poller_thread = None
        self._tick_poller_stop_event = None
        logger.info("[MT5Client] Sub-second tick poller stopped.")

    def _fetch_ticks_sync(self, symbols: list[str]) -> list[tuple[str, Any]]:
        """Fetch latest ticks synchronously for a list of symbols."""
        results: list[tuple[str, Any]] = []
        for symbol in symbols:
            try:
                tick = _get_last_tick(symbol)
                if tick is not None:
                    results.append((symbol, tick))
            except Exception as sym_err:
                logger.debug(f"[MT5TickPoller] Error sampling {symbol}: {sym_err}")
        return results

    async def _poll_ticks(self, symbols: list[str], chunk_size: int = 48) -> list[tuple[str, Any]]:
        """
        Fetch latest ticks asynchronously in bounded chunks (<= 48) through the serialized
        worker queue, preventing PriorityQueue(256) saturation and MT5 COM thread conflicts.
        """
        if not symbols:
            return []
        collected: list[tuple[str, Any]] = []
        step = max(1, min(int(chunk_size), 48))
        for start in range(0, len(symbols), step):
            chunk = symbols[start : start + step]
            res = await self._run(self._fetch_ticks_sync, chunk, priority=PRIORITY_NORMAL, timeout=5.0)
            if isinstance(res, list):
                collected.extend(res)
        return collected

    def _tick_poller_worker(
        self,
        symbols: list[str],
        interval_seconds: float,
        event_bus: Optional[Any],
        loop: Optional[asyncio.AbstractEventLoop],
    ) -> None:
        """Worker loop executing on a dedicated thread for sub-second tick polling."""
        from monika.core.primitives.event_bus import TickPriceEvent

        stop_event = self._tick_poller_stop_event

        while stop_event and not stop_event.is_set():
            try:
                if self._connected:
                    if loop and loop.is_running():
                        fut = asyncio.run_coroutine_threadsafe(self._poll_ticks(symbols), loop)
                        ticks = fut.result(timeout=5.5)
                    else:
                        ticks = self._fetch_ticks_sync(symbols)
                    for symbol, tick in ticks:
                        try:
                            bid = float(getattr(tick, "bid", 0.0) or 0.0)
                            ask = float(getattr(tick, "ask", 0.0) or 0.0)
                            last = float(getattr(tick, "last", 0.0) or 0.0)
                            if bid <= 0 and ask <= 0:
                                continue
                            prev = self._last_ticks.get(symbol)
                            # Deduplication on unchanged tick: only publish if bid or ask changed
                            if prev is None or prev[0] != bid or prev[1] != ask:
                                self._last_ticks[symbol] = (bid, ask)
                                spread = round(ask - bid, 5) if ask > bid else 0.0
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
                                                import inspect

                                                if not inspect.iscoroutinefunction(s.handler):
                                                    s.handler(evt)
                                        except Exception:
                                            import logging as _logging

                                            _logging.getLogger("monika.suppressed").debug("suppressed")
                        except Exception as sym_err:
                            logger.debug(f"[MT5TickPoller] Error processing tick for {symbol}: {sym_err}")
            except Exception as loop_err:
                logger.debug(f"[MT5TickPoller] Poller iteration error: {loop_err}")

            if stop_event:
                stop_event.wait(interval_seconds)

    async def calculate_dom_vwap(self, symbol: str, direction: str, volume: float) -> dict[str, Any]:
        """Calculates L2 DOM ladder walk VWAP and expected slippage for orders."""
        if not await self.ensure_connected():
            return {"has_dom": False, "vwap": None, "slippage_pts": 0.0, "filled_pct": 1.0}
        return await self._run(_calculate_dom_vwap, symbol, direction, volume, priority=PRIORITY_NORMAL)

    def _timeframe_to_mt5(self, timeframe: str) -> int:
        """Map timeframe string to MT5 timeframe integer constant."""
        tf_map = _build_timeframe_map()
        return tf_map.get(timeframe.upper(), 16385)

    def _resolve_timeframe(self, tf_str: str) -> Optional[int]:
        """Ubah string timeframe (mis: H1) menjadi konstanta MT5."""
        if not self._timeframe_map:
            try:
                self._timeframe_map = _build_timeframe_map()
            except Exception as e:
                logger.warning(f"Failed to build MT5 timeframe map: {e}")
                return None
        return self._timeframe_map.get(tf_str.upper())

    async def market_book_add(self, symbol: str) -> bool:
        """Subscribe to Level 2 Market Depth (DOM) for symbol."""
        if not await self.ensure_connected():
            return False
        return await self._run(_market_book_add, symbol, timeout=3.0)

    async def market_book_get(self, symbol: str) -> Any:
        """Fetch Level 2 Market Depth (DOM) snapshot for symbol."""
        if not await self.ensure_connected():
            return None
        return await self._run(_market_book_get, symbol, timeout=3.0)

    async def market_book_release(self, symbol: str) -> bool:
        """Unsubscribe from Level 2 Market Depth (DOM) for symbol."""
        if not self._connected:
            return False
        return await self._run(_market_book_release, symbol, timeout=3.0)
