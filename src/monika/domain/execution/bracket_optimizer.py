"""
Deterministic Bracket Optimizer and Alignment Engine.

Snaps and harmonizes proposed trade execution brackets (Entry, Stop Loss, Take Profit)
to ensure they satisfy structural invariants, ATR noise floors, ADR target bands,
and minimum Risk-to-Reward hurdles without arbitrarily overriding high-conviction
proposals into Forced WAIT.
"""

from dataclasses import dataclass, field
import logging
import math
from typing import Any, Dict, List, Optional

from monika.core.config.risk_defaults import DEFAULT_MIN_RR_RATIO
from monika.domain.market.instrument_identity import resolve_instrument_identity

logger = logging.getLogger(__name__)


def get_symbol_decimals(symbol: str) -> int:
    """Derives standard price display/order decimals for a given symbol."""
    try:
        ident = resolve_instrument_identity(symbol)
        pts = f"{ident.point_size:.8f}".rstrip("0")
        return len(pts.split(".")[1])
    except Exception as exc:
        logger.debug("Fallback decimals lookup for %s: %s", symbol, exc)
    sym_upper = symbol.upper()
    if "JPY" in sym_upper:
        return 3
    if any(k in sym_upper for k in ("XAU", "XTI", "XBR", "BTC")):
        return 2
    return 5


@dataclass(frozen=True)
class OptimizedBrackets:
    """Represents normalized, mathematically aligned trade brackets."""

    symbol: str
    direction: str  # "buy" or "sell"
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_distance: float
    reward_distance: float
    rr_ratio: float
    adjusted: bool
    adjustments: List[str] = field(default_factory=list)
    valid: bool = True
    rejection_reason: Optional[str] = None


