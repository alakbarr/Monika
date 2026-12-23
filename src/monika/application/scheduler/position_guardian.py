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
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, AsyncContextManager, Optional

from monika.application.analysis.memory._outbox_enqueue_helper import enqueue_position_close_safe
from monika.application.scheduler._guardian_threat_friday import (
    check_friday_close_protection as _check_friday_close_protection_helper,
    evaluate_and_handle_threats as _evaluate_and_handle_threats_helper,
    evaluate_position_threat_with_decision_model as _evaluate_position_threat_with_decision_model_helper,
    handle_threat_policy as _handle_threat_policy_helper,
    on_tick as _on_tick_helper,
)
import monika.core.primitives.clock as clock
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort

logger = logging.getLogger("TradingAgent.PositionGuardian")
_EXPORTED_SEAMS = (datetime, timezone, ModelProviderGatewayPort)


def _trade_store() -> SchedulerTradeStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_trade_store", SchedulerTradeStorePort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerTradeStorePort."""
    return _trade_store().open_tx(read_only=read_only)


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
        self._alerted_position_events_ts: dict[tuple[Any, Any], float] = {}
        self._alerted_events_ttl_seconds: float = 86400.0
        self._alerted_events_loaded: bool = False
        self._orphan_retries: dict[int, tuple[int, float]] = {}
        self._kill_switch_triggered: bool = False

    def _prune_alerted_events(self, now_ts: float) -> None:
        cutoff = now_ts - self._alerted_events_ttl_seconds
        expired = [k for k, ts in self._alerted_position_events_ts.items() if ts < cutoff]
        for k in expired:
            self._alerted_position_events_ts.pop(k, None)
            self._alerted_position_events.discard(k)

    async def _hydrate_alerted_events(self) -> None:
        if self._alerted_events_loaded:
            return
        self._alerted_events_loaded = True
        try:
            from monika.core.container import resolve_port
            from monika.core.serialization import fast_json
            from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

            rt_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
            raw = await rt_store.get_system_config_value("position_guardian_alerted_events")
            if not raw:
                return
            payload = fast_json.loads(raw)
            if not isinstance(payload, list):
                return
            now_ts = clock.now().timestamp()
            cutoff = now_ts - self._alerted_events_ttl_seconds
            for entry in payload:
                if isinstance(entry, list) and len(entry) == 3:
                    ts = float(entry[2])
                    if ts >= cutoff:
                        key = (entry[0], entry[1])
                        self._alerted_position_events_ts[key] = ts
                        self._alerted_position_events.add(key)
        except Exception as exc:
            logger.debug("PositionGuardian alerted events hydrate skipped: %s", exc)

    async def _record_alerted_event(self, event_key: tuple[Any, Any]) -> None:
        now_ts = clock.now().timestamp()
        self._prune_alerted_events(now_ts)
        if len(self._alerted_position_events) > 500:
            for k in list(self._alerted_position_events)[: len(self._alerted_position_events) - 250]:
                self._alerted_position_events.discard(k)
                self._alerted_position_events_ts.pop(k, None)
        self._alerted_position_events.add(event_key)
        self._alerted_position_events_ts[event_key] = now_ts
        try:
            from monika.core.container import resolve_port
            from monika.core.serialization import fast_json
            from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

            rt_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
            serialized = [[k[0], k[1], ts] for k, ts in self._alerted_position_events_ts.items()]
            await rt_store.upsert_system_config(
                key="position_guardian_alerted_events",
                value=fast_json.dumps(serialized),
                commit_label="position_guardian_alerted_events",
            )
        except Exception as exc:
            logger.debug("PositionGuardian alerted events persist skipped: %s", exc)

    async def _check_kill_switch_active(self, session: Any) -> tuple[bool, bool]:
        """
        Atomically inspect whether emergency kill switch is active in DB or disk.

        Returns:
            (kill_active, disk_kill_active)
        """
        from monika.core.paths import get_data_dir

        disk_flag = get_data_dir() / "kill_switch.flag"
        disk_kill_active = disk_flag.exists()

        vals = await _trade_store().list_kill_switch_values(tx=session)
        db_kill_active = any(str(v).lower() in ("true", "1", "yes") for v in vals)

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
            store = _trade_store()
            gen_before = getattr(self.state_cache, "generation", None)
            all_active_positions: list[Any] = await store.list_positions_by_status(
                statuses=["open", "orphan_pending_close"],
                tx=session,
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
            if gen_before is not None:
                self.state_cache.update_snapshot(
                    open_symbols=open_syms,
                    orphan_symbols=orphan_syms,
                    kill_switch_active=kill_active,
                    disk_kill_active=disk_kill_active,
                    expected_generation=gen_before,
                )
            else:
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
                            await enqueue_position_close_safe(
                                pos, "position_guardian_orphan", "orphan_retry", tx=session
                            )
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
            upcoming_events: list[Any] = await store.list_upcoming_calendar_events(
                impacts=self.impact_levels,
                window_start=now - timedelta(minutes=5),
                window_end=warning_window,
                tx=session,
            )

            actions_taken = []

            # Fast-path Decision Model Threat Assessment for active positions (batched when >= 2 positions)
            _strategy_managed_ids = frozenset(
                {
                    "connors_rsi2_equity",
                    "equity_intraday_gap_fade",
                    "equity_gap_fade_bear_short",
                    "fx_yield_carry_jpy",
                    "crypto_asymmetric_trend",
                    "index_ibs_pullback",
                    "cta_d1_trend",
                    "asia_brk_metals",
                    "metals_donchian_trend",
                    "crypto_donchian_h4",
                    "london_gold_breakout",
                    "macro_regime_council",
                }
            )
            eligible_pairs: list[tuple[Any, Optional[float]]] = []
            for pos in open_positions:
                if getattr(pos, "source_strategy_id", None) in _strategy_managed_ids:
                    continue
                raw_ov = getattr(pos, "trailing_override_json", None)
                if isinstance(raw_ov, str) and raw_ov:
                    try:
                        import json as _json

                        ov = _json.loads(raw_ov)
                        if isinstance(ov, dict) and ov.get("mode") in (
                            "equity_sma5_d1",
                            "equity_intraday_eod",
                            "d1_atr_trail",
                            "metals_m15_be65",
                            "metals_h4_ema20_trail",
                            "ai_r_ratchet",
                            "macro_council_fixed_horizon",
                        ):
                            continue
                    except Exception as exc:
                        logger.debug("PositionGuardian macro-horizon override check skipped: %s", exc)
                cur_px = None
                if prefetched_positions:
                    for p_snap in prefetched_positions:
                        p_ticket = p_snap.get("ticket") if isinstance(p_snap, dict) else getattr(p_snap, "ticket", None)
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
                        except Exception as exc:
                            logger.debug("PositionGuardian live quote lookup skipped for %s: %s", pos.symbol, exc)
                    elif hasattr(self.execution_service, "mt5") and hasattr(
                        self.execution_service.mt5, "get_current_price"
                    ):
                        try:
                            tick = await self.execution_service.mt5.get_current_price(pos.symbol)
                            if tick and isinstance(tick, dict):
                                cur_px = tick.get("bid") if pos.direction == "buy" else tick.get("ask")
                        except Exception as exc:
                            logger.debug("PositionGuardian MT5 quote lookup skipped for %s: %s", pos.symbol, exc)
                if cur_px is None:
                    try:
                        from monika.application.services.market_snapshot_service import MarketSnapshotService

                        snap = MarketSnapshotService.get_instance().get_snapshot(pos.symbol)
                        if snap is not None:
                            cur_px = snap.close
                    except Exception as exc:
                        logger.debug("PositionGuardian snapshot price lookup skipped for %s: %s", pos.symbol, exc)
                eligible_pairs.append((pos, cur_px))

            if eligible_pairs:
                try:
                    await _evaluate_and_handle_threats_helper(self, eligible_pairs, actions_taken)
                except Exception as decision_threat_err:
                    logger.debug(
                        f"[PositionGuardian] Decision Model position threat check skipped: {decision_threat_err}"
                    )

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

                    if ov_cfg.get("exempt_news_close"):
                        continue

                    pos_currencies = get_symbol_currencies(pos.symbol)
                    for event in upcoming_events:
                        if ov_cfg.get("exempt_usd_news_close") and event.currency == "USD":
                            continue
                        if event.event_time is not None and event.currency in pos_currencies:
                            minutes_to_event = (event.event_time - now).total_seconds() / 60
                            action = await self._protect_position(session, pos, event, minutes_to_event)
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

    async def _close_paired_orphan(self, session: Any, orphan: Any):
        """Close the remaining leg of a stat-arb pair."""
        try:
            if self.execution_service and orphan.mt5_ticket:
                res = await self.execution_service.close_position_by_ticket(
                    orphan.mt5_ticket, requested_by="position_guardian", reason=f"Paired leg closed (orphan cleanup)"
                )
                if isinstance(res, dict) and res.get("success"):
                    await enqueue_position_close_safe(orphan, "position_guardian_paired", "paired_orphan", tx=session)
        except Exception as e:
            logger.error(f"Failed to close paired orphan {orphan.symbol}: {e}")

    async def _handle_tranche_scale_out(
        self,
        session: Any,
        group_id: str,
        open_legs: list[Any],
    ) -> None:
        """
        Manages scale-out lifecycle for multi-leg tranche orders:
        When Leg 1 hits TP and closes, automatically move Leg 2's Stop Loss
        to Breakeven (entry_price) to secure risk-free runner status,
        and enable trailing ATR protection.
        """
        if len(open_legs) != 1:
            return

        runner_leg = open_legs[0]
        if not runner_leg.entry_price:
            return

        store = _trade_store()
        closed_legs = await store.list_positions_by_status(
            statuses=["closed"],
            pair_group_id=group_id,
            tx=session,
        )

        if not closed_legs:
            return

        be_price = runner_leg.entry_price
        current_sl = runner_leg.sl
        is_buy = (runner_leg.direction or "").lower() == "buy"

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
            from monika.application.execution.service._ticket_lock_bridge import acquire_ticket_lock

            async with acquire_ticket_lock(
                self.execution_service,
                int(runner_leg.mt5_ticket),
                is_paper=bool(getattr(runner_leg, "is_paper", False)),
            ):
                try:
                    res = await self.execution_service.modify_position_sl_tp(
                        ticket=runner_leg.mt5_ticket,
                        sl=be_price,
                        requested_by="position_guardian_tranche_scaleout",
                    )
                    if res and res.get("success"):
                        runner_leg.sl = be_price
                        await store.log_activity(
                            category="risk",
                            description=(
                                f"PositionGuardian tranche scale-out: Leg 1 closed. "
                                f"Leg 2 {runner_leg.symbol} (ticket={runner_leg.mt5_ticket}) SL moved to BE {be_price}."
                            ),
                            actor="position_guardian",
                            tx=session,
                            commit=True,
                        )

                        try:
                            from monika.core.container import resolve_port

                            await resolve_port("notification_port", NotificationPort).send_info(
                                "<b>● TRANCHE SCALE-OUT · LEG 1 CLOSED</b>\n"
                                f"Symbol: <b>{runner_leg.symbol}</b> · Ticket: <code>{runner_leg.mt5_ticket}</code>\n"
                                f"SL moved to Breakeven: <code>{be_price}</code>\n"
                                "Leg 2 runner active risk-free with ATR trailing enabled."
                            )
                        except Exception as notif_err:
                            logger.debug(f"Scale-out notification error: {notif_err}")
                except Exception as mod_err:
                    logger.error(f"[PositionGuardian] Failed to move Leg 2 to BE: {mod_err}")

    async def _protect_position(
        self,
        session: Any,
        position: Any,
        event: Any,
        minutes_to_event: float,
    ) -> dict:
        """Mengeksekusi tindakan proteksi pada posisi terkait."""
        msg = (
            "<b>▲ NEWS ALERT · OPEN POSITION</b>\n\n"
            f"Position: {position.symbol} {position.direction.upper()} "
            f"{position.volume}L @ {position.entry_price}\n"
            f"SL: {position.sl} · TP: {position.tp}\n\n"
            f"Upcoming: <b>{event.event_name}</b> ({event.currency})\n"
            f"Time: {event.event_time.strftime('%H:%M UTC') if event.event_time else '?'} "
            f"(~{minutes_to_event:.0f} min)\n"
            f"Impact: {event.impact.upper()}\n\n"
        )

        await self._hydrate_alerted_events()
        self._prune_alerted_events(clock.now().timestamp())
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
                        await enqueue_position_close_safe(
                            position, "position_guardian_news", f"pre_news:{event.event_name}", tx=session
                        )
                        await self._record_alerted_event(event_key)
                    else:
                        action_type = "close_failed"
                except Exception as e:
                    logger.error(f"Pre-news close failed: {e}")
                    action_type = "close_failed"
            else:
                action_type = "no_execution_service"
        else:  # alert_only
            await self._record_alerted_event(event_key)
            msg += (
                f"Action: <b>ALERT ONLY</b> — Manual action recommended.\nConsider closing or widening SL before news."
            )
            action_type = "alerted"

        try:
            from monika.core.container import resolve_port

            await resolve_port("notification_port", NotificationPort).send_warning(msg)
        except Exception as e:
            logger.warning(f"Position guardian alert failed: {e}")

        store = _trade_store()
        await store.log_activity(
            category="risk",
            description=(
                f"PositionGuardian: {action_type} {position.symbol} ticket={position.mt5_ticket} "
                f"before {event.event_name} ({minutes_to_event:.0f}min)"
            ),
            actor="position_guardian",
            tx=session,
            commit=False,
        )
        try:
            await store.emit_trading_event(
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
                tx=session,
            )
        except Exception as exc:
            logger.debug("PositionGuardian audit persistence skipped: %s", exc)
        await session.commit()

        return {
            "symbol": position.symbol,
            "ticket": position.mt5_ticket,
            "action": action_type,
            "event": event.event_name,
            "minutes_to_event": minutes_to_event,
        }

    async def check_friday_close_protection(self) -> dict:
        """Executed between 20:00-21:30 UTC every Friday."""
        return await _check_friday_close_protection_helper(self)

    async def on_tick(self, event: Any) -> None:
        """EventBus subscriber handler for TickPriceEvent."""
        await _on_tick_helper(self, event)

    async def evaluate_position_threat_with_decision_model(
        self, position: Any, current_price: Optional[float] = None
    ) -> dict:
        """Sub-100ms real-time position threat assessment via Decision Model."""
        return await _evaluate_position_threat_with_decision_model_helper(self, position, current_price=current_price)

    async def _handle_threat_policy(
        self,
        position: Any,
        current_price: float,
        threat_policy: str,
        actions_taken: list[Any],
    ) -> None:
        """Apply defensive SL tightening per scheduler.position_guardian_threat_policy."""
        await _handle_threat_policy_helper(self, position, current_price, threat_policy, actions_taken)
