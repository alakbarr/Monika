# ==============================================================================
# File: application/analytics/paper_position_book.py
# ==============================================================================

"""
Paper Position Book — Open/close persistence lifecycle, trailing stop watermarks, and bar lookups.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
from datetime import datetime, timezone, UTC
from typing import Any, Optional, Protocol

import monika.core.primitives.clock as clock
from monika.application.analysis.memory._outbox_enqueue_helper import enqueue_trade_close_outbox_safe
from monika.core.config.settings import get_paper_trading_config
from monika.core.container import get_container
from monika.core.risk.trailing_math import parse_trailing_override
from monika.domain.market.instrument_identity import symbol_query_aliases
from monika.domain.ports.analytics_store_port import (
    BarSnapshot,
    PaperTrackerStorePort,
    PaperTradeView,
)
from monika.domain.risk.position_math import validated_stop_distance

logger = logging.getLogger("TradingAgent.PaperTracker")

_SL_UPDATED_AT: dict[tuple[str, int], datetime] = {}


def get_paper_initial_balance(settings: dict[str, Any] | None) -> float:
    """Resolve paper initial balance from nested or top-level paper_trading config."""
    raw = get_paper_trading_config(settings).get("initial_balance", 10000.0)
    return float(raw if raw is not None else 10000.0)


def savepoint_ctx(session: object) -> Any:
    """Return an async SAVEPOINT context manager when supported by the session, else nullcontext."""
    begin_nested = getattr(session, "begin_nested", None)
    if callable(begin_nested):
        ctx = begin_nested()
        if hasattr(ctx, "__aenter__"):
            return ctx
    return contextlib.nullcontext()


class PaperPositionHost(Protocol):
    """Coordinator interface used by PaperPositionBook when hosted inside PaperTracker."""

    settings: dict[str, Any]

    def _get_store(self) -> PaperTrackerStorePort: ...

    def _get_realistic_spread(self, symbol: str) -> float: ...

    async def _record_factor_outcomes(self, session: object, trade: PaperTradeView) -> None: ...

    async def _record_decay_outcome(self, session: object, trade: PaperTradeView) -> None: ...


class PaperPositionBook:
    """Manages paper position creation, SL watermarks, linked position closure, and bar history lookups."""

    def __init__(
        self,
        host: PaperPositionHost | None = None,
        *,
        settings: dict[str, Any] | None = None,
        store: Optional[PaperTrackerStorePort] = None,
    ) -> None:
        self._host = host
        self._settings_override = settings or {}
        self._store = store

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

    async def apply_trailing_sl_update(
        self,
        session: object,
        trade: PaperTradeView,
        new_sl: float,
        at_ts: datetime,
    ) -> None:
        """Persist updated trailing SL, restart-durable watermark, and open linked Position.sl."""
        trade.stop_loss = float(new_sl)
        setattr(trade, "sl_updated_at", at_ts)
        tid = getattr(trade, "id", None)
        if tid is not None:
            _SL_UPDATED_AT[("trade", int(tid))] = at_ts
        aid = getattr(trade, "analysis_id", None)
        if aid is not None and aid > 0:
            _SL_UPDATED_AT[("analysis", int(aid))] = at_ts

        cfg = parse_trailing_override(getattr(trade, "trailing_override_json", None))
        cfg["sl_updated_at"] = at_ts.isoformat()
        trade.trailing_override_json = json.dumps(cfg)

        if aid is not None and aid > 0:
            await self._get_store().update_linked_open_position_sl(
                int(aid),
                float(new_sl),
                tx=session,
            )

    async def update_paper_trade_sl(self, session: object, analysis_id: int, new_sl: float) -> None:
        """Update the current stop loss for an open paper trade without altering initial_stop_loss."""
        if new_sl is None or not math.isfinite(float(new_sl)) or float(new_sl) <= 0:
            logger.error(f"[PAPER] Refusing invalid trailing SL {new_sl!r} for analysis_id {analysis_id}")
            return
        trade = await self._get_store().get_open_paper_trade_by_analysis(analysis_id, tx=session)

        if trade:
            now_time = clock.now()
            await self.apply_trailing_sl_update(session, trade, float(new_sl), now_time)
            logger.debug(f"[PAPER] Updated SL for analysis_id {analysis_id} to {new_sl} at {now_time}")

    async def resolve_initial_stop_loss(self, session: object, trade: PaperTradeView) -> float | None:
        """Return immutable entry stop, resolving from analysis when legacy rows lack it."""
        if trade.initial_stop_loss is not None:
            return float(trade.initial_stop_loss)
        if not trade.analysis_id:
            return None
        resolved = await self._get_store().get_analysis_stop_loss(int(trade.analysis_id), tx=session)
        if resolved is None:
            return None
        trade.initial_stop_loss = float(resolved)
        if trade.initial_risk_pct is None and trade.risk_pct is not None:
            trade.initial_risk_pct = float(trade.risk_pct)
        return trade.initial_stop_loss

    async def close_linked_position(self, session: object, trade: Any) -> None:
        """Mirror PaperTradeRecord closure into the Position and TradePlan tables."""
        if not trade.analysis_id:
            return
        closed_at = trade.closed_at or datetime.now(UTC)
        pnl_usd: Optional[float] = None
        if trade.pnl_pct is not None:
            init_bal = get_paper_initial_balance(self._settings())
            pnl_usd = round(init_bal * (trade.pnl_pct / 100.0), 2)
        await self._get_store().close_linked_position_and_plans(
            analysis_id=int(trade.analysis_id),
            closed_at=closed_at,
            pnl_usd=pnl_usd,
            stop_loss=float(trade.stop_loss),
            tx=session,
        )
        logger.debug(f"[PAPER] Linked Position/Plans synced closed for PaperTradeRecord {trade.id}")

    async def open_paper_trade(
        self,
        session: object,
        analysis: Any,
        risk_pct: float = 0.75,
        *,
        spread_fn: Any = None,
        **kwargs: Any,
    ) -> None:
        """Open a paper trade respecting the entry condition type."""
        if not analysis.stop_loss or not analysis.take_profit:
            logger.debug(f"[PAPER] Skipping {analysis.symbol}: missing SL or TP")
            return

        entry_cond = {}
        if analysis.entry_zone:
            try:
                entry_cond = json.loads(analysis.entry_zone)
            except Exception as exc:
                logger.debug("Invalid paper position entry_zone JSON: %s", exc)

        entry_type = entry_cond.get("type", "market")
        stated_price = entry_cond.get("price")

        current_price = None
        if "entry_price" in kwargs and kwargs["entry_price"] is not None and float(kwargs["entry_price"]) > 0:
            current_price = float(kwargs["entry_price"])
        else:
            current_price = await self._get_store().get_latest_price_close(
                analysis.symbol,
                aliases=list(symbol_query_aliases(analysis.symbol)),
                preferred_timeframe="H4",
                fallback_price=float(stated_price) if stated_price else None,
                tx=session,
            )

        if not current_price or current_price <= 0:
            logger.warning(f"[PAPER] No valid price for {analysis.symbol}, cannot open paper trade")
            return

        if spread_fn is not None:
            spread = float(spread_fn(analysis.symbol))
        elif self._host is not None:
            spread = float(self._host._get_realistic_spread(analysis.symbol))
        else:
            spread = 0.0

        if entry_type == "market" or stated_price is None:
            if bool(kwargs.get("entry_price_is_fill", False)):
                actual_entry = current_price
            elif analysis.decision == "buy":
                actual_entry = current_price + spread / 2
            else:
                actual_entry = current_price - spread / 2
            is_pending = False
        elif entry_type == "limit":
            actual_entry = stated_price if stated_price else current_price
            is_pending = True
            logger.info(
                f"[PAPER] PENDING limit order for {analysis.symbol} {analysis.decision} @ {stated_price} (current: {current_price})"
            )
        elif entry_type == "trigger":
            actual_entry = stated_price if stated_price else current_price
            is_pending = True
        else:
            actual_entry = current_price
            is_pending = False

        req_lot = kwargs.get("requested_lot") or kwargs.get("lot_size")
        req_lot_float = float(req_lot) if req_lot is not None else None

        entry_anchor_ok = validated_stop_distance(analysis.decision, actual_entry, analysis.stop_loss) is not None
        if not entry_anchor_ok:
            logger.error(
                f"[PAPER] Invalid entry risk anchor for {analysis.symbol} {analysis.decision}: "
                f"entry={actual_entry} stop_loss={analysis.stop_loss}. "
                "Trade is recorded but its realized PnL will not be trusted (fail closed)."
            )

        t_ov_json = kwargs.get("trailing_override_json") or getattr(analysis, "_trailing_override_json", None)
        if not t_ov_json:
            t_meta = getattr(analysis, "_trade_meta", None)
            if isinstance(t_meta, dict):
                t_ov_json = t_meta.get("trailing_override_json")
                if not t_ov_json and isinstance(t_meta.get("trailing_override"), dict):
                    t_ov_json = json.dumps(t_meta["trailing_override"])
        source_strat_id = getattr(analysis, "source_strategy_id", None) or kwargs.get("source_strategy_id")

        await self._get_store().create_paper_trade(
            {
                "analysis_id": analysis.id,
                "symbol": analysis.symbol,
                "direction": analysis.decision,
                "entry_price": actual_entry,
                "stop_loss": analysis.stop_loss,
                "take_profit": analysis.take_profit,
                "initial_stop_loss": analysis.stop_loss,
                "initial_risk_pct": risk_pct,
                "accounting_status": "ok" if entry_anchor_ok else "invalid_initial_stop",
                "opened_at": clock.now(),
                "status": "open",
                "risk_pct": risk_pct,
                "entry_condition_type": entry_type,
                "stated_entry_price": stated_price,
                "is_pending_fill": is_pending,
                "requested_lot": req_lot_float,
                "decision_source": getattr(analysis, "decision_source", None),
                "was_debate_modified": bool(getattr(analysis, "was_debate_modified", False)),
                "source_strategy_id": str(source_strat_id) if source_strat_id else None,
                "trailing_override_json": str(t_ov_json) if t_ov_json else None,
            },
            tx=session,
        )

        if is_pending:
            logger.info(
                f"[PAPER] PENDING {analysis.symbol} {analysis.decision} @ {actual_entry} (awaiting fill, current={current_price})"
            )
        else:
            logger.info(f"[PAPER] Opened {analysis.symbol} {analysis.decision} @ {actual_entry:.5f} (risk={risk_pct}%)")

    async def get_bars_since_open(self, session: object, trade: PaperTradeView, timeframe: str) -> list[BarSnapshot]:
        """Ambil bars sejak posisi dibuka, termasuk bar yang sedang aktif."""

        def _utc(dt: datetime | None) -> datetime | None:
            if dt is None:
                return None
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt

        opened_utc = _utc(getattr(trade, "opened_at", None))
        sl_time = getattr(trade, "sl_updated_at", None)
        if not sl_time and trade.id is not None and ("trade", int(trade.id)) in _SL_UPDATED_AT:
            candidate = _SL_UPDATED_AT[("trade", int(trade.id))]
            cand_utc = _utc(candidate)
            if not opened_utc or (cand_utc is not None and cand_utc >= opened_utc):
                sl_time = candidate
        if not sl_time and trade.analysis_id and ("analysis", int(trade.analysis_id)) in _SL_UPDATED_AT:
            candidate = _SL_UPDATED_AT[("analysis", int(trade.analysis_id))]
            cand_utc = _utc(candidate)
            if not opened_utc or (cand_utc is not None and cand_utc >= opened_utc):
                sl_time = candidate
        if not sl_time:
            ov_cfg = parse_trailing_override(getattr(trade, "trailing_override_json", None))
            raw_sl_ts = ov_cfg.get("sl_updated_at")
            if isinstance(raw_sl_ts, str) and raw_sl_ts.strip():
                try:
                    parsed_ts = datetime.fromisoformat(raw_sl_ts.strip())
                    parsed_utc = _utc(parsed_ts)
                    if parsed_utc is not None and (not opened_utc or parsed_utc >= opened_utc):
                        sl_time = parsed_utc
                except (ValueError, TypeError) as exc:
                    logger.debug("Invalid SL trigger timestamp ignored: %s", exc)

        now_dt = clock.now()
        start_time = sl_time or trade.filled_at or trade.opened_at
        now_utc = _utc(now_dt) or now_dt
        start_utc = _utc(start_time) or now_utc
        age_hours = max(0.0, (now_utc - start_utc).total_seconds() / 3600)

        if timeframe == "M15":
            limit = int(age_hours * 4) + 10
        elif timeframe == "H1":
            limit = int(age_hours) + 10
        elif timeframe == "D1":
            limit = int(age_hours / 24) + 10
        else:
            limit = int(age_hours / 4) + 10

        limit = min(5000, max(50, limit))
        return await self._get_store().list_bars_since(
            list(symbol_query_aliases(trade.symbol)),
            timeframe,
            start_time=sl_time if sl_time is not None else start_time,
            strict_after=sl_time is not None,
            end_time=now_dt,
            limit=limit,
            tx=session,
        )

    async def sync_pending_fill(
        self, session: object, trade: PaperTradeView, fill_time: datetime, fill_price: float
    ) -> None:
        """Sync Order, Position, and TradePlan on pending order fill."""
        if not trade.analysis_id:
            return
        try:
            await self._get_store().sync_pending_fill(
                trade=trade,
                fill_time=fill_time,
                fill_price=fill_price,
                tx=session,
            )
        except Exception as e:
            logger.debug(f"[PAPER] Pending fill sync non-fatal: {e}")

    async def record_factor_outcomes(self, session: object, trade: PaperTradeView) -> None:
        """Record individual confluence factor outcomes after a trade closes."""
        if not trade.analysis_id:
            return
        try:
            await self._get_store().record_factor_outcomes(
                paper_trade_id=trade.id,
                analysis_id=int(trade.analysis_id),
                symbol=trade.symbol,
                exit_reason=trade.exit_reason,
                pnl_pct=trade.pnl_pct,
                tx=session,
            )
        except Exception as e:
            logger.debug(f"_record_factor_outcomes inner error: {e}")

    async def record_decay_outcome(self, session: object, trade: PaperTradeView) -> None:
        """Record paper trade outcome into StrategyDecayMonitor for edge alpha degradation tracking."""
        if not trade.analysis_id:
            return
        if trade.pnl_pct is None:
            logger.warning(f"[PAPER] Skipping decay outcome for trade {trade.id}: PnL is unverified")
            return
        try:
            strat_id = await self._get_store().get_analysis_strategy_id(int(trade.analysis_id), tx=session) or getattr(
                trade, "source_strategy_id", None
            )
            if strat_id is not None:
                from monika.core.container import invoke_runtime_hook

                get_strategy_decay_monitor = invoke_runtime_hook("analytics_get_strategy_decay_monitor_fn")

                mon = get_strategy_decay_monitor()
                _canon_tk = (
                    f"analysis:{int(trade.analysis_id)}"
                    if getattr(trade, "analysis_id", None) is not None
                    else (f"paper:{trade.id}" if getattr(trade, "id", None) is not None else None)
                )
                mon.record_trade_outcome(
                    strategy_id=str(strat_id),
                    win=(trade.pnl_pct or 0.0) > 0,
                    is_paper=True,
                    profit=(float(trade.pnl_pct) if trade.pnl_pct is not None else None),
                    trade_key=_canon_tk,
                )
                await mon.save_to_db(session)
                logger.debug(
                    f"[PAPER] Recorded decay outcome for strategy '{strat_id}', win={(trade.pnl_pct or 0.0) > 0}"
                )
        except Exception as d_err:
            logger.debug(f"[PAPER] StrategyDecayMonitor record error: {d_err}")

    async def _enqueue_close_outbox(self, session: object, trade: PaperTradeView) -> None:
        """Atomically enqueue the durable learning event inside the caller's open close transaction."""
        verified = getattr(trade, "accounting_status", None) in (None, "ok")
        await enqueue_trade_close_outbox_safe(
            is_paper=True,
            entity_id=trade.id,
            symbol=trade.symbol,
            close_path="paper_position_book",
            exit_reason=trade.exit_reason,
            close_seq=1 if trade.exit_reason == "partial_tp" else 0,
            direction=trade.direction,
            entry_price=trade.entry_price,
            exit_price=trade.exit_price,
            pnl_usd=getattr(trade, "pnl_usd", None) if verified else None,
            pnl_pct=trade.pnl_pct if verified else None,
            source_strategy_id=trade.source_strategy_id,
            decision_source=trade.decision_source,
            analysis_id=trade.analysis_id,
            paper_trade_id=trade.id,
            closed_at=trade.closed_at,
            tx=session,
        )

    async def record_post_close_outcomes(
        self,
        session: object,
        trade: PaperTradeView,
        *,
        use_savepoints_for_all: bool = False,
    ) -> None:
        """Run factor attribution, trade autopsy, decay tracking, and OutcomeLinker after trade closure."""
        await self._enqueue_close_outbox(session, trade)
        factor_fn = self._host._record_factor_outcomes if self._host is not None else self.record_factor_outcomes
        decay_fn = self._host._record_decay_outcome if self._host is not None else self.record_decay_outcome

        try:
            async with savepoint_ctx(session):
                await factor_fn(session, trade)
        except Exception as e:
            logger.debug(f"Factor outcome recording failed (non-fatal): {e}")

        try:
            from monika.application.analytics.trade_autopsy import run_trade_autopsy

            async with savepoint_ctx(session):
                await run_trade_autopsy(session, trade, commit=False)
        except Exception as e:
            logger.debug(f"Trade autopsy failed (non-fatal): {e}")

        try:
            if use_savepoints_for_all:
                async with savepoint_ctx(session):
                    await decay_fn(session, trade)
            else:
                await decay_fn(session, trade)
        except Exception as e:
            logger.debug(f"Decay outcome recording failed (non-fatal): {e}")

        if trade.analysis_id and trade.pnl_pct is not None:
            try:
                from monika.core.container import invoke_runtime_hook

                OutcomeLinker = invoke_runtime_hook("analytics_get_outcome_linker_cls")

                linker = OutcomeLinker(self._settings())
                if use_savepoints_for_all:
                    async with savepoint_ctx(session):
                        await linker.process_closed_position(
                            session,
                            analysis_id=trade.analysis_id,
                            pnl=float(trade.pnl_pct),
                            holding_hours=trade.holding_hours or 0.0,
                            exit_reason=trade.exit_reason or "unknown",
                        )
                else:
                    await linker.process_closed_position(
                        session,
                        analysis_id=trade.analysis_id,
                        pnl=trade.pnl_pct,
                        holding_hours=trade.holding_hours or 0.0,
                        exit_reason=trade.exit_reason or "unknown",
                    )
            except Exception as e:
                logger.debug(f"OutcomeLinker failed (non-fatal): {e}")

    @staticmethod
    def clear_sl_watermark(trade: PaperTradeView) -> None:
        """Remove cached SL update timestamps when a trade closes."""
        if trade.id is not None:
            _SL_UPDATED_AT.pop(("trade", int(trade.id)), None)
        if trade.analysis_id:
            _SL_UPDATED_AT.pop(("analysis", int(trade.analysis_id)), None)

    @staticmethod
    def clear_all_sl_watermarks() -> None:
        """Clear all cached SL update timestamps (used for test and cycle isolation)."""
        _SL_UPDATED_AT.clear()


__all__ = [
    "PaperPositionBook",
    "PaperPositionHost",
    "_SL_UPDATED_AT",
    "get_paper_initial_balance",
    "savepoint_ctx",
]
