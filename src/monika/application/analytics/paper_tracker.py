# ==============================================================================
# File: utils/paper_tracker.py
# ==============================================================================

"""
Paper Tracker — Thin coordinator composing PaperPositionBook, PaperFillEvaluator, and PaperEquityProjector.
"""

from __future__ import annotations

import asyncio
import json
import logging
import weakref
from datetime import datetime, timezone
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.application.analytics import paper_suspension
from monika.application.analytics.paper_equity_projector import PaperEquityProjector
from monika.application.analytics.paper_fill_evaluator import PaperFillEvaluator
from monika.application.analytics.paper_position_book import (
    _SL_UPDATED_AT,
    PaperPositionBook,
    get_paper_initial_balance,
    savepoint_ctx,
)
from monika.core.analytics.paper_analytics import (
    _group_by_symbol,
    _group_by_symbol_direction,
    aggregate_trade_statistics,
    calculate_equity_curve,
)
from monika.core.container import get_container
from monika.core.risk.trailing_math import R_TRAILING_MODES
from monika.domain.ports.analytics_store_port import (
    AnalyticsQueryStorePort,
    BarSnapshot,
    PaperTrackerStorePort,
    PaperTradeView,
)
from monika.domain.ports.notification_port import NotificationPort

logger = logging.getLogger("TradingAgent.PaperTracker")

_PAPER_TRACKER_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
_get_paper_initial_balance = get_paper_initial_balance
_savepoint_ctx = savepoint_ctx


def _get_paper_tracker_lock() -> asyncio.Lock:
    """Return a loop-scoped AsyncIO lock so tests across event loops never clash."""
    loop = asyncio.get_running_loop()
    lock = _PAPER_TRACKER_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _PAPER_TRACKER_LOCKS[loop] = lock
    return lock


