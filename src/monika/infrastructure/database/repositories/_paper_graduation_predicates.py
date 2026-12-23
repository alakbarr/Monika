"""Shared FR-5.3 SQL predicates: verified closed paper trades + strict Quant/AI track partition (SSOT)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, false, func, not_, or_

from monika.core.risk.sleeve_policy import QUANT_SLEEVE_IDS
from monika.domain.risk.evaluators.dual_track import (
    QUANT_DECISION_SOURCE_EXACT,
    QUANT_DECISION_SOURCE_PREFIX,
    TRACK_AI,
    TRACK_QUANT,
)

_FINITE_BOUND = 1e300


def quant_track_predicate(strategy_col: Any, source_col: Any) -> ColumnElement[bool]:
    """SQL mirror of ``dual_track.classify_track(...) == "quant"``."""
    sid = func.trim(func.coalesce(strategy_col, ""))
    src = func.lower(func.trim(func.coalesce(source_col, "")))
    return or_(
        sid.in_(sorted(QUANT_SLEEVE_IDS)),
        src == QUANT_DECISION_SOURCE_EXACT,
        src.startswith(QUANT_DECISION_SOURCE_PREFIX, autoescape=True),
    )


def track_predicate(track: str, strategy_col: Any, source_col: Any) -> ColumnElement[bool]:
    """Strict per-track predicate; unknown track fails closed (matches nothing)."""
    if track == TRACK_QUANT:
        return quant_track_predicate(strategy_col, source_col)
    if track == TRACK_AI:
        return not_(quant_track_predicate(strategy_col, source_col))
    return false()


def verified_closed_predicates(model: Any) -> tuple[ColumnElement[bool], ...]:
    """Only closed, ledger-verified (``accounting_status == "ok"``), finite-PnL paper rows may count."""
    pnl = model.pnl_pct
    return (
        model.status == "closed",
        model.accounting_status == "ok",
        pnl.is_not(None),
        pnl > -_FINITE_BOUND,
        pnl < _FINITE_BOUND,
    )


def paper_scope_predicates(
    model: Any,
    *,
    strategy_ids: Sequence[str] | None = None,
    track: str | None = None,
) -> tuple[ColumnElement[bool], ...]:
    """Optional strategy-id and track scoping shared by every graduation query."""
    out: list[ColumnElement[bool]] = []
    if strategy_ids:
        out.append(model.source_strategy_id.in_(tuple(strategy_ids)))
    if track:
        out.append(track_predicate(track, model.source_strategy_id, model.decision_source))
    return tuple(out)


__all__ = [
    "paper_scope_predicates",
    "quant_track_predicate",
    "track_predicate",
    "verified_closed_predicates",
]
