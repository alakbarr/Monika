# ==============================================================================
# File: scheduler/market_data_scheduler.py
# ==============================================================================

"""
Market Data Scheduler: Penjadwal sinkronisasi berkala data pasar (OHLCV & Indikator).

Fungsi:
1. Menjaga tabel PriceOHLCV dan TechnicalIndicator di database selalu mutakhir
   secara independen di luar siklus 6-jam LangGraph.
2. Menyediakan method `sync_now()` untuk sinkronisasi on-demand (saat startup
   dan auto-healing pasca pemulihan koneksi internet/MT5).
3. Mencegah error data freshness pada fast runners (EdgeStrategyRunner,
   PaperTradeMonitor, TriggerChecker, TrailingStopManager).
"""

import asyncio
from datetime import datetime, timedelta, timezone
import inspect
import logging
import math
from typing import Any, AsyncContextManager, Optional

from monika.application.validation.data_validator import is_crypto_symbol, is_forex_market_closed
from monika.application.services.market_structure_service import (
    MarketStructureService as MarketStructureAnalyzer,
)
from monika.application.services.technical_indicator_service import (
    TechnicalIndicatorService as TechnicalIndicatorCalculator,
)
from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort
from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

logger = logging.getLogger("TradingAgent.MarketDataScheduler")

_TF_SECONDS: dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
    "W1": 604800,
    "MN1": 2592000,
}


def _market_store() -> SchedulerMarketStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_market_store", SchedulerMarketStorePort)


def _ingestion_port() -> SchedulerIngestionPort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_ingestion_port", SchedulerIngestionPort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerMarketStorePort."""
    if read_only:
        return _market_store().open_tx(read_only=True)
    return _market_store().open_deferred_tx()


