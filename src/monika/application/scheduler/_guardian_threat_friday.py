# ==============================================================================
# File: scheduler/_guardian_threat_friday.py
# ==============================================================================

"""Friday weekend gap protection, sub-second tick surveillance, and Jev threat policy helpers for PositionGuardian."""

import asyncio
import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


async def check_friday_close_protection(guardian: Any) -> dict:
    """
    Executed between 20:00-21:30 UTC every Friday.
    Ensures all non-exempt positions trigger notifications or are automatically liquidated.
    """
    from monika.application.scheduler import position_guardian as _pg

    now = _pg.clock.now()
    weekday = now.weekday()
    hour = now.hour

    if not (weekday == 4 and 20 <= hour <= 21):
        return {"skipped": True}

    weekend_cfg = guardian.settings.get("trading", {}).get("weekend_management", {})
    strategy = weekend_cfg.get("strategy", "alert_only")
    auto_close_enabled = weekend_cfg.get("auto_close_friday_positions", False) or (
        strategy in ("close_positions", "close_if_profitable")
    )

    from monika.core.config.settings import get_paper_trading_config

    current_is_paper = bool(get_paper_trading_config(guardian.settings).get("enabled", True))
    store = _pg._trade_store()
    async with _pg.get_session() as session:
        # Unconditional live protection: when paper_trading.enabled is True, still load ALL open
        # positions (both paper AND any remaining live is_paper=False positions).
        if current_is_paper:
            open_positions: list[Any] = await store.list_positions_by_status(
                statuses=["open"],
                tx=session,
            )
        else:
            open_positions = await store.list_positions_by_status(
                statuses=["open"],
                is_paper=False,
                tx=session,
            )

        raw_exempted = weekend_cfg.get("exempted_symbols") or ["BTCUSD", "ETHUSD"]
        exempted = {s.upper() for s in raw_exempted}
        exempted.update({"BTCUSD", "ETHUSD", "SOLUSD", "LTCUSD"})
        min_int = now.minute if isinstance(getattr(now, "minute", None), int) else 0
        hhmm_now = f"{hour:02d}:{min_int:02d}"

        at_risk = []
        for p in open_positions:
            p_is_paper = getattr(p, "is_paper", None)
            if not current_is_paper and isinstance(p_is_paper, bool) and p_is_paper:
                continue
            if (p.symbol or "").upper() in exempted:
                continue
            raw_ov = getattr(p, "trailing_override_json", None)
            if isinstance(raw_ov, str) and raw_ov:
                try:
                    ov = json.loads(raw_ov)
                    if isinstance(ov, dict):
                        if ov.get("exempt_friday_close"):
                            continue
                        cutoff = ov.get("friday_close_utc")
                        if isinstance(cutoff, str) and cutoff and hhmm_now < cutoff:
                            continue
                except Exception as exc:
                    logger.debug("Friday close override cutoff check skipped: %s", exc)
            at_risk.append(p)

        if not at_risk:
            return {"positions_at_risk": 0}

        closed_count = 0
        close_errors = []

        if auto_close_enabled:
            _pg.logger.warning(
                f"[PositionGuardian] Friday auto-close AKTIF (strategi={strategy}): mengevaluasi {len(at_risk)} posisi "
                f"sebelum weekend gap risk (21:00 UTC)."
            )
            for p in at_risk:
                pnl_val = getattr(p, "unrealized_pnl", None)
                pnl = float(pnl_val if pnl_val is not None else (getattr(p, "pnl", 0.0) or 0.0))
                if strategy == "close_if_profitable" and pnl <= 0:
                    _pg.logger.info(
                        f"[PositionGuardian] Skipping {p.symbol} ticket={p.mt5_ticket} (Friday close_if_profitable: PnL={pnl:.2f} <= 0)"
                    )
                    continue
                try:
                    if guardian.execution_service and p.mt5_ticket:
                        await guardian.execution_service.close_position_by_ticket(
                            p.mt5_ticket,
                            requested_by="position_guardian_friday",
                            reason=f"Friday auto-close ({strategy}): weekend gap protection",
                        )
                        closed_count += 1
                        _pg.logger.info(
                            f"[PositionGuardian] Closed {p.symbol} ticket={p.mt5_ticket} (Friday auto-close, pnl={pnl:.2f})"
                        )
                    else:
                        close_errors.append(f"{p.symbol}: no execution_service or ticket")
                except Exception as e:
                    close_errors.append(f"{p.symbol}: {e}")
                    _pg.logger.error(f"[PositionGuardian] Friday auto-close failed for {p.symbol}: {e}")

            await store.log_activity(
                category="risk",
                description=(
                    f"PositionGuardian Friday auto-close: "
                    f"closed={closed_count}, errors={len(close_errors)} "
                    f"symbols={[p.symbol for p in at_risk]}"
                ),
                actor="position_guardian",
                tx=session,
                commit=True,
            )

            lines = [" <b>Friday Auto-Close Selesai</b>\n"]
            lines.append(f"Posisi ditutup: <b>{closed_count}/{len(at_risk)}</b>")
            if close_errors:
                lines.append(f"\n[PERINGATAN] Gagal: {', '.join(close_errors[:3])}")
            lines.append("\nSemua posisi at-risk telah diamankan dari weekend gap.")

            try:
                from monika.core.container import resolve_port

                await resolve_port("notification_port", _pg.NotificationPort).send_info("\n".join(lines))
            except Exception as e:
                _pg.logger.error(f"Friday auto-close notification failed: {e}")

            return {
                "positions_at_risk": len(at_risk),
                "auto_closed": closed_count,
                "close_errors": close_errors,
            }

        lines = [" <b>CRITICAL: Market closing in <60 minutes</b>\n"]
        lines.append("Open positions at weekend gap risk:")
        for p in at_risk:
            lines.append(f"• {p.symbol} {p.direction.upper()} {p.volume}L @ {p.entry_price} | SL:{p.sl}")
        lines.append(
            "\nAction required before 21:00 UTC Friday. "
            "Use /close <ticket> if needed.\n"
            "<i>Tip: Set weekend_management.auto_close_friday_positions: true "
            "in settings.yaml to auto-close next time.</i>"
        )

        try:
            from monika.core.container import resolve_port

            await resolve_port("notification_port", _pg.NotificationPort).send_critical("\n".join(lines))
        except Exception as e:
            _pg.logger.error(f"Friday close alert failed: {e}")

        return {"positions_alerted": len(at_risk)}


