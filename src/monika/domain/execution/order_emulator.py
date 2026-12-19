# ==============================================================================
# File: execution/order_emulator.py
# ==============================================================================

"""
Event-Driven Client Order Emulator (ClientOrderEmulator).

Menggantikan evaluasi Breakeven dan Trailing Stop dari polling terjadwal 10 menit
menjadi emulator lokal berbasis event tick (TickPriceEvent) latensi rendah.

Spesifikasi:
1. Berlangganan ke EventBus pada event TickPriceEvent dengan priority=1 (eksekusi cepat).
2. Menyimpan watermark per posisi (high_watermark, low_watermark, status BE, status Trailing).
3. Evaluasi langsung kondisi Breakeven (BE) saat profit >= 1.0 * ATR.
4. Evaluasi langsung kondisi Trailing Stop saat profit >= 2.0 * ATR.
5. Menghubungi ExecutionService untuk update SL real-time tanpa database polling thrashing.
"""

import asyncio
import inspect
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

import monika.core.primitives.clock as clock
from monika.core.primitives.event_bus import EventBus, TickPriceEvent
from monika.core.risk.trailing_math import (
    FIXED_HORIZON_MODE,
    R_TRAILING_MODES,
    compute_partial_tp1_plan,
    compute_r_ratchet_stop,
    parse_trailing_override,
)

logger = logging.getLogger(__name__)


@dataclass
class TrackedPosition:
    """Representasi in-memory posisi aktif yang diawasi oleh emulator."""

    ticket: int
    symbol: str
    direction: str  # 'buy' or 'sell'
    entry_price: float
    current_sl: float
    current_tp: Optional[float] = None
    atr: float = 0.0
    high_watermark: float = 0.0
    low_watermark: float = 0.0
    breakeven_activated: bool = False
    trailing_activated: bool = False
    is_modifying: bool = False
    last_sl_update: float = 0.0
    analysis_id: Optional[int] = None
    pair_group_id: Optional[str] = None
    total_volume: float = 0.0
    volume_min: float = 0.01
    volume_step: float = 0.01
    partial_tp1_executed: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PendingOrder:
    """Representasi pending order untuk evaluasi emulator."""

    ticket: int
    symbol: str
    type: str  # 'buy_stop', 'sell_stop', 'buy_limit', 'sell_limit'
    price: float
    volume: float = 0.01
    sl: Optional[float] = None
    tp: Optional[float] = None
    status: str = "pending"


