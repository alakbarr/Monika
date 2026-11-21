"""Typed per-asset evaluation context and async-task-local accessor."""

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set


@dataclass
class AssetEvaluationContext:
    """Typed context shared across per-asset evaluation components."""

    symbol: str
    session: Any = None
    settings: Dict[str, Any] = field(default_factory=dict)
    raw_bundle_data: Dict[str, Any] = field(default_factory=dict)
    precomputed_invariants: Dict[str, Any] = field(default_factory=dict)
    bracket_options: Optional[Dict[str, Any]] = None
    specialist_biases: Dict[str, Any] = field(default_factory=dict)
    specialist_confidence: float = 0.0
    specialist_trust: float = 0.0
    extra_context: str = ""
    prefetch_satisfied_tools: Set[str] = field(default_factory=set)
    multimodal_images: Optional[List[Dict[str, Any]]] = None


_ACTIVE_EVAL_CTX: ContextVar[Optional[AssetEvaluationContext]] = ContextVar(
    "active_asset_evaluation_context",
    default=None,
)


def set_active_evaluation_context(ctx: AssetEvaluationContext) -> Token[Optional[AssetEvaluationContext]]:
    """Bind an AssetEvaluationContext to the current async task."""
    return _ACTIVE_EVAL_CTX.set(ctx)


def reset_active_evaluation_context(token: Token[Optional[AssetEvaluationContext]]) -> None:
    """Restore the previous AssetEvaluationContext token."""
    _ACTIVE_EVAL_CTX.reset(token)


def get_active_evaluation_context(symbol: Optional[str] = None) -> Optional[AssetEvaluationContext]:
    """Return the active AssetEvaluationContext if bound (optionally matching symbol)."""
    ctx = _ACTIVE_EVAL_CTX.get()
    if ctx is None:
        return None
    if symbol and ctx.symbol != symbol:
        return None
    return ctx