class PaperTracker:
    """
    Memantau posisi paper trade terbuka & melikuidasi saat menyentuh SL/TP.
    Dipanggil setiap siklus oleh CycleScheduler.
    """

    def __init__(
        self,
        settings: dict | None = None,
        *,
        store: Optional[PaperTrackerStorePort] = None,
        analytics_store: Optional[AnalyticsQueryStorePort] = None,
        notification_port: Optional[NotificationPort] = None,
        position_book: Optional[PaperPositionBook] = None,
        fill_evaluator: Optional[PaperFillEvaluator] = None,
        equity_projector: Optional[PaperEquityProjector] = None,
    ):
        self._store = store
        self._analytics_store = analytics_store
        self._notification_port = notification_port
        if settings is None:
            try:
                import yaml
                from monika.core.paths import CONFIG_DIR

                cfg_file = CONFIG_DIR / "settings.yaml"
                if cfg_file.exists():
                    with open(cfg_file, encoding="utf-8") as f:
                        self.settings = yaml.safe_load(f) or {}
                else:
                    self.settings = {}
            except Exception:
                self.settings = {}
        else:
            self.settings = settings

        self.position_book = position_book if position_book is not None else PaperPositionBook(host=self)
        self.fill_evaluator = (
            fill_evaluator
            if fill_evaluator is not None
            else PaperFillEvaluator(host=self, position_book=self.position_book)
        )
        self.equity_projector = equity_projector if equity_projector is not None else PaperEquityProjector(host=self)

    def _get_store(self) -> PaperTrackerStorePort:
        if self._store is not None:
            return self._store
        container = get_container()
        if not container.has("paper_tracker_store"):
            from monika.application.bootstrap import ensure_infra_ports_registered

            ensure_infra_ports_registered()
        resolved = container.get("paper_tracker_store")
        if not isinstance(resolved, PaperTrackerStorePort):
            raise RuntimeError("PaperTrackerStorePort is not registered in ServiceContainer")
        return resolved

    def _get_analytics_store(self) -> AnalyticsQueryStorePort:
        if self._analytics_store is not None:
            return self._analytics_store
        container = get_container()
        if not container.has("analytics_query_store"):
            from monika.application.bootstrap import ensure_infra_ports_registered

            ensure_infra_ports_registered()
        resolved = container.get("analytics_query_store")
        if not isinstance(resolved, AnalyticsQueryStorePort):
            raise RuntimeError("AnalyticsQueryStorePort is not registered in ServiceContainer")
        return resolved

    def _get_notifier(self) -> NotificationPort:
        if self._notification_port is not None:
            return self._notification_port
        container = get_container()
        if not container.has("notification_port"):
            from monika.application.bootstrap import ensure_infra_ports_registered

            ensure_infra_ports_registered()
        resolved = container.get("notification_port")
        if not isinstance(resolved, NotificationPort):
            raise RuntimeError("NotificationPort is not registered in ServiceContainer")
        return resolved

    # -------------------------------------------------------------------------
    # Position book delegations
    # -------------------------------------------------------------------------

    async def _apply_trailing_sl_update(
        self, session: object, trade: PaperTradeView, new_sl: float, at_ts: datetime
    ) -> None:
        await self.position_book.apply_trailing_sl_update(session, trade, new_sl, at_ts)

    async def update_paper_trade_sl(self, session: object, analysis_id: int, new_sl: float) -> None:
        await self.position_book.update_paper_trade_sl(session, analysis_id, new_sl)

    async def _resolve_initial_stop_loss(self, session: object, trade: PaperTradeView) -> float | None:
        return await self.position_book.resolve_initial_stop_loss(session, trade)

    async def _close_linked_position(self, session: object, trade: Any) -> None:
        await self.position_book.close_linked_position(session, trade)

    async def open_paper_trade(self, session: object, analysis: Any, risk_pct: float = 0.75, **kwargs: Any) -> None:
        await self.position_book.open_paper_trade(
            session, analysis, risk_pct=risk_pct, spread_fn=self._get_realistic_spread, **kwargs
        )

    async def _get_bars_since_open(self, session: object, trade: PaperTradeView, timeframe: str) -> list[BarSnapshot]:
        return await self.position_book.get_bars_since_open(session, trade, timeframe)

    async def _sync_pending_fill(
        self, session: object, trade: PaperTradeView, fill_time: datetime, fill_price: float
    ) -> None:
        await self.position_book.sync_pending_fill(session, trade, fill_time, fill_price)

    async def _record_factor_outcomes(self, session: object, trade: PaperTradeView) -> None:
        await self.position_book.record_factor_outcomes(session, trade)

    async def _record_decay_outcome(self, session: object, trade: PaperTradeView) -> None:
        await self.position_book.record_decay_outcome(session, trade)

    # -------------------------------------------------------------------------
    # Fill evaluator delegations
    # -------------------------------------------------------------------------

    def _get_realistic_spread(self, symbol: str) -> float:
        return self.fill_evaluator.get_realistic_spread(symbol)

    async def _is_news_environment(
        self, session: object, trade: PaperTradeView, bar_timestamp: datetime | None
    ) -> bool:
        return await self.fill_evaluator.is_news_environment(session, trade, bar_timestamp)

    async def _check_sl_tp(
        self, session: object, trade: PaperTradeView, bars: list[BarSnapshot], timeframe: str = "H4"
    ) -> dict | None:
        return await self.fill_evaluator.check_sl_tp(session, trade, bars, timeframe=timeframe)

    async def _apply_custom_mode_paper_bar_exit(
        self, session: object, trade: PaperTradeView, override_cfg: dict[str, Any], now: datetime
    ) -> tuple[dict | None, bool]:
        return await self.fill_evaluator.apply_custom_mode_paper_bar_exit(session, trade, override_cfg, now)

    async def _try_fill_pending_order(self, session: object, trade: PaperTradeView) -> bool:
        return await self.fill_evaluator.try_fill_pending_order(session, trade)

    # -------------------------------------------------------------------------
    # Main cycle coordinator
    # -------------------------------------------------------------------------

    async def check_and_close_trades(self, session: object) -> list[dict]:
        """Check and close paper trades using adaptive TF and strategy exit modes."""
        async with _get_paper_tracker_lock():
            closed: list[dict] = []
            open_trades = await self._get_store().list_open_paper_trades(tx=session)

            now = clock.now()
            pt_cfg = self.settings.get("trading", {}).get("paper_trading") or self.settings.get("paper_trading", {})
            MAX_TRADE_AGE_HOURS = float(
                (pt_cfg.get("max_paper_trade_holding_hours", 24) if isinstance(pt_cfg, dict) else 24)
            )

            any_sl_modified = False
            for trade in open_trades:
                current_closed_item: dict | None = None
                override_cfg: dict[str, Any] = {}
                raw_ov = getattr(trade, "trailing_override_json", None)
                if isinstance(raw_ov, str) and raw_ov:
                    try:
                        parsed_ov = json.loads(raw_ov)
                        if isinstance(parsed_ov, dict):
                            override_cfg = parsed_ov
                    except Exception:
                        override_cfg = {}
                custom_mode = str(override_cfg.get("mode") or "")
                if "max_hold_hours" in override_cfg:
                    effective_max_hours = float(override_cfg["max_hold_hours"])
                elif "max_hold_trading_days" in override_cfg:
                    effective_max_hours = max(MAX_TRADE_AGE_HOURS, float(override_cfg["max_hold_trading_days"]) * 48.0)
                else:
                    effective_max_hours = MAX_TRADE_AGE_HOURS

                try:
                    now_utc = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
                    opened_utc = (
                        (
                            trade.opened_at
                            if trade.opened_at.tzinfo is not None
                            else trade.opened_at.replace(tzinfo=timezone.utc)
                        )
                        if trade.opened_at
                        else None
                    )

                    if getattr(trade, "is_pending_fill", False):
                        if trade.stated_entry_price:
                            was_filled = await self._try_fill_pending_order(session, trade)
                            if not was_filled:
                                age_hours = (
                                    (now_utc - opened_utc).total_seconds() / 3600 if opened_utc is not None else 0.0
                                )
                                if age_hours > 48:
                                    trade.status = "closed"
                                    trade.closed_at = now_utc
                                    trade.exit_reason = "expired_limit"
                                    trade.pnl_pct = 0.0
                                    trade.exit_price = trade.entry_price
                                    trade.accounting_status = "not_filled"
                                    await self._close_linked_position(session, trade)
                                    logger.info(
                                        f"[PAPER] EXPIRED limit order {trade.symbol} {trade.direction} (never filled after 48h)"
                                    )
                                    try:
                                        await self._record_factor_outcomes(session, trade)
                                    except Exception as e:
                                        logger.debug(f"Factor outcome recording failed (non-fatal): {e}")
                                continue
                        else:
                            continue

                    result: dict | None = None
                    if custom_mode:
                        result, sl_mod = await self._apply_custom_mode_paper_bar_exit(session, trade, override_cfg, now)
                        if sl_mod:
                            any_sl_modified = True

                    if result is None:
                        trade_age_h = (now_utc - opened_utc).total_seconds() / 3600 if opened_utc is not None else 0.0
                        if custom_mode == "equity_sma5_d1":
                            tfs_to_check = ["D1", "H4", "H1", "M15"]
                        elif custom_mode in R_TRAILING_MODES or trade_age_h < 24:
                            tfs_to_check = ["M15", "H1", "H4", "D1"]
                        else:
                            tfs_to_check = ["H1", "H4", "D1"]

                        for timeframe in tfs_to_check:
                            bars = await self._get_bars_since_open(session, trade, timeframe)
                            if bars:
                                result = await self._check_sl_tp(session, trade, bars, timeframe)
                                if result:
                                    break

                    if result:
                        current_closed_item = result
                        closed.append(result)
                        PaperPositionBook.clear_sl_watermark(trade)
                        await self._close_linked_position(session, trade)
                        pnl_text = f"{result['pnl_pct']:.2f}%" if result["pnl_pct"] is not None else "UNVERIFIED"
                        logger.info(
                            f"[PAPER] Closed {trade.symbol} {trade.direction}: "
                            f"{result['exit_reason']}, P&L={pnl_text}, "
                            f"accounting={result.get('accounting_status', 'unknown')}, "
                            f"detected_on={result.get('detection_tf', 'unknown')}"
                        )
                        await self.position_book.record_post_close_outcomes(
                            session, trade, use_savepoints_for_all=False
                        )
                        continue

                    if opened_utc is not None:
                        age_hours = (now_utc - opened_utc).total_seconds() / 3600
                        if age_hours > effective_max_hours:
                            current_closed_item = await self.fill_evaluator.force_close_expired_trade(
                                session,
                                trade,
                                now=now,
                                age_hours=age_hours,
                                custom_mode=custom_mode,
                            )
                            closed.append(current_closed_item)
                            await self.position_book.record_post_close_outcomes(
                                session, trade, use_savepoints_for_all=True
                            )
                            continue
                except Exception as e:
                    logger.error(f"[PAPER] Trade {trade.id} ({trade.symbol}) check failed, skipping this cycle: {e}")
                    try:
                        await self._get_store().rollback_tx(tx=session)
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                    if current_closed_item and current_closed_item in closed:
                        closed.remove(current_closed_item)
                    continue

            if (
                closed
                or any_sl_modified
                or any(t.status == "closed" and t.exit_reason == "expired_limit" for t in open_trades)
            ):
                await self._get_store().commit_tx(tx=session)
                if closed or any(t.status == "closed" and t.exit_reason == "expired_limit" for t in open_trades):
                    await self.check_recent_streak(session)

            return closed

    # -------------------------------------------------------------------------
    # Suspension & streak delegations
    # -------------------------------------------------------------------------

    async def get_suspended_symbols(self, session: object) -> list[str]:
        return await paper_suspension.get_suspended_symbols(session)

    async def check_and_suspend_poor_performers(self, session: object, settings: dict) -> list[str]:
        return await paper_suspension.check_and_suspend_poor_performers(session, settings)

    async def suspend_symbol(
        self, session: object, symbol: str, duration_hours: float = 24.0, reason: str = "manual_command"
    ) -> dict:
        return await paper_suspension.suspend_symbol(session, symbol, duration_hours, reason)

    async def unsuspend_symbol(self, session: object, symbol: str) -> bool:
        return await paper_suspension.unsuspend_symbol(session, symbol)

    async def unsuspend_all(self, session: object) -> list[str]:
        return await paper_suspension.unsuspend_all(session)

    async def get_streak_status(self, session: object, symbol: str, settings: Optional[dict] = None) -> dict:
        eff_settings = settings if settings is not None else getattr(self, "settings", None)
        return await paper_suspension.get_streak_status(session, symbol, eff_settings)

    async def check_recent_streak(self, session: object, lookback: int = 5) -> dict:
        return await paper_suspension.check_recent_streak(session, lookback)

    # -------------------------------------------------------------------------
    # Equity projector delegations
    # -------------------------------------------------------------------------

    async def get_statistics(
        self,
        session: object,
        days_back: int | None = None,
        symbol: str | None = None,
        strategy_ids: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> dict:
        return await self.equity_projector.get_statistics(
            session, days_back=days_back, symbol=symbol, strategy_ids=strategy_ids
        )

    async def check_and_alert_winrate(self, session: object, settings: dict, min_trades: int = 10) -> None:
        await self.equity_projector.check_and_alert_winrate(session, settings, min_trades=min_trades)

    async def should_regenerate_performance_notes(self, session: object) -> tuple[bool, str]:
        return await self.equity_projector.should_regenerate_performance_notes(session)

    async def simulate_equity_curve(
        self,
        session: object,
        starting_equity: float = 10000.0,
        as_of: datetime | None = None,
    ) -> dict:
        return await self.equity_projector.simulate_equity_curve(session, starting_equity=starting_equity, as_of=as_of)


__all__ = [
    "PaperEquityProjector",
    "PaperFillEvaluator",
    "PaperPositionBook",
    "PaperTracker",
    "_SL_UPDATED_AT",
    "_group_by_symbol",
    "_group_by_symbol_direction",
    "aggregate_trade_statistics",
    "calculate_equity_curve",
]
