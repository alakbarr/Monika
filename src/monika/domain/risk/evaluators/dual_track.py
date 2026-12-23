"""Dual-track (Quant vs AI) hard-partition SSOT for ``decision_mode == "hybrid"``.

Pure helpers: track classification, per-track budgets (concurrent / daily heat / daily trades),
and FR-5.3 per-track graduation scoping. Every other decision mode passes through untouched.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from monika.core.risk.quant_scorecard import is_quantitative_source
from monika.core.risk.sleeve_policy import QUANT_SLEEVE_IDS

TrackName = Literal["quant", "ai"]
TRACK_QUANT: TrackName = "quant"
TRACK_AI: TrackName = "ai"
QUANT_DECISION_SOURCE_EXACT = "edge_registry"
QUANT_DECISION_SOURCE_PREFIX = "quant_"
LEGACY_BLOCKED_KEY = "auto_execute_paper_blocked"
SLEEVE_MIN_SAMPLE_FLOOR = 3
SLEEVE_MIN_SAMPLE_DIVISOR = 10

_METRIC_KEYS: Mapping[str, Mapping[str, str]] = {
    TRACK_QUANT: {
        "concurrent": "quant_max_concurrent",
        "heat": "quant_daily_new_entry_heat_pct",
        "trades": "quant_max_daily_trades",
    },
    TRACK_AI: {
        "concurrent": "ai_council_max_concurrent",
        "heat": "ai_daily_new_entry_heat_pct",
        "trades": "ai_max_daily_trades",
    },
}


def classify_track(source_strategy_id: str | None, decision_source: str | None) -> TrackName:
    """Classify a proposal/position/paper row as ``quant`` or ``ai`` (single SSOT; SQL mirrors this)."""
    if is_quantitative_source(decision_source):
        return TRACK_QUANT
    sid = str(source_strategy_id or "").strip()
    return TRACK_QUANT if sid in QUANT_SLEEVE_IDS else TRACK_AI


def is_hybrid_mode(settings: Mapping[str, Any] | None) -> bool:
    """True only when ``trading.decision_mode == "hybrid"``."""
    trading = settings.get("trading") if isinstance(settings, Mapping) else None
    mode = trading.get("decision_mode") if isinstance(trading, Mapping) else None
    return str(mode or "").strip().lower() == "hybrid"


def hybrid_track(
    settings: Mapping[str, Any] | None,
    source_strategy_id: str | None,
    decision_source: str | None,
) -> TrackName | None:
    """Return the candidate's track in hybrid mode, else ``None`` (pass-through for other modes)."""
    if not is_hybrid_mode(settings):
        return None
    if source_strategy_id is None and decision_source is None:
        return None
    return classify_track(source_strategy_id, decision_source)


def _to_decimal(raw: object) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        dec = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except InvalidOperation, ValueError, TypeError:
        return None
    return dec if dec.is_finite() else None


def track_cap_configured(risk_cfg: Mapping[str, Any] | None, track: TrackName, metric: str) -> bool:
    """True when the per-track budget key for ``metric`` is present in ``risk_cfg``."""
    return isinstance(risk_cfg, Mapping) and risk_cfg.get(_METRIC_KEYS[track][metric]) is not None


def evaluate_track_limit(
    risk_cfg: Mapping[str, Any] | None,
    track: TrackName,
    metric: str,
    used: object,
    proposed: object = 1,
) -> tuple[bool, str]:
    """Fail-closed ``used + proposed <= cap`` check for ``metric`` in {concurrent, heat, trades}."""
    key = _METRIC_KEYS[track][metric]
    raw_cap = risk_cfg.get(key) if isinstance(risk_cfg, Mapping) else None
    if raw_cap is None:
        return True, f"{track}_{metric}_budget_unconfigured"
    cap = _to_decimal(raw_cap)
    used_dec = _to_decimal(used)
    prop_dec = _to_decimal(proposed)
    if cap is None or cap <= 0 or used_dec is None or prop_dec is None or used_dec < 0 or prop_dec < 0:
        return False, f"{track} track {metric} budget unverifiable: {key}={raw_cap!r} used={used!r} (fail-closed)"
    projected = used_dec + prop_dec
    if projected > cap:
        return False, f"{track} track {metric} budget exceeded: {float(projected):g} > {key}={float(cap):g}"
    return True, f"{track}_{metric}={float(projected):g}/{float(cap):g}"


def _entry_track(entry: Any) -> TrackName:
    if isinstance(entry, Mapping):
        sid, dec = entry.get("source_strategy_id") or entry.get("strategy_id"), entry.get("decision_source")
    else:
        sid, dec = getattr(entry, "source_strategy_id", None), getattr(entry, "decision_source", None)
    return classify_track(sid, dec)


def count_track_entries(entries: Iterable[Any], track: TrackName) -> int:
    """Count open/pending exposure entries (dict or object rows) belonging to ``track``."""
    return sum(1 for entry in entries if _entry_track(entry) == track)