async def on_tick(guardian: Any, event: Any) -> None:
    """EventBus subscriber handler for TickPriceEvent."""
    from monika.application.scheduler import position_guardian as _pg

    if not guardian.enabled:
        return

    if guardian.recovery_event and not guardian.recovery_event.is_set():
        return

    symbol = getattr(event, "symbol", "")
    if not symbol:
        return

    from monika.domain.market.instrument_identity import canonical_tick_symbol, symbol_query_aliases

    sym_clean = canonical_tick_symbol(symbol)

    if not hasattr(guardian, "_last_tick_check"):
        guardian._last_tick_check = {}
    evt_time = getattr(event, "timestamp", None) or _pg.clock.now()
    now_ts = evt_time.timestamp()
    if now_ts - guardian._last_tick_check.get(sym_clean, 0) < 1.0:
        return
    guardian._last_tick_check[sym_clean] = now_ts

    from monika.core.paths import get_data_dir

    disk_kill_active = (get_data_dir() / "kill_switch.flag").exists()
    kill_active = disk_kill_active or (guardian.state_cache.is_fresh() and guardian.state_cache.kill_switch_active)
    if kill_active:
        if not getattr(guardian, "_kill_switch_triggered", False):
            guardian._kill_switch_triggered = True
            _pg.logger.critical(
                f"[PositionGuardian][on_tick] Emergency kill switch ACTIVE (disk={disk_kill_active}) on tick {sym_clean}! Liquidating."
            )
            if guardian.execution_service:
                await guardian.execution_service.kill_switch("Emergency kill switch triggered via tick surveillance")
        return
    elif guardian.state_cache.is_fresh() and not guardian.state_cache.kill_switch_active and not disk_kill_active:
        guardian._kill_switch_triggered = False

        if not guardian.state_cache.has_orphan_position(sym_clean):
            return

    if not guardian.state_cache.is_fresh():
        await guardian.state_cache.ensure_fresh(session_factory=_pg.get_session)
        if guardian.state_cache.is_fresh():
            if guardian.state_cache.kill_switch_active:
                if not getattr(guardian, "_kill_switch_triggered", False):
                    guardian._kill_switch_triggered = True
                    _pg.logger.critical(
                        f"[PositionGuardian][on_tick] Emergency kill switch ACTIVE (disk={guardian.state_cache.disk_kill_active}) on tick {sym_clean}! Liquidating."
                    )
                    if guardian.execution_service:
                        await guardian.execution_service.kill_switch(
                            "Emergency kill switch triggered via tick surveillance"
                        )
                return
            guardian._kill_switch_triggered = False
            if not guardian.state_cache.has_orphan_position(sym_clean):
                return

    try:
        async with _pg.get_session() as session:
            kill_active, disk_kill_active = await guardian._check_kill_switch_active(session)
            if kill_active:
                if not getattr(guardian, "_kill_switch_triggered", False):
                    guardian._kill_switch_triggered = True
                    _pg.logger.critical(
                        f"[PositionGuardian][on_tick] Emergency kill switch ACTIVE (disk={disk_kill_active}) on tick {sym_clean}! Liquidating."
                    )
                    if guardian.execution_service:
                        await guardian.execution_service.kill_switch(
                            "Emergency kill switch triggered via tick surveillance"
                        )
                return
            else:
                guardian._kill_switch_triggered = False

            positions: list[Any] = await _pg._trade_store().list_positions_by_status(
                statuses=["open", "orphan_pending_close"],
                symbols=symbol_query_aliases(symbol),
                tx=session,
            )

            if not positions:
                guardian.state_cache.mark_symbol_closed(sym_clean)
                return

            if not hasattr(guardian, "_orphan_retries"):
                guardian._orphan_retries = {}

            for pos in positions:
                if pos.status == "orphan_pending_close" and pos.mt5_ticket:
                    ticket = pos.mt5_ticket
                    retries, last_attempt = guardian._orphan_retries.get(ticket, (0, 0.0))
                    if retries >= 3 or (now_ts - last_attempt < 5.0):
                        continue
                    if guardian.execution_service:
                        if len(guardian._orphan_retries) > 500:
                            excess = len(guardian._orphan_retries) - 250
                            for ok in list(guardian._orphan_retries.keys())[:excess]:
                                guardian._orphan_retries.pop(ok, None)
                        guardian._orphan_retries[ticket] = (retries + 1, now_ts)
                        res = await guardian.execution_service.close_position_by_ticket(
                            pos.mt5_ticket,
                            requested_by="position_guardian_tick",
                            reason="Emergency orphan retry close on tick",
                        )
                        if res and res.get("success"):
                            pos.status = "closed"
                            pos.closed_at = _pg.clock.now()
                            guardian._orphan_retries.pop(ticket, None)
                            guardian.state_cache.mark_symbol_closed(sym_clean)
                            await session.commit()
    except Exception as e:
        _pg.logger.debug(f"[PositionGuardian] on_tick error for {sym_clean}: {e}")


