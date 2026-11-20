"""
File: execution/service/self_healing_executor.py
Deterministic pre-submit order parameter normalizer and post-failure broker reconciler.

Per AGENTS.md §5.5:
- Never automatically retries order submission/modification/closing after broker failure.
- Performs deterministic pre-submit rounding (Decimal ROUND_DOWN for volume, tick_size snapping for SL/TP).
- On ambiguous or failed submission, performs idempotent broker reconciliation only and latches
  EffectGate.require_reconciliation() when state cannot be confirmed.
"""

from __future__ import annotations

import logging
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Dict, Optional

logger = logging.getLogger("TradingAgent.Execution.SelfHealing")

_AMBIGUOUS_RETCODES = frozenset({-1, 10011, 10012, 10031})
_AMBIGUOUS_TOKENS = ("timeout", "timed out", "disconnect", "connection", "network")


def _is_ambiguous_failure(retcode: Any, err_msg: str) -> bool:
    """Return True when broker outcome may have executed remotely despite error."""
    lowered = err_msg.lower()
    if any(tok in lowered for tok in _AMBIGUOUS_TOKENS):
        return True
    if retcode in _AMBIGUOUS_RETCODES:
        return True
    return False


class MT5SelfHealingExecutor:
    """Deterministic pre-submit normalizer and fail-closed post-failure reconciler."""

    MAX_HEALING_ATTEMPTS: int = 0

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
    def _snap_price_to_tick(price: float, tick_size: float, digits: int) -> float:
        """Snap price deterministically to broker trade_tick_size step using Decimal."""
        if digits < 0:
            digits = 5
        d_price = Decimal(str(price))
        d_step = Decimal(str(tick_size)) if tick_size > 0 else Decimal(10) ** (-digits)
        if d_step <= Decimal("0"):
            return float(round(d_price, digits))
        steps = (d_price / d_step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        snapped = steps * d_step
        quant = Decimal(10) ** (-digits)
        return float(snapped.quantize(quant, rounding=ROUND_HALF_UP))

    @staticmethod
    def _snap_volume_down(volume: float, vol_min: float, vol_max: float, vol_step: float) -> Optional[float]:
        """Floor lot volume down to valid broker volume_step using Decimal ROUND_DOWN."""
        if volume <= 0 or vol_step <= 0:
            return None
        d_vol = Decimal(str(volume))
        d_min = Decimal(str(vol_min)) if vol_min > 0 else Decimal("0.01")
        d_max = Decimal(str(vol_max)) if vol_max > 0 else Decimal("100.0")
        d_step = Decimal(str(vol_step))
        steps = (d_vol / d_step).to_integral_value(rounding=ROUND_DOWN)
        floored = steps * d_step
        capped = min(d_max, floored)
        if capped < d_min:
            logger.warning(
                "[PreSubmitNormalizer] Floored volume %s < min_lot %s (fail-closed)",
                capped,
                d_min,
            )
            return None
        return float(capped.quantize(d_step, rounding=ROUND_DOWN))

    async def _fetch_symbol_spec(self, symbol: str) -> Optional[Any]:
        """Fetch symbol specification via broker_adapter or mt5_client without blocking."""
        import inspect

        getter = getattr(self.broker_adapter, "get_symbol_info", None)
        if callable(getter):
            res = getter(symbol)
            if inspect.isawaitable(res):
                return await res
            return res
        if self.mt5_client is not None:
            client_getter = getattr(self.mt5_client, "get_symbol_info", None)
            if callable(client_getter):
                res = client_getter(symbol)
                if inspect.isawaitable(res):
                    return await res
                return res
        return None

    async def _fetch_tick(self, symbol: str) -> Optional[Any]:
        """Fetch latest tick via broker_adapter or mt5_client without blocking."""
        import inspect

        getter = getattr(self.broker_adapter, "get_tick", None)
        if callable(getter):
            res = getter(symbol)
            if inspect.isawaitable(res):
                return await res
            return res
        if self.mt5_client is not None:
            client_getter = getattr(self.mt5_client, "get_tick", None)
            if callable(client_getter):
                res = client_getter(symbol)
                if inspect.isawaitable(res):
                    return await res
                return res
        return None

    async def normalize_pre_submit(
        self,
        symbol: str,
        volume: float,
        sl: Optional[float],
        tp: Optional[float],
        is_buy: bool,
    ) -> Optional[Dict[str, Any]]:
        """Deterministically normalize volume (ROUND_DOWN) and stops before submission.

        Returns None when volume falls below broker minimum (fail-closed).
        """
        info = await self._fetch_symbol_spec(symbol)
        if info is None:
            return {"volume": volume, "sl": sl, "tp": tp}

        def _attr(name: str, default: float) -> float:
            if isinstance(info, dict):
                val = info.get(name, default)
            else:
                val = getattr(info, name, default)
            return float(val) if val is not None else default

        vol_min = _attr("volume_min", 0.01)
        vol_max = _attr("volume_max", 100.0)
        vol_step = _attr("volume_step", 0.01)
        snapped_vol = self._snap_volume_down(volume, vol_min, vol_max, vol_step)
        if snapped_vol is None:
            return None

        digits = int(_attr("digits", 5))
        point = _attr("point", 10.0 ** (-digits))
        tick_size = _attr("trade_tick_size", point) or point
        stops_level = max(_attr("trade_stops_level", 10.0), 10.0)
        spread = _attr("spread", 20.0)

        new_sl = self._snap_price_to_tick(sl, tick_size, digits) if sl is not None and sl > 0 else sl
        new_tp = self._snap_price_to_tick(tp, tick_size, digits) if tp is not None and tp > 0 else tp

        tick = await self._fetch_tick(symbol)
        if tick is not None:
            bid = float(tick.get("bid", 0.0) if isinstance(tick, dict) else getattr(tick, "bid", 0.0) or 0.0)
            ask = float(tick.get("ask", 0.0) if isinstance(tick, dict) else getattr(tick, "ask", 0.0) or 0.0)
            curr_price = bid if is_buy else ask
            if curr_price > 0:
                min_dist = (stops_level + spread + 10.0) * point
                if is_buy:
                    if new_sl is not None and new_sl >= (curr_price - min_dist):
                        new_sl = self._snap_price_to_tick(curr_price - min_dist - (2.0 * point), tick_size, digits)
                    if new_tp is not None and new_tp <= (curr_price + min_dist):
                        new_tp = self._snap_price_to_tick(curr_price + min_dist + (5.0 * point), tick_size, digits)
                else:
                    if new_sl is not None and new_sl <= (curr_price + min_dist):
                        new_sl = self._snap_price_to_tick(curr_price + min_dist + (2.0 * point), tick_size, digits)
                    if new_tp is not None and new_tp >= (curr_price - min_dist):
                        new_tp = self._snap_price_to_tick(curr_price - min_dist - (5.0 * point), tick_size, digits)

        return {"volume": snapped_vol, "sl": new_sl, "tp": new_tp}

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
        """Reconcile failed/ambiguous broker submission without retrying order placement.

        Per AGENTS.md §5.5, automatic retries of order submissions are strictly forbidden.
        """
        del sl, tp, max_spread_multiplier, atr, decision, session, account_equity, source_strategy_id, is_paper
        if mt5_result.get("success"):
            return mt5_result

        symbol = str(getattr(order, "symbol", "") or "")
        client_order_id = getattr(order, "client_order_id", None)
        retcode = mt5_result.get("retcode", -1)
        err_msg = str(mt5_result.get("error", "") or "")

        reconcile_failed = False
        if hasattr(self.broker_adapter, "get_positions"):
            try:
                open_positions = await self.broker_adapter.get_positions()
                for pos in open_positions or []:
                    if pos.get("symbol") == symbol and (
                        (comment and pos.get("comment", "") == comment)
                        or (client_order_id and pos.get("client_order_id") == client_order_id)
                    ):
                        logger.warning(
                            "[ExecutionReconcile] Found active broker position #%s for %s; adopting instead of retrying.",
                            pos.get("ticket"),
                            symbol,
                        )
                        return {
                            "success": True,
                            "ticket": pos.get("ticket"),
                            "price": pos.get("price_open"),
                            "retcode": 10009,
                            "reconciled": True,
                        }
            except Exception as rec_err:
                reconcile_failed = True
                logger.error("[ExecutionReconcile] Broker position reconciliation failed for %s: %s", symbol, rec_err)

        if reconcile_failed or _is_ambiguous_failure(retcode, err_msg):
            reason = f"Ambiguous broker failure for {symbol} (retcode={retcode}, error={err_msg})"
            if self.effect_gate is not None and hasattr(self.effect_gate, "require_reconciliation"):
                self.effect_gate.require_reconciliation(reason)
            updated = dict(mt5_result)
            updated["reconciliation_required"] = True
            return updated

        logger.error(
            "[ExecutionReconcile] Broker rejected order for %s (retcode=%s, error=%s); automatic retry disabled.",
            symbol,
            retcode,
            err_msg,
        )
        return mt5_result