def per_sleeve_min_sample(min_trades: int) -> int:
    """Minimum verified closed paper trades each active sleeve needs before live readiness."""
    if min_trades <= 0:
        return 0
    return min(min_trades, max(SLEEVE_MIN_SAMPLE_FLOOR, math.ceil(min_trades / SLEEVE_MIN_SAMPLE_DIVISOR)))


def graduation_tracks(settings: Mapping[str, Any] | None) -> tuple[TrackName, ...]:
    """Tracks that must each graduate independently (hybrid only; legacy modes stay unscoped)."""
    return (TRACK_QUANT, TRACK_AI) if is_hybrid_mode(settings) else ()


def scoped_blocked_key(track: str | None) -> str:
    """``auto_execute_paper_blocked:{track}`` for a track, legacy un-scoped key when unspecified."""
    return f"{LEGACY_BLOCKED_KEY}:{track}" if track else LEGACY_BLOCKED_KEY


def evaluate_sleeve_readiness(closed_count: int, min_trades: int, strategy_id: str) -> tuple[bool, str]:
    """Require a minimum verified sample per active sleeve (blocks piggybacking on another sleeve)."""
    req = per_sleeve_min_sample(min_trades)
    if closed_count < req:
        return False, f"Sleeve '{strategy_id}' has {closed_count}/{req} verified closed paper trades."
    return True, f"sleeve_{strategy_id}={closed_count}/{req}"


def count_verified_pnl_rows(pnl_rows: Iterable[tuple[float | None, float | None]]) -> tuple[int, int]:
    """Count (closed, wins) ignoring any row whose pnl_pct is non-finite (NaN/Inf)."""
    closed = 0
    wins = 0
    for pnl_usd, pnl_pct in pnl_rows:
        if pnl_pct is not None and not math.isfinite(pnl_pct):
            continue
        if pnl_pct is None and pnl_usd is not None and not math.isfinite(pnl_usd):
            continue
        closed += 1
        if (pnl_pct is not None and pnl_pct > 0) or (pnl_pct is None and pnl_usd is not None and pnl_usd > 0):
            wins += 1
    return closed, wins


async def check_hybrid_daily_trades(
    repo: Any,
    session: Any,
    settings: Mapping[str, Any] | None,
    *,
    is_paper: bool,
    today_start: Any,
    today_end: Any,
    source_strategy_id: str | None,
    decision_source: str | None,
) -> tuple[bool, str]:
    """Enforce global + per-track daily trade cap in hybrid mode; global-only otherwise."""
    live_today, paper_today = await repo.count_daily_positions_and_paper_trades(
        today_start=today_start, today_end=today_end, session=session
    )
    today_trades = paper_today if is_paper else live_today
    trade_label = "paper" if is_paper else "live"
    risk_cfg = (settings.get("trading") or {}).get("risk") or {} if isinstance(settings, Mapping) else {}
    max_daily_trades = risk_cfg.get("max_daily_trades", 3)
    if today_trades >= max_daily_trades:
        return (
            False,
            f"Daily {trade_label} trade limit reached: {today_trades}/{max_daily_trades} trades opened today.",
        )
    track = hybrid_track(settings, source_strategy_id, decision_source)
    if track is not None and track_cap_configured(risk_cfg, track, "trades"):
        t_live, t_paper = await repo.count_daily_positions_and_paper_trades(
            today_start=today_start, today_end=today_end, session=session, track=track
        )
        ok_t, reason_t = evaluate_track_limit(risk_cfg, track, "trades", t_paper if is_paper else t_live, 1)
        if not ok_t:
            return False, reason_t
    return True, f"daily_{trade_label}_trades={today_trades}/{max_daily_trades}"


def check_hybrid_concurrent(
    settings: Mapping[str, Any] | None,
    entries: Iterable[Any],
    *,
    source_strategy_id: str | None,
    decision_source: str | None,
) -> tuple[bool, str]:
    """Enforce per-track concurrent cap in hybrid mode; pass-through otherwise."""
    risk_cfg = (settings.get("trading") or {}).get("risk") or {} if isinstance(settings, Mapping) else {}
    track = hybrid_track(settings, source_strategy_id, decision_source)
    if track is None or not track_cap_configured(risk_cfg, track, "concurrent"):
        return True, "hybrid_concurrent_na"
    return evaluate_track_limit(risk_cfg, track, "concurrent", count_track_entries(entries, track), 1)


__all__ = [
    "LEGACY_BLOCKED_KEY",
    "QUANT_DECISION_SOURCE_EXACT",
    "QUANT_DECISION_SOURCE_PREFIX",
    "TRACK_AI",
    "TRACK_QUANT",
    "TrackName",
    "check_hybrid_concurrent",
    "check_hybrid_daily_trades",
    "classify_track",
    "count_track_entries",
    "count_verified_pnl_rows",
    "evaluate_sleeve_readiness",
    "evaluate_track_limit",
    "graduation_tracks",
    "hybrid_track",
    "is_hybrid_mode",
    "per_sleeve_min_sample",
    "scoped_blocked_key",
    "track_cap_configured",
]