def _normalize_threat_dict(res: Any) -> dict:
    from monika.core.primitives.decision_primitives import parse_noul_bool

    if not isinstance(res, dict) or not res:
        return {}
    normalized = dict(res)
    if "adverse_momentum" in normalized:
        normalized["adverse_momentum"] = parse_noul_bool(normalized["adverse_momentum"], default=True)
    if "should_tighten_stop" in normalized:
        normalized["should_tighten_stop"] = parse_noul_bool(normalized["should_tighten_stop"], default=False)
    return normalized


async def evaluate_position_threat_with_decision_model(
    guardian: Any,
    position: Any,
    current_price: Optional[float] = None,
) -> dict:
    """Sub-100ms real-time position threat assessment via Decision Model."""
    from monika.application.scheduler import position_guardian as _pg

    try:
        from monika.core.container import resolve_port
        from monika.application.scheduler._decision_context_builders import build_position_derived_metrics
        from monika.core.primitives.decision_primitives import build_position_guard_questions

        client: Any = resolve_port("model_provider_port", _pg.ModelProviderGatewayPort).resolve_client_for_role(
            "decision_position_guard", guardian.settings
        )
        if not hasattr(client, "classify_json"):
            return {}

        direction = (getattr(position, "direction", "") or "").lower()
        symbol = getattr(position, "symbol", "UNKNOWN")
        state = build_position_derived_metrics(position, current_price=current_price)
        state["volume"] = getattr(position, "volume", None)
        questions = build_position_guard_questions(symbol, direction)
        async with asyncio.timeout(10.0):
            res = await client.classify_json(
                prompt="",
                state=state,
                decision_questions=questions,
                task_role="decision_position_guard",
            )
        return _normalize_threat_dict(res)
    except Exception as e:
        _pg.logger.debug(f"[PositionGuardian] Decision Model position threat assessment bypassed: {e}")
        return {}