def evaluate_pending_order(order: Any, bar: Any, spread: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """
    Evaluasi apakah pending order terpicu oleh bar harga dengan gap slippage handling.
    Supports both dict and object representations for order and bar.
    Evaluates BUY orders against Ask price (bid + spread) and SELL orders against Bid price.
    """

    def _val(obj: Any, key: str, default: Any = None) -> Any:
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    order_type = str(_val(order, "type", "")).lower()
    order_price = float(_val(order, "price", 0.0) or 0.0)
    bar_open = float(_val(bar, "open", 0.0) or 0.0)
    bar_high = float(_val(bar, "high", bar_open) or bar_open)
    bar_low = float(_val(bar, "low", bar_open) or bar_open)

    if spread is None:
        spread = float(_val(bar, "spread", 0.0) or 0.0)

    if order_price <= 0.0 or bar_open <= 0.0:
        return None

    # Buy orders execute at Ask (Bid + spread); Sell orders execute at Bid
    ask_open = bar_open + spread
    ask_high = bar_high + spread
    ask_low = bar_low + spread

    triggered = False
    fill_price = order_price

    if order_type == "buy_stop":
        triggered = ask_high >= order_price
        if triggered:
            fill_price = ask_open if ask_open > order_price else order_price
    elif order_type == "sell_stop":
        triggered = bar_low <= order_price
        if triggered:
            fill_price = bar_open if bar_open < order_price else order_price
    elif order_type == "buy_limit":
        triggered = ask_low <= order_price
        if triggered:
            # Positive slippage / gap improvement if opened below limit price
            fill_price = ask_open if ask_open < order_price else order_price
    elif order_type == "sell_limit":
        triggered = bar_high >= order_price
        if triggered:
            # Positive slippage / gap improvement if opened above limit price
            fill_price = bar_open if bar_open > order_price else order_price

    if not triggered:
        return None

    return {
        "triggered": True,
        "fill_price": fill_price,
        "order": order,
        "gap_slippage": fill_price != order_price,
    }


class ClientOrderEmulator:
    """
    Sub-second event-driven client-side order emulator for Trailing Stop & Breakeven.
    """

    def __init__(
        self,
        execution_service: Optional[Any] = None,
        event_bus: Optional[EventBus] = None,
        settings: Optional[Dict[str, Any]] = None,
        on_sl_adjustment: Optional[Callable[[int, float, str, Optional[int]], Awaitable[dict]]] = None,
    ):
        self.execution_service = execution_service
        self.event_bus = event_bus
        self.settings = settings or {}
        self.on_sl_adjustment = on_sl_adjustment

        trail_cfg = self.settings.get("trading", {}).get("trailing_stop") or self.settings.get("trailing_stop", {})
        self.enabled = trail_cfg.get("enabled", True)
        self.breakeven_atr_multiple = float(trail_cfg.get("breakeven_atr_multiple", 1.8))
        self.trail_atr_multiple = float(trail_cfg.get("trail_atr_multiple", 1.8))
        self.trailing_activation_atr_multiple = float(
            trail_cfg.get("trailing_activation_atr_multiple", 2.0 * self.breakeven_atr_multiple)
        )
        self.spread_buffer_atr = float(trail_cfg.get("spread_buffer_atr", 0.1))
        self.min_trail_step_atr = float(trail_cfg.get("min_trail_step_atr", 0.1))
        self.partial_tp_enabled = bool(trail_cfg.get("partial_tp_enabled", True))
        self.partial_tp1_fraction = float(trail_cfg.get("partial_tp1_fraction", 0.60))
        self.partial_tp1_atr_multiple = float(trail_cfg.get("partial_tp1_atr_multiple", 1.00))
        self.partial_tp1_be_buffer_atr = float(trail_cfg.get("partial_tp1_be_buffer_atr", 0.05))
        self.runner_tp2_atr_multiple = float(trail_cfg.get("runner_tp2_atr_multiple", 2.25))

        self._positions: Dict[int, TrackedPosition] = {}
        self._lock = asyncio.Lock()
        self._subscribed = False
        self._last_valid_prices: Dict[str, float] = {}
        self._pending_jump_ticks: Dict[str, float] = {}

        if self.event_bus is not None:
            self.subscribe(self.event_bus)

    evaluate_pending_order = staticmethod(evaluate_pending_order)

    @staticmethod
    def get_symbol_digits(symbol: str) -> int:
        """Deterministically resolves decimal precision digits via canonical InstrumentSpec SSOT."""
        from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes
        from monika.domain.risk.instruments.instruments import get_instrument_spec

        spec = get_instrument_spec(symbol)
        if spec is not None and spec.digits is not None:
            return int(spec.digits)
        clean_sym = strip_broker_affixes(symbol) or (symbol or "").strip().upper()
        if "JPY" in clean_sym or "XAG" in clean_sym or "SILVER" in clean_sym:
            return 3
        if any(
            x in clean_sym
            for x in ("XAU", "GOLD", "BTC", "ETH", "SOL", "XTI", "XBR", "OIL", "US30", "SPX", "NAS", "USTEC", "US500")
        ):
            return 2
        if is_equity_cfd_symbol(symbol):
            return 2
        return 5

    def subscribe(self, event_bus: EventBus) -> None:
        """Berlangganan ke TickPriceEvent dengan priority 1."""
        if not self._subscribed:
            event_bus.subscribe(TickPriceEvent, self.on_tick, priority=1)
            self._subscribed = True
            logger.info("[ClientOrderEmulator] Subscribed to TickPriceEvent (priority=1)")

    def unsubscribe(self, event_bus: EventBus) -> None:
        """Berhenti berlangganan dari TickPriceEvent."""
        if self._subscribed:
            event_bus.unsubscribe(TickPriceEvent, self.on_tick)
            self._subscribed = False
            logger.info("[ClientOrderEmulator] Unsubscribed from TickPriceEvent")

    async def register_position(
        self,
        ticket: int,
        symbol: str,
        direction: str,
        entry_price: float,
        current_sl: float,
        atr: float,
        current_tp: Optional[float] = None,
        analysis_id: Optional[int] = None,
        pair_group_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TrackedPosition:
        """Daftarkan posisi aktif ke emulator in-memory."""
        from monika.domain.market.instrument_identity import canonical_tick_symbol

        sym_clean = canonical_tick_symbol(symbol)
        dir_clean = direction.strip().lower()

        async with self._lock:
            existing = self._positions.get(ticket)
            h_wm = max(entry_price, existing.high_watermark if existing else entry_price)
            l_wm = min(entry_price, existing.low_watermark if existing else entry_price)
            be_active = existing.breakeven_activated if existing else False
            trail_active = existing.trailing_activated if existing else False

            # Check if BE already reached based on current SL vs entry
            if dir_clean == "buy" and current_sl > entry_price:
                be_active = True
            elif dir_clean == "sell" and 0.0 < current_sl < entry_price:
                be_active = True

            meta = metadata or {}
            tp1_persisted = bool(meta.get("partial_tp1_executed", False)) or (
                bool(existing.partial_tp1_executed) if existing is not None else False
            )
            raw_ov_json = meta.get("trailing_override_json")
            if not tp1_persisted and isinstance(raw_ov_json, str) and raw_ov_json:
                parsed_ov = parse_trailing_override(raw_ov_json)
                if parsed_ov.get("partial_tp1_executed"):
                    tp1_persisted = True

            eff_atr = atr if atr > 0 else (existing.atr if existing and existing.atr > 0 else 0.0)
            pos = TrackedPosition(
                ticket=ticket,
                symbol=sym_clean,
                direction=dir_clean,
                entry_price=entry_price,
                current_sl=current_sl,
                current_tp=current_tp,
                atr=eff_atr,
                high_watermark=h_wm,
                low_watermark=l_wm,
                breakeven_activated=be_active,
                trailing_activated=trail_active,
                analysis_id=analysis_id,
                pair_group_id=pair_group_id,
                total_volume=float(meta.get("volume", 0.0) or 0.0),
                volume_min=float(meta.get("volume_min", 0.01) or 0.01),
                volume_step=float(meta.get("volume_step", 0.01) or 0.01),
                partial_tp1_executed=tp1_persisted,
                metadata=meta,
            )
            is_new = existing is None
            sl_changed = existing is not None and abs(existing.current_sl - current_sl) > 1e-6
            self._positions[ticket] = pos
            if is_new:
                logger.info(
                    f"[ClientOrderEmulator] Registered position #{ticket} ({sym_clean} {dir_clean.upper()} "
                    f"@ {entry_price}, SL={current_sl}, ATR={eff_atr:.5f})"
                )
            elif sl_changed:
                logger.info(
                    f"[ClientOrderEmulator] Updated position #{ticket} ({sym_clean} {dir_clean.upper()} "
                    f"SL: {existing.current_sl} -> {current_sl})"
                )
            else:
                logger.debug(f"[ClientOrderEmulator] Synced position #{ticket} ({sym_clean})")
            return pos

    async def unregister_position(self, ticket: int) -> Optional[TrackedPosition]:
        """Hapus posisi dari pemantauan (posisi ditutup/likuidasi)."""
        async with self._lock:
            pos = self._positions.pop(ticket, None)
            if pos:
                logger.info(f"[ClientOrderEmulator] Unregistered position #{ticket} ({pos.symbol})")
            return pos

    def get_tracked_position(self, ticket: int) -> Optional[TrackedPosition]:
        """Ambil posisi yang dilacak."""
        return self._positions.get(ticket)

    def get_all_tracked(self) -> Dict[int, TrackedPosition]:
        """Ambil seluruh posisi yang dilacak."""
        return dict(self._positions)

    async def sync_positions(
        self,
        active_positions: Sequence[Any],
        atr_lookup: Optional[Dict[str, float]] = None,
    ) -> None:
        """
        Sinkronkan daftar posisi dari DB/MT5 dengan posisi in-memory.
        Menghapus posisi yang sudah tutup dan memperbarui parameter posisi aktif.
        """
        from monika.domain.market.instrument_identity import canonical_tick_symbol

        atr_map = atr_lookup or {}
        active_tickets = set()

        for p in active_positions:
            t = getattr(p, "mt5_ticket", None) or getattr(p, "ticket", None)
            if t is None:
                continue
            active_tickets.add(int(t))
            sym = getattr(p, "symbol", "")
            direction = getattr(p, "direction", "buy")
            entry = float(getattr(p, "entry_price", 0.0) or 0.0)
            sl = float(getattr(p, "sl", 0.0) or 0.0)
            tp = float(getattr(p, "tp", 0.0) or 0.0) if getattr(p, "tp", None) else None
            analysis_id = getattr(p, "analysis_id", None)
            pair_group_id = getattr(p, "pair_group_id", None)
            raw_key = sym.strip().upper().replace("/", "")
            canon_key = canonical_tick_symbol(sym)
            atr = atr_map.get(raw_key, atr_map.get(canon_key, 0.0))

            curr = self.get_tracked_position(int(t))
            if curr and getattr(curr, "is_modifying", False):
                continue
            pos_atr = atr if atr > 0 else (curr.atr if curr else 0.0)

            meta_updates: Dict[str, Any] = {}
            raw_ov = getattr(p, "trailing_override_json", None)
            if isinstance(raw_ov, (str, dict)) and raw_ov:
                meta_updates["trailing_override_json"] = raw_ov
            if curr and "initial_sl" in (curr.metadata or {}):
                meta_updates["initial_sl"] = curr.metadata["initial_sl"]
            elif sl > 0:
                meta_updates["initial_sl"] = sl
            pos_vol = float(getattr(p, "volume", 0.0) or getattr(p, "total_volume", 0.0) or 0.0)
            if pos_vol > 0.0:
                meta_updates["volume"] = pos_vol
            if curr and getattr(curr, "partial_tp1_executed", False):
                meta_updates["partial_tp1_executed"] = True

            pos = await self.register_position(
                ticket=int(t),
                symbol=sym,
                direction=direction,
                entry_price=entry,
                current_sl=sl,
                atr=pos_atr,
                current_tp=tp,
                analysis_id=analysis_id,
                pair_group_id=pair_group_id,
                metadata=meta_updates or None,
            )
            if meta_updates:
                pos.metadata.update(meta_updates)

        # Unregister orphaned tickets
        async with self._lock:
            existing_tickets = list(self._positions.keys())
            for et in existing_tickets:
                if et not in active_tickets:
                    self._positions.pop(et, None)
                    logger.info(f"[ClientOrderEmulator] Pruned closed position #{et}")

    async def on_tick(self, event: Any) -> List[Dict[str, Any]]:
        """
        Handler event tick berkecepatan tinggi.
        Mengevaluasi kondisi trailing/breakeven dalam memori murni.
        """
        if not self.enabled:
            return []

        symbol = getattr(event, "symbol", "")
        if not symbol:
            return []

        from monika.domain.market.instrument_identity import canonical_tick_symbol

        sym_clean = canonical_tick_symbol(symbol)
        try:
            bid = float(getattr(event, "bid", 0.0) or 0.0)
            ask = float(getattr(event, "ask", 0.0) or 0.0)
            last_price = float(getattr(event, "last", 0.0) or 0.0)
        except TypeError, ValueError:
            return []

        if not (math.isfinite(bid) and math.isfinite(ask) and math.isfinite(last_price)):
            logger.warning("[ClientOrderEmulator] Ignoring non-finite tick price for %s", sym_clean)
            return []

        # Matching positions for this symbol
        async with self._lock:
            matching = [p for p in self._positions.values() if p.symbol == sym_clean]

        if not matching:
            return []

        rep_price = bid if bid > 0 else (ask if ask > 0 else last_price)
        if rep_price > 0:
            async with self._lock:
                prev_valid = self._last_valid_prices.get(sym_clean)
                if prev_valid is not None and prev_valid > 0:
                    rel_jump = abs(rep_price - prev_valid) / prev_valid
                    if rel_jump > 0.15:
                        pending_px = self._pending_jump_ticks.get(sym_clean)
                        if pending_px is None or abs(rep_price - pending_px) / pending_px > 0.10:
                            self._pending_jump_ticks[sym_clean] = rep_price
                            logger.warning(
                                "[ClientOrderEmulator] Suspect 1-tick jump on %s (%.5f -> %.5f); awaiting confirmation tick.",
                                sym_clean,
                                prev_valid,
                                rep_price,
                            )
                            return []
                self._pending_jump_ticks.pop(sym_clean, None)
                self._last_valid_prices[sym_clean] = rep_price

        adjustments = []
        for pos in matching:
            adj = await self._evaluate_tick_for_position(pos, bid=bid, ask=ask, last=last_price)
            if adj:
                adjustments.append(adj)

        return adjustments

    async def _evaluate_tick_for_position(
        self,
        pos: TrackedPosition,
        bid: float,
        ask: float,
        last: float,
    ) -> Optional[Dict[str, Any]]:
        """Evaluasi mutasi harga tick terhadap watermark, BE, dan trailing stop."""
        if not (math.isfinite(bid) and math.isfinite(ask) and math.isfinite(last)):
            return None

        async with self._lock:
            if getattr(pos, "is_modifying", False):
                return None

            current_price = bid if pos.direction == "buy" else (ask if ask > 0 else bid)
            if current_price <= 0:
                current_price = last
            if current_price <= 0 or not math.isfinite(current_price):
                return None

            # Update high/low watermark
            pos.high_watermark = max(pos.high_watermark, current_price)
            pos.low_watermark = min(pos.low_watermark, current_price)

            entry = pos.entry_price
            current_sl = pos.current_sl
            new_sl: Optional[float] = None
            reason = ""

            # Honor per-ticket trailing_override_json custom strategy modes before generic ATR trailing
            raw_meta = getattr(pos, "metadata", None)
            meta = raw_meta if isinstance(raw_meta, dict) else {}
            raw_ov = meta.get("trailing_override") or meta.get("trailing_override_json")
            override_cfg = parse_trailing_override(raw_ov)

            if override_cfg.get("disabled") or override_cfg.get("enabled") is False:
                return None

            custom_mode = override_cfg.get("mode")
            if custom_mode in ("equity_sma5_d1", "equity_intraday_eod", "metals_h4_ema20_trail", FIXED_HORIZON_MODE):
                return None

            atr = pos.atr
            if custom_mode in R_TRAILING_MODES:
                initial_sl = float(meta.get("initial_sl") or current_sl or 0.0)
                cand_sl, cand_reason = compute_r_ratchet_stop(
                    direction=pos.direction,
                    entry_price=entry,
                    initial_sl=initial_sl,
                    current_sl=current_sl,
                    favorable_price=current_price,
                    override_cfg=override_cfg,
                )
                if cand_sl is None:
                    return None
                new_sl = cand_sl
                reason = cand_reason
            else:
                if atr <= 0:
                    return None

                min_step = self.min_trail_step_atr * atr

                if pos.direction == "buy":
                    profit_distance = current_price - entry

                    # 1. Breakeven condition
                    if profit_distance >= (self.breakeven_atr_multiple * atr):
                        be_sl = entry + (self.spread_buffer_atr * atr)
                        if be_sl > current_sl:
                            new_sl = be_sl
                            reason = f"be_triggered (profit={profit_distance:.5f} >= {self.breakeven_atr_multiple}x ATR {atr:.5f})"

                    # 2. Trailing stop condition
                    if profit_distance >= (self.trailing_activation_atr_multiple * atr):
                        trail_sl = pos.high_watermark - (self.trail_atr_multiple * atr)
                        if (trail_sl - current_sl) >= min_step and (new_sl is None or trail_sl > new_sl):
                            new_sl = trail_sl
                            reason = f"trailing_stop (profit={profit_distance:.5f}, trail={trail_sl:.5f})"

                    # 3. Near-TP profit ratchet lock
                    curr_tp = getattr(pos, "current_tp", None) or getattr(pos, "tp", None)
                    if curr_tp is not None and curr_tp > entry:
                        tp_dist = curr_tp - entry
                        if profit_distance >= (0.90 * tp_dist):
                            lock_sl = entry + (0.45 * tp_dist)
                            if lock_sl > (new_sl or current_sl):
                                new_sl = lock_sl
                                reason = f"near_tp_lock (profit={profit_distance:.5f} >= 0.90 TP, locked 0.45 TP {lock_sl:.5f})"

                elif pos.direction == "sell":
                    profit_distance = entry - current_price

                    # 1. Breakeven condition
                    if profit_distance >= (self.breakeven_atr_multiple * atr):
                        be_sl = entry - (self.spread_buffer_atr * atr)
                        if be_sl < current_sl:
                            new_sl = be_sl
                            reason = f"be_triggered (profit={profit_distance:.5f} >= {self.breakeven_atr_multiple}x ATR {atr:.5f})"

                    # 2. Trailing stop condition
                    if profit_distance >= (self.trailing_activation_atr_multiple * atr):
                        trail_sl = pos.low_watermark + (self.trail_atr_multiple * atr)
                        if (current_sl - trail_sl) >= min_step and (new_sl is None or trail_sl < new_sl):
                            new_sl = trail_sl
                            reason = f"trailing_stop (profit={profit_distance:.5f}, trail={trail_sl:.5f})"

                    # 3. Near-TP profit ratchet lock
                    curr_tp = getattr(pos, "current_tp", None) or getattr(pos, "tp", None)
                    if curr_tp is not None and curr_tp < entry:
                        tp_dist = entry - curr_tp
                        if profit_distance >= (0.90 * tp_dist):
                            lock_sl = entry - (0.45 * tp_dist)
                            if lock_sl < (new_sl or current_sl):
                                new_sl = lock_sl
                                reason = f"near_tp_lock (profit={profit_distance:.5f} >= 0.90 TP, locked 0.45 TP {lock_sl:.5f})"

            partial_close_lots: float = 0.0
            pos_vol = float(getattr(pos, "total_volume", 0.0) or getattr(pos, "volume", 0.0) or 0.0)
            pos_done = bool(getattr(pos, "partial_tp1_executed", False))
            if self.partial_tp_enabled and pos_vol > 0.0 and not pos_done and atr > 0:
                tp1_plan = compute_partial_tp1_plan(
                    direction=pos.direction,
                    entry_price=entry,
                    current_price=current_price,
                    current_sl=new_sl or current_sl,
                    atr=atr,
                    total_volume=pos_vol,
                    volume_min=float(getattr(pos, "volume_min", 0.01) or 0.01),
                    volume_step=float(getattr(pos, "volume_step", 0.01) or 0.01),
                    partial_tp_enabled=self.partial_tp_enabled,
                    partial_tp1_fraction=self.partial_tp1_fraction,
                    partial_tp1_atr_multiple=self.partial_tp1_atr_multiple,
                    partial_tp1_be_buffer_atr=self.partial_tp1_be_buffer_atr,
                    runner_tp2_atr_multiple=self.runner_tp2_atr_multiple,
                    stops_level_distance=float(self.settings.get("stops_level", 0.0) or 0.0),
                )
                if tp1_plan["triggered"]:
                    if tp1_plan["should_partial_close"]:
                        partial_close_lots = float(tp1_plan["partial_lots"])
                    if tp1_plan["be_sl"] is not None:
                        be_candidate = float(tp1_plan["be_sl"])
                        new_sl = be_candidate
                        reason = (
                            f"tp1_partial_be (close_lots={partial_close_lots:.2f}, be_sl={be_candidate:.5f})"
                            if partial_close_lots > 0
                            else f"tp1_be_fallback (vol={pos_vol:.2f}, be_sl={be_candidate:.5f})"
                        )

            do_partial_close = False
            if partial_close_lots > 0.0 and self.execution_service is not None:
                if not getattr(pos, "partial_tp1_in_flight", False):
                    setattr(pos, "partial_tp1_in_flight", True)
                    pos.is_modifying = True
                    do_partial_close = True

        # RC-33: Execute partial TP1 close_fn OUTSIDE self._lock so other symbols never freeze!
        if do_partial_close and self.execution_service is not None:
            close_fn = getattr(self.execution_service, "close_position_by_ticket", None)
            shared_done: set[int] = getattr(self.execution_service, "_partial_tp1_done_tickets", set())
            if not hasattr(self.execution_service, "_partial_tp1_done_tickets"):
                self.execution_service._partial_tp1_done_tickets = shared_done
            if callable(close_fn) and int(pos.ticket) not in shared_done:
                try:
                    async with asyncio.timeout(5.0):
                        c_raw = close_fn(
                            pos.ticket,
                            lots=partial_close_lots,
                            requested_by="client_order_emulator_tp1",
                            reason=reason,
                        )
                        c_res = await c_raw if inspect.isawaitable(c_raw) else c_raw
                    if isinstance(c_res, dict) and c_res.get("success"):
                        async with self._lock:
                            pos.partial_tp1_executed = True
                            pos.total_volume = round(max(0.0, pos_vol - partial_close_lots), 8)
                        shared_done.add(int(pos.ticket))
                except Exception as pc_err:
                    logger.warning(f"[ClientOrderEmulator] Partial TP1 close failed for #{pos.ticket}: {pc_err}")
                finally:
                    async with self._lock:
                        setattr(pos, "partial_tp1_in_flight", False)
                        pos.is_modifying = False
            else:
                async with self._lock:
                    if int(pos.ticket) in shared_done:
                        pos.partial_tp1_executed = True
                    setattr(pos, "partial_tp1_in_flight", False)
                    pos.is_modifying = False

        async with self._lock:
            if new_sl is None or not math.isfinite(new_sl):
                return None

            if do_partial_close and getattr(pos, "is_modifying", False):
                return None

            min_stop_distance = float(self.settings.get("stops_level", 0.0) or 0.0)
            min_buffer = max(min_stop_distance, 0.25 * atr if atr > 0 else 0.0001)

            if pos.direction == "buy" and new_sl >= (current_price - min_buffer):
                logger.error(
                    f"[ClientOrderEmulator] Rejected suicide stop adjustment: "
                    f"BUY new_sl ({new_sl:.5f}) >= current_price ({current_price:.5f}) - buffer ({min_buffer:.5f}) "
                    f"for #{pos.ticket} ({pos.symbol})"
                )
                return None
            elif pos.direction == "sell" and new_sl <= (current_price + min_buffer):
                logger.error(
                    f"[ClientOrderEmulator] Rejected suicide stop adjustment: "
                    f"SELL new_sl ({new_sl:.5f}) <= current_price ({current_price:.5f}) + buffer ({min_buffer:.5f}) "
                    f"for #{pos.ticket} ({pos.symbol})"
                )
                return None

            if min_stop_distance > 0 and abs(new_sl - current_price) < min_stop_distance:
                logger.warning(
                    f"[ClientOrderEmulator] New SL {new_sl} is within broker stops level ({min_stop_distance}) "
                    f"of current price {current_price}. Modification skipped."
                )
                return None

            digits = getattr(pos, "digits", None)
            if digits is None:
                digits = self.get_symbol_digits(pos.symbol)
            new_sl = round(new_sl, digits)
            old_sl = pos.current_sl

            logger.info(
                f"[ClientOrderEmulator] Adjusting #{pos.ticket} ({pos.symbol} {pos.direction.upper()}) "
                f"SL {old_sl:.{digits}f} -> {new_sl:.{digits}f} ({reason})"
            )

            pos.is_modifying = True

        success = False
        try:
            # Release self._lock while awaiting network broker dispatch (bounded by timeout)
            success = await self._dispatch_sl_modification(pos.ticket, new_sl, reason, pos.analysis_id)
        finally:
            async with self._lock:
                if success:
                    pos.current_sl = new_sl
                    pos.last_sl_update = clock.now().timestamp()
                    if "be_triggered" in reason or "r_ratchet" in reason:
                        pos.breakeven_activated = True
                    if "trailing_stop" in reason or "r_ratchet" in reason:
                        pos.trailing_activated = True
                        pos.breakeven_activated = True
                else:
                    logger.warning(
                        f"[ClientOrderEmulator] Modification dispatch failed for #{pos.ticket}. "
                        f"Retaining previous SL {old_sl:.5f}."
                    )
                pos.is_modifying = False

        return {
            "ticket": pos.ticket,
            "symbol": pos.symbol,
            "direction": pos.direction,
            "old_sl": old_sl,
            "new_sl": new_sl,
            "reason": reason,
            "success": success,
        }

    async def _dispatch_sl_modification(
        self,
        ticket: int,
        new_sl: float,
        reason: str,
        analysis_id: Optional[int],
    ) -> bool:
        """Mengirim permintaan perubahan SL ke callback atau ExecutionService."""
        if self.on_sl_adjustment:
            try:
                async with asyncio.timeout(5.0):
                    res = await self.on_sl_adjustment(ticket, new_sl, reason, analysis_id)
                return bool(res.get("success", False)) if isinstance(res, dict) else bool(res)
            except Exception as e:
                logger.error(f"[ClientOrderEmulator] Callback adjustment failed for #{ticket}: {e}")
                return False

        if self.execution_service and hasattr(self.execution_service, "modify_position_sl_tp"):
            try:
                async with asyncio.timeout(5.0):
                    res = await self.execution_service.modify_position_sl_tp(
                        ticket=ticket,
                        sl=new_sl,
                        tp=None,
                        requested_by="client_order_emulator",
                    )
                return bool(res.get("success", False)) if isinstance(res, dict) else bool(res)
            except Exception as e:
                logger.error(f"[ClientOrderEmulator] ExecutionService adjustment failed for #{ticket}: {e}")
                return False

        logger.warning(f"[ClientOrderEmulator] No broker handler bound (fail-closed) to modify SL for #{ticket}")
        return False
