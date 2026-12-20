# ==============================================================================
# File: scheduler/flash_crash_detector.py
# ==============================================================================

"""
Flash Crash Circuit Breaker (Async).

Mendeteksi lonjakan / anomali volatilitas ekstrem intra-candle dengan Dual-Threshold Confluence:
1. Lonjakan Relatif: Range Move >= N x ATR_14 (H1)
2. Lonjakan Absolut: Move Percentage >= Min % Move (berdasarkan kelas aset: Crypto, FX, Komoditas)

Tindakan saat terdeteksi:
1. Kirim notifikasi darurat ke Telegram via AgentNotifier.
2. Geser Stop Loss ke Breakeven (entry price) untuk semua posisi terbuka pada simbol tersebut.
3. Karantina / blokir entry baru pada simbol terkait selama cooldown (default 30 min) di Risk Gate.
4. Persistensi status karantina ke PostgreSQL SystemConfig agar tahan restart.
"""

import asyncio
from collections import deque
import inspect
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, Optional

import monika.core.primitives.clock as clock
from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus
from monika.domain.market.instrument_identity import canonical_tick_symbol
from monika.domain.ports.scheduler_risk_store_port import SchedulerRiskStorePort

logger = logging.getLogger("TradingAgent.FlashCrashDetector")


def _risk_store() -> SchedulerRiskStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_risk_store", SchedulerRiskStorePort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerRiskStorePort."""
    return _risk_store().open_tx(read_only=read_only)


def _push_monotonic_window(
    buf: deque[tuple[Any, float]],
    min_dqs: dict[str, deque[tuple[Any, float, int]]],
    max_dqs: dict[str, deque[tuple[Any, float, int]]],
    seqs: dict[str, int],
    sym_clean: str,
    ts: Any,
    price: float,
    cutoff: Any,
) -> Optional[tuple[float, float]]:
    """Push a price sample into a bounded deque and return (min, max) in O(1) amortized."""
    min_dq = min_dqs.get(sym_clean)
    max_dq = max_dqs.get(sym_clean)
    if min_dq is None or max_dq is None:
        min_dq = deque()
        max_dq = deque()
        seq = 0
        for item_ts, item_px in buf:
            while min_dq and min_dq[-1][1] >= item_px:
                min_dq.pop()
            min_dq.append((item_ts, item_px, seq))
            while max_dq and max_dq[-1][1] <= item_px:
                max_dq.pop()
            max_dq.append((item_ts, item_px, seq))
            seq += 1
        min_dqs[sym_clean] = min_dq
        max_dqs[sym_clean] = max_dq
    else:
        seq = seqs[sym_clean]

    buf.append((ts, price))
    item_seq = seq
    seq += 1
    seqs[sym_clean] = seq

    while min_dq and min_dq[-1][1] >= price:
        min_dq.pop()
    min_dq.append((ts, price, item_seq))
    while max_dq and max_dq[-1][1] <= price:
        max_dq.pop()
    max_dq.append((ts, price, item_seq))

    while buf and buf[0][0] < cutoff:
        buf.popleft()
    oldest_seq = seq - len(buf)
    while min_dq and min_dq[0][2] < oldest_seq:
        min_dq.popleft()
    while max_dq and max_dq[0][2] < oldest_seq:
        max_dq.popleft()

    if len(buf) < 2:
        return None
    return min_dq[0][1], max_dq[0][1]


# Baseline fallback thresholds per asset class
DEFAULT_SYMBOL_RULES = {
    "BTCUSD": {"atr_multiplier": 6.0, "min_pct_move": 4.0},
    "EURUSD": {"atr_multiplier": 5.0, "min_pct_move": 1.2},
    "GBPUSD": {"atr_multiplier": 5.0, "min_pct_move": 1.2},
    "USDJPY": {"atr_multiplier": 5.0, "min_pct_move": 1.2},
    "AUDUSD": {"atr_multiplier": 5.0, "min_pct_move": 1.2},
    "XAUUSD": {"atr_multiplier": 4.5, "min_pct_move": 2.5},
    "XTIUSD": {"atr_multiplier": 4.5, "min_pct_move": 2.5},
    "XBRUSD": {"atr_multiplier": 4.5, "min_pct_move": 2.5},
}


