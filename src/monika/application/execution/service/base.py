# ==============================================================================
# File: application/execution/service/base.py
# ==============================================================================

"""
Base typing infrastructure for modular execution service mixins.
Provides static attribute and cross-mixin method declarations during type-checking
without introducing any runtime overhead or metaclass conflicts.
"""

from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

if TYPE_CHECKING:
    import asyncio

    from monika.application.benchmark.trade_trajectory_logger import TradeTrajectoryLogger
    from monika.application.execution.effect_gate import EffectGate
    from monika.domain.entities.order import OrderEntity as Order
    from monika.domain.entities.order_status import OrderStatus
    from monika.domain.entities.position import PositionEntity as Position
    from monika.domain.execution.verification_engine import EvidenceFirstVerifier
    from monika.domain.risk.position_sizing import PositionSizer, SizingResult
    from monika.domain.risk.risk_gate import RiskGate

    AssetAnalysis = Any
    MT5Client = Any
    BrokerAdapter = Any
    RateThrottler = Any


class _ExecutionServiceMixinBase:
    """
    Type-checking base class for ExecutionService mixins.
    Attributes and cross-mixin methods are only declared during static analysis.
    At runtime, this class is an empty lightweight base.
    """

    if TYPE_CHECKING:
        settings: Dict[str, Any]
        mt5: MT5Client
        mt5_client: MT5Client
        sizer: PositionSizer
        gate: RiskGate
        risk_gate: RiskGate
        dry_run: bool
        broker_adapter: BrokerAdapter
        evidence_verifier: EvidenceFirstVerifier
        trajectory_logger: TradeTrajectoryLogger
        rate_throttler: RateThrottler
        effect_gate: EffectGate
        _ticket_locks: Dict[int, Any]
        _closing_tickets: set[int]
        _kill_lock: Any

        def get_ticket_lock(self, ticket: int) -> asyncio.Lock: ...

        # Cross-mixin methods provided by sibling mixins
        async def _count_open_positions(self, session: Any, symbol: Optional[str] = None) -> int: ...
        async def _get_dynamic_risk_percent(self, session: Any, symbol: str, base_risk_pct: float) -> float: ...
        async def _get_current_price(self, symbol: str, direction: str = "buy") -> Tuple[float, bool, float]: ...
        async def _get_equity(self) -> Optional[float]: ...
        async def _save_position(self, *args: Any, **kwargs: Any) -> Any: ...
        async def _transition_order_state(self, *args: Any, **kwargs: Any) -> Any: ...
        async def _handle_stop_loss_hit(self, *args: Any, **kwargs: Any) -> Any: ...
        async def _close_paper_position(self, *args: Any, **kwargs: Any) -> Any: ...
        async def _log_result(self, *args: Any, **kwargs: Any) -> Any: ...
        async def _execute_analysis_internal(self, *args: Any, **kwargs: Any) -> Any: ...
        async def execute_preplanned_order(self, *args: Any, **kwargs: Any) -> Any: ...


async def find_open_symbol_conflict(
    session: Any,
    *,
    symbol: str,
    req_slot: str | None,
    direction: str | None,
    is_paper: bool,
    settings: dict[str, Any] | None,
) -> Any | None:
    """Check open ``Position`` and (when ``is_paper``) ``PaperTradeRecord`` for slot or netting conflicts."""
    from sqlalchemy import select

    from monika.core.config.risk_defaults import DEFAULT_ALLOW_HEDGING
    from monika.core.risk.quant_scorecard import find_conflicting_exposure_row
    from monika.infrastructure.database.models import PaperTradeRecord, Position

    trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
    allow_hedging = bool(
        (trading_cfg if isinstance(trading_cfg, dict) else {}).get("allow_hedging", DEFAULT_ALLOW_HEDGING)
    )
    pos_res = await session.execute(
        select(
            Position.id,
            Position.source_strategy_id,
            Position.direction,
            Position.decision_source,
        ).where(
            Position.symbol == symbol,
            Position.status == "open",
            Position.is_paper == is_paper,
        )
    )
    conflict = find_conflicting_exposure_row(
        pos_res,
        req_slot=req_slot,
        req_direction=direction,
        allow_hedging=allow_hedging,
    )
    if conflict is not None or not is_paper:
        return conflict
    paper_res = await session.execute(
        select(
            PaperTradeRecord.id,
            PaperTradeRecord.source_strategy_id,
            PaperTradeRecord.direction,
            PaperTradeRecord.decision_source,
        ).where(
            PaperTradeRecord.symbol == symbol,
            PaperTradeRecord.status.in_(["open", "pending"]),
        )
    )
    return find_conflicting_exposure_row(
        paper_res,
        req_slot=req_slot,
        req_direction=direction,
        allow_hedging=allow_hedging,
    )


__all__ = ["_ExecutionServiceMixinBase", "find_open_symbol_conflict"]
