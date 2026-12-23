"""Zero-Core-Harm 3-Track Portfolio Isolation, Track-Local CPPI, and Core Currency Reserve.

Implements empirically proven Opt1C / V8 Hardened partitioning:
  - Track ``core`` (HF9): 24 concurrent, 6.5% daily new heat, 22.0% open heat, 20% local CPPI floor.
  - Track ``satellite`` (Certified Catalog): 6 concurrent, 1.8% daily new heat, 4.5% open heat, 10% local CPPI floor.
  - Track ``ai_council`` (Track A+ / AI Agent): 4 concurrent, 1.5% daily new heat, 3.0% open heat, 10% local CPPI floor.
  - Core Currency Reserve: Core exclusively owns 2 JPY & 2 USD slots; Non-Core allows 0 JPY and at most 1 USD when total USD == 0.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import math
from typing import Any, Literal

from monika.core.risk.quant_scorecard import is_macro_council_source
from monika.core.risk.sleeve_policy import QUANT_SLEEVE_IDS
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.risk.cppi_governor import CppiDecision, evaluate_linear_cppi_multiplier

TrackId = Literal["core", "satellite", "ai_council"]

_ZERO = Decimal("0")
_CRISIS_HEDGE_FLOOR = Decimal("0.85")


@dataclass(frozen=True, slots=True)
class ThreeTrackBudget:
    """Immutable per-track risk and concurrency ceilings (pure Decimal)."""

    track: TrackId
    max_concurrent: int
    daily_new_heat_pct: Decimal
    max_open_heat_pct: Decimal
    cppi_dd_floor_pct: Decimal


DEFAULT_THREE_TRACK_BUDGETS: Mapping[TrackId, ThreeTrackBudget] = {
    "core": ThreeTrackBudget(
        track="core",
        max_concurrent=24,
        daily_new_heat_pct=Decimal("6.5"),
        max_open_heat_pct=Decimal("22.0"),
        cppi_dd_floor_pct=Decimal("20.0"),
    ),
    "satellite": ThreeTrackBudget(
        track="satellite",
        max_concurrent=6,
        daily_new_heat_pct=Decimal("1.8"),
        max_open_heat_pct=Decimal("4.5"),
        cppi_dd_floor_pct=Decimal("10.0"),
    ),
    "ai_council": ThreeTrackBudget(
        track="ai_council",
        max_concurrent=4,
        daily_new_heat_pct=Decimal("1.5"),
        max_open_heat_pct=Decimal("3.0"),
        cppi_dd_floor_pct=Decimal("10.0"),
    ),
}


def _safe_dec(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, float) and not math.isfinite(raw):
        return None
    try:
        val = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except InvalidOperation, ValueError:
        return None
    return val if val.is_finite() else None


def classify_three_track(
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> TrackId:
    """Classify a signal or open position into its isolated 3-track partition."""
    sid = str(source_strategy_id or "").strip().lower()
    if sid in QUANT_SLEEVE_IDS or sid == "crypto_donchian_h4":
        return "core"
    if (
        sid.startswith(("sat_", "custom_", "alpha_"))
        or str(decision_source or "").strip().lower() == "catalog_satellite"
    ):
        return "satellite"
    if is_macro_council_source(source_strategy_id, decision_source) or sid in (
        "ai_discretionary",
        "macro_regime_council",
    ):
        return "ai_council"
    dec = str(decision_source or "").strip().lower()
    if dec.startswith(("llm", "ai_", "macro_council")):
        return "ai_council"
    return "satellite" if sid else "ai_council"


def _extract_entry_symbol_and_track(entry: Any) -> tuple[str, TrackId]:
    if isinstance(entry, Mapping):
        sym = str(entry.get("symbol") or "").strip().upper()
        strat = entry.get("source_strategy_id") or entry.get("strategy_id")
        dec = entry.get("decision_source")
    else:
        sym = str(getattr(entry, "symbol", None) or "").strip().upper()
        strat = getattr(entry, "source_strategy_id", None) or getattr(entry, "strategy_id", None)
        dec = getattr(entry, "decision_source", None)
    return sym, classify_three_track(str(strat) if strat else None, str(dec) if dec else None)


def check_core_currency_reserve(
    open_entries: Sequence[Any],
    *,
    symbol: str,
    track: TrackId,
) -> tuple[bool, str]:
    """Enforce Core Currency Reserve: Core exclusively owns JPY/USD priority; Non-Core gets 0 JPY and <=1 USD if total USD==0."""
    if track == "core":
        return True, "core_currency_priority_granted"
    ccys = {str(c).upper() for c in get_symbol_currencies(symbol)}
    if "JPY" in ccys:
        return False, f"core_currency_reserve: non-core track '{track}' blocked on JPY symbol {symbol}"
    if "USD" in ccys:
        open_usd = 0
        for entry in open_entries:
            e_sym, _ = _extract_entry_symbol_and_track(entry)
            if e_sym and "USD" in {str(c).upper() for c in get_symbol_currencies(e_sym)}:
                open_usd += 1
        if open_usd >= 1:
            return (
                False,
                f"core_currency_reserve: non-core track '{track}' blocked on USD symbol {symbol} (open_usd={open_usd})",
            )
    return True, "core_currency_reserve_ok"


def check_three_track_admission(
    open_entries: Sequence[Any],
    *,
    symbol: str,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    candidate_risk_pct: Any = Decimal("0"),
    track_daily_heat_pct: Any = Decimal("0"),
    track_open_heat_pct: Any = Decimal("0"),
    budgets: Mapping[TrackId, ThreeTrackBudget] | None = None,
) -> tuple[bool, str]:
    """Fail-closed admission check across 3-track concurrency, daily/open heat, and Core Currency Reserve."""
    cand_r = _safe_dec(candidate_risk_pct)
    day_h = _safe_dec(track_daily_heat_pct)
    open_h = _safe_dec(track_open_heat_pct)
    if cand_r is None or day_h is None or open_h is None or cand_r < _ZERO or day_h < _ZERO or open_h < _ZERO:
        return False, "three_track_invalid_heat_fail_closed"

    track = classify_three_track(source_strategy_id, decision_source)
    eff_budgets = budgets or DEFAULT_THREE_TRACK_BUDGETS
    budget = eff_budgets[track]

    track_open_count = 0
    for entry in open_entries:
        _, e_track = _extract_entry_symbol_and_track(entry)
        if e_track == track:
            track_open_count += 1

    if track_open_count >= budget.max_concurrent:
        return False, f"three_track_concurrent_cap({track}={track_open_count}/{budget.max_concurrent})"
    if (day_h + cand_r) > budget.daily_new_heat_pct:
        return False, f"three_track_daily_heat_cap({track}={day_h + cand_r}%>{budget.daily_new_heat_pct}%)"
    if (open_h + cand_r) > budget.max_open_heat_pct:
        return False, f"three_track_open_heat_cap({track}={open_h + cand_r}%>{budget.max_open_heat_pct}%)"

    ok_ccy, reason_ccy = check_core_currency_reserve(open_entries, symbol=symbol, track=track)
    if not ok_ccy:
        return False, reason_ccy

    return True, f"three_track_ok({track}={track_open_count}/{budget.max_concurrent})"


def evaluate_track_local_cppi(
    *,
    track: TrackId,
    track_equity: Any,
    track_hwm_equity: Any,
    utc_now: datetime | None = None,
    crisis_hedge: bool = False,
    budgets: Mapping[TrackId, ThreeTrackBudget] | None = None,
    exempt_friday_cap: bool = False,
) -> CppiDecision:
    """Evaluate Track-Local CPPI strictly isolated per track (zero cross-track drawdown bleed)."""
    eff_budgets = budgets or DEFAULT_THREE_TRACK_BUDGETS
    budget = eff_budgets[track]
    dec = evaluate_linear_cppi_multiplier(
        current_equity=track_equity,
        hwm_equity=track_hwm_equity,
        utc_now=utc_now,
        dd_floor_pct=budget.cppi_dd_floor_pct,
        min_multiplier=Decimal("0.30"),
        max_boost_multiplier=Decimal("1.00") if track != "core" else Decimal("1.40"),
        exempt_friday_cap=exempt_friday_cap,
    )
    if crisis_hedge and dec.multiplier < _CRISIS_HEDGE_FLOOR:
        return CppiDecision(
            multiplier=_CRISIS_HEDGE_FLOOR,
            drawdown_frac=dec.drawdown_frac,
            friday_capped=dec.friday_capped,
            reason=f"crisis_hedge_floor({dec.reason})",
            nav=dec.nav,
            hwm_nav=dec.hwm_nav,
        )
    return dec