async def evaluate_positions_threat_batch(
    guardian: Any,
    pos_price_pairs: list[tuple[Any, Optional[float]]],
) -> list[dict]:
    """Evaluate all open positions in a single batched Decision Model forward pass."""
    if not pos_price_pairs:
        return []
    from monika.application.scheduler import position_guardian as _pg

    try:
        from monika.core.container import resolve_port
        from monika.application.scheduler._decision_context_builders import build_position_derived_metrics
        from monika.core.primitives._decision_batch import run_batched_decision_items
        from monika.core.primitives.decision_primitives import build_position_guard_questions

        client: Any = resolve_port("model_provider_port", _pg.ModelProviderGatewayPort).resolve_client_for_role(
            "decision_position_guard", guardian.settings
        )
        if not callable(getattr(client, "classify_json", None)):
            return [{} for _ in pos_price_pairs]

        def _build_q(_idx: int, pair: tuple[Any, Optional[float]]) -> dict[str, Any]:
            pos_obj, _ = pair
            return build_position_guard_questions(
                getattr(pos_obj, "symbol", "UNKNOWN"),
                (getattr(pos_obj, "direction", "") or "").lower(),
            )

        def _build_state(chunk_pairs: Any) -> dict[str, Any]:
            rows = []
            for idx, (pos_obj, px) in enumerate(chunk_pairs, start=1):
                st = build_position_derived_metrics(pos_obj, current_price=px)
                st["item_index"] = idx
                st["volume"] = getattr(pos_obj, "volume", None)
                rows.append(st)
            return {"open_positions": rows}

        batch_res = await run_batched_decision_items(
            items=pos_price_pairs,
            client=client,
            build_item_questions=_build_q,
            build_batch_state=_build_state,
            task_role="decision_position_guard",
            chunk_size=12,
            timeout_seconds=12.0,
        )
        return [_normalize_threat_dict(raw) for raw in batch_res.items]
    except Exception as e:
        _pg.logger.debug(f"[PositionGuardian] Batched position threat assessment bypassed: {e}")
        return [{} for _ in pos_price_pairs]