class MarketDataScheduler:
    """
    Background worker untuk sinkronisasi data pasar MT5 berkala.
    """

    def __init__(self, settings: dict, mt5_client: Optional[Any] = None, event_bus: Optional[Any] = None):
        self.settings = settings
        self._mt5 = mt5_client
        self.event_bus = event_bus
        self._running = False
        self._stop_event = asyncio.Event()
        self._sync_lock = asyncio.Lock()

        sched_cfg = settings.get("trading", {}).get("schedule", {})
        self.interval_seconds = int(sched_cfg.get("market_data_sync_interval_seconds", 180))  # Default 3 menit
        self.asset_universe: list[str] = settings.get("trading", {}).get("asset_universe", ["XAUUSD", "EURUSD"])
        self.quant_universe: list[str] = list(settings.get("trading", {}).get("quant_universe", []) or [])

        mt5_cfg = settings.get("trading", {}).get("mt5", {})
        self.timeframes: list[str] = mt5_cfg.get("timeframes", ["M15", "H1", "H4", "D1"])
        self._last_sync_time: Optional[datetime] = None
        self._last_quant_d1_sync_slot: Optional[tuple[str, str]] = None
        self._warmed_pairs: set[tuple[str, str]] = set()
        self._structure_candle_cache: dict[tuple[str, str], tuple[Any, float, float, float]] = {}
        self._structure_counts_cache: dict[tuple[str, str], dict[str, int]] = {}
        self._discovered_universe_symbols: list[str] = []
        self._discovered_universe_at: Optional[datetime] = None
        self._symbol_ohlcv_backoff: dict[str, tuple[int, datetime]] = {}
        self._initial_sync_done: bool = False

    def _is_symbol_backed_off(self, symbol: str, now_utc: datetime) -> bool:
        entry = self._symbol_ohlcv_backoff.get(symbol.upper())
        if entry is None:
            return False
        _, until_dt = entry
        if now_utc < until_dt:
            return True
        return False

    def _update_symbol_ohlcv_backoff(self, sym_chunk: list[str], chunk_res: dict[str, Any], now_utc: datetime) -> None:
        raw_failed = getattr(self._mt5, "_last_fetch_failed_keys", None)
        failed_keys = raw_failed if isinstance(raw_failed, (set, frozenset, list, tuple)) else set()
        for sym in sym_chunk:
            sym_up = sym.upper()
            pair_keys = [f"{sym}/{tf}" for tf in self.timeframes]
            if pair_keys and all(k in failed_keys or int(chunk_res.get(k, 0) or 0) == 0 for k in pair_keys):
                if failed_keys and all(k in failed_keys for k in pair_keys):
                    prev = self._symbol_ohlcv_backoff.get(sym_up)
                    streak = (prev[0] + 1) if prev else 1
                    wait_min = 3 if streak == 1 else (15 if streak == 2 else 60)
                    until_dt = now_utc + timedelta(minutes=wait_min)
                    self._symbol_ohlcv_backoff[sym_up] = (streak, until_dt)
                    logger.info(
                        "[MarketDataSync] Symbol %s returned no OHLCV across %d timeframes; backing off for %dm.",
                        sym_up,
                        len(pair_keys),
                        wait_min,
                    )
            else:
                self._symbol_ohlcv_backoff.pop(sym_up, None)

    def _compute_adaptive_counts(
        self,
        symbols: list[str],
        now_utc: datetime,
        db_last_timestamps: Optional[dict[tuple[str, str], datetime]] = None,
    ) -> tuple[int, Optional[dict[tuple[str, str], int]]]:
        """Compute per-(symbol, timeframe) bar fetch counts: cold warmup once, incremental steady state + gap healing."""
        mt5_cfg = self.settings.get("trading", {}).get("mt5", {}) if isinstance(self.settings, dict) else {}
        mt5_cfg_dict = mt5_cfg if isinstance(mt5_cfg, dict) else {}
        if not bool(mt5_cfg_dict.get("incremental_ohlcv_sync", True)):
            return 300, None

        from monika.domain.market.candle_ring_buffer import RingBufferHub

        hub = RingBufferHub.get_instance()
        w1_cold = max(20, min(300, int(mt5_cfg_dict.get("w1_cold_start_bars", 150))))
        min_inc = max(2, min(50, int(mt5_cfg_dict.get("incremental_min_bars", 5))))
        overlap = max(1, min(20, int(mt5_cfg_dict.get("incremental_overlap_bars", 4))))
        tf_max_caps = {"M15": 1500, "H1": 750, "H4": 500, "D1": 400, "W1": w1_cold}

        counts: dict[tuple[str, str], int] = {}
        for sym in symbols:
            for tf in self.timeframes:
                tf_up = str(tf).upper()
                target_full = w1_cold if tf_up == "W1" else 300
                pair_key = (sym.upper(), tf_up)
                latest_ts = hub.get_buffer(sym, tf).latest_timestamp
                if pair_key not in self._warmed_pairs or latest_ts is None:
                    db_ts = db_last_timestamps.get(pair_key) if db_last_timestamps else None
                    if db_ts is not None and tf_up != "W1":
                        db_utc = (
                            db_ts.replace(tzinfo=timezone.utc)
                            if db_ts.tzinfo is None
                            else db_ts.astimezone(timezone.utc)
                        )
                        tf_sec = _TF_SECONDS.get(tf_up, 900)
                        gap_sec = max(0.0, (now_utc - db_utc).total_seconds())
                        needed = int(math.ceil(gap_sec / float(tf_sec))) + 20
                        counts[(sym, tf)] = min(max(target_full, needed), tf_max_caps.get(tf_up, 500))
                    else:
                        counts[(sym, tf)] = target_full
                else:
                    tf_sec = _TF_SECONDS.get(tf_up, 900)
                    elapsed = max(0.0, now_utc.timestamp() - float(latest_ts))
                    bars_elapsed = int(math.ceil(elapsed / float(tf_sec)))
                    counts[(sym, tf)] = max(min_inc, min(target_full, bars_elapsed + overlap))
        default_count = max(counts.values()) if counts else 300
        return default_count, counts

    def _mark_chunk_warmed(self, sym_chunk: list[str], chunk_res: dict[str, Any]) -> None:
        from monika.domain.market.candle_ring_buffer import RingBufferHub

        hub = RingBufferHub.get_instance()
        raw_failed = getattr(self._mt5, "_last_fetch_failed_keys", None)
        failed_keys = raw_failed if isinstance(raw_failed, (set, frozenset, list, tuple)) else ()
        for sym in sym_chunk:
            for tf in self.timeframes:
                pair_key = f"{sym}/{tf}"
                if (
                    pair_key in chunk_res
                    and pair_key not in failed_keys
                    and hub.get_buffer(sym, tf).latest_timestamp is not None
                ):
                    self._warmed_pairs.add((sym.upper(), str(tf).upper()))

    def _get_tier2_quant_symbols(self) -> list[str]:
        """Return pure Tier-2 quant symbols (D1-only equities) not already in Tier-1 asset_universe."""
        tier1 = {s.upper() for s in self.asset_universe}
        return [s for s in self.quant_universe if s and s.upper() not in tier1]

    async def _resolve_active_sync_symbols(self, now_utc: datetime) -> list[str]:
        """Expand active sync symbols with MT5 broker-wide liquid discovery when enabled."""
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
        scanner_cfg = trading_cfg.get("scanner", {}) if isinstance(trading_cfg, dict) else {}
        if not isinstance(scanner_cfg, dict) or scanner_cfg.get("universe_mode") != "mt5_liquid":
            return list(self.asset_universe)

        if self._discovered_universe_symbols and self._discovered_universe_at is not None:
            age_sec = (now_utc - self._discovered_universe_at).total_seconds()
            if 0.0 <= age_sec < 21600.0:
                return list(self._discovered_universe_symbols)

        from monika.core.container import resolve_port
        from monika.domain.ports.broker_gateway_port import BrokerGatewayPort

        gateway = resolve_port("broker_gateway_port", BrokerGatewayPort)
        discovered = await gateway.discover_broker_universe(
            self._mt5,
            include_equities=bool(scanner_cfg.get("include_equities", False)),
            base_watchlist=self.asset_universe,
        )
        merged: list[str] = []
        seen: set[str] = set()
        for sym in list(self.asset_universe) + [str(d["symbol"]) for d in discovered]:
            clean = sym.strip()
            if clean and clean.upper() not in seen:
                seen.add(clean.upper())
                merged.append(clean)
        self._discovered_universe_symbols = merged
        self._discovered_universe_at = now_utc
        return list(merged)

    @staticmethod
    def _quant_d1_sync_slot(now_utc: datetime) -> Optional[tuple[str, str]]:
        """Determine NYSE D1 ingestion window ('open' post-09:30 ET, 'close' post-16:00 ET) or None."""
        from zoneinfo import ZoneInfo

        from monika.application.validation.data_validator import _is_nyse_holiday

        et_dt = now_utc.astimezone(ZoneInfo("America/New_York"))
        if et_dt.weekday() >= 5 or _is_nyse_holiday(et_dt.date()):
            return None
        mins = et_dt.hour * 60 + et_dt.minute
        day_str = et_dt.date().isoformat()
        if (8 * 60 + 30) <= mins <= (10 * 60 + 15):
            return (day_str, "open")
        if mins >= (16 * 60):
            return (day_str, "close")
        return None

    async def sync_now(self, session: Optional[Any] = None) -> dict:
        """
        Menjalankan sinkronisasi data pasar instan untuk semua simbol dan timeframe aktif.
        Dapat dipanggil saat startup, setelah reconnect internet, atau secara periodik.
        """
        if self._sync_lock.locked():
            logger.debug("[MarketDataSync] Sinkronisasi sedang berlangsung, melewati panggilan bersamaan.")
            return {"status": "in_progress", "reason": "sync_already_running"}

        async with self._sync_lock:
            if not self._mt5:
                logger.warning("[MarketDataSync] MT5 client tidak tersedia, sinkronisasi dibatalkan.")
                return {"status": "skipped", "reason": "no_mt5_client"}

            # Pastikan koneksi MT5 aktif
            if not await self._mt5.ensure_connected():
                logger.warning("[MarketDataSync] MT5 offline, tidak dapat mengambil data pasar.")
                return {"status": "failed", "reason": "mt5_disconnected"}

            now_utc = datetime.now(timezone.utc)
            forex_closed = is_forex_market_closed(now_utc)
            tier2_symbols = self._get_tier2_quant_symbols()
            tier2_slot = self._quant_d1_sync_slot(now_utc)
            should_sync_tier2 = bool(
                tier2_symbols and tier2_slot is not None and tier2_slot != self._last_quant_d1_sync_slot
            )

            # Tentukan simbol target (jika weekend, prioritaskan aset crypto 24/7;
            # saat cold-start pertama di weekend, lakukan SATU kali catch-up untuk simbol non-crypto yang tertinggal sebelum Jumat 20:00 UTC)
            is_cold_boot = not getattr(self, "_initial_sync_done", False)
            db_last_timestamps: dict[tuple[str, str], datetime] = {}
            active_universe = await self._resolve_active_sync_symbols(now_utc)
            target_symbols = [s for s in active_universe if not self._is_symbol_backed_off(s, now_utc)]
            if is_cold_boot and target_symbols:
                try:
                    from monika.core.container import resolve_port
                    from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort

                    cal_store = resolve_port("calibration_validation_store", CalibrationValidationStorePort)
                    async with get_session(read_only=True) as ts_sess:
                        for sym in target_symbols:
                            for tf in self.timeframes:
                                latest_db_ts = await cal_store.get_latest_ohlcv_timestamp(
                                    sym, tf, as_of=now_utc, use_canonical=True, tx=ts_sess
                                )
                                if isinstance(latest_db_ts, datetime):
                                    db_last_timestamps[(sym.upper(), str(tf).upper())] = latest_db_ts
                except Exception as db_ts_err:
                    logger.debug(f"[MarketDataSync] Cold-start DB timestamp scan skipped: {db_ts_err}")
            if forex_closed:
                crypto_symbols = [s for s in target_symbols if is_crypto_symbol(s)]
                stale_non_crypto: list[str] = []
                if is_cold_boot and db_last_timestamps:
                    days_since_fri = (now_utc.weekday() - 4) % 7
                    fri_close_utc = (now_utc - timedelta(days=days_since_fri)).replace(
                        hour=20, minute=0, second=0, microsecond=0
                    )
                    for s in target_symbols:
                        if is_crypto_symbol(s):
                            continue
                        s_ts = db_last_timestamps.get((s.upper(), "M15")) or db_last_timestamps.get((s.upper(), "H1"))
                        if s_ts is None:
                            stale_non_crypto.append(s)
                        else:
                            s_utc = (
                                s_ts.replace(tzinfo=timezone.utc)
                                if s_ts.tzinfo is None
                                else s_ts.astimezone(timezone.utc)
                            )
                            if s_utc < fri_close_utc:
                                stale_non_crypto.append(s)
                if crypto_symbols or stale_non_crypto or should_sync_tier2:
                    target_symbols = list(dict.fromkeys(crypto_symbols + stale_non_crypto))
                    if crypto_symbols or stale_non_crypto:
                        logger.debug(
                            f"[MarketDataSync] Pasar forex tutup. Target sync: crypto={crypto_symbols}, cold_catchup={stale_non_crypto}"
                        )
                else:
                    self._initial_sync_done = True
                    logger.debug(
                        "[MarketDataSync] Pasar forex tutup dan tidak ada simbol crypto. Sinkronisasi dilewati."
                    )
                    return {"status": "skipped", "reason": "market_closed"}
            self._initial_sync_done = True

            summary: dict[str, Any] = {
                "started_at": now_utc.isoformat(),
                "price_fetch": {},
                "indicators": {},
                "structure": {},
                "schmitt_regime": {},
            }

            async def _execute_sync(sess: Any):
                if not self._mt5:
                    return
                if target_symbols:
                    # 1. Fetch & Save OHLCV (M15, H1, H4, D1, W1) for Tier-1 universe (chunked <=5 for IPC headroom)
                    price_results: dict[str, Any] = {}
                    chunk_size = 5
                    fetch_fn = self._mt5.fetch_and_save_all
                    supports_counts_map = False
                    try:
                        sig = inspect.signature(fetch_fn)
                        supports_counts_map = "counts_by_pair" in sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                        )
                    except ValueError, TypeError:
                        supports_counts_map = False

                    for idx in range(0, len(target_symbols), chunk_size):
                        sym_chunk = target_symbols[idx : idx + chunk_size]
                        chunk_count, counts_by_pair = self._compute_adaptive_counts(
                            sym_chunk, now_utc, db_last_timestamps=db_last_timestamps or None
                        )
                        fetch_kwargs: dict[str, Any] = {
                            "symbols": sym_chunk,
                            "timeframes": self.timeframes,
                            "count": chunk_count,
                        }
                        if supports_counts_map and counts_by_pair is not None:
                            fetch_kwargs["counts_by_pair"] = counts_by_pair
                        try:
                            async with asyncio.timeout(60.0):
                                chunk_res = await fetch_fn(sess, **fetch_kwargs)
                            if isinstance(chunk_res, dict):
                                price_results.update(chunk_res)
                                self._mark_chunk_warmed(sym_chunk, chunk_res)
                                self._update_symbol_ohlcv_backoff(sym_chunk, chunk_res, now_utc)
                        except Exception as mt5_to_err:
                            err_desc = (
                                f"{type(mt5_to_err).__name__}: {mt5_to_err}"
                                if str(mt5_to_err)
                                else type(mt5_to_err).__name__
                            )
                            logger.warning(
                                f"[MarketDataSync] OHLCV fetch timed out / failed for {sym_chunk}: {err_desc}"
                            )
                            try:
                                rb_fn = getattr(sess, "rollback", None)
                                if callable(rb_fn):
                                    rb_res = rb_fn()
                                    if inspect.isawaitable(rb_res):
                                        await rb_res
                                await _market_store().safe_expunge_tx(sess)
                            except Exception as rb_err:
                                logger.debug(f"[MarketDataSync] Post-timeout chunk cleanup skipped: {rb_err}")
                    summary["price_fetch"].update(price_results)

                    # Publish live TickPriceEvent for each synced symbol to EventBus
                    bus = self.event_bus
                    if bus is None:
                        try:
                            from monika.core.primitives.event_bus import get_event_bus

                            bus = get_event_bus()
                        except Exception:
                            bus = None

                    if bus and hasattr(self._mt5, "get_current_price"):
                        for sym in target_symbols:
                            try:
                                async with asyncio.timeout(10.0):
                                    quote = await self._mt5.get_current_price(sym)
                                if quote and isinstance(quote, dict):
                                    bid = float(quote.get("bid", 0.0) or 0.0)
                                    ask = float(quote.get("ask", 0.0) or 0.0)
                                    last = float(quote.get("last", 0.0) or 0.0)
                                    if bid > 0 or ask > 0:
                                        raw_time = quote.get("time")
                                        quote_dt: Optional[datetime] = None
                                        if isinstance(raw_time, datetime):
                                            quote_dt = (
                                                raw_time.replace(tzinfo=timezone.utc)
                                                if raw_time.tzinfo is None
                                                else raw_time.astimezone(timezone.utc)
                                            )
                                        elif (
                                            isinstance(raw_time, (int, float))
                                            and not isinstance(raw_time, bool)
                                            and math.isfinite(float(raw_time))
                                            and float(raw_time) > 0.0
                                        ):
                                            quote_dt = datetime.fromtimestamp(float(raw_time), tz=timezone.utc)
                                        if quote_dt is not None and (now_utc - quote_dt).total_seconds() > 259200.0:
                                            logger.debug(
                                                "[MarketDataSync] Dropping stale tick for %s (age=%.0fs)",
                                                sym,
                                                (now_utc - quote_dt).total_seconds(),
                                            )
                                            continue
                                        from monika.core.primitives.event_bus import TickPriceEvent

                                        t_evt = TickPriceEvent(
                                            symbol=sym,
                                            bid=bid,
                                            ask=ask,
                                            last=last or ((bid + ask) / 2.0 if bid and ask else bid or ask),
                                            spread=round(ask - bid, 5) if ask > bid else 0.0,
                                            timestamp=quote_dt or datetime.now(timezone.utc),
                                        )
                                        await bus.publish(t_evt)
                            except Exception as tick_err:
                                logger.debug(f"[MarketDataSync] Failed to publish tick for {sym}: {tick_err}")

                    # 2. Compute Technical Indicators (M15, H1, H4, D1) for Tier-1
                    store = _market_store()
                    try:
                        await store.safe_expunge_tx(sess)
                    except Exception as exc:
                        logger.debug("MarketDataScheduler pre-indicator expunge skipped: %s", exc)
                    indicator_timeframes = list(self.timeframes)
                    calc = TechnicalIndicatorCalculator(sess, self.settings.get("trading", {}))
                    ind_results = await calc.compute_all_symbols(target_symbols, indicator_timeframes)
                    summary["indicators"].update(ind_results or {})

                    # 3. Analyze Market Structure (Swings, SR, FVG) for Tier-1 only
                    try:
                        await store.safe_expunge_tx(sess)
                    except Exception as exc:
                        logger.debug("MarketDataScheduler pre-structure expunge skipped: %s", exc)
                    analyzer = MarketStructureAnalyzer(sess, self.settings)
                    analyzer._last_analyzed_candle = self._structure_candle_cache
                    analyzer._last_analysis_counts = self._structure_counts_cache
                    struct_results = await analyzer.analyze_all(target_symbols, indicator_timeframes)
                    summary["structure"] = {k: sum(v.values()) for k, v in struct_results.items()}
                    try:
                        await store.safe_expunge_tx(sess)
                    except Exception as exc:
                        logger.debug("MarketDataScheduler post-structure expunge skipped: %s", exc)

                    # 3b. Refresh cross-asset contagion regime detector for RiskGate
                    regime_info = await self._refresh_schmitt_regime(sess, self.asset_universe, now_utc)
                    if regime_info is not None:
                        summary["schmitt_regime"] = regime_info

                # 4. Tier-2 Quant Universe (D1-only batched ingestion post NYSE open/close OR cold-start catch-up)
                effective_tier2_sync = should_sync_tier2
                effective_tier2_slot = tier2_slot
                if not effective_tier2_sync and tier2_symbols and self._last_quant_d1_sync_slot is None:
                    try:
                        from datetime import datetime as _real_datetime

                        probe_store = _market_store()
                        sample_rows = await probe_store.fetch_recent_closes_for_regime(
                            symbols=tier2_symbols[:5],
                            timeframe="D1",
                            limit=5,
                            tx=sess,
                        )
                        newest_t2 = max((r[1] for r in sample_rows if isinstance(r[1], _real_datetime)), default=None)
                        if newest_t2 is None:
                            effective_tier2_sync = True
                            effective_tier2_slot = (now_utc.date().isoformat(), "cold_start_catchup")
                        else:
                            t2_utc = (
                                newest_t2 if newest_t2.tzinfo is not None else newest_t2.replace(tzinfo=timezone.utc)
                            )
                            if (now_utc - t2_utc).total_seconds() > (96.0 * 3600.0):
                                effective_tier2_sync = True
                                effective_tier2_slot = (now_utc.date().isoformat(), "cold_start_catchup")
                    except Exception as t2_probe_err:
                        logger.debug(f"[MarketDataSync] Tier-2 cold-start probe skipped: {t2_probe_err}")

                if effective_tier2_sync:
                    store = _market_store()
                    tier2_batch = list(tier2_symbols)
                    target_upper = {s.upper() for s in target_symbols}
                    if "US500" not in target_upper and "US500" not in {s.upper() for s in tier2_batch}:
                        tier2_batch.append("US500")

                    tier2_prices_total = 0
                    tier2_inds_total = 0
                    batch_size = 25
                    for idx in range(0, len(tier2_batch), batch_size):
                        chunk = tier2_batch[idx : idx + batch_size]
                        b_prices = await self._mt5.fetch_and_save_all(sess, symbols=chunk, timeframes=["D1"], count=220)
                        if isinstance(b_prices, dict):
                            summary["price_fetch"].update(b_prices)
                            tier2_prices_total += sum(b_prices.values())
                        await store.commit_tx(sess, label=f"tier2_d1_ohlcv_{idx}")
                        await store.safe_expunge_tx(sess)

                        b_calc = TechnicalIndicatorCalculator(sess, self.settings.get("trading", {}))
                        b_inds = await b_calc.compute_all_symbols(chunk, ["D1"])
                        if isinstance(b_inds, dict):
                            summary["indicators"].update(b_inds)
                            tier2_inds_total += sum(b_inds.values())
                        if session is None:
                            await store.commit_tx(sess, label=f"tier2_d1_ind_{idx}")
                        await store.safe_expunge_tx(sess)

                    self._last_quant_d1_sync_slot = effective_tier2_slot
                    summary["tier2_quant"] = {
                        "slot": list(effective_tier2_slot) if effective_tier2_slot else None,
                        "symbols": len(tier2_batch),
                        "price_bars": tier2_prices_total,
                        "indicators": tier2_inds_total,
                    }

            try:
                if session is not None:
                    await _execute_sync(session)
                else:
                    async with get_session() as sess:
                        await _execute_sync(sess)

                self._last_sync_time = datetime.now(timezone.utc)
                logger.info(
                    f"[MarketDataSync] Sinkronisasi selesai untuk {len(target_symbols)} simbol. "
                    f"Price bars: {sum(summary['price_fetch'].values())} | "
                    f"Indicators: {sum(summary['indicators'].values())} | "
                    f"Structure elements: {sum(summary['structure'].values())}"
                )
                summary["status"] = "success"
                return summary

            except Exception as e:
                logger.error(f"[MarketDataSync] Gagal melakukan sinkronisasi data pasar: {e}")
                summary["status"] = "error"
                summary["error"] = str(e)
                return summary

    async def _refresh_schmitt_regime(
        self,
        sess: Any,
        symbols: list[str],
        now_utc: datetime,
    ) -> Optional[dict[str, Any]]:
        """Update SchmittRegimeDetector from recent cross-asset H1/D1 returns."""
        clean_symbols = [s for s in dict.fromkeys(symbols) if s]
        if len(clean_symbols) < 2:
            return None

        try:
            import math
            import pandas as pd

            from monika.domain.indicators.regime_detector import get_schmitt_regime_detector

            store = _market_store()
            detector = get_schmitt_regime_detector()
            fallback_candidate: Optional[tuple[str, pd.DataFrame, int]] = None

            for tf in ("H1", "D1"):
                rows = await store.fetch_recent_closes_for_regime(
                    symbols=clean_symbols,
                    timeframe=tf,
                    limit=len(clean_symbols) * 90,
                    tx=sess,
                )
                if not rows or len(rows) < 20:
                    continue

                records = [(r[1], r[0], float(r[2])) for r in rows]
                df_raw = pd.DataFrame(records, columns=["timestamp", "symbol", "close"])
                if tf == "D1":
                    df_raw["timestamp"] = pd.to_datetime(df_raw["timestamp"], utc=True).dt.normalize()
                close_df = df_raw.pivot_table(
                    index="timestamp", columns="symbol", values="close", aggfunc="last"
                ).sort_index()
                # Exclude weekend/off-session crypto-only rows before windowing so TradFi returns stay contiguous
                min_row_syms = max(2, int(close_df.shape[1] * 0.5))
                close_df = close_df.loc[close_df.notna().sum(axis=1) >= min_row_syms].tail(90)
                if tf != "D1" and len(close_df) >= 12:
                    # Drop closed regional-session indices with sparse overlap in the aligned H1 window
                    min_col_obs = max(12, int(len(close_df) * 0.5))
                    filtered_df = close_df.dropna(axis=1, thresh=min_col_obs)
                    if filtered_df.shape[1] >= 2:
                        close_df = filtered_df

                close_df = close_df.tail(80)
                if close_df.shape[1] < 2 or len(close_df) < 12:
                    continue

                returns_df = close_df.pct_change(fill_method=None).iloc[1:]
                density_probe = detector.compute_edge_density(returns_df)
                if math.isfinite(density_probe):
                    new_state = detector.update(returns_df, as_of=now_utc)
                    return {
                        "timeframe": tf,
                        "state": new_state.value,
                        "density": detector.last_density,
                        "assets": int(close_df.shape[1]),
                        "bars": int(len(returns_df)),
                    }
                fallback_candidate = (tf, returns_df, int(close_df.shape[1]))

            if fallback_candidate is not None:
                tf, returns_df, n_assets = fallback_candidate
                new_state = detector.update(returns_df, as_of=now_utc)
                return {
                    "timeframe": tf,
                    "state": new_state.value,
                    "density": detector.last_density,
                    "assets": n_assets,
                    "bars": int(len(returns_df)),
                }
        except (ValueError, TypeError, AttributeError, RuntimeError) as exc:
            logger.debug(f"[MarketDataSync] Schmitt regime refresh skipped: {exc}")
        return None

    async def ensure_deep_history(self, session: Optional[Any] = None) -> dict:
        """
        Cold-start auto-bootstrap: ensures sufficient historical data for pattern similarity screening.
        Runs once on startup.
        1. Bulk-loads multi-year OHLCV bars from MT5.
        2. Backfills 5 years of daily VIX and DXY from Yahoo Finance if DB is sparse.
        3. Seeds 2022-2026 historical macroeconomic milestones into MarketChronicle.
        """
        DEEP_REQ = {
            "D1": 1400,  # ~4 years
            "H4": 4500,  # ~3 years
            "H1": 9000,  # ~1.5 years
        }

        async def _run_bootstrap(sess: Any) -> dict:
            from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

            store = _market_store()
            ingestion = _ingestion_port()
            report = {"ohlcv_bulk": {}, "vix": 0, "dxy": 0, "milestones": 0}

            # 1. Check & Bulk-Load OHLCV from MT5 (Tier-1 full depth + Tier-2 D1-only in chunks of 25)
            if self._mt5 and await self._mt5.ensure_connected():
                for sym in self.asset_universe:
                    for tf, needed_count in DEEP_REQ.items():
                        cnt = await store.count_ohlcv_bars(symbol=sym, timeframe=tf, tx=sess)
                        if cnt < int(needed_count * 0.75):
                            logger.info(
                                f"[DeepHistory] Bulk-loading {sym} {tf} from MT5: have {cnt}, requesting {needed_count}..."
                            )
                            try:
                                res = await self._mt5.fetch_and_save_all(
                                    sess, symbols=[sym], timeframes=[tf], count=needed_count
                                )
                                report["ohlcv_bulk"][f"{sym}_{tf}"] = res.get(f"{sym}/{tf}", res.get(f"{sym}_{tf}", 0))
                            except Exception as e:
                                logger.warning(f"[DeepHistory] Failed bulk loading {sym} {tf}: {e}")

                tier2_syms = self._get_tier2_quant_symbols()
                if tier2_syms:
                    tier2_bootstrap = list(tier2_syms)
                    tier1_upper = {s.upper() for s in self.asset_universe}
                    if "US500" not in tier1_upper and "US500" not in {s.upper() for s in tier2_bootstrap}:
                        tier2_bootstrap.append("US500")
                    missing_tier2: list[str] = []
                    tier2_d1_count = 250
                    for sym in tier2_bootstrap:
                        cnt = await store.count_ohlcv_bars(symbol=sym, timeframe="D1", tx=sess)
                        if cnt < int(tier2_d1_count * 0.75):
                            missing_tier2.append(sym)
                    for idx in range(0, len(missing_tier2), 25):
                        chunk = missing_tier2[idx : idx + 25]
                        try:
                            res = await self._mt5.fetch_and_save_all(
                                sess, symbols=chunk, timeframes=["D1"], count=tier2_d1_count
                            )
                            if isinstance(res, dict):
                                for sym in chunk:
                                    val = res.get(f"{sym}/D1", res.get(f"{sym}_D1", 0))
                                    if val:
                                        report["ohlcv_bulk"][f"{sym}_D1"] = val
                            await store.commit_tx(sess, label=f"tier2_deep_d1_{idx}")
                            await store.safe_expunge_tx(sess)
                        except Exception as e:
                            logger.warning(f"[DeepHistory] Failed Tier-2 D1 chunk {chunk[:3]}: {e}")

            # 2. Check & Backfill 5-Year VIX from Yahoo Finance
            try:
                vix_cnt = await store.count_vix_rows(tx=sess)
                if vix_cnt < 365:
                    logger.info(f"[DeepHistory] VIX rows={vix_cnt} (<365). Downloading 5y VIX history...")
                    vix_fetcher: Any = ingestion.create_macro_fetcher("vix", sess, settings=self.settings)
                    report["vix"] = await vix_fetcher.fetch(period="5y")
            except Exception as e:
                logger.warning(f"[DeepHistory] VIX 5y backfill skipped: {e}")

            # 3. Check & Backfill 5-Year DXY from Yahoo Finance
            try:
                dxy_cnt = await store.count_dxy_rows(tx=sess)
                if dxy_cnt < 365:
                    logger.info(f"[DeepHistory] DXY rows={dxy_cnt} (<365). Downloading 5y DXY history...")
                    dxy_fetcher: Any = ingestion.create_macro_fetcher("dxy", sess, settings=self.settings)
                    report["dxy"] = await dxy_fetcher.fetch(period="5y")
            except Exception as e:
                logger.warning(f"[DeepHistory] DXY 5y backfill skipped: {e}")

            # 4. Seed Historical Macro Milestones
            try:
                c_writer = ChronicleWriter(self.settings)
                report["milestones"] = await c_writer.seed_historical_macro_milestones(sess)
            except Exception as e:
                logger.warning(f"[DeepHistory] Macro milestones seed skipped: {e}")

            return report

        async with self._sync_lock:
            try:
                if session is not None:
                    return await _run_bootstrap(session)
                else:
                    async with get_session() as sess:
                        return await _run_bootstrap(sess)
            except Exception as e:
                logger.error(f"[DeepHistory] Bootstrap failed: {e}")
                return {"error": str(e)}

    async def start(self) -> None:
        """Loop latar belakang untuk sinkronisasi berkala data pasar."""
        self._running = True
        logger.info(f"MarketDataScheduler dimulai (interval: {self.interval_seconds} detik).")

        # Run cold-start deep history bootstrap once upon starting
        try:
            await self.ensure_deep_history()
        except Exception as e:
            logger.warning(f"Initial deep history check encountered an error: {e}")

        while self._running:
            try:
                await self.sync_now()
            except Exception as e:
                logger.error(f"Error pada loop MarketDataScheduler: {e}")

            # Jeda sebelum iterasi berikutnya
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
                break
            except asyncio.TimeoutError:
                logger.debug("MarketDataScheduler %ss sleep elapsed.", self.interval_seconds)
            except asyncio.CancelledError:
                break

    def stop(self) -> None:
        """Menghentikan background scheduler."""
        self._running = False
        self._stop_event.set()
        logger.info("MarketDataScheduler dihentikan.")
