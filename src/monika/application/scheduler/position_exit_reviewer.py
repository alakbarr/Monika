import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Any, AsyncContextManager

import monika.core.primitives.clock as clock
from monika.application.scheduler._decision_context_builders import (
    build_position_derived_metrics,
    has_deterministic_exit_force,
    should_skip_exit_review_prescreen,
)
from monika.core.config.trading_mode import resolve_trading_mode
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.scheduler_risk_store_port import SchedulerRiskStorePort

logger = logging.getLogger("TradingAgent.PositionExitReviewer")

_MAX_PRICE_AGE_SECONDS = 900.0  # 15-minute data staleness guard (fail-closed)


def _risk_store() -> SchedulerRiskStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_risk_store", SchedulerRiskStorePort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerRiskStorePort."""
    return _risk_store().open_tx(read_only=read_only)


class PositionExitReviewer:
    def __init__(self, settings: dict, per_asset_stage=None, execution_service=None, recovery_event=None):
        self.settings = settings
        self._per_asset = per_asset_stage
        self._execution_service = execution_service
        self._recovery_event = recovery_event
        self._review_interval_hours = settings.get("trading", {}).get("position_review_interval_hours", 4.0)
        self._running = False
        self._stop_event = asyncio.Event()

    async def _get_last_review_time(self, session, position_id: int):
        key = f"position_exit_review_last_{position_id}"
        val = await _risk_store().get_system_config_value(key=key, tx=session)
        if not val:
            return None
        try:
            dt = datetime.fromisoformat(val)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            return None

    async def _set_last_review_time(self, session, position_id: int, when: datetime) -> None:
        key = f"position_exit_review_last_{position_id}"
        await _risk_store().upsert_system_config(key=key, value=when.isoformat(), tx=session, commit=True)

    async def _cleanup_stale_review_markers(self, session, open_position_ids: set) -> None:
        store = _risk_store()
        rows = await store.list_system_configs_by_prefix(prefix="position_exit_review_last_", tx=session)
        stale_keys: list[str] = []
        for row_key, _ in rows:
            try:
                pid = int(row_key.rsplit("_", 1)[-1])
            except ValueError:
                continue
            if pid not in open_position_ids:
                stale_keys.append(row_key)
        deleted = await store.delete_system_configs_by_keys(keys=stale_keys, tx=session, commit=True)
        if deleted:
            logger.debug(f"PositionExitReviewer: cleaned up {deleted} stale review markers")

    async def review_open_positions(self) -> list[dict]:
        current_is_paper = resolve_trading_mode(getattr(self, "settings", None)).is_paper
        results = []
        now = clock.now()
        async with get_session() as session:
            # Unconditional live protection: include live is_paper=False positions even if paper mode is active.
            if current_is_paper:
                raw_positions: list[Any] = await _risk_store().list_open_positions(tx=session)
                open_positions = list(raw_positions)
            else:
                raw_positions = await _risk_store().list_open_positions(is_paper=False, tx=session)
                open_positions = [
                    p
                    for p in raw_positions
                    if not isinstance(getattr(p, "is_paper", None), bool) or not getattr(p, "is_paper", None)
                ]
            if not open_positions:
                return results

            await self._cleanup_stale_review_markers(session, {p.id for p in open_positions})

            for position in open_positions:
                last_review = await self._get_last_review_time(session, position.id)
                if last_review and (now - last_review).total_seconds() < self._review_interval_hours * 3600:
                    # Sudah direview dalam interval ini (termasuk sebelum restart terakhir) — skip.
                    continue
                try:
                    async with asyncio.timeout(60.0):
                        result = await self._review_single_position(position)
                    results.append(result)
                    await self._set_last_review_time(session, position.id, now)
                except Exception as e:
                    logger.error(f"Position exit review failed for {position.symbol}: {e}")
        return results

    async def _review_single_position(self, position: Any) -> dict:
        raw_ov = getattr(position, "trailing_override_json", None)
        if isinstance(raw_ov, str) and raw_ov:
            import json as _json

            try:
                ov = _json.loads(raw_ov)
                if isinstance(ov, dict) and (
                    ov.get("mode")
                    in (
                        "equity_sma5_d1",
                        "equity_intraday_eod",
                        "d1_atr_trail",
                        "metals_m15_be65",
                        "metals_h4_ema20_trail",
                        "ai_r_ratchet",
                        "macro_council_fixed_horizon",
                    )
                    or ov.get("exempt_llm_exit_review")
                ):
                    return {
                        "position_id": position.id,
                        "action": "skipped_deterministic_exit",
                        "reason": f"mechanical_exit_mode:{ov.get('mode') or 'exempt'}",
                    }
            except Exception as exc:
                logger.debug("PositionExitReviewer mechanical exit override check skipped: %s", exc)
        if getattr(position, "source_strategy_id", None) in (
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
        ):
            return {
                "position_id": position.id,
                "action": "skipped_deterministic_exit",
                "reason": f"strategy_managed_exit:{position.source_strategy_id}",
            }
        if not self._per_asset:
            return {"position_id": position.id, "action": "no_reviewer"}

        holding_hours_so_far = 0.0
        if position.opened_at:
            opened = (
                position.opened_at.replace(tzinfo=timezone.utc)
                if position.opened_at.tzinfo is None
                else position.opened_at
            )
            holding_hours_so_far = (clock.now() - opened).total_seconds() / 3600
        max_intraday_hours = (
            self.settings.get("trading", {}).get("risk", {}).get("max_position_holding_hours_intraday", 30)
        )
        intraday_overdue_note = ""
        if holding_hours_so_far > max_intraday_hours:
            intraday_overdue_note = (
                f"\n[WAKTU] INTRADAY TIMEOUT NOTICE: This position was opened as an INTRADAY RANGE-EDGE trade "
                f"(target: 40-90% of daily ADR), expected to resolve within ~1 trading day. It has now been "
                f"open {holding_hours_so_far:.1f}h — beyond the {max_intraday_hours}h expected window — "
                f"without hitting SL or TP. This is a strong signal the original thesis likely stalled or "
                f"the day's range was exhausted without reaching target. Default toward recommending EXIT "
                f"(decision='avoid') unless there is a clear, FRESH, strong reason to keep holding.\n"
            )

        exit_context = f"\nPOSITION EXIT REVIEW MODE:\nYou are reviewing an EXISTING OPEN position, NOT looking for new entries.\n{intraday_overdue_note}\nCurrent Position:\n- Symbol: {position.symbol}\n- Direction: {position.direction.upper()}\n- Entry Price: {position.entry_price}\n- Current SL: {position.sl}\n- Current TP: {position.tp}\n- Opened: {position.opened_at}\n- Position Ticket: {position.mt5_ticket}\n\nYOUR TASK:\n1. Analyze current market conditions for {position.symbol}\n2. Determine if the ORIGINAL THESIS is still valid\n3. Submit your decision as:\n   - decision='wait': Position still valid, keep holding\n   - decision='avoid': Original thesis invalidated → PROPOSE closing position\n   \nIf you recommend closing (decision='avoid'), provide:\n- Clear reason WHY the thesis is invalidated\n- Specific price evidence\n- Estimated pnl impact if closed now vs held\n\nDO NOT look for new entry signals. Focus only on whether to KEEP or EXIT the existing position.\n"

        # Decision Model Pre-Screen: Check if thesis is clearly intact to save expensive Stage 2 run
        try:
            review_cfg = self.settings.get("trading", {}).get("position_review")
            prescreen_enabled = (
                bool(review_cfg.get("decision_prescreen_enabled", True)) if isinstance(review_cfg, dict) else True
            )
            if prescreen_enabled:
                from monika.core.container import resolve_port
                from monika.core.primitives.decision_primitives import build_exit_review_prescreen

                decision_exit_client: Any = resolve_port(
                    "model_provider_port", ModelProviderGatewayPort
                ).resolve_client_for_role("decision_exit_prescreen", self.settings)
                if hasattr(decision_exit_client, "classify_json"):
                    exit_q = build_exit_review_prescreen(position.symbol, position.direction)
                    cur_price = getattr(position, "current_price", None)
                    price_ts = getattr(position, "current_price_updated_at", None) or getattr(
                        position, "price_updated_at", None
                    )
                    if cur_price is not None and price_ts is not None:
                        if price_ts.tzinfo is None:
                            price_ts = price_ts.replace(tzinfo=timezone.utc)
                        if abs((clock.now() - price_ts).total_seconds()) > _MAX_PRICE_AGE_SECONDS:
                            logger.warning(
                                f"[PositionExitReviewer] Stale position price (>15m) for {position.symbol} — failing closed."
                            )
                            cur_price = None
                    if cur_price is None:
                        try:
                            async with get_session() as s_px:
                                latest_bar = await _risk_store().get_latest_price_bar(symbol=position.symbol, tx=s_px)
                                if latest_bar is not None:
                                    bar_close, bar_ts = latest_bar
                                    if bar_ts is not None:
                                        if bar_ts.tzinfo is None:
                                            bar_ts = bar_ts.replace(tzinfo=timezone.utc)
                                        age_sec = abs((clock.now() - bar_ts).total_seconds())
                                        if age_sec <= _MAX_PRICE_AGE_SECONDS:
                                            cur_price = float(bar_close)
                                        else:
                                            logger.warning(
                                                f"[PositionExitReviewer] Latest bar stale ({age_sec:.0f}s > {_MAX_PRICE_AGE_SECONDS:.0f}s) "
                                                f"for {position.symbol} — rejecting Decision Model skip (fail-closed)."
                                            )
                        except Exception:
                            cur_price = None
                    if cur_price is None or float(cur_price) <= 0.0:
                        logger.warning(
                            f"[PositionExitReviewer] Live bid/ask missing for {position.symbol} — rejecting Decision Model exit skip (fail-closed)."
                        )
                    else:
                        derived_state = build_position_derived_metrics(
                            position,
                            current_price=float(cur_price),
                            holding_hours=holding_hours_so_far,
                            max_intraday_hours=float(max_intraday_hours),
                        )
                        det_force, det_reason = has_deterministic_exit_force(derived_state)
                        if det_force:
                            logger.debug(
                                f"[PositionExitReviewer] Deterministic guard forces Stage 2 review for {position.symbol} ({det_reason})."
                            )
                        else:
                            prescreen_res = await decision_exit_client.classify_json(
                                prompt="", state=derived_state, decision_questions=exit_q
                            )
                            can_skip, skip_reason = should_skip_exit_review_prescreen(prescreen_res, derived_state)
                            if can_skip:
                                logger.info(
                                    f"[PositionExitReviewer] Decision Model pre-screen verified thesis intact for {position.symbol} "
                                    f"({skip_reason}, urgency={prescreen_res.get('exit_urgency') if prescreen_res else None}) — skipping full Stage 2 review."
                                )
                                return {
                                    "position_id": position.id,
                                    "action": "kept",
                                    "reason": "decision_prescreen_intact",
                                }
                            logger.debug(
                                f"[PositionExitReviewer] Pre-screen declined skip for {position.symbol} ({skip_reason}) — running Stage 2."
                            )
        except Exception as decision_prescreen_err:
            logger.debug(f"[PositionExitReviewer] Decision Model exit pre-screen bypassed: {decision_prescreen_err}")

        async with get_session() as session:
            try:
                result = await self._per_asset.run_one(
                    session=session,
                    symbol=position.symbol,
                    extra_context=exit_context,
                    skip_cooldown=True,
                    bypass_prescreen=True,
                )
            except Exception as e:
                logger.warning(f"Primary model failed for exit review ({e}), falling back to secondary...")
                result = await self._per_asset.run_one(
                    session=session,
                    symbol=position.symbol,
                    extra_context=exit_context,
                    skip_cooldown=True,
                    is_secondary=True,
                    bypass_prescreen=True,
                )

        ai_decision = result.get("decision", "wait")
        should_exit = False
        if position.direction == "buy" and ai_decision in ("sell", "avoid"):
            should_exit = True
        elif position.direction == "sell" and ai_decision in ("buy", "avoid"):
            should_exit = True
        pos_is_paper = bool(getattr(position, "is_paper", resolve_trading_mode(self.settings).is_paper))
        if should_exit and position.mt5_ticket:
            holding_hours = 0.0
            if position.opened_at:
                opened = (
                    position.opened_at.replace(tzinfo=timezone.utc)
                    if position.opened_at.tzinfo is None
                    else position.opened_at
                )
                holding_hours = (clock.now() - opened).total_seconds() / 3600
            current_pnl_pct = 0.0
            try:
                cli = (
                    getattr(self._execution_service, "mt5_client", None)
                    or getattr(self._execution_service, "mt5", None)
                    if self._execution_service
                    else None
                )
                if cli and hasattr(cli, "get_open_positions"):
                    mt5_positions = await cli.get_open_positions()
                    for mp in mt5_positions:
                        mp_ticket = mp.get("ticket") if isinstance(mp, dict) else getattr(mp, "ticket", None)
                        if mp_ticket == position.mt5_ticket:
                            entry = float(position.entry_price or 0.0)
                            current = float(
                                (mp.get("price_current") if isinstance(mp, dict) else getattr(mp, "price_current", 0.0))
                                or 0.0
                            )
                            if entry > 0.0 and current > 0.0 and math.isfinite(entry) and math.isfinite(current):
                                move = (current - entry) / entry * 100.0
                                current_pnl_pct = move if position.direction == "buy" else -move
                            break
            except Exception as e:
                logger.debug(f"PnL check failed: {e}")
            # Read-only Black-Swan advisory: NEVER place/modify/close live orders bypassing RiskGate.
            from monika.core.container import resolve_port

            rationale = result.get("rationale", "No rationale provided")[:300]
            mode_tag = "PAPER" if pos_is_paper else "LIVE"
            await resolve_port("notification_port", NotificationPort).send_warning(
                f"[SYNC] <b>Black-Swan Advisory ({mode_tag}) — {position.symbol}</b>\n"
                f"AI Recommends: EXIT (read-only advisory, RiskGate preserved)\n"
                f"Holding: {holding_hours:.1f}h, PnL: {current_pnl_pct:.2f}%\n"
                f"Reason: {rationale}\n\nUse /close {position.mt5_ticket} to confirm."
            )
            return {
                "position_id": position.id,
                "symbol": position.symbol,
                "is_paper": pos_is_paper,
                "ai_decision": ai_decision,
                "claude_decision": ai_decision,
                "should_exit": should_exit,
                "action": "advisory_only",
                "auto_closed": False,
            }
        res: dict[str, Any] = {
            "position_id": position.id,
            "symbol": position.symbol,
            "ai_decision": ai_decision,
            "claude_decision": ai_decision,
            "should_exit": should_exit,
        }
        if should_exit:
            res.update(is_paper=pos_is_paper, action="advisory_only", auto_closed=False)
        return res

    async def start(self):
        self._running = True
        logger.info(
            f"PositionExitReviewer started (interval per posisi: {self._review_interval_hours}h, "
            f"state review dipersist ke DB — restart TIDAK memicu review ulang jika belum due)"
        )
        if self._recovery_event:
            logger.info("[PositionExitReviewer] Waiting for recovery event before first review pass...")
            try:
                await asyncio.wait_for(self._recovery_event.wait(), timeout=180.0)
                logger.info("[PositionExitReviewer] Recovery complete, starting review loop.")
            except asyncio.TimeoutError:
                logger.warning("[PositionExitReviewer] Recovery wait timed out (180s). Proceeding anyway.")

        while self._running:
            try:
                results = await self.review_open_positions()
                if results:
                    logger.info(f"Position exit review completed: {len(results)} positions reviewed")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"PositionExitReviewer error: {e}")
            # Poll cukup sering (maks tiap 15 menit) supaya posisi yang dibuka
            # pada jam berbeda-beda tetap direview mendekati waktu due
            # masing-masing, tanpa memicu Claude untuk posisi yang belum due
            # (state due-check dipersist di DB, jadi aman lintas restart).
            poll_seconds = min(self._review_interval_hours * 3600, 900)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_seconds)
                break
            except asyncio.TimeoutError:
                logger.debug("PositionExitReviewer %ss poll interval elapsed.", poll_seconds)
            except asyncio.CancelledError:
                break

    def stop(self):
        self._running = False
        self._stop_event.set()