async def evaluate_and_handle_threats(
    guardian: Any,
    eligible_pairs: list[tuple[Any, Any]],
    actions_taken: list[Any],
) -> None:
    """Evaluate Decision Model adverse threat signals (including should_tighten_stop) and apply policy."""
    from monika.application.scheduler import position_guardian as _pg
    from monika.core.primitives.decision_primitives import extract_binary_prob, parse_noul_bool

    has_pos_override = "evaluate_position_threat_with_decision_model" in getattr(guardian, "__dict__", {})
    if len(eligible_pairs) > 1 and not has_pos_override:
        threats = await evaluate_positions_threat_batch(guardian, eligible_pairs)
    else:
        threats = [
            await guardian.evaluate_position_threat_with_decision_model(pos, current_price=cur_px)
            for pos, cur_px in eligible_pairs
        ]
    threat_policy = (
        (getattr(guardian, "settings", None) or {})
        .get("scheduler", {})
        .get("position_guardian_threat_policy", "approval_then_tighten")
    )
    for (pos, cur_px), threat in zip(eligible_pairs, threats):
        if not threat:
            continue
        p_adv = extract_binary_prob(threat, "adverse_momentum")
        p_tighten = extract_binary_prob(threat, "should_tighten_stop")
        lvl = float(threat.get("sl_threat_level") or 0)
        flagged = (
            lvl >= 3.0
            or (lvl >= 2.2 and p_adv is not None and p_adv >= 0.55)
            or (p_adv is not None and p_adv >= 0.65)
            or parse_noul_bool(threat.get("adverse_momentum"), default=False)
            or (p_tighten is not None and p_tighten >= 0.70)
            or parse_noul_bool(threat.get("should_tighten_stop"), default=False)
        )
        if flagged:
            _pg.logger.warning(
                f"[PositionGuardian] Decision Model flagged elevated adverse threat on {pos.symbol} "
                f"(ticket={pos.mt5_ticket}, threat_level={threat.get('sl_threat_level')})"
            )
            if threat_policy in ("approval_then_tighten", "auto_tighten_sl") and cur_px is not None:
                await guardian._handle_threat_policy(pos, float(cur_px), str(threat_policy), actions_taken)


async def handle_threat_policy(
    guardian: Any,
    position: Any,
    current_price: float,
    threat_policy: str,
    actions_taken: list[Any],
) -> None:
    """Apply defensive SL tightening per scheduler.position_guardian_threat_policy."""
    from monika.application.scheduler import position_guardian as _pg
    from monika.domain.risk.position_sizing import get_instrument_spec

    _ = threat_policy
    entry_px = float(getattr(position, "entry_price", 0.0) or 0.0)
    cur_sl = float(getattr(position, "sl", 0.0) or 0.0)
    is_buy = str(getattr(position, "direction", "")).lower() == "buy"
    if entry_px <= 0.0 or current_price <= 0.0:
        return
    can_tighten = (
        (current_price > entry_px and cur_sl < entry_px)
        if is_buy
        else (current_price < entry_px and (cur_sl <= 0.0 or cur_sl > entry_px))
    )
    if not can_tighten:
        return
    mt5_client = getattr(guardian, "mt5", None) or getattr(getattr(guardian, "execution_service", None), "mt5", None)
    spec = get_instrument_spec(str(getattr(position, "symbol", "") or ""), mt5_client=mt5_client)
    if spec is not None:
        min_stop_dist = max(0.0, float(spec.stops_level_pips)) * float(spec.pip_size)
        if min_stop_dist > 0.0 and abs(current_price - entry_px) < min_stop_dist:
            return
    if guardian.execution_service is not None and hasattr(guardian.execution_service, "modify_position_sl_tp"):
        try:
            res = await guardian.execution_service.modify_position_sl_tp(
                position.mt5_ticket,
                sl=entry_px,
                tp=getattr(position, "tp", None),
                requested_by="position_guardian_threat",
            )
            if isinstance(res, dict) and res.get("success"):
                actions_taken.append({"symbol": position.symbol, "action": "defensive_sl_tighten", "sl": entry_px})
        except Exception as mod_err:
            _pg.logger.warning(f"[PositionGuardian] Defensive SL tighten failed for {position.symbol}: {mod_err}")
        return
    elif guardian.mt5 is not None and hasattr(guardian.mt5, "modify_position"):
        try:
            res = await guardian.mt5.modify_position(
                position.mt5_ticket,
                sl=entry_px,
                tp=getattr(position, "tp", None),
            )
            if isinstance(res, dict) and res.get("success"):
                actions_taken.append({"symbol": position.symbol, "action": "defensive_sl_tighten", "sl": entry_px})
        except Exception as mod_err:
            _pg.logger.warning(
                f"[PositionGuardian] Defensive SL tighten via mt5 failed for {position.symbol}: {mod_err}"
            )
        return
    _pg.logger.warning(
        f"[PositionGuardian] ExecutionService missing or lacks modify_position_sl_tp; "
        f"failing closed for defensive SL tighten on {position.symbol} (ticket {position.mt5_ticket})."
    )
