"""Order, position sizing, spread, duplicate, and loss cooldown checks for RiskGate."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, UTC
from typing import Any

import monika.core.primitives.clock as clock
from monika.core.config.trading_mode import resolve_trading_mode
from monika.core.risk.quant_scorecard import (
    find_conflicting_exposure_row,
    is_macro_council_source,
    resolve_effective_strategy_slot,
)
from monika.domain.risk.evaluators._council_risk_helpers import (
    check_per_leg_position_cap,
    classify_engine_leg,
    evaluate_min_rr_with_council,
    evaluate_paper_fallback_spread_to_tp,
    extract_analysis_strategy_slots,
    validate_council_spread_to_tp,
)
from monika.domain.risk.evaluators.base import RiskEvaluatorBase, get_trading_day_start
from monika.domain.risk.evaluators.dual_track import (
    check_hybrid_concurrent,
    check_hybrid_daily_trades,
    hybrid_track,
    track_cap_configured,
)
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.spread_limits import DEFAULT_SYMBOL_MAX_SPREAD_POINTS as DEFAULT_SYMBOL_MAX_SPREAD_POINTS

logger = logging.getLogger(__name__)


class RiskExecutionChecks(RiskEvaluatorBase):
    """Execution, order size, spread, duplicate, and loss streak validation evaluator."""

    async def check_consecutive_losses(
        self,
        session: Any,
        symbol: str,
        is_backtest: bool = False,
        proposed_sizing: Any = None,
        is_paper: bool | None = None,
        source_strategy_id: str | None = None,
    ) -> tuple[bool, str]:
        """Check apakah symbol ini sedang dalam losing streak yang berbahaya."""
        if is_backtest:
            return (True, "consecutive_losses_backtest_ok")

        settings = self._host_settings()
        trading_cfg = settings.get("trading", {}) if isinstance(settings.get("trading"), dict) else {}
        auto_execute = trading_cfg.get("auto_execute", False)
        mode_spec = resolve_trading_mode(settings)
        streak_policy = mode_spec.streak_loss_policy
        risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg.get("risk"), dict) else {}
        max_consecutive = risk_cfg.get("max_consecutive_losses_per_symbol", 3)

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return (False, "Consecutive loss check failed: RiskDataProvider unavailable (fail-closed)")

        cutoff = clock.now() - timedelta(days=7)
        consecutive_losses = int(
            await repo.count_recent_closed_losses(
                symbol=symbol,
                cutoff=cutoff,
                max_consecutive=max_consecutive,
                source_strategy_id=source_strategy_id,
                session=session,
            )
            or 0
        )

        if not auto_execute or is_paper:
            if streak_policy == "disabled":
                return (True, f"consecutive_losses_paper_disabled(streak={consecutive_losses})")
            elif streak_policy == "warn_and_scale":
                scale_factor = mode_spec.streak_risk_scale_factor
                if consecutive_losses >= max_consecutive:
                    if proposed_sizing is None:
                        return (
                            False,
                            f"Consecutive loss limit reached ({consecutive_losses}/{max_consecutive}): "
                            f"cannot verify streak risk scaling without sizing payload (fail-closed)",
                        )
                    is_scaled = getattr(proposed_sizing, "metadata", {}).get("streak_scaled", False)
                    if not is_scaled:
                        return (
                            False,
                            f"Consecutive loss limit reached ({consecutive_losses}/{max_consecutive}): "
                            f"trade proposal was not scaled by PositionSizer under warn_and_scale policy",
                        )
                    return (
                        True,
                        f"consecutive_losses_paper_warn_and_scale(streak={consecutive_losses}, scale={scale_factor})",
                    )
                return (True, f"consecutive_losses_paper_ok({consecutive_losses}/{max_consecutive})")
            elif streak_policy in ("strict", "block") and consecutive_losses >= max_consecutive:
                return (
                    False,
                    f"Consecutive loss limit reached ({consecutive_losses}/{max_consecutive}): "
                    f"trading halted on {symbol}",
                )

        from monika.domain.ports import get_default_suspended_symbols_provider

        provider_factory = get_default_suspended_symbols_provider()
        if provider_factory is not None:
            try:
                susp_tracker = provider_factory(getattr(self._host(), "settings", None))
                try:
                    suspended = await susp_tracker.get_suspended_symbols(session, strategy_id=source_strategy_id)
                except TypeError:
                    suspended = await susp_tracker.get_suspended_symbols(session)
            except Exception as e:
                logger.error("Failed to fetch suspended symbols for %s; failing closed: %s", symbol, e)
                return (False, f"Fail-Closed: Unable to verify suspension status for {symbol} due to tracker error")
        else:
            return (False, f"Fail-Closed: Suspended symbols provider not configured for {symbol}")
        if symbol in suspended or "*" in suspended:
            return (False, f"{symbol} is suspended due to consecutive losses")

        if consecutive_losses >= max_consecutive:
            return (
                False,
                f"{symbol}: {consecutive_losses} consecutive SL hits detected. "
                f"Auto-suspend should have triggered. Blocking as safety measure.",
            )

        return (True, f"consecutive_losses={consecutive_losses}/{max_consecutive}")

    async def check_not_paused(self, session: Any, is_backtest: bool = False) -> tuple[bool, str]:
        """Read-only check verifying trading is not manually paused or killed (queues expired unpause)."""
        if is_backtest:
            return (True, "ok")

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "Trading pause status unverifiable: RiskDataProvider unavailable (fail-closed)"

        host = self._host()
        today_start = get_trading_day_start(self._host_settings())
        status_data = await repo.get_pause_and_kill_status(today_start=today_start, session=session)
        clear_manual_cfg = False
        now_utc = clock.now()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)
        for cfg in status_data.get("pause_configs") or []:
            key = cfg.get("key")
            val = cfg.get("value")
            if key == "circuit_breaker_paused":
                from monika.domain.risk.risk_state_manager import evaluate_circuit_breaker_pause

                cb_ok, cb_reason = evaluate_circuit_breaker_pause(val, now_utc)
                if not cb_ok:
                    return False, cb_reason
                continue
            if isinstance(val, str) and val.split(":", 1)[0].strip().lower() == "true":
                val_parts = val.split("|unpause_at:", 1)
                if len(val_parts) > 1 and key == "manual_trading_paused":
                    try:
                        exp_dt = datetime.fromisoformat(val_parts[1].strip())
                        if clock.now() >= exp_dt:
                            clear_manual_cfg = True
                            continue
                    except Exception as exc:
                        logger.warning("Malformed manual_trading_paused unpause_at %r: %s", val_parts[1], exc)
                reason = val.split(":", 1)[1] if ":" in val else f"kill switch active ({key})"
                return False, f"Trading is blocked by {key}: {reason}"

        state = status_data.get("risk_state")
        if isinstance(state, dict) and state.get("trading_paused"):
            unpause_time = state.get("unpause_at")
            if isinstance(unpause_time, datetime) and clock.now() >= unpause_time:
                host._pending_auto_unpause = {
                    "risk_state_id": state.get("id"),
                    "clear_manual_pause_cfg": True,
                }
                logger.info("Timed trading pause expired; scheduled post-evaluation resume.")
                return True, "ok"
            return False, f"Trading is manually paused: {state.get('reason') or 'no reason given'}"

        if clear_manual_cfg:
            host._pending_auto_unpause = {
                "risk_state_id": None,
                "clear_manual_pause_cfg": True,
            }
        return True, "ok"

    async def check_daily_trade_count(
        self,
        session: Any,
        is_backtest: bool = False,
        is_paper: bool | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
    ) -> tuple[bool, str]:
        """Hard limit: max N trades per day regardless of other conditions"""
        if is_backtest:
            return (True, "daily_trades_backtest_ok")
        settings = self._host_settings()
        today_start = get_trading_day_start(settings)
        today_end = today_start + timedelta(days=1)

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "Daily trade count unverifiable: RiskDataProvider unavailable (fail-closed)"
        return await check_hybrid_daily_trades(
            repo,
            session,
            settings,
            is_paper=self._resolve_is_paper(is_paper),
            today_start=today_start,
            today_end=today_end,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
        )

    async def check_sizing_valid(self, sizing: SizingResult) -> tuple[bool, str]:
        """Validasi bahwa position sizing sebelumnya (engine) telah sukses."""
        if not sizing or not getattr(sizing, "is_valid", False):
            reasons = "; ".join(getattr(sizing, "rejection_reasons", [])) if sizing else "Missing sizing"
            return False, f"Invalid sizing: {reasons}"
        if (
            sizing.recommended_lots is None
            or not math.isfinite(sizing.recommended_lots)
            or sizing.recommended_lots <= 0
        ):
            return False, "Recommended lots is zero, negative, or non-finite"
        if not math.isfinite(sizing.entry_price) or not math.isfinite(sizing.stop_loss):
            return False, "Entry price or stop loss is non-finite"

        dir_clean = str(sizing.direction).lower().strip()
        if dir_clean == "buy":
            if sizing.stop_loss >= sizing.entry_price:
                return False, f"BUY geometry violation: Stop loss ({sizing.stop_loss}) >= Entry ({sizing.entry_price})"
            if sizing.take_profit and sizing.take_profit <= sizing.entry_price:
                return (
                    False,
                    f"BUY geometry violation: Take profit ({sizing.take_profit}) <= Entry ({sizing.entry_price})",
                )
        elif dir_clean == "sell":
            if sizing.stop_loss <= sizing.entry_price:
                return False, f"SELL geometry violation: Stop loss ({sizing.stop_loss}) <= Entry ({sizing.entry_price})"
            if sizing.take_profit and sizing.take_profit >= sizing.entry_price:
                return (
                    False,
                    f"SELL geometry violation: Take profit ({sizing.take_profit}) >= Entry ({sizing.entry_price})",
                )

        from monika.domain.risk.evaluators._daily_heat_checks import check_max_single_trade_risk_pct

        cap_ok, cap_reason = check_max_single_trade_risk_pct(
            getattr(sizing, "risk_percent", None), self._host_settings()
        )
        if not cap_ok:
            return False, cap_reason
        return True, "ok"

    async def check_lot_size(self, sizing: SizingResult) -> tuple[bool, str]:
        """Validasi bahwa ukuran lot berada dalam batas aman."""
        if (
            sizing.recommended_lots is None
            or not math.isfinite(sizing.recommended_lots)
            or sizing.recommended_lots <= 0
        ):
            return False, "Lot size is non-finite, zero, or negative"

        ABSOLUTE_MAX_LOTS = 100.0
        try:
            from monika.domain.market.instrument_identity import is_equity_cfd_symbol
            from monika.domain.risk.instruments.instruments import get_instrument_spec

            sym_val = str(getattr(sizing, "symbol", "") or "")
            if sym_val and is_equity_cfd_symbol(sym_val):
                spec = get_instrument_spec(sym_val)
                if spec is None:
                    return False, f"Unknown equity CFD instrument spec for {sym_val} (fail-closed)"
                ABSOLUTE_MAX_LOTS = max(100.0, float(spec.max_lot or 500.0))
        except Exception as spec_err:
            return False, f"Failed to verify instrument max_lot limit (fail-closed): {spec_err}"
        if sizing.recommended_lots > ABSOLUTE_MAX_LOTS:
            return False, f"Lot size {sizing.recommended_lots} exceeds absolute maximum {ABSOLUTE_MAX_LOTS}"

        ABSOLUTE_MIN_LOTS = 0.001
        if sizing.recommended_lots < ABSOLUTE_MIN_LOTS:
            return False, f"Lot size {sizing.recommended_lots} is below minimum tradeable {ABSOLUTE_MIN_LOTS}"

        return True, f"lot_size={sizing.recommended_lots} (valid)"

    async def check_min_rr_ratio(self, sizing: SizingResult, analysis: Any | None = None) -> tuple[bool, str]:
        """Validasi bahwa Risk-to-Reward ratio proposal memenuhi batas minimum atau EV-positive policy (FR-4.1)."""
        return evaluate_min_rr_with_council(sizing, analysis, self._host_settings())

    async def check_max_spread(
        self,
        session: Any,
        symbol: str,
        is_backtest: bool = False,
        is_paper: bool | None = None,
        sizing: SizingResult | None = None,
        analysis: Any | None = None,
    ) -> tuple[bool, str]:
        """Validasi batas spread pasar tidak sedang melebar (FR-4.1) + fail-closed spread/TP budget."""
        if is_backtest:
            return True, "backtest_spread_ok"
        effective_paper = self._resolve_is_paper(is_paper)
        host = self._host()
        settings = self._host_settings()
        strat, dec = extract_analysis_strategy_slots(analysis)

        def _paper_fallback_spread_check(skip_reason: str) -> tuple[bool, str]:
            return evaluate_paper_fallback_spread_to_tp(
                symbol=symbol,
                sizing=sizing,
                settings=settings,
                source_strategy_id=strat,
                decision_source=dec,
                skip_reason=skip_reason,
            )

        try:
            client: Any = getattr(host, "_mt5", None)
            if client is None:
                from monika.domain.ports import get_default_broker_client

                client = get_default_broker_client(getattr(host, "settings", None))
            if client is None:
                if effective_paper:
                    return _paper_fallback_spread_check("no_client_spread_skipped")
                return False, "mt5_client_unavailable_spread_blocked"
            is_conn = (
                await client.is_connected()
                if callable(getattr(client, "is_connected", None))
                else getattr(client, "is_connected", False)
            )
            if asyncio.iscoroutine(is_conn):
                is_conn = await is_conn
            if not is_conn:
                if effective_paper:
                    return _paper_fallback_spread_check("client_disconnected_spread_skipped")
                return False, "client_disconnected_spread_blocked"
            if hasattr(client, "get_spread"):
                spread_info = await client.get_spread(symbol)
            elif hasattr(client, "get_tick"):
                tick = await client.get_tick(symbol)
                if tick and isinstance(tick, dict):
                    raw_bid = tick.get("bid")
                    raw_ask = tick.get("ask")
                    if raw_bid is None or raw_ask is None or isinstance(raw_bid, bool) or isinstance(raw_ask, bool):
                        return (
                            False,
                            f"Invalid/missing tick bid={raw_bid!r}, ask={raw_ask!r} for {symbol} (fail-closed)",
                        )
                    try:
                        bid = float(raw_bid)
                        ask = float(raw_ask)
                    except TypeError, ValueError:
                        return False, f"Unparseable tick bid={raw_bid!r}, ask={raw_ask!r} for {symbol} (fail-closed)"
                    if not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0.0 or ask <= 0.0:
                        return False, f"Invalid/non-positive tick bid={bid!r}, ask={ask!r} for {symbol} (fail-closed)"
                    if ask < bid:
                        return False, f"Crossed quote bid={bid!r} > ask={ask!r} for {symbol} (fail-closed)"
                    diff = ask - bid
                    from monika.domain.risk.instruments.instruments import get_instrument_spec

                    spec = get_instrument_spec(symbol)
                    if (
                        spec is None
                        or isinstance(spec.pip_size, bool)
                        or not math.isfinite(float(spec.pip_size))
                        or spec.pip_size <= 0
                    ):
                        return False, f"Unknown instrument pip_size for spread check on {symbol} (fail-closed)"
                    pip_size = float(spec.pip_size)
                    pts = round(diff / pip_size, 1)
                    if not math.isfinite(pts) or pts < 0.0:
                        return False, f"Non-finite/negative computed spread for {symbol} (fail-closed)"
                    spread_info = {
                        "symbol": symbol,
                        "spread_points": pts,
                        "spread": pts,
                        "bid": bid,
                        "ask": ask,
                        "spread_cost": diff,
                    }
                else:
                    spread_info = None
            else:
                spread_info = None
            if asyncio.iscoroutine(spread_info):
                spread_info = await spread_info
            if not isinstance(spread_info, dict) or not spread_info:
                if effective_paper:
                    return _paper_fallback_spread_check("spread_data_unavailable_paper_skipped")
                return False, f"Spread data unavailable from broker for {symbol} (fail-closed)"
            if spread_info.get("error"):
                return False, f"Broker spread error for {symbol}: {spread_info.get('error')} (fail-closed)"

            bid_opt: float | None = None
            ask_opt: float | None = None
            if "bid" in spread_info and spread_info["bid"] is not None:
                raw_b = spread_info["bid"]
                if isinstance(raw_b, bool):
                    return False, f"Invalid bool bid in spread data for {symbol} (fail-closed)"
                try:
                    bid_opt = float(raw_b)
                except TypeError, ValueError:
                    return False, f"Unparseable bid in spread data for {symbol} (fail-closed)"
                if not math.isfinite(bid_opt) or bid_opt <= 0.0:
                    return False, f"Invalid/non-positive bid={bid_opt!r} in spread data for {symbol} (fail-closed)"
            if "ask" in spread_info and spread_info["ask"] is not None:
                raw_a = spread_info["ask"]
                if isinstance(raw_a, bool):
                    return False, f"Invalid bool ask in spread data for {symbol} (fail-closed)"
                try:
                    ask_opt = float(raw_a)
                except TypeError, ValueError:
                    return False, f"Unparseable ask in spread data for {symbol} (fail-closed)"
                if not math.isfinite(ask_opt) or ask_opt <= 0.0:
                    return False, f"Invalid/non-positive ask={ask_opt!r} in spread data for {symbol} (fail-closed)"
            if bid_opt is not None and ask_opt is not None and ask_opt < bid_opt:
                return (
                    False,
                    f"Crossed quote bid={bid_opt!r} > ask={ask_opt!r} in spread data for {symbol} (fail-closed)",
                )

            raw_pts = spread_info.get("spread_points")
            if raw_pts is None or isinstance(raw_pts, bool):
                return False, f"Invalid or missing spread points for {symbol} (fail-closed)"
            try:
                spread_pts = float(raw_pts)
            except TypeError, ValueError:
                return False, f"Unparseable spread points {raw_pts!r} for {symbol} (fail-closed)"
            if not math.isfinite(spread_pts) or spread_pts < 0.0:
                return False, f"Invalid or non-finite spread points for {symbol} (fail-closed)"
            if not effective_paper and spread_pts <= 0.0:
                return False, f"Non-positive live spread {spread_pts} pts for {symbol} (fail-closed)"

            from monika.domain.market.instrument_identity import canonical_symbol, resolve_instrument_identity

            sym_canon = canonical_symbol(symbol)
            max_spread_cfg = settings.get("trading", {}).get("risk", {}).get("max_spread_points") or {}
            default_spread = DEFAULT_SYMBOL_MAX_SPREAD_POINTS.get(
                sym_canon, DEFAULT_SYMBOL_MAX_SPREAD_POINTS.get(symbol, max_spread_cfg.get("default", 100.0))
            )
            raw_max_spread = max_spread_cfg.get(symbol, max_spread_cfg.get(sym_canon, default_spread))
            if isinstance(raw_max_spread, bool):
                return False, f"Invalid max_spread configuration for {symbol} (fail-closed)"
            max_spread = float(raw_max_spread)
            if not math.isfinite(max_spread) or max_spread < 0.0:
                return False, f"Invalid/non-finite max_spread={max_spread!r} for {symbol} (fail-closed)"

            if spread_pts > max_spread:
                return False, f"Current spread {spread_pts} pts exceeds maximum allowed {max_spread} pts"
            raw_scost = spread_info.get("spread_cost")
            if raw_scost is not None and not isinstance(raw_scost, bool):
                spread_cost_val: float | None = float(raw_scost)
            elif bid_opt is not None and ask_opt is not None:
                spread_cost_val = ask_opt - bid_opt
            else:
                spread_cost_val = spread_pts * float(resolve_instrument_identity(symbol).point_size)
            ok_stp, reason_stp = validate_council_spread_to_tp(
                spread_cost=spread_cost_val,
                sizing=sizing,
                settings=settings,
                source_strategy_id=strat,
                decision_source=dec,
            )
            if not ok_stp:
                return False, reason_stp
            return True, "ok"
        except Exception as e:
            logger.warning(f"Spread check error (fail-closed): {e}")
            return False, f"spread_check_error: {e}"

    async def check_max_positions(
        self,
        session: Any,
        simulated_positions: list | None = None,
        is_paper: bool | None = None,
        symbol: str | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
        exclude_order_id: str | None = None,
    ) -> tuple[bool, str]:
        """Pastikan batas maksimal posisi terbuka global dan per-leg belum terlewati."""
        max_concurrent = int(getattr(self._host(), "max_concurrent", 5))
        settings = self._host_settings()
        risk_cfg = settings.get("trading", {}).get("risk", {})
        track = hybrid_track(settings, source_strategy_id, decision_source)
        need_track_cap = track is not None and track_cap_configured(risk_cfg, track, "concurrent")
        if simulated_positions is not None:
            count = len(simulated_positions)
            if count >= max_concurrent:
                return False, f"Max concurrent positions reached (simulated): {count}/{max_concurrent}"
            ok_t, reason_t = check_hybrid_concurrent(
                settings, simulated_positions, source_strategy_id=source_strategy_id, decision_source=decision_source
            )
            if not ok_t:
                return False, reason_t
            ok_leg, reason_leg = check_per_leg_position_cap(
                simulated_positions,
                source_strategy_id=source_strategy_id,
                decision_source=decision_source,
                symbol=symbol,
                risk_cfg=risk_cfg,
            )
            if not ok_leg:
                return False, reason_leg
            return True, f"open_positions={count}/{max_concurrent}"

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "Max concurrent exposure unverifiable: RiskDataProvider unavailable (fail-closed)"

        snap = await repo.get_active_exposure_snapshot(
            symbol="",
            is_paper=is_paper,
            pair_group_id=None,
            session=session,
        )
        count = int(snap.get("open_count") or 0)
        pending_count = int(snap.get("pending_count") or 0)
        pending_ids = snap.get("pending_order_ids")
        if (
            exclude_order_id
            and isinstance(pending_ids, (list, set, tuple))
            and str(exclude_order_id) in {str(pid) for pid in pending_ids}
            and pending_count > 0
        ):
            pending_count -= 1
        total_exposure = count + pending_count

        if total_exposure >= max_concurrent:
            return False, (
                f"Max concurrent exposure reached: {total_exposure}/{max_concurrent} "
                f"(open={count}, pending={pending_count})"
            )
        need_leg_cap = classify_engine_leg(source_strategy_id, decision_source, symbol=symbol) != "default"
        if need_leg_cap or (need_track_cap and track is not None):
            all_rows = list(await repo.get_open_positions_detailed(is_paper=is_paper, session=session)) + list(
                snap.get("pending_rows") or []
            )
            ok_t, reason_t = check_hybrid_concurrent(
                settings, all_rows, source_strategy_id=source_strategy_id, decision_source=decision_source
            )
            if not ok_t:
                return False, reason_t
            if need_leg_cap:
                ok_leg, reason_leg = check_per_leg_position_cap(
                    all_rows,
                    source_strategy_id=source_strategy_id,
                    decision_source=decision_source,
                    symbol=symbol,
                    risk_cfg=risk_cfg,
                )
                if not ok_leg:
                    return False, reason_leg
        return True, f"open_positions={count}, pending={pending_count}, total={total_exposure}/{max_concurrent}"

    async def check_no_duplicate(
        self,
        session: Any,
        symbol: str,
        simulated_positions: list | None = None,
        pair_group_id: str | None = None,
        is_paper: bool | None = None,
        direction: str | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
        exclude_order_id: str | None = None,
        allow_manual_pending: bool = False,
    ) -> tuple[bool, str]:
        """Pastikan tidak ada posisi duplikat untuk tuple (symbol, is_paper, slot) atau opposite direction saat netting."""
        req_dir = str(direction).lower().strip() if direction else None
        allow_hedging = self._is_hedging_allowed()
        req_slot = resolve_effective_strategy_slot(source_strategy_id, decision_source)
        risk_cfg = self._host_settings().get("trading", {}).get("risk", {})

        if simulated_positions is not None:
            from monika.domain.risk.evaluators._xau_exclusivity import check_overlap_and_xau_exclusivity

            ok_ov, reason_ov = check_overlap_and_xau_exclusivity(
                simulated_positions,
                symbol=symbol,
                source_strategy_id=source_strategy_id,
                decision_source=decision_source,
                risk_cfg=risk_cfg,
            )
            if not ok_ov:
                return False, reason_ov
            from monika.domain.market.instrument_identity import canonical_symbol

            canon_target = canonical_symbol(symbol)
            for pos in simulated_positions:
                pos_sym = getattr(pos, "symbol", None) or (pos.get("symbol") if isinstance(pos, dict) else None)
                pos_group = getattr(pos, "pair_group_id", None) or (
                    pos.get("pair_group_id") if isinstance(pos, dict) else None
                )
                pos_strat = getattr(pos, "source_strategy_id", None) or (
                    pos.get("source_strategy_id") if isinstance(pos, dict) else None
                )
                pos_dec = getattr(pos, "decision_source", None) or (
                    pos.get("decision_source") if isinstance(pos, dict) else None
                )
                pos_dir = getattr(pos, "direction", None) or (pos.get("direction") if isinstance(pos, dict) else None)
                if pos_sym and canonical_symbol(str(pos_sym)) == canon_target:
                    if pair_group_id and pos_group == pair_group_id:
                        continue
                    pos_slot = resolve_effective_strategy_slot(pos_strat, pos_dec)
                    if req_slot and pos_slot and pos_slot != req_slot:
                        if req_dir and pos_dir and req_dir != str(pos_dir).lower().strip() and not allow_hedging:
                            return (
                                False,
                                f"Netting account disallows opposite-direction {symbol} ({pos_slot} {pos_dir} vs {req_slot} {req_dir})",
                            )
                        continue
                    return False, f"Already have an open simulated position for {symbol}"
            return True, "no duplicate (simulated)"

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "Duplicate exposure check failed: RiskDataProvider unavailable (fail-closed)"

        snap = await repo.get_active_exposure_snapshot(
            symbol=symbol,
            is_paper=is_paper,
            pair_group_id=pair_group_id,
            session=session,
        )

        raw_pending_rows = list(snap.get("pending_rows") or [])
        filtered_pending_rows = []
        for row in raw_pending_rows:
            if isinstance(row, (tuple, list)):
                rid = str(row[0]) if len(row) > 0 else ""
                if exclude_order_id and rid == str(exclude_order_id):
                    continue
                r_dir = str(row[2]).lower().strip() if len(row) > 2 and row[2] else None
                r_dec = str(row[3]).lower().strip() if len(row) > 3 and row[3] else None
                if allow_manual_pending and r_dec == "manual" and req_dir and r_dir == req_dir:
                    continue
            filtered_pending_rows.append(row)

        from monika.domain.risk.evaluators._xau_exclusivity import check_overlap_and_xau_exclusivity

        ok_ov, reason_ov = check_overlap_and_xau_exclusivity(
            filtered_pending_rows + list(snap.get("paper_rows") or []) + list(snap.get("existing_rows") or []),
            symbol=symbol,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            risk_cfg=risk_cfg,
            entries_already_symbol_filtered=True,
        )
        if not ok_ov:
            return False, reason_ov

        pending_order = find_conflicting_exposure_row(
            filtered_pending_rows,
            req_slot=req_slot,
            req_direction=req_dir,
            allow_hedging=allow_hedging,
        )
        if pending_order is not None and not pair_group_id:
            return False, f"Already have an active pending/in-flight order for {symbol} (id={pending_order})"

        existing_paper = None
        if is_paper:
            existing_paper = find_conflicting_exposure_row(
                snap.get("paper_rows") or [],
                req_slot=req_slot,
                req_direction=req_dir,
                allow_hedging=allow_hedging,
            )
            if not pair_group_id and existing_paper is not None:
                return False, f"Already have an open paper trade for {symbol} (id={existing_paper})"

        if pair_group_id:
            conflict = snap.get("outside_pair_conflict_id")
            if conflict is not None:
                return (
                    False,
                    f"Already have an open position for {symbol} outside pair group {pair_group_id} (id={conflict})",
                )
            group_count = int(snap.get("pair_group_count") or 0)
            if group_count == 0:
                if pending_order is not None:
                    return (
                        False,
                        f"Already have an active pending/in-flight order for {symbol} outside pair group {pair_group_id} (id={pending_order})",
                    )
                if existing_paper is not None:
                    return (
                        False,
                        f"Already have an open paper trade for {symbol} outside pair group {pair_group_id} (id={existing_paper})",
                    )
            if group_count >= 2:
                return False, f"Pair group {pair_group_id} already has max legs ({group_count}) for {symbol}"
            return True, "no duplicate (pair group leg allowed)"

        existing = find_conflicting_exposure_row(
            snap.get("existing_rows") or [],
            req_slot=req_slot,
            req_direction=req_dir,
            allow_hedging=allow_hedging,
        )

        if existing is not None:
            return False, f"Already have an open position for {symbol} (id={existing})"
        return True, "no duplicate"

    async def check_post_loss_cooldown(
        self,
        session: Any,
        symbol: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
        source_strategy_id: str | None = None,
    ) -> tuple[bool, str]:
        """Blokir re-entry pada simbol yang sama selama N jam jika baru saja terkena Stop Loss (isolated is_paper/strategy)."""
        if is_backtest:
            return True, "cooldown_backtest_ok"
        cooldown_hours = self._host_settings().get("trading", {}).get("risk", {}).get("post_sl_cooldown_hours", 6)
        if cooldown_hours <= 0:
            return True, "cooldown disabled"
        if is_macro_council_source(source_strategy_id, None):
            cooldown_hours = min(float(cooldown_hours), 1.0)

        now = as_of or clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        since = now - timedelta(hours=cooldown_hours)

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "Post-SL cooldown unverifiable: RiskDataProvider unavailable (fail-closed)"

        last_sl_closed = await repo.get_latest_stop_loss_hit(
            symbol=symbol,
            cutoff=since,
            as_of=as_of,
            is_paper=is_paper,
            source_strategy_id=source_strategy_id,
            session=session,
        )
        if last_sl_closed is not None:
            c_at = last_sl_closed if last_sl_closed.tzinfo is not None else last_sl_closed.replace(tzinfo=UTC)
            hours_ago = (now - c_at).total_seconds() / 3600
            return False, (
                f"Post-SL cooldown active for {symbol}: SL was hit {hours_ago:.1f}h ago. Cooldown: {cooldown_hours}h."
            )

        return True, "no recent SL hits"

    async def check_restricted_asset(self, symbol: str) -> tuple[bool, str]:
        """Fail-closed block on new entries/pending orders for canonically restricted assets."""
        from monika.domain.market.instrument_identity import is_symbol_restricted

        if not symbol or not str(symbol).strip():
            return False, "Restricted asset check failed: empty symbol (fail-closed)"
        restricted_raw = self._host_settings().get("trading", {}).get("restricted_assets")
        if is_symbol_restricted(str(symbol), restricted_raw):
            return (
                False,
                f"Asset '{symbol}' is restricted by trading.restricted_assets policy (new entries/pending blocked)",
            )
        return True, "asset unrestricted"

    # Backward-compatible aliases (until R5.4)
    _check_consecutive_losses = check_consecutive_losses
    _check_not_paused = check_not_paused
    _check_daily_trade_count = check_daily_trade_count
    _check_sizing_valid = check_sizing_valid
    _check_lot_size = check_lot_size
    _check_min_rr_ratio = check_min_rr_ratio
    _check_max_spread = check_max_spread
    _check_max_positions = check_max_positions
    _check_no_duplicate = check_no_duplicate
    _check_post_loss_cooldown = check_post_loss_cooldown
    _check_restricted_asset = check_restricted_asset


RiskExecutionChecksMixin = RiskExecutionChecks

__all__ = [
    "DEFAULT_SYMBOL_MAX_SPREAD_POINTS",
    "RiskExecutionChecks",
    "RiskExecutionChecksMixin",
]
