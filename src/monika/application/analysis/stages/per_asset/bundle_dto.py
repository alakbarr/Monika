"""Typed Stage 2 perception & microstructure bundle shared across prefetch, prescreen, and single-asset runner."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import math
from typing import Any


def _opt_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fv = float(val)
    except TypeError, ValueError:
        return None
    return fv if math.isfinite(fv) else None


@dataclass(frozen=True, slots=True)
class Stage2Bundle:
    """Immutable cross-stage Stage 2 telemetry and raw tool bundle."""

    symbol: str
    adx_h4: float | None = None
    regime_h4: str = "UNKNOWN"
    close_price: float | None = None
    atr_h4: float | None = None
    dxy: float | None = None
    vix: float | None = None
    spread_ratio: float | None = None
    vpin: float | None = None
    minutes_to_tier1_event: float | None = None
    priced_in_score: float | None = None
    triggers_detected: tuple[str, ...] = ()
    weekend_freeze: bool = False
    macro_regime: str = "NEUTRAL"
    orderbook_imbalance: float | None = None
    cvd: float | None = None
    kyle_lambda: float | None = None
    amihud_illiquidity: float | None = None
    roll_spread: float | None = None
    order_flow_mode: str = "unavailable"
    raw_tools: Mapping[str, Any] = field(default_factory=dict)

    def to_pretriage_snapshot(self) -> dict[str, object]:
        """Serialize deterministic fields for Stage 2 prescreen & Decision Model triage."""
        return {
            "symbol": self.symbol,
            "adx_h4": self.adx_h4,
            "regime_h4": self.regime_h4,
            "close_price": self.close_price,
            "atr_h4": self.atr_h4,
            "dxy": self.dxy,
            "vix": self.vix,
            "spread_ratio": self.spread_ratio,
            "vpin": self.vpin,
            "minutes_to_tier1_event": self.minutes_to_tier1_event,
            "priced_in_score": self.priced_in_score,
            "triggers_detected": list(self.triggers_detected),
            "weekend_freeze": self.weekend_freeze,
            "macro_regime": self.macro_regime,
            "orderbook_imbalance": self.orderbook_imbalance,
            "cvd": self.cvd,
            "kyle_lambda": self.kyle_lambda,
            "amihud_illiquidity": self.amihud_illiquidity,
            "roll_spread": self.roll_spread,
            "order_flow_mode": self.order_flow_mode,
        }

    @classmethod
    def from_raw_tools(
        cls,
        symbol: str,
        raw_tools: Mapping[str, Any] | None = None,
        *,
        weekend_freeze: bool = False,
        triggers_detected: tuple[str, ...] = (),
        macro_regime: str = "NEUTRAL",
    ) -> Stage2Bundle:
        """Build a typed Stage2Bundle safely from prefetched tool payloads."""
        tools = dict(raw_tools) if isinstance(raw_tools, Mapping) else {}
        h4_ind = tools.get("get_technical_indicators:H4")
        h4_map = h4_ind if isinstance(h4_ind, Mapping) else {}
        atr_raw = tools.get("get_atr:H4")
        atr_map = atr_raw if isinstance(atr_raw, Mapping) else {}
        dxy_raw = tools.get("get_dxy")
        dxy_map = dxy_raw if isinstance(dxy_raw, Mapping) else {}
        vix_raw = tools.get("get_vix")
        vix_map = vix_raw if isinstance(vix_raw, Mapping) else {}
        of_raw = tools.get("get_order_flow")
        of_map = of_raw if isinstance(of_raw, Mapping) else {}
        brief_raw = tools.get("get_fundamental_brief")
        brief_map = brief_raw if isinstance(brief_raw, Mapping) else {}

        return cls(
            symbol=str(symbol).strip().upper(),
            adx_h4=_opt_finite_float(h4_map.get("adx")),
            regime_h4=str(h4_map.get("regime") or "UNKNOWN"),
            close_price=_opt_finite_float(h4_map.get("close") or atr_map.get("close")),
            atr_h4=_opt_finite_float(atr_map.get("atr") or h4_map.get("atr")),
            dxy=_opt_finite_float(dxy_map.get("close") or dxy_map.get("value")),
            vix=_opt_finite_float(vix_map.get("close") or vix_map.get("value")),
            spread_ratio=_opt_finite_float(of_map.get("spread_ratio")),
            vpin=_opt_finite_float(of_map.get("vpin")),
            minutes_to_tier1_event=_opt_finite_float(tools.get("minutes_to_tier1_event")),
            priced_in_score=_opt_finite_float(brief_map.get("priced_in_score")),
            triggers_detected=tuple(triggers_detected),
            weekend_freeze=bool(weekend_freeze),
            macro_regime=str(brief_map.get("macro_regime") or macro_regime or "NEUTRAL"),
            orderbook_imbalance=_opt_finite_float(of_map.get("orderbook_imbalance")),
            cvd=_opt_finite_float(of_map.get("cvd")),
            kyle_lambda=_opt_finite_float(of_map.get("kyle_lambda")),
            amihud_illiquidity=_opt_finite_float(of_map.get("amihud_illiquidity")),
            roll_spread=_opt_finite_float(of_map.get("roll_spread")),
            order_flow_mode=str(of_map.get("order_flow_mode") or "unavailable"),
            raw_tools=tools,
        )


__all__ = ["Stage2Bundle"]
