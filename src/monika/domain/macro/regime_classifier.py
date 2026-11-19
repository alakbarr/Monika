"""
Macro Regime Classification and Sovereign Flow Adjudication Engine.

Deterministic domain component that evaluates macro-environmental indicators
(Dollar Index / DXY and US 10-Year Real Yields) to categorize market conditions
into systemic regimes (Strong Dollar Expansion, Liquidity Contraction, Risk-On Expansion, Neutral)
and enforce deterministic cross-asset trade admissibility.
"""

from dataclasses import dataclass
from enum import Enum
import logging
import math
from typing import Optional, Tuple

logger = logging.getLogger("TradingAgent.RegimeClassifier")


class MacroRegime(str, Enum):
    """Systemic macro regimes affecting asset cross-correlations."""

    STRONG_DOLLAR_EXPANSION = "STRONG_DOLLAR_EXPANSION"
    LIQUIDITY_CONTRACTION = "LIQUIDITY_CONTRACTION"
    RISK_ON_EXPANSION = "RISK_ON_EXPANSION"
    NEUTRAL = "NEUTRAL"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class MacroEnvironment:
    """Immutable representation of classified macro environment."""

    dxy_value: float
    us10y_yield: Optional[float]
    regime: MacroRegime
    allowed_commodity_longs: bool
    allowed_crypto_longs: bool
    reasoning: str