class FlashCrashDetector:
    """
    Sistem pemantau dan circuit breaker lonjakan harga kilat (Flash Crash) berbasis Dual-Threshold.
    """

    def __init__(
        self,
        settings: dict,
        execution_service: Any = None,
        notifier: Any = None,
        breakeven_callback: Any = None,
        mt5_client: Any = None,
    ):
        self.settings = settings or {}
        self.execution_service = execution_service
        self.notifier = notifier
        self._breakeven_callback = breakeven_callback
        self._mt5 = mt5_client

        trading_cfg = self.settings.get("trading") or {}
        risk_cfg = trading_cfg.get("risk") or {}
        flash_cfg = risk_cfg.get("flash_crash") or {}
        self.enabled: bool = flash_cfg.get("enabled", True)
        self.default_atr_multiplier: float = float(
            flash_cfg.get("default_atr_multiplier", flash_cfg.get("atr_multiplier", 5.0))
        )
        self.default_min_pct_move: float = float(flash_cfg.get("default_min_pct_move", 2.0))
        self.lookback_minutes: int = int(flash_cfg.get("lookback_minutes", 15))
        self.cooldown_minutes: int = int(flash_cfg.get("cooldown_minutes", 30))
        self.symbol_rules: dict[str, dict] = flash_cfg.get("symbol_rules") or {}

        # Simpan waktu expiry blokir per simbol {symbol: datetime_utc}
        self._blocked_symbols: dict[str, datetime] = {}
        self._tick_windows: dict[str, deque[tuple[float, float]]] = {}
        self._window_min_deques: dict[str, deque[tuple[float, float, int]]] = {}
        self._window_max_deques: dict[str, deque[tuple[float, float, int]]] = {}
        self._window_seqs: dict[str, int] = {}
        self._tick_min_deques: dict[str, deque[tuple[datetime, float, int]]] = {}
        self._tick_max_deques: dict[str, deque[tuple[datetime, float, int]]] = {}
        self._tick_seqs: dict[str, int] = {}
        self._persisted_loaded: bool = False

    def set_breakeven_callback(self, callback: Any, mt5_client: Any = None) -> None:
        """Bind a late-initialized breakeven SL/TP modifier callback without constructor cycles."""
        self._breakeven_callback = callback
        if mt5_client is not None:
            self._mt5 = mt5_client

    def get_symbol_thresholds(self, symbol: str) -> tuple[float, float]:
        """Mengembalikan (atr_multiplier, min_pct_move) untuk simbol tertentu."""
        sym_clean = canonical_tick_symbol(symbol)
        rule = self.symbol_rules.get(sym_clean) or DEFAULT_SYMBOL_RULES.get(sym_clean)
        if rule:
            atr_mult = float(rule.get("atr_multiplier", self.default_atr_multiplier))
            min_pct = float(rule.get("min_pct_move", self.default_min_pct_move))
            return atr_mult, min_pct
        return self.default_atr_multiplier, self.default_min_pct_move

    async def get_latest_atr(self, session: Any, symbol: str) -> Optional[float]:
        """Fetch latest H1 ATR_14 value for symbol from TechnicalIndicator table."""
        try:
            return await _risk_store().get_latest_atr_h1(symbol=symbol, as_of=clock.now(), tx=session)
        except Exception as e:
            logger.debug(f"Failed to query latest ATR for {symbol}: {e}")
            return None

    async def load_persisted_blocks(self, session: Any) -> None:
        """Memuat status karantina aktif dari database SystemConfig saat inisialisasi/restart."""
        try:
            now = clock.now()
            store = _risk_store()
            configs = await store.list_system_configs_by_prefix(prefix="flash_crash_blocked_", tx=session)
            expired_keys: list[str] = []

            for cfg_key, cfg_val in configs:
                if not cfg_val:
                    continue
                sym = cfg_key.replace("flash_crash_blocked_", "").strip().upper()
                try:
                    expiry = datetime.fromisoformat(cfg_val)
                    if expiry.tzinfo is None:
                        expiry = expiry.replace(tzinfo=timezone.utc)
                    if expiry > now:
                        self._blocked_symbols[sym] = expiry
                        logger.info(f"Loaded active flash crash quarantine for {sym} until {expiry.isoformat()}")
                    else:
                        expired_keys.append(cfg_key)
                except Exception as parse_err:
                    logger.debug(f"Could not parse flash crash config timestamp {cfg_val}: {parse_err}")
            if expired_keys:
                await store.delete_system_configs_by_keys(keys=expired_keys, tx=session, commit=True)
            else:
                await session.commit()
            self._persisted_loaded = True
        except Exception as e:
            logger.debug(f"Failed loading persisted flash crash blocks: {e}")

    async def ensure_blocks_loaded(self, session_factory: Any = None) -> None:
        """Eagerly load persisted flash crash blocks if not yet loaded into memory."""
        if self._persisted_loaded:
            return
        if session_factory is None:
            if not _risk_store().is_tx_factory_initialized():
                return
            session_factory = get_session
        async with session_factory() as session:
            await self.load_persisted_blocks(session)

    def is_symbol_blocked(self, symbol: str) -> bool:
        """Mengecek apakah simbol sedang dalam status karantina flash crash."""
        if not self.enabled:
            return False
        sym_clean = canonical_tick_symbol(symbol)
        blocked_until = self._blocked_symbols.get(sym_clean)
        if not blocked_until:
            return False
        now = clock.now()
        if blocked_until.tzinfo is None and now.tzinfo is not None:
            blocked_until = blocked_until.replace(tzinfo=timezone.utc)
        elif blocked_until.tzinfo is not None and now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        if now < blocked_until:
            return True
        else:
            self._blocked_symbols.pop(sym_clean, None)
            return False

    def record_tick(
        self, symbol: str, price: float, atr_h1: Optional[float] = None, now_ts: Optional[float] = None
    ) -> bool:
        """Record a tick in the 30-second sliding ring buffer (PRD FR-4.3).

        Returns True when the 30s tick range breaches Dual-Threshold Confluence.
        """
        if not self.enabled or not math.isfinite(price) or price <= 0.0:
            return False
        sym_clean = canonical_tick_symbol(symbol)
        ts = now_ts if now_ts is not None else clock.now().timestamp()
        buf = self._tick_windows.setdefault(sym_clean, deque(maxlen=600))
        extrema = _push_monotonic_window(
            buf,
            self._window_min_deques,
            self._window_max_deques,
            self._window_seqs,
            sym_clean,
            ts,
            float(price),
            ts - 30.0,
        )
        if extrema is None:
            return False
        min_price, max_price = extrema
        move = max_price - min_price
        move_pct = (move / float(buf[0][1])) * 100.0
        atr_mult_thresh, min_pct_thresh = self.get_symbol_thresholds(sym_clean)
        if atr_h1 is not None and atr_h1 > 0.0:
            return (move >= (atr_mult_thresh * atr_h1)) and (move_pct >= min_pct_thresh)
        return move_pct >= min_pct_thresh

    async def check(self, session: Any) -> list[dict]:
        """
        Memeriksa semua simbol universe terhadap kondisi flash crash menggunakan Dual-Threshold Confluence.
        """
        if not self.enabled:
            return []

        if not self._persisted_loaded:
            await self.load_persisted_blocks(session)

        now = clock.now()
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
        asset_u = trading_cfg.get(
            "asset_universe", ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "BTCUSD", "XTIUSD", "XBRUSD"]
        )
        quant_u = trading_cfg.get("quant_universe", []) or []
        store = _risk_store()
        open_pos_syms: list[str] = []
        try:
            open_pos_syms = await store.list_open_position_symbols(tx=session)
        except Exception:
            open_pos_syms = []

        seen_clean: set[str] = set()
        symbols: list[str] = []
        for raw_s in list(asset_u) + list(quant_u) + open_pos_syms:
            clean_s = canonical_tick_symbol(str(raw_s))
            if clean_s and clean_s not in seen_clean:
                seen_clean.add(clean_s)
                symbols.append(clean_s)
        alerts = []

        for symbol in symbols:
            try:
                # 1. Ambil nilai ATR_14 H1 terbaru
                atr_h1 = await self.get_latest_atr(session, symbol)
                if not atr_h1 or atr_h1 <= 0:
                    continue

                # 2. Ambil candle M15 (atau fallback M5) dalam lookback window (ISOLASI TIMEFRAME: TIDAK H1)
                lookback_dt = now - timedelta(minutes=self.lookback_minutes)
                candles = await store.list_recent_candles_since(
                    symbol=symbol,
                    timeframe="M15",
                    since=lookback_dt,
                    tx=session,
                )

                if not candles:
                    candles = await store.list_recent_candles_since(
                        symbol=symbol,
                        timeframe="M5",
                        since=lookback_dt,
                        tx=session,
                    )

                if not candles:
                    continue

                max_high = max(c.high for c in candles)
                min_low = min(c.low for c in candles)
                range_move = max_high - min_low
                current_price = (
                    candles[0].close if hasattr(candles[0], "close") and candles[0].close > 0 else candles[0].open
                )

                if current_price <= 0:
                    continue

                move_pct = (range_move / current_price) * 100.0
                atr_mult_thresh, min_pct_thresh = self.get_symbol_thresholds(symbol)

                # 3. DUAL-THRESHOLD CONFLUENCE: Lonjakan Relatif (ATR) DAN Lonjakan Absolut (% Harga)
                is_flash_crash = (range_move >= (atr_mult_thresh * atr_h1)) and (move_pct >= min_pct_thresh)

                if is_flash_crash:
                    sym_clean = canonical_tick_symbol(symbol)
                    if self.is_symbol_blocked(sym_clean):
                        continue

                    blocked_until = now + timedelta(minutes=self.cooldown_minutes)
                    self._blocked_symbols[sym_clean] = blocked_until
                    try:
                        await store.upsert_system_config(
                            key=f"flash_crash_blocked_{sym_clean}",
                            value=blocked_until.isoformat(),
                            tx=session,
                            commit=True,
                        )
                    except Exception as e:
                        logger.debug(f"Failed to persist flash crash block to DB (non-fatal): {e}")

                    multiplier = round(range_move / atr_h1, 2)
                    alert_info = {
                        "symbol": symbol,
                        "range_move": range_move,
                        "move_pct": round(move_pct, 2),
                        "atr_h1": atr_h1,
                        "multiplier": multiplier,
                        "high": max_high,
                        "low": min_low,
                        "blocked_until": blocked_until.isoformat(),
                    }
                    alerts.append(alert_info)
                    logger.critical(
                        f"[DARURAT] FLASH CRASH DETECTED on {symbol}! Move={range_move:.5f} ({move_pct:.2f}% | {multiplier}x ATR H1). "
                        f"Symbol blocked for {self.cooldown_minutes} min until {blocked_until}."
                    )

                    # 4. Emergency SL tighten ke breakeven untuk posisi terbuka
                    await self._protect_open_positions(session, sym_clean, now)

                    try:
                        await get_event_bus().publish(
                            CircuitBreakerEvent(
                                component=f"flash_crash:{sym_clean}",
                                reason=f"FLASH_CRASH {sym_clean} move={move_pct:.2f}% ({multiplier}x ATR)",
                                is_active=True,
                                cooldown_seconds=int(self.cooldown_minutes) * 60,
                                scope="symbol",
                                symbol=sym_clean,
                            )
                        )
                    except Exception as bus_err:
                        logger.error(f"Failed to publish CircuitBreakerEvent for {sym_clean}: {bus_err}")

                    # 5. Kirim notifikasi Telegram (mendukung .send() dan .send_critical())
                    if self.notifier:
                        msg = (
                            f"[DARURAT] <b>CIRCUIT BREAKER: FLASH CRASH DETECTED</b>\n\n"
                            f"Instrumen: <b>{symbol}</b>\n"
                            f"Pergerakan: <code>{range_move:.5f}</code> ({move_pct:.2f}% | {multiplier}x ATR H1: {atr_h1:.5f})\n"
                            f"High: {max_high:.5f} | Low: {min_low:.5f}\n\n"
                            f"[KEAMANAN] <b>Tindakan Otomatis</b>:\n"
                            f"• Stop Loss posisi terbuka otomatis digeser ke Breakeven\n"
                            f"• Entry baru diblokir selama {self.cooldown_minutes} menit."
                        )
                        try:
                            if hasattr(self.notifier, "send"):
                                await self.notifier.send(msg)
                            elif hasattr(self.notifier, "send_critical"):
                                await self.notifier.send_critical(msg)
                        except Exception as e:
                            logger.error(f"Failed to send flash crash alert: {e}")

                    # Catat ke ActivityLog
                    try:
                        await store.record_flash_crash_audit(
                            description=f"FLASH CRASH: {symbol} moved {range_move:.5f} ({move_pct:.2f}% / {multiplier}x ATR). Cooldown {self.cooldown_minutes}m.",
                            payload={
                                "symbol": symbol,
                                "range_move": range_move,
                                "move_pct": move_pct,
                                "multiplier": multiplier,
                                "cooldown_minutes": self.cooldown_minutes,
                            },
                            correlation_id=f"flash_crash_{symbol}_{int(now.timestamp())}",
                            actor="flash_crash_detector",
                            tx=session,
                        )
                    except Exception as exc:
                        logger.debug("Flash crash event record persistence skipped: %s", exc)

            except Exception as e:
                logger.error(f"Error checking flash crash for {symbol}: {e}")

        return alerts

    async def _protect_open_positions(self, session: Any, symbol: str, now: datetime):
        """Memperketat SL ke level breakeven untuk posisi terbuka pada simbol terdampak."""
        try:
            from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

            eff_is_paper = resolve_paper_trading_enabled(self.settings)
            positions: list[Any] = await _risk_store().list_open_positions(
                is_paper=bool(eff_is_paper),
                symbol=symbol,
                tx=session,
            )

            from monika.core.primitives.async_locks import get_shared_ticket_lock
            from monika.core.risk.trailing_math import is_exempt_news_sl_modification

            for pos in positions:
                try:
                    if not pos.mt5_ticket:
                        continue
                    if is_exempt_news_sl_modification(
                        getattr(pos, "trailing_override_json", None),
                        source_strategy_id=getattr(pos, "source_strategy_id", None),
                        decision_source=getattr(pos, "decision_source", None),
                    ):
                        logger.debug(
                            "FlashCrash: Skipping breakeven snap for exempt strategy position %s ticket=%s",
                            pos.symbol,
                            pos.mt5_ticket,
                        )
                        continue
                    direction = (pos.direction or "").lower()
                    entry = pos.entry_price
                    current_sl = pos.sl

                    if not entry:
                        continue

                    # Fetch live quote to verify position is in profit before moving SL to breakeven
                    current_price = None
                    exec_svc = self.execution_service
                    mt5_cli = self._mt5 or (getattr(exec_svc, "mt5", None) if exec_svc else None)
                    if exec_svc and hasattr(exec_svc, "get_current_price"):
                        try:
                            p_val = await asyncio.wait_for(exec_svc.get_current_price(pos.symbol), timeout=5.0)
                            if isinstance(p_val, (tuple, list)) and len(p_val) > 0:
                                current_price = p_val[0]
                            elif isinstance(p_val, dict):
                                current_price = p_val.get("bid" if direction == "buy" else "ask") or p_val.get("price")
                            else:
                                current_price = p_val
                        except Exception as exc:
                            logger.debug("Flash crash primary quote lookup skipped for %s: %s", pos.symbol, exc)
                    if current_price is None and mt5_cli and hasattr(mt5_cli, "get_current_price"):
                        try:
                            tick = await asyncio.wait_for(mt5_cli.get_current_price(pos.symbol), timeout=5.0)
                            if isinstance(tick, dict):
                                current_price = tick.get("bid") if direction == "buy" else tick.get("ask")
                            else:
                                current_price = tick
                        except Exception as exc:
                            logger.debug("Flash crash fallback MT5 tick lookup skipped for %s: %s", pos.symbol, exc)
                    pos_curr_price = getattr(pos, "current_price", None)
                    if current_price is None and pos_curr_price is not None:
                        current_price = pos_curr_price

                    parsed_price: Optional[float] = None
                    if isinstance(current_price, (int, float, str)):
                        try:
                            parsed_price = float(current_price)
                        except ValueError, TypeError:
                            parsed_price = None
                    current_price = parsed_price

                    should_tighten = False
                    new_sl: Optional[float] = None
                    if current_price is not None and math.isfinite(current_price):
                        # Only tighten to BE if position is currently in profit (avoid MT5 INVALID_STOPS rejection)
                        if direction == "buy" and current_price > entry:
                            if current_sl is None or current_sl < entry:
                                should_tighten = True
                                new_sl = entry
                        elif direction == "sell" and current_price < entry:
                            if current_sl is None or current_sl > entry:
                                should_tighten = True
                                new_sl = entry

                    be_cb = self._breakeven_callback or (
                        getattr(exec_svc, "modify_position_sl_tp", None) if exec_svc else None
                    )
                    if should_tighten and new_sl is not None and callable(be_cb):
                        async with get_shared_ticket_lock(int(pos.mt5_ticket)):
                            cb_result = be_cb(
                                ticket=pos.mt5_ticket, sl=new_sl, tp=pos.tp, requested_by="flash_crash_detector"
                            )
                            if inspect.isawaitable(cb_result):
                                await cb_result
                        logger.info(
                            f"FlashCrash: SL tightened to breakeven ({new_sl}) for {pos.symbol} ticket={pos.mt5_ticket}"
                        )
                except Exception as pos_err:
                    logger.warning(f"FlashCrash: Failed protecting ticket {getattr(pos, 'mt5_ticket', '?')}: {pos_err}")
        except Exception as e:
            logger.error(f"FlashCrash _protect_open_positions error for {symbol}: {e}")

    async def on_tick(self, event: Any) -> None:
        """
        EventBus subscriber handler for TickPriceEvent.
        Performs fast, low-latency evaluation of sudden price spikes/crashes.
        """
        if not self.enabled:
            return

        symbol = getattr(event, "symbol", "")
        if not symbol:
            return

        sym_clean = canonical_tick_symbol(symbol)
        if self.is_symbol_blocked(sym_clean):
            return

        bid = float(getattr(event, "bid", 0.0) or 0.0)
        ask = float(getattr(event, "ask", 0.0) or 0.0)
        last_px = float(getattr(event, "last", 0.0) or 0.0)
        current_price = last_px or ((bid + ask) / 2.0 if bid and ask else bid or ask)
        if not math.isfinite(current_price) or current_price <= 0:
            return

        if not hasattr(self, "_tick_history"):
            self._tick_history = {}
        if not hasattr(self, "_tick_min_deques"):
            self._tick_min_deques = {}
            self._tick_max_deques = {}
            self._tick_seqs = {}

        now = getattr(event, "timestamp", None) or clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        history = self._tick_history.get(sym_clean)
        if history is None or not hasattr(history, "popleft"):
            history = deque(maxlen=600)
            self._tick_history[sym_clean] = history
            self._tick_min_deques.pop(sym_clean, None)
            self._tick_max_deques.pop(sym_clean, None)

        extrema = _push_monotonic_window(
            history,
            self._tick_min_deques,
            self._tick_max_deques,
            self._tick_seqs,
            sym_clean,
            now,
            current_price,
            now - timedelta(minutes=self.lookback_minutes),
        )
        if extrema is None:
            return

        min_price, max_price = extrema
        range_move = max_price - min_price
        move_pct = (range_move / history[0][1]) * 100.0

        atr_mult_thresh, min_pct_thresh = self.get_symbol_thresholds(sym_clean)

        if move_pct >= min_pct_thresh:
            try:
                store = _risk_store()
                async with get_session() as session:
                    atr_h1 = await self.get_latest_atr(session, sym_clean)
                    if atr_h1 and atr_h1 > 0 and range_move < (atr_mult_thresh * atr_h1):
                        # Filter out tick spikes that do not breach the ATR multiplier threshold
                        return
                    alerts = await self.check(session)
                    if not alerts:
                        # Direct sub-second flash crash protection if DB candles have not yet closed
                        blocked_until = now + timedelta(minutes=self.cooldown_minutes)
                        self._blocked_symbols[sym_clean] = blocked_until
                        try:
                            await store.upsert_system_config(
                                key=f"flash_crash_blocked_{sym_clean}",
                                value=blocked_until.isoformat(),
                                tx=session,
                                commit=True,
                            )
                        except Exception as cfg_err:
                            logger.debug(f"Failed to persist flash crash block to DB: {cfg_err}")

                        await self._protect_open_positions(session, sym_clean, now)
                        try:
                            from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus

                            bus = get_event_bus()
                            cb_event = CircuitBreakerEvent(
                                component=f"flash_crash:{sym_clean}",
                                reason=f"Flash crash on {sym_clean}: {move_pct:.2f}% price move",
                                is_active=True,
                                cooldown_seconds=self.cooldown_minutes * 60,
                                scope="symbol",
                                symbol=sym_clean,
                                timestamp=now,
                            )
                            await bus.publish(cb_event)
                        except Exception as pub_err:
                            logger.debug(f"Failed to publish CircuitBreakerEvent from FlashCrashDetector: {pub_err}")
            except Exception as e:
                logger.error(f"[FlashCrashDetector] on_tick check failed for {sym_clean}: {e}")
