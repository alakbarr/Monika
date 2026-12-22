# ==============================================================================
# File: application/analytics/paper_fill_evaluator.py
# ==============================================================================

"""
Paper Fill Evaluator — Spread/slippage modeling, SL/TP touch detection, custom trailing/exits, and pending limit fills.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone, UTC
from typing import Any, Optional, Protocol

from monika.application.analytics._paper_equity_exits import apply_equity_custom_paper_exit
from monika.application.analytics.paper_position_book import PaperPositionBook, get_paper_initial_balance
from monika.core.config.settings import get_paper_trading_config
from monika.core.container import get_container
from monika.core.risk.trailing_math import (
    FIXED_HORIZON_MODE,
    LONDON_GOLD_INTRADAY_MODE,
    R_TRAILING_MODES,
    compute_r_ratchet_stop,
)
from monika.domain.execution.market_friction import default_friction_for_symbol
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, symbol_query_aliases
from monika.domain.ports.analytics_store_port import (
    BarSnapshot,
    PaperTrackerStorePort,
    PaperTradeView,
)
from monika.domain.risk.position_math import compute_risk_anchored_pnl_pct, validated_stop_distance
from monika.domain.risk.position_sizing import get_instrument_spec

logger = logging.getLogger("TradingAgent.PaperTracker")

SLIPPAGE_MODEL: dict[str, dict[str, float]] = {
    "XAUUSD": {"normal": 0.3, "news": 4.0, "weekend_open": 8.0, "off_peak": 1.0},
    "XAGUSD": {"normal": 0.015, "news": 0.15, "weekend_open": 0.30, "off_peak": 0.04},
    "US500": {"normal": 0.25, "news": 1.50, "weekend_open": 3.00, "off_peak": 0.50},
    "US100": {"normal": 1.00, "news": 5.00, "weekend_open": 10.00, "off_peak": 2.00},
    "US30": {"normal": 2.00, "news": 10.00, "weekend_open": 20.00, "off_peak": 4.00},
    "USTEC": {"normal": 1.00, "news": 5.00, "weekend_open": 10.00, "off_peak": 2.00},
    "EURUSD": {"normal": 0.00012, "news": 0.0010, "weekend_open": 0.0020, "off_peak": 0.0003},
    "GBPUSD": {"normal": 0.00018, "news": 0.0015, "weekend_open": 0.0025, "off_peak": 0.0005},
    "USDJPY": {"normal": 0.06, "news": 0.30, "weekend_open": 0.50, "off_peak": 0.12},
    "AUDUSD": {"normal": 0.00012, "news": 0.0008, "weekend_open": 0.0015, "off_peak": 0.0003},
    "XTIUSD": {"normal": 0.15, "news": 1.20, "weekend_open": 2.50, "off_peak": 0.40},
    "BTCUSD": {"normal": 5.0, "news": 25.0, "weekend_open": 40.0, "off_peak": 15.0},
    "ETHUSD": {"normal": 1.5, "news": 8.0, "weekend_open": 15.0, "off_peak": 4.0},
    "SOLUSD": {"normal": 0.10, "news": 0.50, "weekend_open": 1.00, "off_peak": 0.25},
}

_EQUITY_SLIPPAGE: dict[str, float] = {"normal": 0.01, "news": 0.03, "weekend_open": 0.05, "off_peak": 0.02}


class PaperFillHost(Protocol):
    """Coordinator interface used by PaperFillEvaluator when hosted inside PaperTracker."""

    settings: dict[str, Any]

    def _get_store(self) -> PaperTrackerStorePort: ...

    def _get_realistic_spread(self, symbol: str) -> float: ...

    async def _is_news_environment(
        self, session: object, trade: PaperTradeView, bar_timestamp: datetime | None
    ) -> bool: ...

    async def _resolve_initial_stop_loss(self, session: object, trade: PaperTradeView) -> float | None: ...

    async def _get_bars_since_open(
        self, session: object, trade: PaperTradeView, timeframe: str
    ) -> list[BarSnapshot]: ...

    async def _apply_trailing_sl_update(
        self, session: object, trade: PaperTradeView, new_sl: float, at_ts: datetime
    ) -> None: ...

    async def _sync_pending_fill(
        self, session: object, trade: PaperTradeView, fill_time: datetime, fill_price: float
    ) -> None: ...

    async def _close_linked_position(self, session: object, trade: Any) -> None: ...


async def apply_swap_cost_to_pnl_pct(
    *,
    settings: dict[str, Any],
    trade: PaperTradeView,
    pnl_pct: float | None,
    holding_hours: float,
    start_time: datetime | None,
    mt5_client: object | None,
    running_equity: float | None = None,
) -> float | None:
    """Apply overnight swap cost adjustment when holding > 24h and swap modeling is enabled."""
    if holding_hours <= 24 or pnl_pct is None:
        return pnl_pct
    swap_enabled = settings.get("trading", {}).get("edge_strategy", {}).get("swap_modeling_enabled", True)
    if not swap_enabled:
        return pnl_pct
    from monika.domain.market.swap_estimator import estimate_swap_cost

    lots = (
        getattr(trade, "requested_lot", None) or getattr(trade, "volume", None) or getattr(trade, "lots", None) or 0.01
    )
    spec = get_instrument_spec(trade.symbol)
    if spec is None:
        return pnl_pct
    swap_abs = await estimate_swap_cost(
        symbol=trade.symbol,
        direction=trade.direction,
        lots=float(lots),
        holding_hours=holding_hours,
        start_time=start_time,
        mt5_client=mt5_client,
        entry_price=trade.entry_price,
        contract_size=float(spec.contract_size),
    )
    base_eq = (
        float(running_equity)
        if (running_equity is not None and math.isfinite(running_equity) and running_equity > 0.0)
        else get_paper_initial_balance(settings)
    )
    return pnl_pct + swap_abs / max(1.0, base_eq) * 100


class PaperFillEvaluator:
    """Evaluates paper order fills, realistic spread/slippage exits, and custom trailing exits."""

    def __init__(
        self,
        host: PaperFillHost | None = None,
        *,
        settings: dict[str, Any] | None = None,
        store: Optional[PaperTrackerStorePort] = None,
        position_book: Optional[PaperPositionBook] = None,
    ) -> None:
        self._host = host
        self._settings_override = settings or {}
        self._store = store
        self._position_book = position_book

    def _settings(self) -> dict[str, Any]:
        if self._host is not None:
            return self._host.settings
        return self._settings_override

    def _get_store(self) -> PaperTrackerStorePort:
        if self._host is not None:
            return self._host._get_store()
        if self._store is not None:
            return self._store
        container = get_container()
        if not container.has("paper_tracker_store"):
            from monika.core.container import ensure_infra_ports_registered

            ensure_infra_ports_registered()
        resolved = container.get("paper_tracker_store")
        if not isinstance(resolved, PaperTrackerStorePort):
            raise RuntimeError("PaperTrackerStorePort is not registered in ServiceContainer")
        return resolved

    def _spread(self, symbol: str) -> float:
        if self._host is not None:
            return self._host._get_realistic_spread(symbol)
        return self.get_realistic_spread(symbol)

    async def _resolve_init_sl(self, session: object, trade: PaperTradeView) -> float | None:
        if self._host is not None:
            return await self._host._resolve_initial_stop_loss(session, trade)
        if self._position_book is not None:
            return await self._position_book.resolve_initial_stop_loss(session, trade)
        return trade.initial_stop_loss

    async def _bars_since_open(self, session: object, trade: PaperTradeView, tf: str) -> list[BarSnapshot]:
        if self._host is not None:
            return await self._host._get_bars_since_open(session, trade, tf)
        if self._position_book is not None:
            return await self._position_book.get_bars_since_open(session, trade, tf)
        return []

    def get_realistic_spread(self, symbol: str) -> float:
        """Calculate realistic spread utilizing multipliers based on settings.yaml and base spreads."""
        base_spreads = {
            "XAUUSD": 0.15,
            "XAGUSD": 0.025,
            "EURUSD": 0.00008,
            "GBPUSD": 0.00012,
            "USDJPY": 0.012,
            "AUDUSD": 0.00008,
            "XTIUSD": 0.03,
            "XBRUSD": 0.04,
            "BTCUSD": 15.0,
            "ETHUSD": 2.0,
            "SOLUSD": 0.20,
            "US500": 0.50,
            "US30": 2.5,
            "US100": 1.2,
            "USTEC": 1.2,
        }
        if is_equity_cfd_symbol(symbol):
            spread = 0.02
        elif symbol in base_spreads:
            spread = base_spreads[symbol]
        else:
            spec = get_instrument_spec(symbol)
            if spec is not None and spec.pip_size > 0:
                fric = default_friction_for_symbol(symbol)
                spread = float(fric.get("spread_pips", 1.5)) * float(spec.pip_size)
            else:
                spread = 0.0003

        pt_cfg = get_paper_trading_config(self._settings())
        multipliers = pt_cfg.get("spread_multipliers") or {}
        base_mult = float(pt_cfg.get("spread_realistic_multiplier") or 1.5)
        multiplier = multipliers.get(symbol, multipliers.get("default", base_mult))
        return float(spread * multiplier)

    async def is_news_environment(self, session: object, trade: PaperTradeView, bar_timestamp: datetime | None) -> bool:
        """Gunakan database EconomicCalendar untuk deteksi rilis berita High impact."""
        if bar_timestamp is None:
            return False
        try:
            currencies = list(get_symbol_currencies(trade.symbol))
            if "USD" not in currencies:
                currencies.append("USD")
            return await self._get_store().has_high_impact_calendar_event(
                currencies,
                start_time=bar_timestamp - timedelta(minutes=30),
                end_time=bar_timestamp + timedelta(minutes=30),
                tx=session,
            )
        except Exception as e:
            logger.debug(f"_is_news_environment check failed (non-fatal, assuming normal): {e}")
            return False

    async def check_sl_tp(
        self, session: object, trade: PaperTradeView, bars: list[BarSnapshot], timeframe: str = "H4"
    ) -> dict | None:
        """Simulate symmetrical BID/ASK SL and TP touch detection across bars."""
        spread = self._spread(trade.symbol)
        settings = self._settings()
        pt_cfg = get_paper_trading_config(settings)
        tp_method = pt_cfg.get("tp_detection_method", "close_price")
        sl_conflict = pt_cfg.get("realistic_sl_tp_conflict", "sl_wins")

        risk_pct = trade.initial_risk_pct if trade.initial_risk_pct is not None else trade.risk_pct
        if risk_pct is None or float(risk_pct) <= 0.0:
            risk_pct = None
        initial_stop = await self._resolve_init_sl(session, trade)
        sl_distance = validated_stop_distance(trade.direction, trade.entry_price, initial_stop)
        if sl_distance is None:
            logger.error(
                f"[PAPER] Unverifiable risk anchor for trade {trade.id} "
                f"({trade.symbol} {trade.direction}): entry={trade.entry_price} "
                f"initial_stop={initial_stop}. Realized PnL will be recorded as unverified."
            )

        def _get_slip_key(bar_timestamp: datetime, is_news: bool) -> str:
            if is_news:
                return "news"
            hour = bar_timestamp.hour
            if 21 <= hour <= 23 or 0 <= hour < 2:
                return "off_peak"
            return "normal"

        news_fn = self._host._is_news_environment if self._host is not None else self.is_news_environment

        for bar in bars:
            is_news = await news_fn(session, trade, bar.timestamp)
            slip_key = _get_slip_key(bar.timestamp, is_news)
            is_weekend_open = bool(bar.timestamp and bar.timestamp.weekday() == 6 and 20 <= bar.timestamp.hour <= 22)
            if is_weekend_open:
                slip_key = "weekend_open"

            slip_profile = (
                _EQUITY_SLIPPAGE if is_equity_cfd_symbol(trade.symbol) else SLIPPAGE_MODEL.get(trade.symbol, {})
            )
            slippage = slip_profile.get(slip_key, spread)

            if trade.direction == "buy":
                sl_hit = bar.low <= trade.stop_loss
                tp_hit = (
                    (bar.close >= trade.take_profit) if tp_method == "close_price" else (bar.high >= trade.take_profit)
                )
            else:
                sl_hit = (bar.high + spread) >= trade.stop_loss
                tp_hit = (
                    ((bar.close + spread) <= trade.take_profit)
                    if tp_method == "close_price"
                    else ((bar.low + spread) <= trade.take_profit)
                )

            if sl_hit and tp_hit and sl_conflict == "sl_wins":
                tp_hit = False

            if not sl_hit and not tp_hit:
                continue

            gap_multiplier = 2.0 if is_news else 1.5
            actual_slippage = slippage * gap_multiplier
            if sl_hit:
                is_be_or_profit_sl = bool(
                    trade.entry_price
                    and trade.stop_loss
                    and (
                        (trade.direction == "buy" and trade.stop_loss >= trade.entry_price)
                        or (trade.direction == "sell" and trade.stop_loss <= trade.entry_price)
                    )
                )
                if is_be_or_profit_sl:
                    if trade.direction == "buy":
                        exit_price = max(trade.entry_price, trade.stop_loss - spread / 2)
                    else:
                        exit_price = min(trade.entry_price, trade.stop_loss + spread / 2)
                    exit_reason = "breakeven" if abs(exit_price - trade.entry_price) < 1e-9 else "trailing_sl"
                else:
                    exit_reason = "sl_hit"
                    exit_price = (
                        trade.stop_loss - spread / 2 - actual_slippage
                        if trade.direction == "buy"
                        else trade.stop_loss + spread / 2 + actual_slippage
                    )
            else:
                exit_reason = "tp_hit"
                exit_price = (
                    trade.take_profit - spread / 2 - slippage * 0.5
                    if trade.direction == "buy"
                    else trade.take_profit + spread / 2 + slippage * 0.5
                )

            rr_achieved: float | None = None
            pnl_pct: float | None = None
            if trade.entry_price is not None and exit_price is not None:
                if sl_distance is not None and risk_pct is not None:
                    actual_move = (
                        float(exit_price) - float(trade.entry_price)
                        if trade.direction == "buy"
                        else float(trade.entry_price) - float(exit_price)
                    )
                    rr_achieved = actual_move / sl_distance
                    pnl_pct = risk_pct * rr_achieved
                    trade.accounting_status = "ok"
                else:
                    trade.accounting_status = "invalid_initial_stop"
            else:
                trade.accounting_status = "invalid_exit_price"

            raw_opened = trade.opened_at
            raw_bar_ts = bar.timestamp
            if raw_opened is not None and raw_bar_ts is not None:
                bar_ts = raw_bar_ts if raw_bar_ts.tzinfo is not None else raw_bar_ts.replace(tzinfo=timezone.utc)
                open_ts = raw_opened if raw_opened.tzinfo is not None else raw_opened.replace(tzinfo=timezone.utc)
                holding_hours = max(0.01, (bar_ts - open_ts).total_seconds() / 3600.0)
            else:
                holding_hours = 0.0
            trade.holding_hours = holding_hours

            pnl_pct = await apply_swap_cost_to_pnl_pct(
                settings=settings,
                trade=trade,
                pnl_pct=pnl_pct,
                holding_hours=holding_hours,
                start_time=trade.opened_at,
                mt5_client=getattr(self._host or self, "_mt5", None),
            )

            trade.status = "closed"
            trade.closed_at = bar.timestamp if bar.timestamp.tzinfo is not None else bar.timestamp.replace(tzinfo=UTC)
            raw_closed = trade.closed_at
            if raw_opened is not None and raw_closed is not None:
                c_ts = raw_closed if raw_closed.tzinfo is not None else raw_closed.replace(tzinfo=timezone.utc)
                o_ts = raw_opened if raw_opened.tzinfo is not None else raw_opened.replace(tzinfo=timezone.utc)
                if c_ts < o_ts:
                    trade.closed_at = raw_opened
            trade.slippage_applied = slippage if exit_reason == "sl_hit" else 0.0
            trade.exit_price = exit_price
            trade.exit_reason = exit_reason[:100]
            trade.detection_method = f"{tp_method}_tp_{sl_conflict}_sl"[:100]
            trade.pnl_pct = round(pnl_pct, 4) if pnl_pct is not None else None

            return {
                "analysis_id": getattr(trade, "analysis_id", None),
                "symbol": trade.symbol,
                "direction": trade.direction,
                "entry": trade.entry_price,
                "exit": trade.exit_price,
                "pnl_pct": trade.pnl_pct,
                "exit_reason": trade.exit_reason,
                "holding_hours": trade.holding_hours,
                "rr_achieved": rr_achieved,
                "accounting_status": trade.accounting_status,
                "detection_tf": timeframe,
            }
        return None

    async def apply_custom_mode_paper_bar_exit(
        self,
        session: object,
        trade: PaperTradeView,
        override_cfg: dict[str, Any],
        now: datetime,
    ) -> tuple[dict | None, bool]:
        """Apply custom strategy trailing/exit modes (R-ratchet, metals_h4_ema20_trail, equity_sma5_d1)."""
        mode = str(override_cfg.get("mode") or "")
        if not mode:
            return None, False

        sl_modified = False
        spread = self._spread(trade.symbol)
        settings = self._settings()
        risk_pct = trade.initial_risk_pct if trade.initial_risk_pct is not None else trade.risk_pct
        if risk_pct is None or float(risk_pct) <= 0.0:
            risk_pct = None
        init_sl = await self._resolve_init_sl(session, trade)
        sl_distance = validated_stop_distance(trade.direction, trade.entry_price, init_sl)
        sym_aliases = symbol_query_aliases(trade.symbol)
        trail_fn = (
            self._host._apply_trailing_sl_update
            if self._host is not None
            else (self._position_book.apply_trailing_sl_update if self._position_book is not None else None)
        )

        async def _finalize_bar_close(bar_ts: datetime, exit_px: float, exit_reason: str) -> dict:
            raw_open = trade.opened_at
            open_utc = (
                raw_open
                if (raw_open and raw_open.tzinfo is not None)
                else (raw_open.replace(tzinfo=timezone.utc) if raw_open else bar_ts)
            )
            close_utc = bar_ts if bar_ts.tzinfo is not None else bar_ts.replace(tzinfo=timezone.utc)
            if close_utc < open_utc:
                close_utc = open_utc
            holding_hours = max(0.01, (close_utc - open_utc).total_seconds() / 3600.0)

            pnl_pct = compute_risk_anchored_pnl_pct(trade.direction, trade.entry_price, exit_px, init_sl, risk_pct)
            trade.accounting_status = "ok" if pnl_pct is not None else "invalid_initial_stop"

            pnl_pct = await apply_swap_cost_to_pnl_pct(
                settings=settings,
                trade=trade,
                pnl_pct=pnl_pct,
                holding_hours=holding_hours,
                start_time=open_utc,
                mt5_client=getattr(self._host or self, "_mt5", None),
            )

            trade.status = "closed"
            trade.closed_at = close_utc
            trade.exit_price = float(exit_px)
            trade.exit_reason = exit_reason[:100]
            trade.pnl_pct = round(pnl_pct, 4) if pnl_pct is not None else None
            trade.holding_hours = holding_hours
            trade.slippage_applied = 0.0
            return {
                "id": trade.id,
                "analysis_id": getattr(trade, "analysis_id", None),
                "symbol": trade.symbol,
                "direction": trade.direction,
                "exit_reason": trade.exit_reason,
                "pnl_pct": trade.pnl_pct,
                "accounting_status": trade.accounting_status,
                "detection_tf": (
                    "D1"
                    if mode in ("equity_sma5_d1", "d1_atr_trail")
                    else (
                        "M15"
                        if (mode in R_TRAILING_MODES or mode in ("equity_intraday_eod", LONDON_GOLD_INTRADAY_MODE))
                        else "H4"
                    )
                ),
            }

        if mode == LONDON_GOLD_INTRADAY_MODE:
            friday_cutoff = str(override_cfg.get("friday_close_utc", "20:30"))
            max_hold_hours = float(override_cfg.get("max_hold_hours", 14.0))
            bars: list[BarSnapshot] = []
            for tf in ("M15", "H1"):
                bars = await self._bars_since_open(session, trade, tf)
                if bars:
                    break
            open_utc = (
                trade.opened_at.replace(tzinfo=timezone.utc) if trade.opened_at.tzinfo is None else trade.opened_at
            )
            for bar in bars:
                bt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
                if trade.direction == "buy":
                    if trade.stop_loss is not None and bar.low <= trade.stop_loss:
                        return await _finalize_bar_close(bt, float(trade.stop_loss), "sl_hit"), sl_modified
                    if trade.take_profit is not None and bar.high >= trade.take_profit:
                        return await _finalize_bar_close(bt, float(trade.take_profit), "tp_hit"), sl_modified
                else:
                    if trade.stop_loss is not None and (float(bar.high) + spread) >= trade.stop_loss:
                        return await _finalize_bar_close(bt, float(trade.stop_loss), "sl_hit"), sl_modified
                    if trade.take_profit is not None and (float(bar.low) + spread) <= trade.take_profit:
                        return await _finalize_bar_close(bt, float(trade.take_profit), "tp_hit"), sl_modified
                age_h = (bt - open_utc).total_seconds() / 3600.0
                is_fri_due = (bt.weekday() == 4 and bt.strftime("%H:%M") >= friday_cutoff) or bt.weekday() >= 5
                if is_fri_due or age_h >= max_hold_hours:
                    exit_px = (
                        (float(bar.close) - spread / 2) if trade.direction == "buy" else (float(bar.close) + spread / 2)
                    )
                    reason = "london_gold_intraday_friday_close" if is_fri_due else "london_gold_intraday_max_hold"
                    return await _finalize_bar_close(bt, exit_px, reason), sl_modified
            return None, sl_modified

        if mode in R_TRAILING_MODES:
            friday_cutoff = str(override_cfg.get("friday_close_utc", "20:30"))
            max_hold_hours = float(override_cfg.get("max_hold_hours", 12.0))
            bars: list[BarSnapshot] = []
            for tf in ("M15", "H1", "H4"):
                bars = await self._bars_since_open(session, trade, tf)
                if bars:
                    break
            for bar in bars:
                bt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
                if (trade.direction == "buy" and bar.low <= trade.stop_loss) or (
                    trade.direction == "sell" and (bar.high + spread) >= trade.stop_loss
                ):
                    return None, sl_modified
                if sl_distance and trade.entry_price is not None and init_sl is not None and trail_fn is not None:
                    fav_px = float(bar.high) if trade.direction == "buy" else float(bar.low)
                    ratchet_sl, _ = compute_r_ratchet_stop(
                        direction=trade.direction,
                        entry_price=float(trade.entry_price),
                        initial_sl=float(init_sl),
                        current_sl=float(trade.stop_loss),
                        favorable_price=fav_px,
                        override_cfg=override_cfg,
                    )
                    if ratchet_sl is not None:
                        await trail_fn(session, trade, ratchet_sl, bt)
                        sl_modified = True
                if mode == "metals_m15_be65":
                    open_utc = (
                        trade.opened_at.replace(tzinfo=timezone.utc)
                        if trade.opened_at.tzinfo is None
                        else trade.opened_at
                    )
                    age_h = (bt - open_utc).total_seconds() / 3600.0
                    if (bt.weekday() == 4 and bt.strftime("%H:%M") >= friday_cutoff) or age_h >= max_hold_hours:
                        exit_px = (
                            (float(bar.close) - spread / 2)
                            if trade.direction == "buy"
                            else (float(bar.close) + spread / 2)
                        )
                        reason = "metals_m15_be65_friday_close" if bt.weekday() == 4 else "metals_m15_be65_max_hold"
                        return await _finalize_bar_close(bt, exit_px, reason), sl_modified
            return None, sl_modified

        if mode == "metals_h4_ema20_trail":
            trail_trigger_r = float(override_cfg.get("trail_trigger_r", 1.2))
            ema_period = int(override_cfg.get("trail_ema_period", 20))
            trail_atr_mult = float(override_cfg.get("trail_atr_mult", 0.5))
            trail_tf = str(override_cfg.get("trail_timeframe", "H4")).upper()
            all_h4 = await self._get_store().list_recent_bars(
                list(sym_aliases), trail_tf, as_of=now, limit=ema_period + 60, tx=session
            )
            if len(all_h4) < ema_period + 2 or sl_distance is None or trade.entry_price is None:
                return None, sl_modified
            open_utc = (
                trade.opened_at.replace(tzinfo=timezone.utc) if trade.opened_at.tzinfo is None else trade.opened_at
            )
            alpha = 2.0 / (ema_period + 1)
            ema_val = sum(float(b.close) for b in all_h4[:ema_period]) / float(ema_period)
            trs: list[float] = []
            for idx in range(1, len(all_h4)):
                cur = all_h4[idx]
                prev = all_h4[idx - 1]
                tr = max(
                    float(cur.high) - float(cur.low),
                    abs(float(cur.high) - float(prev.close)),
                    abs(float(cur.low) - float(prev.close)),
                )
                trs.append(tr)
                if idx >= ema_period:
                    ema_val = alpha * float(cur.close) + (1.0 - alpha) * ema_val
                cur_ts = cur.timestamp.replace(tzinfo=timezone.utc) if cur.timestamp.tzinfo is None else cur.timestamp
                if cur_ts <= open_utc or idx < ema_period:
                    continue
                if (trade.direction == "buy" and cur.low <= trade.stop_loss) or (
                    trade.direction == "sell" and (float(cur.high) + spread) >= trade.stop_loss
                ):
                    return None, sl_modified
                h4_atr = sum(trs[-14:]) / float(len(trs[-14:]))
                if trail_fn is None:
                    continue
                if trade.direction == "buy" and (float(cur.high) - trade.entry_price) >= (
                    trail_trigger_r * sl_distance
                ):
                    new_trail = ema_val - trail_atr_mult * h4_atr
                    if new_trail > float(trade.stop_loss) and new_trail < float(cur.close):
                        await trail_fn(session, trade, new_trail, cur_ts)
                        sl_modified = True
                elif trade.direction == "sell" and (trade.entry_price - float(cur.low)) >= (
                    trail_trigger_r * sl_distance
                ):
                    new_trail = ema_val + trail_atr_mult * h4_atr
                    if new_trail < float(trade.stop_loss) and new_trail > float(cur.close):
                        await trail_fn(session, trade, new_trail, cur_ts)
                        sl_modified = True
            return None, sl_modified

        if mode in ("equity_intraday_eod", "equity_sma5_d1"):
            return await apply_equity_custom_paper_exit(
                evaluator=self,
                session=session,
                trade=trade,
                override_cfg=override_cfg,
                now=now,
                mode=mode,
                spread=spread,
                sym_aliases=list(sym_aliases),
                trail_fn=trail_fn,
                finalize_bar_close=_finalize_bar_close,
            )

        if mode == "d1_atr_trail":
            from monika.application.analytics._paper_d1_atr_exit import apply_d1_atr_trail_paper_exit

            return await apply_d1_atr_trail_paper_exit(
                evaluator=self,
                session=session,
                trade=trade,
                override_cfg=override_cfg,
                now=now,
                spread=spread,
                trail_fn=trail_fn,
                finalize_bar_close=_finalize_bar_close,
            )

        if mode == FIXED_HORIZON_MODE:
            return await self._apply_fixed_horizon_paper_exit(session, trade, override_cfg, spread, _finalize_bar_close)

        return None, False

    async def _apply_fixed_horizon_paper_exit(
        self,
        session: object,
        trade: PaperTradeView,
        override_cfg: dict[str, Any],
        spread: float,
        finalize_bar_close: Any,
    ) -> tuple[dict | None, bool]:
        max_hold_hours = float(override_cfg.get("max_hold_hours", 120.0))
        open_utc = trade.opened_at.replace(tzinfo=timezone.utc) if trade.opened_at.tzinfo is None else trade.opened_at
        fh_bars: list[BarSnapshot] = []
        for tf in ("H1", "H4"):
            fh_bars = await self._bars_since_open(session, trade, tf)
            if fh_bars:
                break
        for bar in fh_bars:
            bt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
            if trade.direction == "buy":
                sl_hit = trade.stop_loss is not None and bar.low <= trade.stop_loss
                tp_hit = trade.take_profit is not None and bar.high >= trade.take_profit
            else:
                sl_hit = trade.stop_loss is not None and (bar.high + spread) >= trade.stop_loss
                tp_hit = trade.take_profit is not None and (bar.low + spread) <= trade.take_profit
            if sl_hit:
                return await finalize_bar_close(bt, float(trade.stop_loss), "sl_hit"), False
            if tp_hit:
                return await finalize_bar_close(bt, float(trade.take_profit), "tp_hit"), False
            if (bt - open_utc).total_seconds() / 3600.0 >= max_hold_hours:
                exit_px = (
                    (float(bar.close) - spread / 2) if trade.direction == "buy" else (float(bar.close) + spread / 2)
                )
                return await finalize_bar_close(bt, exit_px, "fixed_horizon_time_exit"), False
        return None, False

    async def try_fill_pending_order(self, session: object, trade: PaperTradeView) -> bool:
        """Check if a pending limit order has been filled. Returns True if filled."""
        sync_fn = (
            self._host._sync_pending_fill
            if self._host is not None
            else (self._position_book.sync_pending_fill if self._position_book is not None else None)
        )
        if sync_fn is None:
            return False

        bars = await self._bars_since_open(session, trade, "M15")
        if not bars:
            bars = await self._bars_since_open(session, trade, "H1")
        if not bars:
            bars = await self._bars_since_open(session, trade, "H4")
        if not bars:
            return False

        stated_entry = trade.stated_entry_price
        if stated_entry is None:
            return False

        for bar in bars:
            if trade.direction == "buy" and bar.low <= stated_entry:
                trade.entry_price = stated_entry
                trade.is_pending_fill = False
                trade.filled_at = bar.timestamp
                logger.info(f"[PAPER] BUY LIMIT FILLED {trade.symbol} @ {stated_entry:.5f}")
                await sync_fn(session, trade, bar.timestamp, stated_entry)
                await self._get_store().commit_tx(tx=session)
                return True
            if trade.direction == "sell" and bar.high >= stated_entry:
                trade.entry_price = stated_entry
                trade.is_pending_fill = False
                trade.filled_at = bar.timestamp
                logger.info(f"[PAPER] SELL LIMIT FILLED {trade.symbol} @ {stated_entry:.5f}")
                await sync_fn(session, trade, bar.timestamp, stated_entry)
                await self._get_store().commit_tx(tx=session)
                return True

        return False

    async def force_close_expired_trade(
        self,
        session: object,
        trade: PaperTradeView,
        *,
        now: datetime,
        age_hours: float,
        custom_mode: str,
    ) -> dict[str, Any]:
        """Force-close a trade exceeding max holding hours using point-in-time fallback price."""
        fallback_tfs = ("D1", "H4", "H1", "M15") if custom_mode == "equity_sma5_d1" else ("M15", "H1", "H4", "D1")
        exit_price = await self._get_store().get_latest_bar_close_fallback(
            list(symbol_query_aliases(trade.symbol)),
            fallback_tfs,
            as_of=now,
            tx=session,
        )
        initial_stop = await self._resolve_init_sl(session, trade)
        sl_dist = validated_stop_distance(trade.direction, trade.entry_price, initial_stop)
        risk_pct = trade.initial_risk_pct if trade.initial_risk_pct is not None else trade.risk_pct
        if risk_pct is not None and float(risk_pct) <= 0.0:
            risk_pct = None

        pnl_pct: float | None = None
        if exit_price is None:
            trade.accounting_status = "invalid_exit_price"
            logger.error(
                f"[PAPER] Force-close {trade.symbol} trade {trade.id}: no price bar available; PnL left unverified"
            )
        elif sl_dist is None or risk_pct is None:
            trade.accounting_status = "invalid_initial_stop"
            logger.error(
                f"[PAPER] Force-close {trade.symbol} trade {trade.id}: invalid risk anchor (entry={trade.entry_price}, sl={initial_stop}, risk={risk_pct})"
            )
        else:
            move = exit_price - trade.entry_price if trade.direction == "buy" else trade.entry_price - exit_price
            pnl_pct = (move / sl_dist) * float(risk_pct)
            trade.accounting_status = "ok"

        pnl_pct = await apply_swap_cost_to_pnl_pct(
            settings=self._settings(),
            trade=trade,
            pnl_pct=pnl_pct,
            holding_hours=age_hours,
            start_time=trade.opened_at,
            mt5_client=getattr(self._host or self, "_mt5", None),
        )

        trade.status, trade.closed_at, trade.exit_price = "closed", now, exit_price
        trade.exit_reason = "max_holding_time"
        trade.pnl_pct = round(pnl_pct, 4) if pnl_pct is not None else None
        trade.holding_hours = age_hours
        PaperPositionBook.clear_sl_watermark(trade)
        close_fn = (
            self._host._close_linked_position
            if self._host is not None
            else (self._position_book.close_linked_position if self._position_book is not None else None)
        )
        if close_fn is not None:
            await close_fn(session, trade)
        logger.warning(
            f"[PAPER] Force-closed {trade.symbol} after {age_hours:.0f}h (max holding time), accounting={trade.accounting_status}"
        )
        return {
            "analysis_id": getattr(trade, "analysis_id", None),
            "symbol": trade.symbol,
            "exit_reason": "max_holding_time",
            "pnl_pct": trade.pnl_pct,
            "accounting_status": trade.accounting_status,
        }


__all__ = [
    "PaperFillEvaluator",
    "PaperFillHost",
    "SLIPPAGE_MODEL",
    "apply_swap_cost_to_pnl_pct",
]