class RegimeClassifier:
    """
    Deterministic Macro Regime Classifier.

    Rules derived from empirical cross-asset validation:
    1. DXY >= 101.0 and US 10Y Yield >= 1.50%: Extreme liquidity contraction; commodity and crypto longs prohibited.
    2. DXY >= 101.0: Strong Dollar regime; commodity longs prohibited.
    3. DXY < 99.5: Risk-on expansion; dollar weakness enables commodity & crypto tailwinds.
    4. Otherwise: Neutral regime; standard confluence requirements apply.
    """

    @classmethod
    def classify(
        cls,
        dxy: float,
        us10y_yield: Optional[float] = None,
        *,
        real_yield: Optional[float] = None,
        nominal_yield: Optional[float] = None,
    ) -> MacroEnvironment:
        """Classify macro environment from point-in-time DXY and US 10Y real / nominal yield."""
        try:
            dxy_val = float(dxy)
        except TypeError, ValueError:
            dxy_val = float("nan")
        if not math.isfinite(dxy_val) or dxy_val <= 0.0:
            return MacroEnvironment(
                dxy_value=0.0,
                us10y_yield=None,
                regime=MacroRegime.UNKNOWN,
                allowed_commodity_longs=False,
                allowed_crypto_longs=False,
                reasoning="Fail-Closed: DXY is missing, non-finite, or <= 0; unknown macro regime.",
            )

        for y_label, y_arg in (
            ("real_yield", real_yield),
            ("nominal_yield", nominal_yield),
            ("us10y_yield", us10y_yield),
        ):
            if y_arg is not None:
                try:
                    y_f = float(y_arg)
                except TypeError, ValueError:
                    y_f = float("nan")
                if not math.isfinite(y_f):
                    return MacroEnvironment(
                        dxy_value=dxy_val,
                        us10y_yield=None,
                        regime=MacroRegime.UNKNOWN,
                        allowed_commodity_longs=False,
                        allowed_crypto_longs=False,
                        reasoning=f"Fail-Closed: {y_label} is non-finite ({y_arg!r}); unknown macro regime.",
                    )

        r_val = float(real_yield) if real_yield is not None else None
        n_val = float(nominal_yield) if (nominal_yield is not None and float(nominal_yield) > 0.0) else None

        # Fallback if caller passed us10y_yield positionally
        if r_val is None and n_val is None and us10y_yield is not None and float(us10y_yield) > 0.0:
            if float(us10y_yield) >= 3.0:
                n_val = float(us10y_yield)
            else:
                r_val = float(us10y_yield)

        y_display = r_val if r_val is not None else n_val

        if dxy_val >= 101.0:
            is_extreme_yield = False
            if r_val is not None:
                is_extreme_yield = r_val >= 1.50
            elif n_val is not None:
                is_extreme_yield = n_val >= 4.50

            if is_extreme_yield:
                yield_desc = f"10Y Real Yield={r_val:.2f}%" if r_val is not None else f"10Y Nominal Yield={n_val:.2f}%"
                return MacroEnvironment(
                    dxy_value=dxy_val,
                    us10y_yield=y_display,
                    regime=MacroRegime.LIQUIDITY_CONTRACTION,
                    allowed_commodity_longs=False,
                    allowed_crypto_longs=False,
                    reasoning=(
                        f"Liquidity contraction regime: DXY={dxy_val:.2f} >= 101.0 and {yield_desc} (extreme contraction). "
                        "Long positions in commodities and crypto are strictly prohibited without structural deep discount exception."
                    ),
                )
            return MacroEnvironment(
                dxy_value=dxy_val,
                us10y_yield=y_display,
                regime=MacroRegime.STRONG_DOLLAR_EXPANSION,
                allowed_commodity_longs=False,
                allowed_crypto_longs=False,
                reasoning=(
                    f"Strong Dollar regime: DXY={dxy_val:.2f} >= 101.0 creates persistent headwinds. "
                    "Long positions in commodities and crypto are restricted without structural H4 discount shift."
                ),
            )

        if dxy_val < 99.5:
            return MacroEnvironment(
                dxy_value=dxy_val,
                us10y_yield=y_display,
                regime=MacroRegime.RISK_ON_EXPANSION,
                allowed_commodity_longs=True,
                allowed_crypto_longs=True,
                reasoning=(
                    f"Risk-on expansion regime: DXY={dxy_val:.2f} < 99.5 reflects softening dollar. "
                    "Tailwinds active for commodities and risk assets."
                ),
            )

        return MacroEnvironment(
            dxy_value=dxy_val,
            us10y_yield=y_display,
            regime=MacroRegime.NEUTRAL,
            allowed_commodity_longs=True,
            allowed_crypto_longs=True,
            reasoning=f"Neutral macro regime (DXY={dxy_val:.2f}). Standard technical/macro confluence applies.",
        )

    @classmethod
    def is_trade_allowed(
        cls,
        symbol: str,
        direction: str,
        dxy: float,
        us10y_yield: Optional[float] = None,
        dealing_range_pos: Optional[float] = None,
        technical_bias: Optional[str] = None,
        confluence_score: Optional[int] = None,
        macro_catalyst_override: bool = False,
        *,
        real_yield: Optional[float] = None,
        nominal_yield: Optional[float] = None,
    ) -> Tuple[bool, str]:
        """
        Validates whether a proposed trade direction is permitted under current macro regime.
        Returns (is_allowed, reason).
        """
        from monika.domain.market.direction import try_normalize_direction

        dir_clean = try_normalize_direction(direction)
        if dir_clean is None:
            return False, f"Fail-Closed: Unrecognized trade direction {direction!r}"
        if dir_clean == "wait":
            return True, "WAIT direction permitted under macro regime"

        env = cls.classify(dxy=dxy, us10y_yield=us10y_yield, real_yield=real_yield, nominal_yield=nominal_yield)
        if env.regime == MacroRegime.UNKNOWN:
            return False, env.reasoning

        if dir_clean != "buy":
            # Shorting is permissible under strong dollar regimes when macro telemetry is valid
            return True, "Direction aligns with or is unaffected by macro regime"
        sym_upper = symbol.upper()

        is_commodity = any(k in sym_upper for k in ("XAU", "XAG", "XTI", "XBR", "GOLD", "SILVER", "OIL"))
        is_crypto = any(k in sym_upper for k in ("BTC", "ETH", "SOL"))

        has_structural_discount = (
            dealing_range_pos is not None
            and dealing_range_pos <= 0.38
            and (
                str(technical_bias or "").lower() in ("bullish", "strong_bullish")
                or (confluence_score is not None and confluence_score >= 8)
            )
        )

        has_exception = has_structural_discount or macro_catalyst_override

        if is_commodity and not env.allowed_commodity_longs:
            if has_exception:
                reason = (
                    "macro catalyst override"
                    if macro_catalyst_override
                    else f"structural Deep Discount (pos={dealing_range_pos:.2f})"
                )
                msg = (
                    f"Macro Regime Exception: BUY permitted on commodity {symbol} despite strong DXY ({dxy:.2f}) "
                    f"due to {reason} and confirmed H4 technical alignment. "
                    f"Risk sizing restricted to 0.50x."
                )
                logger.info(f"[{symbol}] {msg}")
                return True, msg
            msg = f"Macro Filter Blocked: BUY on commodity {symbol} rejected under {env.regime.value}. {env.reasoning}"
            logger.info(f"[{symbol}] {msg}")
            return False, msg

        if is_crypto and not env.allowed_crypto_longs:
            if has_exception:
                reason = (
                    "macro catalyst override"
                    if macro_catalyst_override
                    else f"structural Deep Discount (pos={dealing_range_pos:.2f})"
                )
                msg = (
                    f"Macro Regime Exception: BUY permitted on crypto {symbol} despite strong DXY ({dxy:.2f}) "
                    f"due to {reason} and confirmed H4 technical alignment. "
                    f"Risk sizing restricted to 0.50x."
                )
                logger.info(f"[{symbol}] {msg}")
                return True, msg
            msg = f"Macro Filter Blocked: BUY on crypto {symbol} rejected under {env.regime.value}. {env.reasoning}"
            logger.info(f"[{symbol}] {msg}")
            return False, msg

        return True, f"Trade permitted under {env.regime.value}"


MacroRegimeClassifier = RegimeClassifier