class BracketOptimizer:
    """
    Deterministic bracket optimizer.
    Pre-flight aligns Entry, Stop Loss, and Take Profit before validation,
    eliminating preventable 'Forced WAIT' rejections.
    """

    def __init__(self, default_min_rr: float = DEFAULT_MIN_RR_RATIO) -> None:
        self.default_min_rr = float(default_min_rr)

    def optimize(
        self,
        symbol: str,
        direction: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        atr: Optional[float] = None,
        adr_ctx: Optional[Dict[str, Any]] = None,
        min_rr: Optional[float] = None,
        min_sl_atr_multiplier: float = 1.0,
        structural_buffer: Optional[float] = None,
        enforce_structural_buffer: bool = False,
        preserve_exact_bracket: bool = False,
    ) -> OptimizedBrackets:
        """
        Calculates optimized brackets respecting ATR noise floors, ADR bands,
        structural invalidation buffers, and minimum R:R constraints.
        """
        dir_clean = str(direction).lower().strip()
        if dir_clean not in ("buy", "sell"):
            raise ValueError(f"Invalid direction '{direction}', expected 'buy' or 'sell'")

        if entry_price <= 0 or math.isnan(entry_price) or math.isinf(entry_price):
            raise ValueError(f"Invalid entry_price {entry_price}, must be strictly positive and finite")
        if math.isnan(stop_loss) or math.isinf(stop_loss):
            raise ValueError(f"Invalid stop_loss {stop_loss}, must be finite")
        if math.isnan(take_profit) or math.isinf(take_profit):
            raise ValueError(f"Invalid take_profit {take_profit}, must be finite")
        if atr is not None and (math.isnan(atr) or math.isinf(atr)):
            raise ValueError(f"Invalid atr {atr}, must be finite")

        decimals = get_symbol_decimals(symbol)
        adjustments: List[str] = []
        is_buy = dir_clean == "buy"

        target_min_rr = float(min_rr if min_rr is not None and min_rr > 0 else self.default_min_rr)

        # 1. Fail-Closed Geometry Validation (never flip inverted SL/TP or synthesize missing SL)
        cur_sl = float(stop_loss)
        cur_tp = float(take_profit)

        def _reject(reason: str) -> OptimizedBrackets:
            logger.warning(f"[{symbol}] BracketOptimizer rejected ({dir_clean}): {reason}")
            return OptimizedBrackets(
                symbol=symbol,
                direction=dir_clean,
                entry_price=round(entry_price, decimals),
                stop_loss=0.0,
                take_profit=0.0,
                risk_distance=0.0,
                reward_distance=0.0,
                rr_ratio=0.0,
                adjusted=False,
                adjustments=[reason],
                valid=False,
                rejection_reason=reason,
            )

        if cur_sl <= 0.0:
            return _reject(f"Non-positive stop_loss ({stop_loss}) cannot be synthesized safely")
        if cur_tp <= 0.0:
            return _reject(f"Non-positive take_profit ({take_profit}) cannot be synthesized safely")
        if is_buy:
            if cur_sl >= entry_price:
                return _reject(
                    f"Inverted BUY stop_loss ({cur_sl}) >= entry_price ({entry_price}); refusing silent flip"
                )
            if cur_tp > 0.0 and cur_tp <= entry_price:
                return _reject(
                    f"Inverted BUY take_profit ({cur_tp}) <= entry_price ({entry_price}); refusing silent flip"
                )
        else:
            if cur_sl <= entry_price:
                return _reject(
                    f"Inverted SELL stop_loss ({cur_sl}) <= entry_price ({entry_price}); refusing silent flip"
                )
            if cur_tp > 0.0 and cur_tp >= entry_price:
                return _reject(
                    f"Inverted SELL take_profit ({cur_tp}) >= entry_price ({entry_price}); refusing silent flip"
                )

        # 2. Stop Loss Floor Alignment (ATR Floor & Structural Invalidation Buffer)
        raw_sl_dist = abs(entry_price - cur_sl) if cur_sl > 0 else 0.0
        if preserve_exact_bracket:
            aligned_sl = round(cur_sl, decimals)
            aligned_tp = round(cur_tp, decimals)
            final_sl_dist = round(abs(entry_price - aligned_sl), decimals)
            final_tp_dist = round(abs(aligned_tp - entry_price), decimals)
            if final_sl_dist <= 0.0 or final_tp_dist <= 0.0:
                return _reject("Exact bracket SL or TP distance resolved to non-positive value")
            final_rr = final_tp_dist / final_sl_dist
            if (final_rr + 1e-6) < target_min_rr:
                return _reject(
                    f"Exact bracket R:R {final_rr:.3f} below minimum {target_min_rr:.2f} (refusing TP expansion)"
                )
            return OptimizedBrackets(
                symbol=symbol,
                direction=dir_clean,
                entry_price=round(entry_price, decimals),
                stop_loss=aligned_sl,
                take_profit=aligned_tp,
                risk_distance=final_sl_dist,
                reward_distance=final_tp_dist,
                rr_ratio=round(final_rr, 4),
                adjusted=False,
                adjustments=[],
            )
        effective_atr = float(atr) if atr is not None and atr > 0 else None

        # Determine structural buffer
        applied_buffer = 0.0
        if structural_buffer is not None and structural_buffer > 0:
            applied_buffer = float(structural_buffer)
        elif enforce_structural_buffer and effective_atr is not None:
            sym_upper = symbol.upper()
            is_commodity_or_crypto = any(k in sym_upper for k in ("XAU", "XTI", "XBR", "BTC"))
            buf_mult = 1.20 if is_commodity_or_crypto else 0.35
            applied_buffer = effective_atr * buf_mult

        min_sl_dist = 0.0
        if effective_atr is not None:
            min_sl_dist = effective_atr * max(0.5, float(min_sl_atr_multiplier))

        # Check ADR ceiling for SL if available
        adr_sl_ceiling: Optional[float] = None
        if adr_ctx and "target_sl_max_distance" in adr_ctx:
            try:
                adr_sl_ceiling = float(adr_ctx["target_sl_max_distance"])
            except TypeError, ValueError:
                adr_sl_ceiling = None

        effective_sl_ceiling = adr_sl_ceiling
        if adr_sl_ceiling is not None and min_sl_dist > 0:
            effective_sl_ceiling = max(adr_sl_ceiling, min_sl_dist * 1.25)
            min_sl_dist = min(min_sl_dist, effective_sl_ceiling * 0.85)

        target_sl_dist = raw_sl_dist
        if applied_buffer > 0:
            target_sl_dist = target_sl_dist + applied_buffer
            adjustments.append(
                f"Structural noise buffer (+{applied_buffer:.{decimals}f}) added to SL distance -> {target_sl_dist:.{decimals}f}"
            )

        if min_sl_dist > 0 and target_sl_dist < min_sl_dist:
            target_sl_dist = min_sl_dist
            adjustments.append(
                f"SL distance expanded from {raw_sl_dist:.{decimals}f} to ATR floor {target_sl_dist:.{decimals}f}"
            )
        elif effective_sl_ceiling is not None and target_sl_dist > (effective_sl_ceiling * 1.10):
            target_sl_dist = effective_sl_ceiling
            adjustments.append(
                f"SL distance capped from {raw_sl_dist:.{decimals}f} to ADR ceiling {target_sl_dist:.{decimals}f}"
            )

        if target_sl_dist <= 0:
            return _reject("Target SL distance resolved to non-positive value; refusing ATR fallback SL synthesis")

        # Calculate aligned SL price
        aligned_sl = (entry_price - target_sl_dist) if is_buy else (entry_price + target_sl_dist)
        aligned_sl = round(aligned_sl, decimals)
        final_sl_dist = round(abs(entry_price - aligned_sl), decimals)

        # 3. Take Profit Alignment (R:R & ADR Band)
        required_min_tp_dist = final_sl_dist * target_min_rr
        raw_tp_dist = abs(cur_tp - entry_price) if cur_tp > 0 else 0.0

        target_tp_dist = raw_tp_dist
        if target_tp_dist < required_min_tp_dist:
            target_tp_dist = required_min_tp_dist + (10**-decimals * 0.5)
            adjustments.append(
                f"TP distance expanded from {raw_tp_dist:.{decimals}f} to meet R:R >= {target_min_rr:.2f} ({target_tp_dist:.{decimals}f})"
            )

        # Harmonize with ADR Target Band if available
        if adr_ctx and "target_tp_min_distance" in adr_ctx and "target_tp_max_distance" in adr_ctx:
            try:
                adr_tp_min = float(adr_ctx["target_tp_min_distance"])
                adr_tp_max = float(adr_ctx["target_tp_max_distance"])
                tol = float(adr_ctx.get("band_tolerance_pct", 0.10))

                eff_tp_min = adr_tp_min * (1.0 - tol)
                eff_tp_max = adr_tp_max * (1.0 + tol)

                if target_tp_dist < eff_tp_min:
                    target_tp_dist = max(eff_tp_min, required_min_tp_dist)
                    adjustments.append(f"TP snapped to ADR min target band {eff_tp_min:.{decimals}f}")
                elif target_tp_dist > eff_tp_max:
                    if eff_tp_max >= required_min_tp_dist:
                        target_tp_dist = eff_tp_max
                        adjustments.append(f"TP capped to ADR max target band {eff_tp_max:.{decimals}f}")
            except (TypeError, ValueError) as exc:
                logger.debug("Ignoring invalid ADR TP constraint bounds: %s", exc)

        aligned_tp = (entry_price + target_tp_dist) if is_buy else (entry_price - target_tp_dist)
        aligned_tp = round(aligned_tp, decimals)
        final_tp_dist = round(abs(aligned_tp - entry_price), decimals)

        # Strict fail-closed verification of execution geometry
        if is_buy:
            if aligned_sl >= entry_price:
                raise ValueError(
                    f"Fail-closed: BUY stop_loss ({aligned_sl}) must be strictly below entry_price ({entry_price})"
                )
            if aligned_tp <= entry_price:
                raise ValueError(
                    f"Fail-closed: BUY take_profit ({aligned_tp}) must be strictly above entry_price ({entry_price})"
                )
        else:
            if aligned_sl <= entry_price:
                raise ValueError(
                    f"Fail-closed: SELL stop_loss ({aligned_sl}) must be strictly above entry_price ({entry_price})"
                )
            if aligned_tp >= entry_price:
                raise ValueError(
                    f"Fail-closed: SELL take_profit ({aligned_tp}) must be strictly below entry_price ({entry_price})"
                )

        final_rr = (final_tp_dist / final_sl_dist) if final_sl_dist > 0 else 0.0

        adjusted = len(adjustments) > 0 or aligned_sl != stop_loss or aligned_tp != take_profit

        return OptimizedBrackets(
            symbol=symbol,
            direction=dir_clean,
            entry_price=round(entry_price, decimals),
            stop_loss=aligned_sl,
            take_profit=aligned_tp,
            risk_distance=final_sl_dist,
            reward_distance=final_tp_dist,
            rr_ratio=round(final_rr, 2),
            adjusted=adjusted,
            adjustments=adjustments,
        )

    @classmethod
    def validate_bracket_coherence(
        cls,
        direction: str = "buy",
        entry: float = 0.0,
        sl: float = 0.0,
        tp: float = 0.0,
        min_rr: float = 1.0,
        max_rr: float = 10.0,
        **kwargs: Any,
    ) -> tuple[bool, str]:
        """
        Validates bracket geometric coherence and R:R bounds before order creation.
        Guarantees:
        1. Directional physics: Buy (SL < entry < TP), Sell (TP < entry < SL).
        2. Non-zero SL distance.
        3. R:R ratio within [min_rr, max_rr].
        """
        eff_entry = float(entry or kwargs.get("entry_price", 0.0))
        eff_sl = float(sl or kwargs.get("stop_loss", 0.0))
        eff_tp = float(tp or kwargs.get("take_profit", 0.0))
        dir_clean = str(direction).lower().strip()
        if eff_entry <= 0 or eff_sl <= 0 or eff_tp <= 0:
            return False, "non_positive_price"

        if dir_clean == "buy":
            if not (eff_sl < eff_entry < eff_tp):
                return False, f"incoherent_buy_geometry: SL={eff_sl}, Entry={eff_entry}, TP={eff_tp}"
            sl_dist = eff_entry - eff_sl
            tp_dist = eff_tp - eff_entry
        elif dir_clean == "sell":
            if not (eff_tp < eff_entry < eff_sl):
                return False, f"incoherent_sell_geometry: TP={eff_tp}, Entry={eff_entry}, SL={eff_sl}"
            sl_dist = eff_sl - eff_entry
            tp_dist = eff_entry - eff_tp
        else:
            return False, f"invalid_direction: {direction}"

        if sl_dist <= 1e-7:
            return False, "zero_sl_distance"

        rr = tp_dist / sl_dist
        if rr < min_rr:
            return False, f"sub_minimum_rr: {rr:.2f} < {min_rr:.2f}"
        if rr > max_rr:
            return False, f"excessive_rr: {rr:.2f} > {max_rr:.2f}"

        return True, "coherent"
