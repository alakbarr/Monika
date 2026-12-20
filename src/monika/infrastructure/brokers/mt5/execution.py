"""
Order placement, trade modification, position synchronization, and emergency actions for MT5Client.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.risk.spread_limits import resolve_max_spread_points_limit
from monika.infrastructure.database.models import Position

from .base import MT5ClientBase
from .constants import PRIORITY_CRITICAL, PRIORITY_STANDARD, logger
from ._order_reconciliation import reconcile_async_timeout_submission
from ._pending_ops import _modify_pending_order
from .order_ops import (
    _cancel_order,
    _close_position,
    _get_deal_history,
    _get_open_positions,
    _get_order_history,
    _get_orders,
    _modify_position,
    _place_order,
)
from .primitives import _capture_chart_screenshot


class MT5ExecutionComponent(MT5ClientBase):
    """Mixin providing trade dispatch, position lifecycle, emergency liquidation, and DB sync."""

    async def _safe_broker_offset(self) -> int:
        fn = getattr(self, "get_broker_utc_offset_seconds", None)
        if not callable(fn):
            return 0
        try:
            raw = fn()
            val = await raw if asyncio.iscoroutine(raw) else raw
            if isinstance(val, bool):
                return 0
            if isinstance(val, (int, float)):
                return int(val)
            return 0
        except Exception:
            return 0

    async def place_order(
        self,
        symbol: str,
        direction: str,
        volume: float,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        comment: str = "AIAgent",
        order_type: str = "market",
        max_spread_multiplier: Optional[float] = None,
        expiration_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Ajukan order baru (market, limit, atau stop) ke MT5."""
        if not await self.ensure_connected():
            return {"success": False, "error": "MT5 disconnected", "retcode": -1}

        direction = (direction or "").lower().strip()
        if max_spread_multiplier is None:
            exec_cfg = self.settings.get("execution", {})
            mult_map = exec_cfg.get("max_spread_multiplier", {})
            max_spread_multiplier = mult_map.get(symbol, 10.0)  # Default 10x if not found

        # Phase 1: Persistent pre-dispatch marker with exact m:<16-hex> correlation token
        pending_act = None
        broker_comment = comment or ""
        if hasattr(self, "pending_action_manager") and self.pending_action_manager:
            try:
                pending_act = self.pending_action_manager.begin_action(
                    symbol=symbol,
                    action=direction,
                    volume=volume,
                    price=price,
                    sl=sl,
                    tp=tp,
                    order_type=order_type,
                    comment=comment,
                )
                marker = f"m:{pending_act.nonce[:16]}"
                raw_comment = (comment or "").replace(marker, "").strip()
                max_tail = max(0, 31 - len(marker) - 1)
                broker_comment = (
                    f"{marker} {raw_comment[:max_tail]}".strip() if raw_comment and max_tail > 0 else marker
                )
            except Exception as e:
                logger.error(f"Failed writing Phase 1 pending action marker: {e}")

        broker_offset = await self._safe_broker_offset()
        expected_marker = f"m:{pending_act.nonce[:16]}" if pending_act and getattr(pending_act, "nonce", "") else ""
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
        risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg, dict) else {}
        mt5_cfg = trading_cfg.get("mt5", {}) if isinstance(trading_cfg, dict) else {}
        resolved_spread_pts = resolve_max_spread_points_limit(symbol, risk_cfg.get("max_spread_points"))
        raw_dev = mt5_cfg.get("deviation", 50)
        resolved_deviation = (
            max(5, min(200, int(raw_dev)))
            if isinstance(raw_dev, (int, float)) and not isinstance(raw_dev, bool)
            else 50
        )
        try:
            result = await self._run(
                _place_order,
                symbol,
                direction,
                volume,
                price,
                sl,
                tp,
                broker_comment,
                order_type,
                max_spread_multiplier,
                broker_offset,
                resolved_spread_pts,
                expiration_utc,
                resolved_deviation,
                priority=PRIORITY_CRITICAL,
                timeout=3.0,
            )
        except (TimeoutError, asyncio.TimeoutError) as te:
            pam = getattr(self, "pending_action_manager", None)
            if pending_act and pam:
                pam.mark_unconfirmed(pending_act.client_order_id, f"Timeout 3.0s: {te}")
            logger.warning(
                f"MT5 place_order timed out after 3.0s for {symbol}. Performing in-flight order reconciliation..."
            )
            await asyncio.sleep(0.5)
            return await reconcile_async_timeout_submission(
                symbol=symbol,
                direction=direction,
                volume=volume,
                expected_marker=expected_marker,
                pending_act=pending_act,
                pending_action_manager=pam,
                get_open_positions=self.get_open_positions,
                get_orders=self.get_orders,
            )
        except Exception as general_err:
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                self.pending_action_manager.mark_unconfirmed(
                    pending_act.client_order_id, f"Execution exception: {general_err}"
                )
            raise

        if result.get("success"):
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                self.pending_action_manager.commit_action(
                    pending_act.client_order_id, broker_ticket=result.get("ticket")
                )
            logger.info(
                f"Order placed: {direction.upper()} {volume} {symbol} "
                f"@ {result.get('price')} | ticket={result.get('ticket')}"
            )
        else:
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                if str(result.get("status") or "").startswith("AMBIGUOUS_"):
                    self.pending_action_manager.mark_ambiguous(
                        pending_act.client_order_id,
                        str(result.get("error") or "Ambiguous broker order_send result"),
                    )
                else:
                    self.pending_action_manager.fail_action(
                        pending_act.client_order_id, error_message=str(result.get("error"))
                    )
            logger.error(
                f"Order failed: {direction.upper()} {volume} {symbol} | "
                f"error={result.get('error')} retcode={result.get('retcode')}"
            )
        return result

    async def modify_position(
        self,
        ticket: Any,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
    ) -> dict[str, Any]:
        """Ubah SL/TP dari posisi terbuka yang ada."""
        if not await self.ensure_connected():
            return {"success": False, "error": "MT5 disconnected", "retcode": -1}
        try:
            ticket_id = int(str(ticket).strip())
        except ValueError, TypeError:
            logger.warning(f"Failed to parse ticket: {ticket!r}")
            return {"success": False, "error": f"Invalid ticket: {ticket}", "retcode": -1}
        pending_act = None
        if hasattr(self, "pending_action_manager") and self.pending_action_manager:
            try:
                pending_act = self.pending_action_manager.begin_action(
                    symbol=f"TICKET_{ticket_id}",
                    action="modify",
                    volume=0.0,
                    sl=sl,
                    tp=tp,
                    order_type="modify",
                )
            except Exception as e:
                logger.error(f"Failed writing modify pending action marker: {e}")
        try:
            result = await self._run(_modify_position, ticket_id, sl, tp, priority=PRIORITY_CRITICAL, timeout=3.0)
        except TimeoutError, asyncio.TimeoutError:
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                self.pending_action_manager.mark_unconfirmed(pending_act.client_order_id, "Modify timeout")
            logger.error(f"Modify position {ticket_id} timed out")
            return {"success": False, "error": f"Modify position {ticket_id} timed out", "retcode": -999}

        if result.get("success"):
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                self.pending_action_manager.commit_action(pending_act.client_order_id, broker_ticket=ticket_id)
            logger.info(f"Position {ticket_id} modified: SL={sl}, TP={tp}")
        else:
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                self.pending_action_manager.fail_action(pending_act.client_order_id, str(result.get("error")))
            logger.error(f"Modify {ticket_id} failed: {result.get('error')}")
        return result

    async def close_position(
        self,
        ticket: Any,
        volume: Optional[float] = None,
        comment: str = "AIAgent-Close",
        lots: Optional[float] = None,
    ) -> dict[str, Any]:
        """Tutup posisi terbuka (sepenuhnya atau sebagian)."""
        if not await self.ensure_connected():
            return {"success": False, "error": "MT5 disconnected", "retcode": -1}
        try:
            ticket_id = int(str(ticket).strip())
        except ValueError, TypeError:
            logger.warning(f"Failed to parse ticket: {ticket!r}")
            return {"success": False, "error": f"Invalid ticket: {ticket}", "retcode": -1}
        eff_volume = lots if volume is None and lots is not None else volume
        pending_act = None
        close_comment = comment or ""
        if hasattr(self, "pending_action_manager") and self.pending_action_manager:
            try:
                pending_act = self.pending_action_manager.begin_action(
                    symbol=f"TICKET_{ticket_id}",
                    action="close",
                    volume=float(eff_volume or 0.0),
                    order_type="close",
                    comment=close_comment,
                )
                marker = f"m:{pending_act.nonce[:16]}"
                if marker not in close_comment:
                    max_prefix = max(0, 31 - len(marker) - 1)
                    prefix = close_comment[:max_prefix].strip()
                    close_comment = f"{prefix} {marker}".strip() if prefix else marker
            except Exception as e:
                logger.error(f"Failed writing close pending action marker: {e}")
        try:
            result = await self._run(
                _close_position,
                ticket_id,
                eff_volume,
                close_comment,
                lots=lots,
                priority=PRIORITY_CRITICAL,
                timeout=3.0,
            )
        except TimeoutError, asyncio.TimeoutError:
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                self.pending_action_manager.mark_unconfirmed(pending_act.client_order_id, "Close timeout")
            logger.error(f"Close position {ticket_id} timed out")
            return {"success": False, "error": f"Close position {ticket_id} timed out", "retcode": -999}

        if result.get("success"):
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                self.pending_action_manager.commit_action(pending_act.client_order_id, broker_ticket=ticket_id)
            logger.info(f"Position {ticket_id} closed @ {result.get('price')} | profit={result.get('profit')}")
        else:
            if pending_act and hasattr(self, "pending_action_manager") and self.pending_action_manager:
                self.pending_action_manager.fail_action(pending_act.client_order_id, str(result.get("error")))
            logger.error(f"Close {ticket_id} failed: {result.get('error')}")
        return result

    async def get_open_positions(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        """Ambil semua posisi terbuka dari MT5."""
        if not await self.ensure_connected():
            return []
        broker_offset = await self._safe_broker_offset()
        positions = await self._run(_get_open_positions, symbol, broker_offset, priority=PRIORITY_STANDARD)
        return positions or []

    async def get_orders(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        """Ambil daftar semua order pending yang aktif di terminal MT5."""
        if not await self.ensure_connected():
            return []
        broker_offset = await self._safe_broker_offset()
        orders = await self._run(_get_orders, symbol, broker_offset, priority=PRIORITY_STANDARD)
        return orders or []

    async def cancel_order(self, ticket_or_id: Any) -> dict[str, Any]:
        """Batalkan pending order di MT5 berdasarkan ticket."""
        if not await self.ensure_connected():
            return {"success": False, "error": "MT5 disconnected", "retcode": -1}
        try:
            ticket = int(str(ticket_or_id).strip())
        except ValueError, TypeError:
            logger.warning(f"Failed to parse ticket: {ticket_or_id!r}")
            return {"success": False, "error": f"Invalid ticket: {ticket_or_id}", "retcode": -1}
        return await self._run(_cancel_order, ticket, priority=PRIORITY_CRITICAL, timeout=3.0)

    async def cancel_all_pending_orders(self, symbol: Optional[str] = None) -> dict[str, Any]:
        """Batalkan semua pending/resting order di MT5 untuk menenangkan buku order (Cancel-Before-Flatten)."""
        orders = await self.get_orders(symbol)
        canceled = 0
        failed = 0
        errors = []
        for o in orders:
            t = o.get("ticket")
            if t:
                res = await self.cancel_order(t)
                if res.get("success"):
                    canceled += 1
                else:
                    failed += 1
                    errors.append(res.get("error", "Unknown error"))
        logger.info(f"[MT5Client] Cancelled {canceled}/{len(orders)} pending orders (failed={failed})")
        return {"total": len(orders), "canceled": canceled, "failed": failed, "errors": errors}

    async def get_order_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        as_dicts: bool = False,
    ) -> list[dict[str, Any]]:
        """Ambil riwayat order dari MT5 berdasarkan ticket, symbol, dan/atau rentang tanggal."""
        if not await self.ensure_connected():
            return []
        has_range_or_symbol = symbol is not None or date_from is not None or date_to is not None
        if ticket is None and not has_range_or_symbol:
            return []
        ticket_id: Optional[int] = None
        if ticket is not None:
            try:
                parsed = int(str(ticket).strip())
                ticket_id = parsed if parsed != 0 else 0
            except ValueError, TypeError:
                logger.warning(f"Failed to parse ticket: {ticket!r}")
                ticket_id = 0
            if ticket_id == 0 and not has_range_or_symbol:
                return []
        if not has_range_or_symbol and not as_dicts and ticket_id is not None:
            return await self._run(_get_order_history, ticket_id, priority=PRIORITY_STANDARD) or []
        offset_s = await self._safe_broker_offset()
        return (
            await self._run(
                _get_order_history,
                ticket_id,
                symbol,
                date_from,
                date_to,
                offset_s,
                as_dicts,
                priority=PRIORITY_STANDARD,
            )
            or []
        )

    async def get_deal_history(
        self,
        ticket: Optional[int] = None,
        position: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        as_dicts: bool = False,
    ) -> list[dict[str, Any]]:
        """Ambil riwayat deal dari MT5 berdasarkan ticket posisi/order, symbol, atau rentang tanggal."""
        if not await self.ensure_connected():
            return []
        target_ticket = position if position is not None else ticket
        has_range_or_symbol = symbol is not None or date_from is not None or date_to is not None
        if target_ticket is None and not has_range_or_symbol:
            return []
        ticket_id: Optional[int] = None
        if target_ticket is not None:
            try:
                parsed = int(str(target_ticket).strip())
                ticket_id = parsed if parsed != 0 else 0
            except ValueError, TypeError:
                logger.warning(f"Failed to parse ticket: {target_ticket!r}")
                ticket_id = 0
            if ticket_id == 0 and not has_range_or_symbol:
                return []
        if not has_range_or_symbol and not as_dicts and ticket_id is not None:
            return await self._run(_get_deal_history, ticket_id, priority=PRIORITY_STANDARD) or []
        offset_s = await self._safe_broker_offset()
        return (
            await self._run(
                _get_deal_history,
                ticket_id,
                symbol,
                date_from,
                date_to,
                offset_s,
                as_dicts,
                priority=PRIORITY_STANDARD,
            )
            or []
        )

    async def close_all_positions(
        self,
        symbol: Optional[str] = None,
        comment: str = "AIAgent-CloseAll",
    ) -> dict[str, Any]:
        """Tutup SEMUA posisi terbuka (dipakai oleh kill-switch) - Priority 0."""
        if not await self.ensure_connected():
            return {"closed": 0, "failed": 0, "total": 0, "error": "MT5 disconnected"}
        positions = await self._run(_get_open_positions, symbol, priority=PRIORITY_CRITICAL)
        closed = failed = 0
        for pos in positions or []:
            result = await self.close_position(pos["ticket"], comment=comment)
            if result.get("success"):
                closed += 1
            else:
                failed += 1
                logger.error(f"Failed to close position {pos['ticket']}: {result.get('error')}")
        logger.warning(f"close_all_positions: closed={closed}, failed={failed}, total={len(positions or [])}")
        return {"closed": closed, "failed": failed, "total": len(positions or [])}

    async def emergency_close_all(self, comment: str = "AIAgent-EmergencyCloseAll") -> dict[str, Any]:
        """Emergency liquidate all positions (Priority 0)."""
        return await self.close_all_positions(comment=comment)

    async def kill_switch(self, comment: str = "AIAgent-KillSwitch") -> dict[str, Any]:
        """Emergency kill-switch: liquidate all positions and disconnect (Priority 0)."""
        res = await self.close_all_positions(comment=comment)
        await self.disconnect()
        return res

    async def modify_order(
        self,
        ticket: int,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
    ) -> dict[str, Any]:
        """Alias for modify_position (Priority 0)."""
        return await self.modify_position(ticket=ticket, sl=sl, tp=tp)

    async def modify_pending_order(
        self,
        ticket_or_id: Any,
        *,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Modify an active MT5 pending order via TRADE_ACTION_MODIFY."""
        if not await self.ensure_connected():
            return {"success": False, "error": "MT5 disconnected", "retcode": -1}
        broker_offset = await self._safe_broker_offset()
        return await self._run(
            _modify_pending_order,
            ticket_or_id,
            price,
            sl,
            tp,
            expiration_utc,
            broker_offset,
            priority=PRIORITY_CRITICAL,
            timeout=3.0,
        )

    async def capture_chart_screenshot(
        self,
        symbol: str,
        timeframe: str = "H1",
        width: int = 1280,
        height: int = 720,
        filepath: Optional[str] = None,
    ) -> dict[str, Any]:
        """Takes an on-demand screenshot of the active MT5 chart window via mt5.chart_screenshot()."""
        if not await self.ensure_connected():
            return {"success": False, "error": "MT5 disconnected"}

        from pathlib import Path

        if not filepath:
            out_dir = Path("results/charts/mt5_screenshots")
            await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
            ts_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            filepath = str(out_dir / f"{symbol}_{timeframe}_{ts_str}.png")

        tf_val = self._timeframe_to_mt5(timeframe)
        res = await self._run(_capture_chart_screenshot, symbol, tf_val, width, height, filepath)
        return res

    def get_chart_objects(self, symbol: str) -> dict[str, Any]:
        """Reads exported user chart objects from shared MT5 FILE_COMMON (Q151)."""
        import json
        from pathlib import Path

        from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager

        common_path = HeartbeatManager().get_common_path()
        if not common_path:
            return {
                "symbol": symbol,
                "objects": [],
                "status": "unavailable",
                "message": "MT5 common directory not found",
            }

        obj_file = Path(common_path) / f"chart_objects_{symbol}.json"
        if not obj_file.exists():
            return {
                "symbol": symbol,
                "objects": [],
                "status": "not_found",
                "message": f"No chart_objects_{symbol}.json found in MT5 common folder. Ensure AIAgent_EA is attached to the chart.",
            }

        try:
            with open(obj_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return {"status": "success", **data}
        except Exception as e:
            return {"symbol": symbol, "objects": [], "status": "error", "error": str(e)}

    async def sync_positions_from_mt5(
        self,
        session: AsyncSession,
    ) -> dict[str, Any]:
        """Sinkronkan posisi terbuka dari MT5 ke DB lokal (perbarui status DB yang sudah tertutup di MT5)."""
        if not await self.ensure_connected():
            logger.warning("[PositionSync] MT5 disconnected; skipping DB position reconciliation (fail-closed).")
            return {
                "synced": 0,
                "closed_in_db": 0,
                "closed_positions": [],
                "skipped": True,
                "reason": "mt5_disconnected",
            }
        mt5_positions = await self.get_open_positions()
        mt5_orders = await self.get_orders()
        if mt5_positions is None or mt5_orders is None:
            logger.warning(
                "[PositionSync] MT5 returned None for positions/orders; skipping reconciliation (fail-closed)."
            )
            return {
                "synced": 0,
                "closed_in_db": 0,
                "closed_positions": [],
                "skipped": True,
                "reason": "mt5_query_none",
            }
        mt5_tickets = {p["ticket"] for p in mt5_positions}
        pending_tickets = {o["ticket"] for o in mt5_orders}
        active_tickets = mt5_tickets.union(pending_tickets)
        broker_offset_sec = int(getattr(self, "_broker_utc_offset_seconds", 0) or 0)
        now_utc = datetime.now(timezone.utc)

        synced = closed_in_db = 0
        closed_positions = []

        # Insert any new MT5 positions not yet in DB
        for pos in mt5_positions:
            existing = (
                await session.execute(select(Position).where(Position.mt5_ticket == pos["ticket"]))
            ).scalar_one_or_none()
            if existing is None:
                direction = "buy" if pos["type"] == 0 else "sell"
                session.add(
                    Position(
                        mt5_ticket=pos["ticket"],
                        symbol=pos["symbol"],
                        direction=direction,
                        volume=pos["volume"],
                        entry_price=pos["price_open"],
                        sl=pos.get("sl"),
                        tp=pos.get("tp"),
                        opened_at=pos["time"],
                        status="open",
                    )
                )
                synced += 1
            else:
                # Update volume/lots and status upon partial close
                mt5_vol = float(pos.get("volume", 0.0))
                if mt5_vol != existing.lots:
                    logger.info(f"Position {existing.mt5_ticket} volume changed: {existing.lots} -> {mt5_vol}")
                    existing.volume = mt5_vol
                    if mt5_vol == 0:
                        existing.status = "closed"
                        existing.closed_at = datetime.now(timezone.utc)
                        zero_deals = await self._run(_get_deal_history, existing.mt5_ticket)
                        if zero_deals:
                            from monika.domain.risk.position_math import (
                                extract_mt5_close_deal_utc,
                                map_mt5_deal_reason,
                                summarize_mt5_close_deals,
                            )

                            z_close_dt = extract_mt5_close_deal_utc(
                                zero_deals, broker_offset_seconds=broker_offset_sec, now_utc=now_utc
                            )
                            if z_close_dt is not None:
                                existing.closed_at = z_close_dt
                            z_prof, z_px, z_reason = summarize_mt5_close_deals(zero_deals)
                            if z_prof is not None:
                                existing.pnl = z_prof
                                existing.accounting_status = "ok"
                            else:
                                existing.accounting_status = "unreconciled_missing_deal"
                            if z_px is not None:
                                existing.exit_price = z_px
                            existing.exit_reason = map_mt5_deal_reason(z_reason)
                        else:
                            existing.accounting_status = "unreconciled_missing_deal"

        # Mark DB-open positions that are no longer on MT5 as closed
        db_open = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
        for db_pos in db_open:
            # Skip paper/dry-run positions — they don't exist in MT5
            if getattr(db_pos, "is_paper", False):
                continue
            if db_pos.mt5_ticket and db_pos.mt5_ticket not in active_tickets:
                db_pos.status = "closed"
                db_pos.closed_at = datetime.now(timezone.utc)

                # Fetch deal history to get PnL and close reason (with wide-window fallback when live)
                deals = await self._run(_get_deal_history, db_pos.mt5_ticket)
                if not deals and getattr(db_pos, "symbol", None):
                    try:
                        from datetime import timedelta

                        open_ref = getattr(db_pos, "opened_at", None) or db_pos.closed_at
                        since_dt = open_ref - timedelta(days=1) if open_ref is not None else None
                        all_sym_deals = await self.get_deal_history(
                            symbol=db_pos.symbol,
                            date_from=since_dt,
                            date_to=db_pos.closed_at + timedelta(hours=1) if db_pos.closed_at else None,
                        )
                        deals = [
                            d
                            for d in (all_sym_deals or [])
                            if getattr(d, "position_id", None) == db_pos.mt5_ticket
                            or getattr(d, "order", None) == db_pos.mt5_ticket
                            or (
                                isinstance(d, dict)
                                and (d.get("position_id") == db_pos.mt5_ticket or d.get("order") == db_pos.mt5_ticket)
                            )
                        ]
                    except TypeError as err:
                        logger.debug(f"MT5 deal wide-window fallback skipped: {err}")
                if deals:
                    from monika.domain.risk.position_math import (
                        extract_mt5_close_deal_utc,
                        map_mt5_deal_reason,
                        summarize_mt5_close_deals,
                    )

                    d_close_dt = extract_mt5_close_deal_utc(
                        deals, broker_offset_seconds=broker_offset_sec, now_utc=now_utc
                    )
                    if d_close_dt is not None:
                        db_pos.closed_at = d_close_dt
                    d_prof, d_px, d_reason = summarize_mt5_close_deals(deals)
                    if d_prof is not None:
                        db_pos.pnl = d_prof
                        if hasattr(db_pos, "accounting_status"):
                            db_pos.accounting_status = "ok"
                    elif hasattr(db_pos, "accounting_status"):
                        db_pos.accounting_status = "unreconciled_missing_deal"
                    setattr(db_pos, "_mt5_close_reason", d_reason)
                    if d_px is not None:
                        setattr(db_pos, "_mt5_exit_price", d_px)
                        if hasattr(db_pos, "exit_price"):
                            db_pos.exit_price = d_px
                    if hasattr(db_pos, "exit_reason"):
                        db_pos.exit_reason = map_mt5_deal_reason(d_reason)
                elif hasattr(db_pos, "accounting_status"):
                    db_pos.accounting_status = "unreconciled_missing_deal"
                # Sync matching PaperTradeRecord to track demo performance statistics
                if db_pos.analysis_id:
                    try:
                        from monika.infrastructure.database.models import PaperTradeRecord

                        pt_record = (
                            await session.execute(
                                select(PaperTradeRecord).where(
                                    PaperTradeRecord.analysis_id == db_pos.analysis_id,
                                    PaperTradeRecord.status == "open",
                                )
                            )
                        ).scalar_one_or_none()
                        if pt_record:
                            pt_record.status = "closed"
                            pt_record.closed_at = db_pos.closed_at
                            exit_px = getattr(db_pos, "_mt5_exit_price", None) or getattr(db_pos, "exit_price", None)
                            if exit_px is not None:
                                pt_record.exit_price = float(exit_px)
                            reason_code = getattr(db_pos, "_mt5_close_reason", None)
                            from monika.domain.risk.position_math import (
                                compute_risk_anchored_pnl_pct,
                                map_mt5_deal_reason,
                            )

                            pt_record.exit_reason = (
                                map_mt5_deal_reason(reason_code) if deals else "unreconciled_missing_deal"
                            )
                            if not deals and exit_px is None:
                                pt_record.accounting_status = "unreconciled_missing_deal"
                            else:
                                risk_anchor_sl = (
                                    pt_record.initial_stop_loss
                                    if pt_record.initial_stop_loss is not None
                                    else pt_record.stop_loss
                                )
                                risk_anchor_pct = (
                                    pt_record.initial_risk_pct
                                    if pt_record.initial_risk_pct is not None
                                    else pt_record.risk_pct
                                )
                                computed_pnl = compute_risk_anchored_pnl_pct(
                                    pt_record.direction,
                                    pt_record.entry_price,
                                    pt_record.exit_price,
                                    risk_anchor_sl,
                                    risk_anchor_pct,
                                )
                                if computed_pnl is not None:
                                    pt_record.pnl_pct = computed_pnl
                                    pt_record.accounting_status = "ok"
                                else:
                                    pt_record.accounting_status = "invalid_initial_stop"
                            op_at = pt_record.opened_at
                            cl_at = pt_record.closed_at
                            if op_at is not None and cl_at is not None:
                                op_utc = op_at if op_at.tzinfo is not None else op_at.replace(tzinfo=timezone.utc)
                                cl_utc = cl_at if cl_at.tzinfo is not None else cl_at.replace(tzinfo=timezone.utc)
                                pt_record.holding_hours = round(max(0.0, (cl_utc - op_utc).total_seconds() / 3600.0), 2)
                    except Exception as pt_err:
                        logger.debug(f"Syncing PaperTradeRecord for position {db_pos.id} non-fatal: {pt_err}")

                closed_positions.append(db_pos)
                closed_in_db += 1

        await session.commit()
        logger.info(f"Position sync: {synced} new, {closed_in_db} closed")
        return {"synced": synced, "closed_in_db": closed_in_db, "closed_positions": closed_positions}


MT5ExecutionMixin = MT5ExecutionComponent
