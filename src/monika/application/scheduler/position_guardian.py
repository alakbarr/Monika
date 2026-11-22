# ==============================================================================
# File: scheduler/position_guardian.py
# ==============================================================================

"""
Position Guardian: Proteksi posisi terbuka saat rilis berita penting.

Opsi perlindungan (diatur di settings.yaml):
1. WIDEN_SL: Perlebar Stop Loss sementara untuk hindari slippage.
2. CLOSE_POSITION: Tutup posisi sebelum berita rilis.
3. ALERT_ONLY: Kirim notifikasi Telegram untuk intervensi manual.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import ActivityLog, EconomicCalendar, Position

logger = logging.getLogger("TradingAgent.PositionGuardian")

# Centralized currency mapping imported on-demand from monika.domain.market.currency_utils


class PositionGuardian:
    """
    Memeriksa kalender ekonomi untuk event high-impact dan melindungi posisi.
    """

    def __init__(
        self,
        settings: dict,
        execution_service=None,
        recovery_event: Optional[asyncio.Event] = None,
        state_cache=None,
    ):
        self.settings = settings
        self.execution_service = execution_service
        self.recovery_event: Optional[asyncio.Event] = recovery_event
        self.mt5: Optional[Any] = None
        from monika.application.scheduler.position_state_cache import get_position_state_cache

        self.state_cache = state_cache or get_position_state_cache()
        guardian_cfg = settings.get("trading", {}).get("position_guardian", {})
        self.enabled = guardian_cfg.get("enabled", True)
        # Options: "alert_only", "close_before_news"
        self.strategy = guardian_cfg.get("strategy", "alert_only")
        # Minutes before news to take action
        self.warning_minutes = guardian_cfg.get("warning_minutes", 30)
        # Only act on events with impact level in this list (normalized to lowercase)
        self.impact_levels = [str(x).strip().lower() for x in guardian_cfg.get("impact_levels", ["high"])]
        self._alerted_position_events: set[tuple[Any, Any]] = set()
        self._orphan_retries: dict[int, tuple[int, float]] = {}
        self._kill_switch_triggered: bool = False

    async def _check_kill_switch_active(self, session: Any) -> tuple[bool, bool]:
        """
        Atomically inspect whether emergency kill switch is active in DB or disk.

        Returns:
            (kill_active, disk_kill_active)
        """
        from monika.core.paths import get_data_dir
        from monika.infrastructure.database.models import SystemConfig

        disk_flag = get_data_dir() / "kill_switch.flag"
        disk_kill_active = disk_flag.exists()

        cfg_kill = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch"))
        ).scalar_one_or_none()
        db_kill_active = bool(cfg_kill and str(cfg_kill.value).lower() in ("true", "1", "yes"))

        return (disk_kill_active or db_kill_active), disk_kill_active

    async def check_and_protect(
        self,
        emergency: bool = False,
        prefetched_positions: Optional[list[Any]] = None,
        prefetched_account: Optional[Any] = None,
    ) -> dict:
        """
        Cek kalender dan eksekusi proteksi posisi terbuka.
        Dipanggil rutin dari loop news_watcher.
        """
        if not self.enabled:
            return {"checked": True, "action_taken": False}

        # Zero-cost in-memory fast exit when flat and kill switch disarmed
        if not emergency and getattr(self, "state_cache", None) and self.state_cache.is_fresh():
            if not self.state_cache.has_any_open_positions and not self.state_cache.kill_switch_active:
                return {"checked": True, "action_taken": False, "fast_exit": True, "positions_checked": 0}

        now = clock.now()
        warning_window = now + timedelta(minutes=self.warning_minutes)

        async with get_session() as session:
            # Check DB & Disk emergency kill switch flag
            kill_active, disk_kill_active = await self._check_kill_switch_active(session)
            if kill_active:
                if not getattr(self, "_kill_switch_triggered", False):
                    self._kill_switch_triggered = True
                    logger.critical(
                        f"[PositionGuardian] Emergency kill switch is ACTIVE (disk={disk_kill_active})! Liquidating all positions."
                    )
                    if self.execution_service:
                        await self.execution_service.kill_switch("Database/disk emergency kill switch triggered")
                return {"checked": True, "action_taken": True, "kill_switch_active": True}
            else:
                self._kill_switch_triggered = False

            # Get open and orphan_pending_close positions
            all_active_positions = (
                (await session.execute(select(Position).where(Position.status.in_(["open", "orphan_pending_close"]))))
                .scalars()
                .all()
            )

            from monika.domain.market.instrument_identity import canonical_tick_symbol

            # Update in-memory state cache snapshot
            open_syms = {
                canonical_tick_symbol(p.symbol)
                for p in all_active_positions
                if getattr(p, "status", "") == "open" and getattr(p, "symbol", None)
            }
            orphan_syms = {
                canonical_tick_symbol(p.symbol)
                for p in all_active_positions
                if getattr(p, "status", "") == "orphan_pending_close" and getattr(p, "symbol", None)
            }
            self.state_cache.update_snapshot(
                open_symbols=open_syms,
                orphan_symbols=orphan_syms,
                kill_switch_active=kill_active,
                disk_kill_active=disk_kill_active,
            )

            if not all_active_positions:
                return {"checked": True, "action_taken": False, "positions_checked": 0}

            # Retry any emergency orphan positions
            for pos in all_active_positions:
                if pos.status == "orphan_pending_close" and pos.mt5_ticket:
                    logger.warning(f"Retrying close for orphan position {pos.symbol} ticket={pos.mt5_ticket}")
                    if self.execution_service:
                        res = await self.execution_service.close_position_by_ticket(
                            pos.mt5_ticket,
                            requested_by="position_guardian",
                            reason="Emergency orphan retry close",
                        )
                        if res and res.get("success"):
                            pos.status = "closed"
                            pos.closed_at = clock.now()
                            await session.commit()

            open_positions = [p for p in all_active_positions if p.status == "open"]

            # Orphan check: if one leg of a pair is closed, close the other
            paired_positions = [p for p in open_positions if p.pair_group_id]
            pair_groups = {}
            for p in paired_positions:
                pair_groups.setdefault(p.pair_group_id, []).append(p)

            for group_id, legs in pair_groups.items():
                if group_id and group_id.startswith("tranche_"):
                    await self._handle_tranche_scale_out(session, group_id, legs)
                    continue

                if len(legs) == 1:
                    # Only one leg open — other was closed (by SL/TP hit on MT5)
                    orphan = legs[0]
                    logger.warning(
                        f"Orphan paired leg detected: {orphan.symbol} ticket={orphan.mt5_ticket} [group={group_id[:8]}]"
                    )
                    await self._close_paired_orphan(session, orphan)

            # Get upcoming high-impact events
            upcoming_events = (
                (
                    await session.execute(
                        select(EconomicCalendar)
                        .where(EconomicCalendar.impact.in_(self.impact_levels))
                        .where(EconomicCalendar.event_time >= now - timedelta(minutes=5))
                        .where(EconomicCalendar.event_time <= warning_window)
                    )
                )
                .scalars()
                .all()
            )

            actions_taken = []

            # Fast-path Jev Threat Assessment for active positions (sub-100ms)
            for pos in open_positions:
                raw_ov = getattr(pos, "trailing_override_json", None)
                if isinstance(raw_ov, str) and raw_ov:
                    try:
                        import json as _json

                        ov = _json.loads(raw_ov)
                        if isinstance(ov, dict) and ov.get("mode") in (
                            "equity_sma5_d1",
                            "metals_m15_be65",
                            "metals_h4_ema20_trail",
                            "ai_r_ratchet",
                        ):
                            continue
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                try:
                    cur_px = None
                    if prefetched_positions:
                        for p_snap in prefetched_positions:
                            p_ticket = (
                                p_snap.get("ticket") if isinstance(p_snap, dict) else getattr(p_snap, "ticket", None)
                            )
                            if p_ticket == pos.mt5_ticket:
                                cur_px = (
                                    p_snap.get("price_current")
                                    if isinstance(p_snap, dict)
                                    else getattr(p_snap, "price_current", None)
                                )
                                break
                    if cur_px is None and self.execution_service is not None:
                        if hasattr(self.execution_service, "get_current_price"):
                            try:
                                tick = await self.execution_service.get_current_price(pos.symbol)
                                if tick and isinstance(tick, dict):
                                    cur_px = tick.get("bid") if pos.direction == "buy" else tick.get("ask")
                            except Exception:
                                logging.getLogger("monika.suppressed").debug("suppressed")
                        elif hasattr(self.execution_service, "mt5") and hasattr(
                            self.execution_service.mt5, "get_current_price"
                        ):
                            try:
                                tick = await self.execution_service.mt5.get_current_price(pos.symbol)
                                if tick and isinstance(tick, dict):
                                    cur_px = tick.get("bid") if pos.direction == "buy" else tick.get("ask")
                            except Exception:
                                logging.getLogger("monika.suppressed").debug("suppressed")
                    if cur_px is None:
                        try:
                            from monika.application.services.market_snapshot_service import MarketSnapshotService

                            snap = MarketSnapshotService.get_instance().get_snapshot(pos.symbol)
                            if snap is not None:
                                cur_px = snap.close
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")

                    threat = await self.evaluate_position_threat_with_jev(pos, current_price=cur_px)
                    if threat and (threat.get("sl_threat_level", 0) >= 3 or threat.get("adverse_momentum") is True):
                        logger.warning(
                            f"[PositionGuardian] Jev flagged elevated adverse threat on {pos.symbol} "
                            f"(ticket={pos.mt5_ticket}, threat_level={threat.get('sl_threat_level')})"
                        )
                        threat_policy = (
                            (getattr(self, "settings", None) or {})
                            .get("scheduler", {})
                            .get("position_guardian_threat_policy", "approval_then_tighten")
                        )
                        if threat_policy in ("approval_then_tighten", "auto_tighten_sl") and cur_px is not None:
                            await self._handle_threat_policy(pos, float(cur_px), str(threat_policy), actions_taken)
                except Exception as jev_threat_err:
                    logger.debug(f"[PositionGuardian] Jev position threat check skipped: {jev_threat_err}")

            if upcoming_events:
                import json as _json

                from monika.domain.market.currency_utils import get_symbol_currencies

                # Check which positions are exposed to upcoming events
                for pos in open_positions:
                    if pos.pair_group_id:
                        continue  # Paired positions managed by orphan check above

                    ov_cfg: dict[str, Any] = {}
                    raw_ov = getattr(pos, "trailing_override_json", None)
                    if isinstance(raw_ov, str) and raw_ov:
                        try:
                            parsed_ov = _json.loads(raw_ov)
                            if isinstance(parsed_ov, dict):
                                ov_cfg = parsed_ov
                        except Exception:
                            ov_cfg = {}

                    pos_currencies = get_symbol_currencies(pos.symbol)
                    for event in upcoming_events:
                        if ov_cfg.get("exempt_usd_news_close") and event.currency == "USD":
                            continue
                        if event.event_time is not None and event.currency in pos_currencies:
                            minutes_to_event = (event.event_time - now).total_seconds() / 60
                            action = await self._protect_position(session, pos, event, minutes_to_event)
                            if action:
                                actions_taken.append(action)
                            break  # One action per position

            return {
                "checked": True,
                "action_taken": len(actions_taken) > 0,
                "actions": actions_taken,
                "upcoming_events": [
                    {
                        "event": e.event_name,
                        "currency": e.currency,
                        "time": e.event_time.strftime("%H:%M UTC") if e.event_time else "?",
                    }
                    for e in upcoming_events
                ],
            }

    async def _close_paired_orphan(self, session: AsyncSession, orphan: Position):
        """Close the remaining leg of a stat-arb pair."""
        try:
            if self.execution_service and orphan.mt5_ticket:
                await self.execution_service.close_position_by_ticket(
                    orphan.mt5_ticket, requested_by="position_guardian", reason=f"Paired leg closed (orphan cleanup)"
                )
        except Exception as e:
            logger.error(f"Failed to close paired orphan {orphan.symbol}: {e}")

    async def _handle_tranche_scale_out(
        self,
        session: AsyncSession,
        group_id: str,
        open_legs: list[Position],
    ) -> None:
        """
        Manages scale-out lifecycle for multi-leg tranche orders:
        When Leg 1 hits TP and closes, automatically move Leg 2's Stop Loss
        to Breakeven (entry_price) to secure risk-free runner status,
        and enable trailing ATR protection.
        """
        if len(open_legs) != 1:
            # Either both still open (waiting for TP1), or both closed
            return

        runner_leg = open_legs[0]
        if not runner_leg.entry_price:
            return

        # Check if the other tranche leg is already closed
        closed_legs = (
            (
                await session.execute(
                    select(Position).where(Position.pair_group_id == group_id).where(Position.status == "closed")
                )
            )
            .scalars()
            .all()
        )

        if not closed_legs:
            return

        # Closed leg exists -> Leg 1 closed at TP. Move Leg 2 SL to Breakeven
        be_price = runner_leg.entry_price
        current_sl = runner_leg.sl
        is_buy = (runner_leg.direction or "").lower() == "buy"

        # Check if SL is already at or past breakeven
        is_at_be = False
        if current_sl is not None:
            if is_buy and current_sl >= be_price:
                is_at_be = True
            elif not is_buy and current_sl <= be_price:
                is_at_be = True

        if not is_at_be and self.execution_service and runner_leg.mt5_ticket:
            logger.info(
                f"[PositionGuardian] Tranche scale-out: Leg 1 closed for {runner_leg.symbol}. "
                f"Moving Leg 2 (ticket={runner_leg.mt5_ticket}) SL to Breakeven {be_price}."
            )
            ticket_lock = None
            if hasattr(self.execution_service, "get_ticket_lock"):
                try:
                    raw_lock = self.execution_service.get_ticket_lock(runner_leg.mt5_ticket)
                    if hasattr(raw_lock, "__aenter__") and hasattr(raw_lock, "__aexit__"):
                        ticket_lock = raw_lock
                    elif asyncio.iscoroutine(raw_lock):
                        raw_lock.close()
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            async with ticket_lock if ticket_lock is not None else asyncio.Lock():
                try:
                    res = await self.execution_service.modify_position_sl_tp(
                        ticket=runner_leg.mt5_ticket,
                        sl=be_price,
                        requested_by="position_guardian_tranche_scaleout",
                    )
                    if res and res.get("success"):
                        runner_leg.sl = be_price
                        session.add(
                            ActivityLog(
                                category="risk",
                                description=(
                                    f"PositionGuardian tranche scale-out: Leg 1 closed. "
                                    f"Leg 2 {runner_leg.symbol} (ticket={runner_leg.mt5_ticket}) SL moved to BE {be_price}."
                                ),
                                actor="position_guardian",
                            )
                        )
                        await session.commit()

                        try:
                            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                            await AgentNotifier().send_info(
                                f"[TARGET] <b>Tranche Scale-Out: Leg 1 Closed</b>\n"
                                f"Symbol: <b>{runner_leg.symbol}</b> | Ticket: <code>{runner_leg.mt5_ticket}</code>\n"
                                f"SL moved to Breakeven: <code>{be_price}</code>\n"
                                f"Leg 2 runner running risk-free with Trailing ATR active."
                            )
                        except Exception as notif_err:
                            logger.debug(f"Scale-out notification error: {notif_err}")
                except Exception as mod_err:
                    logger.error(f"[PositionGuardian] Failed to move Leg 2 to BE: {mod_err}")

    async def _protect_position(
        self,
        session: AsyncSession,
        position: Position,
        event: EconomicCalendar,
        minutes_to_event: float,
    ) -> dict:
        """Mengeksekusi tindakan proteksi pada posisi terkait."""

        msg = (
            f"[PERINGATAN] <b>News Alert — Open Position</b>\n\n"
            f"Position: {position.symbol} {position.direction.upper()} "
            f"{position.volume}L @ {position.entry_price}\n"
            f"SL: {position.sl} | TP: {position.tp}\n\n"
            f"Upcoming: <b>{event.event_name}</b> ({event.currency})\n"
            f"Time: {event.event_time.strftime('%H:%M UTC') if event.event_time else '?'} "
            f"(~{minutes_to_event:.0f} min)\n"
            f"Impact: {event.impact.upper()}\n\n"
        )

        event_key = (position.mt5_ticket or position.id, event.id or event.event_name)
        if event_key in self._alerted_position_events:
            return {
                "symbol": position.symbol,
                "ticket": position.mt5_ticket,
                "action": "already_acted",
                "event": event.event_name,
                "minutes_to_event": minutes_to_event,
            }
        if self.strategy == "close_before_news":
            msg += f"Action: <b>AUTO-CLOSING position before news.</b>"
            logger.warning(
                f"PositionGuardian: closing {position.symbol} ticket={position.mt5_ticket} before {event.event_name}"
            )
            if self.execution_service and position.mt5_ticket:
                try:
                    close_res = await self.execution_service.close_position_by_ticket(
                        position.mt5_ticket,
                        requested_by="position_guardian",
                        reason=f"Pre-news close: {event.event_name}",
                    )
                    if isinstance(close_res, dict) and close_res.get("success", False):
                        action_type = "closed"
                        if len(self._alerted_position_events) > 500:
                            for k in list(self._alerted_position_events)[: len(self._alerted_position_events) - 250]:
                                self._alerted_position_events.discard(k)
                        self._alerted_position_events.add(event_key)
                    else:
                        action_type = "close_failed"
                except Exception as e:
                    logger.error(f"Pre-news close failed: {e}")
                    action_type = "close_failed"
            else:
                action_type = "no_execution_service"
        else:  # alert_only
            if len(self._alerted_position_events) > 500:
                for k in list(self._alerted_position_events)[: len(self._alerted_position_events) - 250]:
                    self._alerted_position_events.discard(k)
            self._alerted_position_events.add(event_key)
            msg += (
                f"Action: <b>ALERT ONLY</b> — Manual action recommended.\nConsider closing or widening SL before news."
            )
            action_type = "alerted"

        try:
            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

            await AgentNotifier().send_warning(msg)
        except Exception as e:
            logger.warning(f"Position guardian alert failed: {e}")

        # Log to activity_log
        session.add(
            ActivityLog(
                category="risk",
                description=(
                    f"PositionGuardian: {action_type} {position.symbol} ticket={position.mt5_ticket} "
                    f"before {event.event_name} ({minutes_to_event:.0f}min)"
                ),
                actor="position_guardian",
            )
        )
        try:
            from monika.infrastructure.database.event_store import TradingEventStore

            await TradingEventStore.emit(
                session=session,
                event_type="position.protected",
                payload={
                    "symbol": position.symbol,
                    "ticket": position.mt5_ticket,
                    "action": action_type,
                    "event": event.event_name,
                    "minutes_to_event": minutes_to_event,
                },
                correlation_id=f"pos_{position.mt5_ticket or position.id}",
                actor="position_guardian",
            )
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        await session.commit()

        return {
            "symbol": position.symbol,
            "ticket": position.mt5_ticket,
            "action": action_type,
            "event": event.event_name,
            "minutes_to_event": minutes_to_event,
        }

    async def check_friday_close_protection(self) -> dict:
        """
        Executed between 20:00-21:30 UTC every Friday.
        Ensures all non-exempt positions trigger notifications or are automatically liquidated.

        Evaluates auto_close_friday_positions configuration: if True, positions at risk
        are automatically liquidated (rather than alert-only). Defaults to False for safety.
        """
        now = clock.now()
        weekday = now.weekday()
        hour = now.hour

        # Hanya aktif Jumat 20:00-21:30 UTC
        if not (weekday == 4 and 20 <= hour <= 21):
            return {"skipped": True}

        weekend_cfg = self.settings.get("trading", {}).get("weekend_management", {})
        # Baca setting strategy atau boolean legacy auto_close_friday_positions
        strategy = weekend_cfg.get("strategy", "alert_only")
        auto_close_enabled = weekend_cfg.get("auto_close_friday_positions", False) or (
            strategy in ("close_positions", "close_if_profitable")
        )

        from monika.core.config.settings import get_paper_trading_config

        current_is_paper = bool(get_paper_trading_config(self.settings).get("enabled", True))
        async with get_session() as session:
            open_positions = (
                (
                    await session.execute(
                        select(Position).where(Position.status == "open").where(Position.is_paper == current_is_paper)
                    )
                )
                .scalars()
                .all()
            )

            raw_exempted = weekend_cfg.get("exempted_symbols") or ["BTCUSD", "ETHUSD"]
            exempted = {s.upper() for s in raw_exempted}
            # 24/7 crypto assets trade continuously and are never subject to forex weekend gaps
            exempted.update({"BTCUSD", "ETHUSD", "SOLUSD", "LTCUSD"})
            min_int = now.minute if isinstance(getattr(now, "minute", None), int) else 0
            hhmm_now = f"{hour:02d}:{min_int:02d}"

            import json as _json

            at_risk = []
            for p in open_positions:
                p_is_paper = getattr(p, "is_paper", None)
                if isinstance(p_is_paper, bool) and p_is_paper != current_is_paper:
                    continue
                if (p.symbol or "").upper() in exempted:
                    continue
                raw_ov = getattr(p, "trailing_override_json", None)
                if isinstance(raw_ov, str) and raw_ov:
                    try:
                        ov = _json.loads(raw_ov)
                        if isinstance(ov, dict):
                            if ov.get("exempt_friday_close"):
                                continue
                            cutoff = ov.get("friday_close_utc")
                            if isinstance(cutoff, str) and cutoff and hhmm_now < cutoff:
                                continue
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                at_risk.append(p)

            if not at_risk:
                return {"positions_at_risk": 0}

            closed_count = 0
            close_errors = []

            if auto_close_enabled:
                # AUTO-CLOSE MODE: Tutup posisi at-risk sesuai strategi
                logger.warning(
                    f"[PositionGuardian] Friday auto-close AKTIF (strategi={strategy}): mengevaluasi {len(at_risk)} posisi "
                    f"sebelum weekend gap risk (21:00 UTC)."
                )
                for p in at_risk:
                    pnl_val = getattr(p, "unrealized_pnl", None)
                    pnl = float(pnl_val if pnl_val is not None else (getattr(p, "pnl", 0.0) or 0.0))
                    if strategy == "close_if_profitable" and pnl <= 0:
                        logger.info(
                            f"[PositionGuardian] Skipping {p.symbol} ticket={p.mt5_ticket} (Friday close_if_profitable: PnL={pnl:.2f} <= 0)"
                        )
                        continue
                    try:
                        if self.execution_service and p.mt5_ticket:
                            await self.execution_service.close_position_by_ticket(
                                p.mt5_ticket,
                                requested_by="position_guardian_friday",
                                reason=f"Friday auto-close ({strategy}): weekend gap protection",
                            )
                            closed_count += 1
                            logger.info(
                                f"[PositionGuardian] Closed {p.symbol} ticket={p.mt5_ticket} (Friday auto-close, pnl={pnl:.2f})"
                            )
                        else:
                            close_errors.append(f"{p.symbol}: no execution_service or ticket")
                    except Exception as e:
                        close_errors.append(f"{p.symbol}: {e}")
                        logger.error(f"[PositionGuardian] Friday auto-close failed for {p.symbol}: {e}")

                # Log ke ActivityLog
                session.add(
                    ActivityLog(
                        category="risk",
                        description=(
                            f"PositionGuardian Friday auto-close: "
                            f"closed={closed_count}, errors={len(close_errors)} "
                            f"symbols={[p.symbol for p in at_risk]}"
                        ),
                        actor="position_guardian",
                    )
                )
                await session.commit()

                # Notifikasi hasil
                lines = [f" <b>Friday Auto-Close Selesai</b>\n"]
                lines.append(f"Posisi ditutup: <b>{closed_count}/{len(at_risk)}</b>")
                if close_errors:
                    lines.append(f"\n[PERINGATAN] Gagal: {', '.join(close_errors[:3])}")
                lines.append("\nSemua posisi at-risk telah diamankan dari weekend gap.")

                try:
                    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                    await AgentNotifier().send_info("\n".join(lines))
                except Exception as e:
                    logger.error(f"Friday auto-close notification failed: {e}")

                return {
                    "positions_at_risk": len(at_risk),
                    "auto_closed": closed_count,
                    "close_errors": close_errors,
                }

            else:
                # ALERT-ONLY MODE (default): Kirim alert kritis
                lines = [" <b>CRITICAL: Market closing in <60 minutes</b>\n"]
                lines.append("Open positions at weekend gap risk:")
                for p in at_risk:
                    lines.append(f"• {p.symbol} {p.direction.upper()} {p.volume}L @ {p.entry_price} | SL:{p.sl}")
                lines.append(
                    f"\nAction required before 21:00 UTC Friday. "
                    f"Use /close <ticket> if needed.\n"
                    f"<i>Tip: Set weekend_management.auto_close_friday_positions: true "
                    f"in settings.yaml to auto-close next time.</i>"
                )

                try:
                    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                    await AgentNotifier().send_critical("\n".join(lines))
                except Exception as e:
                    logger.error(f"Friday close alert failed: {e}")

                return {"positions_alerted": len(at_risk)}

    async def on_tick(self, event: Any) -> None:
        """
        EventBus subscriber handler for TickPriceEvent.
        Provides sub-second event-driven position health and risk boundary surveillance.
        """
        if not self.enabled:
            return

        if self.recovery_event and not self.recovery_event.is_set():
            return

        symbol = getattr(event, "symbol", "")
        if not symbol:
            return

        from monika.domain.market.instrument_identity import canonical_tick_symbol, symbol_query_aliases

        sym_clean = canonical_tick_symbol(symbol)

        # Throttle checks per symbol to at most once per second to prevent DB pool thrashing
        if not hasattr(self, "_last_tick_check"):
            self._last_tick_check = {}
        evt_time = getattr(event, "timestamp", None) or clock.now()
        now_ts = evt_time.timestamp()
        if now_ts - self._last_tick_check.get(sym_clean, 0) < 1.0:
            return
        self._last_tick_check[sym_clean] = now_ts

        # Fast path 1: Check physical disk kill switch (0 DB sessions, instant fail-closed)
        from monika.core.paths import get_data_dir

        disk_kill_active = (get_data_dir() / "kill_switch.flag").exists()
        kill_active = disk_kill_active or (self.state_cache.is_fresh() and self.state_cache.kill_switch_active)
        if kill_active:
            if not getattr(self, "_kill_switch_triggered", False):
                self._kill_switch_triggered = True
                logger.critical(
                    f"[PositionGuardian][on_tick] Emergency kill switch ACTIVE (disk={disk_kill_active}) on tick {sym_clean}! Liquidating."
                )
                if self.execution_service:
                    await self.execution_service.kill_switch("Emergency kill switch triggered via tick surveillance")
            return
        elif self.state_cache.is_fresh() and not self.state_cache.kill_switch_active and not disk_kill_active:
            self._kill_switch_triggered = False

            # Fast path 2: If no orphan positions for this symbol in fresh cache, return immediately (0 DB sessions)
            if not self.state_cache.has_orphan_position(sym_clean):
                return

        from sqlalchemy import select

        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import Position

        if not self.state_cache.is_fresh():
            await self.state_cache.ensure_fresh(session_factory=get_session)
            if self.state_cache.is_fresh():
                if self.state_cache.kill_switch_active:
                    if not getattr(self, "_kill_switch_triggered", False):
                        self._kill_switch_triggered = True
                        logger.critical(
                            f"[PositionGuardian][on_tick] Emergency kill switch ACTIVE (disk={self.state_cache.disk_kill_active}) on tick {sym_clean}! Liquidating."
                        )
                        if self.execution_service:
                            await self.execution_service.kill_switch(
                                "Emergency kill switch triggered via tick surveillance"
                            )
                    return
                self._kill_switch_triggered = False
                if not self.state_cache.has_orphan_position(sym_clean):
                    return

        try:
            async with get_session() as session:
                # Fast check for DB and Disk emergency kill switch
                kill_active, disk_kill_active = await self._check_kill_switch_active(session)
                if kill_active:
                    if not getattr(self, "_kill_switch_triggered", False):
                        self._kill_switch_triggered = True
                        logger.critical(
                            f"[PositionGuardian][on_tick] Emergency kill switch ACTIVE (disk={disk_kill_active}) on tick {sym_clean}! Liquidating."
                        )
                        if self.execution_service:
                            await self.execution_service.kill_switch(
                                "Emergency kill switch triggered via tick surveillance"
                            )
                    return
                else:
                    self._kill_switch_triggered = False

                # Check if we have active positions for this symbol
                positions = (
                    (
                        await session.execute(
                            select(Position)
                            .where(Position.symbol.in_(symbol_query_aliases(symbol)))
                            .where(Position.status.in_(["open", "orphan_pending_close"]))
                        )
                    )
                    .scalars()
                    .all()
                )

                if not positions:
                    self.state_cache.mark_symbol_closed(sym_clean)
                    return

                # Retry orphan closes with bounded attempts and backoff
                if not hasattr(self, "_orphan_retries"):
                    self._orphan_retries = {}

                for pos in positions:
                    if pos.status == "orphan_pending_close" and pos.mt5_ticket:
                        ticket = pos.mt5_ticket
                        retries, last_attempt = self._orphan_retries.get(ticket, (0, 0.0))
                        if retries >= 3 or (now_ts - last_attempt < 5.0):
                            continue
                        if self.execution_service:
                            if len(self._orphan_retries) > 500:
                                excess = len(self._orphan_retries) - 250
                                for ok in list(self._orphan_retries.keys())[:excess]:
                                    self._orphan_retries.pop(ok, None)
                            self._orphan_retries[ticket] = (retries + 1, now_ts)
                            res = await self.execution_service.close_position_by_ticket(
                                pos.mt5_ticket,
                                requested_by="position_guardian_tick",
                                reason="Emergency orphan retry close on tick",
                            )
                            if res and res.get("success"):
                                pos.status = "closed"
                                pos.closed_at = clock.now()
                                self._orphan_retries.pop(ticket, None)
                                self.state_cache.mark_symbol_closed(sym_clean)
                                await session.commit()
        except Exception as e:
            logger.debug(f"[PositionGuardian] on_tick error for {sym_clean}: {e}")

    async def evaluate_position_threat_with_jev(self, position: Any, current_price: Optional[float] = None) -> dict:
        """
        Sub-100ms real-time position threat assessment via TypeSafe Jev System One.
        Evaluates adverse momentum and stop-loss vulnerability without generating text.
        """
        try:
            from monika.core.primitives.jev_primitives import build_position_guard_questions
            from monika.infrastructure.providers.llm_factory import get_client_for_task

            client = get_client_for_task("jev_position_guard", self.settings)
            if not hasattr(client, "classify_json"):
                return {}

            direction = (getattr(position, "direction", "") or "").lower()
            symbol = getattr(position, "symbol", "UNKNOWN")
            state = {
                "symbol": symbol,
                "direction": direction,
                "entry_price": getattr(position, "entry_price", None),
                "current_price": current_price,
                "sl": getattr(position, "sl", None),
                "tp": getattr(position, "tp", None),
                "volume": getattr(position, "volume", None),
            }
            questions = build_position_guard_questions(symbol, direction)
            res = await client.classify_json(prompt="", state=state, jev_questions=questions)
            return res or {}
        except Exception as e:
            logger.debug(f"[PositionGuardian] Jev position threat assessment bypassed: {e}")
            return {}

    async def _handle_threat_policy(
        self,
        position: Any,
        current_price: float,
        threat_policy: str,
        actions_taken: list[Any],
    ) -> None:
        """Apply defensive SL tightening per scheduler.position_guardian_threat_policy."""
        entry_px = float(getattr(position, "entry_price", 0.0) or 0.0)
        cur_sl = float(getattr(position, "sl", 0.0) or 0.0)
        is_buy = str(getattr(position, "direction", "")).lower() == "buy"
        if entry_px <= 0.0 or current_price <= 0.0:
            return
        # Only tighten defensively when position is in profit or SL is wider than breakeven
        can_tighten = (
            (current_price > entry_px and cur_sl < entry_px)
            if is_buy
            else (current_price < entry_px and (cur_sl <= 0.0 or cur_sl > entry_px))
        )
        if not can_tighten:
            return
        # PRD NFR-4: Deterministic capital protection routes through locked ExecutionService without blocking on HITL.
        if self.execution_service is not None and hasattr(self.execution_service, "modify_position_sl_tp"):
            try:
                res = await self.execution_service.modify_position_sl_tp(
                    position.mt5_ticket,
                    sl=entry_px,
                    tp=getattr(position, "tp", None),
                    requested_by="position_guardian_threat",
                )
                if isinstance(res, dict) and res.get("success"):
                    actions_taken.append({"symbol": position.symbol, "action": "defensive_sl_tighten", "sl": entry_px})
            except Exception as mod_err:
                logger.warning(f"[PositionGuardian] Defensive SL tighten failed for {position.symbol}: {mod_err}")
            return
        elif self.mt5 is not None and hasattr(self.mt5, "modify_position"):
            try:
                res = await self.mt5.modify_position(
                    position.mt5_ticket,
                    sl=entry_px,
                    tp=getattr(position, "tp", None),
                )
                if isinstance(res, dict) and res.get("success"):
                    actions_taken.append({"symbol": position.symbol, "action": "defensive_sl_tighten", "sl": entry_px})
            except Exception as mod_err:
                logger.warning(
                    f"[PositionGuardian] Defensive SL tighten via mt5 failed for {position.symbol}: {mod_err}"
                )
            return
        logger.warning(
            f"[PositionGuardian] ExecutionService missing or lacks modify_position_sl_tp; "
            f"failing closed for defensive SL tighten on {position.symbol} (ticket {position.mt5_ticket})."
        )
