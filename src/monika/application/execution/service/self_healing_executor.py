"""
File: execution/service/self_healing_executor.py
Autonomous self-healing execution harness for MetaTrader 5 orders.
Intercepts broker rejections (stops_level violation, requotes, volume snapping)
and performs zero-token deterministic micro-repairs without dropping trades.
"""

import asyncio
import logging
import math
from typing import Any, Dict, Optional

logger = logging.getLogger("TradingAgent.Execution.SelfHealing")


class MT5SelfHealingExecutor:
    """
    Closed-loop autonomous executor that repairs recoverable broker errors.
    Deterministic mathematical healing ensures high-probability setups are not dropped.
    """

    MAX_HEALING_ATTEMPTS: int = 3
    BACKOFF_CAP: float = 30.0
    INITIAL_DELAY: float = 1.0
    GLOBAL_TIMEOUT: float = 60.0

    def __init__(
        self,
        broker_adapter: Any,
        mt5_client: Optional[Any] = None,
        risk_gate: Optional[Any] = None,
        effect_gate: Optional[Any] = None,
    ):
        self.broker_adapter = broker_adapter
        self.mt5_client = mt5_client or getattr(broker_adapter, "mt5_client", None)
        self.risk_gate = risk_gate
        self.effect_gate = effect_gate

    @staticmethod
    def _resolve_mt5_symbol(mt5: Any, symbol: str) -> str:
        """Resolve broker symbol only when exact lookup returns None (preserves unit test mocks)."""
        fn = getattr(mt5, "symbol_info", None)
        if not callable(fn) or fn(symbol) is not None:
            return symbol
        from monika.infrastructure.brokers.mt5.constants import _resolve_broker_symbol

        return _resolve_broker_symbol(symbol)

    @staticmethod
    def _snap_price_to_tick(price: float, tick_size: float, digits: int) -> float:
        """Round price cleanly to broker trade_tick_size step."""
        step = tick_size if tick_size > 0 else (10.0 ** (-digits))
        snapped = round(price / step) * step
        return round(snapped, digits)

    async def _resubmit_repaired_order(
        self,
        order: Any,
        symbol: str,
        current_sl: Optional[float],
        current_tp: Optional[float],
        comment: str,
        attempt: int,
        max_spread_multiplier: Optional[float],
        session: Optional[Any] = None,
        account_equity: Optional[float] = None,
        source_strategy_id: Optional[str] = None,
        is_paper: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Validate ESTOP, RiskGate/EffectGate (when bound), and submit with <=31-char comment & derived key."""
        from monika.application.agent.estop import is_estop_active

        if is_estop_active():
            return {"success": False, "retcode": -1, "error": "ESTOP active during self-healing re-submission"}

        base_key = getattr(order, "idempotency_key", None) or getattr(order, "client_order_id", None) or symbol
        derived_key = f"{base_key}:h{attempt}"
        if hasattr(order, "idempotency_key"):
            order.idempotency_key = derived_key

        if self.effect_gate is not None and hasattr(self.effect_gate, "check_and_record"):
            ok, reason = await self.effect_gate.check_and_record(
                action_type="self_heal_resubmit",
                target=symbol,
                idempotency_key=derived_key,
            )
            if not ok:
                return {"success": False, "retcode": -1, "error": f"EffectGate blocked repair: {reason}"}

        if self.risk_gate is not None and hasattr(self.risk_gate, "evaluate_proposal"):
            from monika.domain.risk.trade_proposal import TradeProposal

            entry_px = float(
                getattr(order, "planned_entry_price", None) or getattr(order, "requested_price", 0.0) or 0.0
            )
            vol = float(getattr(order, "requested_volume", 0.0) or 0.0)
            direction = str(getattr(order, "order_type", "BUY")).upper()
            prop = TradeProposal(
                symbol=symbol,
                direction="BUY" if "BUY" in direction else "SELL",
                entry_price=entry_px,
                stop_loss=float(current_sl or 0.0),
                take_profit=float(current_tp or 0.0),
                lot_size=vol,
                allow_open_tp=(not current_tp or float(current_tp) <= 0.0),
                metadata={"source_strategy_id": source_strategy_id} if source_strategy_id else {},
            )
            verdict = await self.risk_gate.evaluate_proposal(
                session,
                prop,
                account_equity=account_equity,
                is_paper=is_paper,
            )
            if not getattr(verdict, "approved", False):
                reasons = ", ".join(getattr(verdict, "rejection_reasons", []) or ["RiskGate rejected"])
                return {"success": False, "retcode": -1, "error": f"RiskGate blocked repair: {reasons}"}

        heal_comment = f"{comment[:24]}|h{attempt}"[:31]
        return await self.broker_adapter.submit_order(
            order=order,
            sl=current_sl,
            tp=current_tp,
            comment=heal_comment,
            max_spread_multiplier=max_spread_multiplier,
        )

    async def heal_and_reexecute(
        self,
        order: Any,
        mt5_result: Dict[str, Any],
        sl: Optional[float],
        tp: Optional[float],
        comment: str,
        max_spread_multiplier: Optional[float] = None,
        atr: Optional[float] = None,
        decision: str = "buy",
        session: Optional[Any] = None,
        account_equity: Optional[float] = None,
        source_strategy_id: Optional[str] = None,
        is_paper: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Attempts up to MAX_HEALING_ATTEMPTS deterministic micro-repairs upon broker rejection.
        Returns the updated mt5_result dict (success=True if healed and filled).
        """
        if mt5_result.get("success"):
            return mt5_result

        symbol = getattr(order, "symbol", "")
        current_sl = sl
        current_tp = tp
        curr_volume = float(getattr(order, "requested_volume", 0.01) or 0.01)
        direction = (decision or getattr(order, "order_type", "buy")).lower()
        is_buy = "buy" in direction

        BACKOFF_CAP = self.BACKOFF_CAP
        initial_delay = self.INITIAL_DELAY
        global_timeout = self.GLOBAL_TIMEOUT

        async def _healing_retry_loop() -> Dict[str, Any]:
            nonlocal current_sl, current_tp, curr_volume, mt5_result
            for attempt in range(1, self.MAX_HEALING_ATTEMPTS + 1):
                if attempt > 1:
                    delay = min(BACKOFF_CAP, initial_delay * (2**attempt))
                    logger.info(f"[SelfHealingMT5] Exponential backoff delay {delay}s for attempt {attempt}")
                    await asyncio.sleep(delay)

                retcode = mt5_result.get("retcode", -1)
                err_msg = str(mt5_result.get("error", "")).lower()

                logger.info(
                    f"[SelfHealingMT5] Attempt {attempt}/{self.MAX_HEALING_ATTEMPTS} for {symbol}: "
                    f"Retcode={retcode}, Error='{err_msg}'"
                )
                # MANDATORY RECONCILIATION: Check if position already exists on broker
                try:
                    if hasattr(self.broker_adapter, "get_positions"):
                        open_positions = await self.broker_adapter.get_positions()
                        for p in open_positions or []:
                            if p.get("symbol") == symbol and (
                                p.get("comment", "") == comment
                                or p.get("client_order_id") == getattr(order, "client_order_id", None)
                            ):
                                logger.warning(
                                    f"[SelfHealingMT5] Reconciled in-flight order before retry: position #{p.get('ticket')} already active at broker. Halting re-submission to prevent double execution!"
                                )
                                return {
                                    "success": True,
                                    "ticket": p.get("ticket"),
                                    "price": p.get("price_open"),
                                    "retcode": 10009,
                                }
                except Exception as rec_err:
                    logger.error(f"[SelfHealingMT5] Reconciliation error prior to retry: {rec_err}")

                # Never retry ambiguous broker failures (timeout, disconnect, network) after reconciliation
                is_ambiguous = retcode in (10011, 10012, 10031) or any(
                    tok in err_msg for tok in ("timeout", "timed out", "disconnect", "connection", "network")
                )
                if is_ambiguous or (retcode == -1 and not err_msg):
                    logger.error(
                        f"[SelfHealingMT5] {symbol} Ambiguous broker failure ({retcode}: '{err_msg}'). "
                        "Reconciled only — refusing blind retry (fail-closed)."
                    )
                    return mt5_result

                # ── 1. Retcode 10016: TRADE_RETCODE_INVALID_STOPS ──
                if retcode == 10016 or "invalid stops" in err_msg or "stops" in err_msg:
                    healed_stops = await self._heal_stops(symbol, current_sl, current_tp, is_buy)
                    if healed_stops:
                        new_sl, new_tp = healed_stops
                        logger.warning(
                            f"[SelfHealingMT5] {symbol} Stop levels healed: "
                            f"SL: {current_sl} -> {new_sl}, TP: {current_tp} -> {new_tp}"
                        )
                        current_sl, current_tp = new_sl, new_tp
                        mt5_result = await self._resubmit_repaired_order(
                            order=order,
                            symbol=symbol,
                            current_sl=current_sl,
                            current_tp=current_tp,
                            comment=comment,
                            attempt=attempt,
                            max_spread_multiplier=max_spread_multiplier,
                            session=session,
                            account_equity=account_equity,
                            source_strategy_id=source_strategy_id,
                            is_paper=is_paper,
                        )
                        if mt5_result.get("success"):
                            logger.info(f"[SelfHealingMT5] {symbol} Order successfully FILLED after stops repair!")
                            return mt5_result
                        continue

                # ── 2. Retcode 10014: TRADE_RETCODE_INVALID_VOLUME ──
                if retcode == 10014 or "invalid volume" in err_msg or "volume" in err_msg:
                    snapped_vol = await self._snap_volume(symbol, curr_volume)
                    if snapped_vol and snapped_vol != curr_volume:
                        logger.warning(f"[SelfHealingMT5] {symbol} Volume healed: {curr_volume} -> {snapped_vol}")
                        curr_volume = snapped_vol
                        order.requested_volume = curr_volume
                        mt5_result = await self._resubmit_repaired_order(
                            order=order,
                            symbol=symbol,
                            current_sl=current_sl,
                            current_tp=current_tp,
                            comment=comment,
                            attempt=attempt,
                            max_spread_multiplier=max_spread_multiplier,
                            session=session,
                            account_equity=account_equity,
                            source_strategy_id=source_strategy_id,
                            is_paper=is_paper,
                        )
                        if mt5_result.get("success"):
                            logger.info(f"[SelfHealingMT5] {symbol} Order successfully FILLED after volume repair!")
                            return mt5_result
                        continue

                # ── 3. Retcode 10004 / 10015: REQUOTE or INVALID_PRICE ──
                if retcode in (10004, 10015, 10021) or "requote" in err_msg or "price" in err_msg:
                    can_reprice = await self._check_reprice_tolerance(symbol, order, is_buy, atr)
                    if can_reprice:
                        logger.warning(f"[SelfHealingMT5] {symbol} Re-pricing order within ATR tolerance buffer...")
                        mt5_result = await self._resubmit_repaired_order(
                            order=order,
                            symbol=symbol,
                            current_sl=current_sl,
                            current_tp=current_tp,
                            comment=comment,
                            attempt=attempt,
                            max_spread_multiplier=max_spread_multiplier,
                            session=session,
                            account_equity=account_equity,
                            source_strategy_id=source_strategy_id,
                            is_paper=is_paper,
                        )
                        if mt5_result.get("success"):
                            logger.info(f"[SelfHealingMT5] {symbol} Order successfully FILLED after re-pricing!")
                            return mt5_result
                        continue

                # Non-recoverable error (e.g. 10019 NO_MONEY, 10027 AUTOTRADING_DISABLED)
                logger.error(f"[SelfHealingMT5] {symbol} Encountered non-recoverable error ({retcode}): {err_msg}")
                break

            return mt5_result

        try:
            return await asyncio.wait_for(_healing_retry_loop(), timeout=global_timeout)
        except asyncio.TimeoutError, TimeoutError:
            logger.error(f"[SelfHealingMT5] Healing loop timed out after {global_timeout}s for {symbol}")
            return mt5_result

    async def _heal_stops(
        self, symbol: str, sl: Optional[float], tp: Optional[float], is_buy: bool
    ) -> Optional[tuple[float, float]]:
        """Calculates deterministic SL/TP offset outside broker stops_level zone."""
        try:

            def _fetch_symbol_data():
                import MetaTrader5 as mt5

                resolved = self._resolve_mt5_symbol(mt5, symbol)
                s_info = mt5.symbol_info(resolved)
                s_tick = mt5.symbol_info_tick(resolved) if s_info else None
                return s_info, s_tick

            info, tick = await asyncio.to_thread(_fetch_symbol_data)
            if not info or not tick:
                return None

            point = info.point or 0.00001
            digits = info.digits or 5
            tick_size = float(getattr(info, "trade_tick_size", 0.0) or point)
            stops_level = max(getattr(info, "trade_stops_level", 10), 10)
            spread = getattr(info, "spread", 20)

            # In MT5, Buy positions close at Bid, Sell positions close at Ask
            curr_price = tick.bid if is_buy else tick.ask
            min_buffer_pts = stops_level + spread + 10  # 10 point extra buffer
            min_dist = min_buffer_pts * point

            new_sl = sl
            new_tp = tp

            if is_buy:
                # For Buy: SL must be below curr_price by at least min_dist
                if sl is not None:
                    max_allowed_sl = curr_price - min_dist
                    if sl >= max_allowed_sl:
                        new_sl = self._snap_price_to_tick(max_allowed_sl - (2 * point), tick_size, digits)
                # For Buy: TP must be above curr_price by at least min_dist
                if tp is not None:
                    min_allowed_tp = curr_price + min_dist
                    if tp <= min_allowed_tp:
                        new_tp = self._snap_price_to_tick(min_allowed_tp + (5 * point), tick_size, digits)
            else:
                # For Sell: SL must be above curr_price by at least min_dist
                if sl is not None:
                    min_allowed_sl = curr_price + min_dist
                    if sl <= min_allowed_sl:
                        new_sl = self._snap_price_to_tick(min_allowed_sl + (2 * point), tick_size, digits)
                # For Sell: TP must be below curr_price by at least min_dist
                if tp is not None:
                    max_allowed_tp = curr_price - min_dist
                    if tp >= max_allowed_tp:
                        new_tp = self._snap_price_to_tick(max_allowed_tp - (5 * point), tick_size, digits)

            return (new_sl if new_sl is not None else 0.0, new_tp if new_tp is not None else 0.0)
        except Exception as e:
            logger.debug(f"[SelfHealingMT5] Error calculating healed stops: {e}")
            return None

    async def _snap_volume(self, symbol: str, volume: float) -> Optional[float]:
        """Snaps lot volume to valid broker min, max, and volume_step."""
        try:

            def _fetch_volume_info():
                import MetaTrader5 as mt5

                resolved = self._resolve_mt5_symbol(mt5, symbol)
                return mt5.symbol_info(resolved)

            info = await asyncio.to_thread(_fetch_volume_info)
            if not info:
                return None

            vol_min = getattr(info, "volume_min", 0.01) or 0.01
            vol_max = getattr(info, "volume_max", 100.0) or 100.0
            vol_step = getattr(info, "volume_step", 0.01) or 0.01

            # Snap to step using floor rounding down (AGENTS.md §5.5)
            steps = math.floor((volume / vol_step) + 1e-9)
            floored = steps * vol_step
            decimals = 2 if vol_step >= 0.01 else (3 if vol_step >= 0.001 else 0)
            floored_rounded = round(floored, decimals)
            if floored_rounded < vol_min:
                logger.warning(
                    f"[SelfHealingMT5] {symbol} Floored volume {floored_rounded} < min_lot {vol_min} (fail-closed)"
                )
                return None
            snapped = min(vol_max, floored_rounded)
            return round(snapped, decimals)
        except Exception as e:
            logger.debug(f"[SelfHealingMT5] Error snapping volume: {e}")
            return None

    async def _check_reprice_tolerance(self, symbol: str, order: Any, is_buy: bool, atr: Optional[float]) -> bool:
        """Verifies if fresh tick price is within safe ATR drift tolerance (<= 0.20 * ATR)."""
        try:

            def _fetch_tick():
                from monika.infrastructure.brokers.mt5_compat import get_mt5_module

                mt5 = get_mt5_module()
                if not mt5:
                    return None
                resolved = self._resolve_mt5_symbol(mt5, symbol)
                return mt5.symbol_info_tick(resolved)

            tick = await asyncio.to_thread(_fetch_tick)
            if not tick:
                return False

            fresh_price = tick.ask if is_buy else tick.bid
            old_price = float(
                getattr(order, "requested_price", None) or getattr(order, "planned_entry_price", 0.0) or fresh_price
            )

            if atr and atr > 0:
                drift = abs(fresh_price - old_price)
                max_allowed_drift = 0.20 * atr
                if drift > max_allowed_drift:
                    logger.warning(
                        f"[SelfHealingMT5] Price drift {drift:.5f} exceeds ATR buffer {max_allowed_drift:.5f}. "
                        f"Skipping re-pricing to prevent slippage violation."
                    )
                    return False

            # Update planned and requested entry price
            order.planned_entry_price = fresh_price
            if hasattr(order, "requested_price"):
                order.requested_price = fresh_price
            return True
        except Exception as e:
            logger.debug(f"[SelfHealingMT5] Error checking reprice tolerance: {e}")
            return False
