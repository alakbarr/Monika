# ==============================================================================
# File: domain/entities/position.py
# ==============================================================================

"""
Position Domain Entity.

Pure domain representation of an open or closed trading position,
completely decoupled from SQLAlchemy database models and sessions.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

import monika.core.primitives.clock as clock


class PositionEntity(BaseModel):
    """Pure domain entity representing a trading position."""

    model_config = ConfigDict(from_attributes=True, arbitrary_types_allowed=True)

    id: Optional[int] = None
    order_id: Optional[str] = None
    analysis_id: Optional[int] = None
    mt5_ticket: Optional[int] = None
    symbol: str
    direction: str  # buy, sell
    volume: float
    initial_volume: Optional[float] = None
    requested_volume: Optional[float] = None
    entry_price: float
    sl: Optional[float] = None
    tp: Optional[float] = None
    slippage_pips: Optional[float] = 0.0
    partially_filled: Optional[bool] = False
    opened_at: datetime = Field(default_factory=clock.now)
    closed_at: Optional[datetime] = None
    status: str = "open"  # open, closed
    pnl: Optional[float] = None
    pnl_pct: Optional[float] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    accounting_status: Optional[str] = None
    is_paper: bool = True
    pair_group_id: Optional[str] = None
    trailing_override_json: Optional[str] = None
    mae_pips: Optional[float] = None
    mfe_pips: Optional[float] = None
    sl_slippage_pips: Optional[float] = 0.0
    entry_session: Optional[str] = None
    market_regime: Optional[str] = None
    source_strategy_id: Optional[str] = None
    decision_source: Optional[str] = None

    @model_validator(mode="after")
    def validate_invariants(self) -> PositionEntity:
        if not math.isfinite(self.volume) or self.volume <= 0:
            raise ValueError(f"Position volume must be finite and > 0, got {self.volume}")
        if not math.isfinite(self.entry_price) or self.entry_price <= 0:
            raise ValueError(f"Position entry_price must be finite and > 0, got {self.entry_price}")
        if self.direction.lower() not in ("buy", "sell"):
            raise ValueError(f"Position direction must be buy or sell, got {self.direction}")
        if self.sl is not None and (not math.isfinite(self.sl) or self.sl <= 0):
            raise ValueError(f"Position sl must be finite and > 0 if provided, got {self.sl}")
        if self.tp is not None and (not math.isfinite(self.tp) or self.tp <= 0):
            raise ValueError(f"Position tp must be finite and > 0 if provided, got {self.tp}")
        return self

    @property
    def ticket(self) -> Optional[int]:
        """Convenience alias for mt5_ticket."""
        return self.mt5_ticket

    @property
    def stop_loss(self) -> Optional[float]:
        """Convenience alias for sl."""
        return self.sl

    @property
    def take_profit(self) -> Optional[float]:
        """Convenience alias for tp."""
        return self.tp

    @classmethod
    def from_orm(cls, obj: Any) -> PositionEntity:
        """Create domain PositionEntity from ORM model or compatible object."""
        if obj is None:
            raise ValueError("Cannot convert None to PositionEntity")
        if isinstance(obj, cls):
            return obj

        ent: PositionEntity
        try:
            ent = cls.model_validate(obj, from_attributes=True)
        except Exception as err:

            def _clean(val: Any) -> Any:
                if val is None or callable(val):
                    return None
                return val

            raw_symbol = _clean(getattr(obj, "symbol", None))
            raw_entry = _clean(getattr(obj, "entry_price", None))
            raw_vol = _clean(getattr(obj, "volume", None))
            raw_dir = _clean(getattr(obj, "direction", None))

            if not raw_symbol or raw_entry is None or raw_vol is None or not raw_dir:
                raise ValueError(f"Cannot convert object to PositionEntity (missing mandatory fields): {obj}") from err

            try:
                entry_price_val = float(raw_entry)
                volume_val = float(raw_vol)
            except (TypeError, ValueError) as conv_err:
                raise ValueError(
                    f"Cannot convert object to PositionEntity (invalid numeric values): {obj}"
                ) from conv_err

            if volume_val <= 0 or entry_price_val <= 0:
                raise ValueError(
                    f"Cannot convert object to PositionEntity (volume={volume_val} and entry_price={entry_price_val} must be positive): {obj}"
                ) from err

            raw_paper = getattr(obj, "is_paper", None)
            eff_paper = bool(raw_paper) if raw_paper is not None else False

            ent = cls(
                id=_clean(getattr(obj, "id", None)),
                order_id=_clean(getattr(obj, "order_id", None)),
                analysis_id=_clean(getattr(obj, "analysis_id", None)),
                mt5_ticket=int(_clean(getattr(obj, "mt5_ticket", None) or getattr(obj, "ticket", None)) or 0),
                symbol=str(raw_symbol),
                direction=str(raw_dir).lower(),
                volume=volume_val,
                initial_volume=_clean(getattr(obj, "initial_volume", None)),
                requested_volume=_clean(getattr(obj, "requested_volume", None)),
                entry_price=entry_price_val,
                sl=_clean(getattr(obj, "sl", None)),
                tp=_clean(getattr(obj, "tp", None)),
                slippage_pips=float(_clean(getattr(obj, "slippage_pips", None)) or 0.0),
                partially_filled=bool(_clean(getattr(obj, "partially_filled", None)) or False),
                opened_at=_clean(getattr(obj, "opened_at", None)) or clock.now(),
                closed_at=_clean(getattr(obj, "closed_at", None)),
                status=str(_clean(getattr(obj, "status", None)) or "open"),
                pnl=_clean(getattr(obj, "pnl", None)),
                pnl_pct=_clean(getattr(obj, "pnl_pct", None)),
                is_paper=eff_paper,
                pair_group_id=_clean(getattr(obj, "pair_group_id", None)),
                trailing_override_json=_clean(getattr(obj, "trailing_override_json", None)),
                mae_pips=_clean(getattr(obj, "mae_pips", None)),
                mfe_pips=_clean(getattr(obj, "mfe_pips", None)),
                sl_slippage_pips=float(_clean(getattr(obj, "sl_slippage_pips", None)) or 0.0),
                entry_session=_clean(getattr(obj, "entry_session", None)),
                market_regime=_clean(getattr(obj, "market_regime", None)),
                source_strategy_id=_clean(getattr(obj, "source_strategy_id", None)),
                decision_source=_clean(getattr(obj, "decision_source", None)),
            )

        if getattr(obj, "is_paper", None) is None:
            ent.is_paper = False
        return ent

    def to_dict(self) -> Dict[str, Any]:
        """Convert entity to a plain dictionary."""
        return self.model_dump()
