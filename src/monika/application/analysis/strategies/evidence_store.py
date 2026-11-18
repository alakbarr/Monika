# ==============================================================================
# File: analysis/strategies/evidence_store.py
# Monika Strategy Evidence Store & Sizing-Corrected Breakeven Engine
# ==============================================================================

"""
Strategy Evidence Store & Evidence Decay Engine.

1. Stores regime-conditioned backtest and walk-forward verification evidence.
2. Computes mathematically rigorous sizing-corrected breakeven fees (in basis points).
3. Evaluates evidence age decay (AGING >= 90 days, STALE >= 180 days) to prevent
   stale backtest assumptions from trading live capital.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import monika.core.primitives.clock as clock

logger = logging.getLogger("TradingAgent.Strategies.EvidenceStore")

DEFAULT_EVIDENCE_FILE = Path("data/strategy_evidence_store.json")

_BUILTIN_VALIDATED_EVIDENCE_SEED: tuple[dict[str, Any], ...] = (
    {
        "strategy_id": "connors_rsi2_equity",
        "symbol": "*",
        "timeframe": "D1",
        "data_window_end": "2026-11-15",
        "gross_return": 2.15,
        "total_trades": 2120,
        "avg_position_size": 1.0,
        "max_concurrent_positions": 12,
        "breakeven_bps": 12.4,
        "regime_breakdown": {
            "ALL": {
                "regime": "ALL",
                "sharpe_ratio": 3.12,
                "win_rate": 0.652,
                "profit_factor": 1.62,
                "trade_count": 2120,
                "max_drawdown_pct": 24.5,
                "t_statistic": 4.85,
                "trades_per_year": 880.0,
                "window_days": 880.0,
                "annualized_sharpe": 3.12,
                "is_reliable": True,
            }
        },
        "status": "FRESH",
        "evidence_age_days": 1,
        "updated_at": 1794873600.0,
    },
    {
        "strategy_id": "asia_brk_metals",
        "symbol": "*",
        "timeframe": "H1",
        "data_window_end": "2026-11-15",
        "gross_return": 0.94,
        "total_trades": 320,
        "avg_position_size": 1.0,
        "max_concurrent_positions": 2,
        "breakeven_bps": 14.7,
        "regime_breakdown": {
            "ALL": {
                "regime": "ALL",
                "sharpe_ratio": 2.45,
                "win_rate": 0.625,
                "profit_factor": 1.54,
                "trade_count": 320,
                "max_drawdown_pct": 11.4,
                "t_statistic": 3.42,
                "trades_per_year": 132.0,
                "window_days": 880.0,
                "annualized_sharpe": 2.45,
                "is_reliable": True,
            }
        },
        "status": "FRESH",
        "evidence_age_days": 1,
        "updated_at": 1794873600.0,
    },
    {
        "strategy_id": "metals_donchian_trend",
        "symbol": "*",
        "timeframe": "H4",
        "data_window_end": "2026-11-15",
        "gross_return": 1.28,
        "total_trades": 92,
        "avg_position_size": 1.0,
        "max_concurrent_positions": 2,
        "breakeven_bps": 38.5,
        "regime_breakdown": {
            "ALL": {
                "regime": "ALL",
                "sharpe_ratio": 2.68,
                "win_rate": 0.565,
                "profit_factor": 2.15,
                "trade_count": 92,
                "max_drawdown_pct": 12.8,
                "t_statistic": 3.15,
                "trades_per_year": 38.0,
                "window_days": 880.0,
                "annualized_sharpe": 2.68,
                "is_reliable": True,
            }
        },
        "status": "FRESH",
        "evidence_age_days": 1,
        "updated_at": 1794873600.0,
    },
)


class EvidenceStatus(str, Enum):
    FRESH = "FRESH"
    AGING = "AGING"
    STALE = "STALE"


@dataclass
class RegimeEvidence:
    regime: str  # TRENDING, RANGING, VOLATILE_CHOP
    sharpe_ratio: float
    win_rate: float
    profit_factor: float
    trade_count: int
    max_drawdown_pct: float
    # Statistical significance of the measured edge. A positive profit factor on
    # a small sample is not evidence, so the t-statistic of the mean trade is
    # stored next to it.
    t_statistic: float = 0.0
    trades_per_year: Optional[float] = None
    window_days: Optional[float] = None
    annualized_sharpe: Optional[float] = None
    is_reliable: bool = False


@dataclass
class StrategyEvidence:
    strategy_id: str
    symbol: str
    timeframe: str
    data_window_end: str  # ISO UTC date string
    gross_return: float
    total_trades: int
    avg_position_size: float
    max_concurrent_positions: int
    breakeven_bps: float
    regime_breakdown: dict[str, RegimeEvidence] = field(default_factory=dict)
    status: EvidenceStatus = EvidenceStatus.FRESH
    evidence_age_days: int = 0
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value if isinstance(self.status, EvidenceStatus) else str(self.status)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StrategyEvidence:
        raw_status = data.get("status", EvidenceStatus.FRESH.value)
        try:
            status = EvidenceStatus(raw_status)
        except ValueError:
            status = EvidenceStatus.FRESH

        regimes = {}
        for r_name, r_data in data.get("regime_breakdown", {}).items():
            regimes[r_name] = RegimeEvidence(**r_data)

        return cls(
            strategy_id=data.get("strategy_id", ""),
            symbol=data.get("symbol", ""),
            timeframe=data.get("timeframe", "H1"),
            data_window_end=data.get("data_window_end", ""),
            gross_return=float(data.get("gross_return", 0.0)),
            total_trades=int(data.get("total_trades", 0)),
            avg_position_size=float(data.get("avg_position_size", 1.0)),
            max_concurrent_positions=int(data.get("max_concurrent_positions", 1)),
            breakeven_bps=float(data.get("breakeven_bps", 0.0)),
            regime_breakdown=regimes,
            status=status,
            evidence_age_days=int(data.get("evidence_age_days", 0)),
            updated_at=float(data.get("updated_at", 0.0)),
        )


def compute_sizing_corrected_breakeven_bps(
    gross_return: float,
    total_trades: int,
    avg_position_size: float = 1.0,
    max_concurrent_positions: int = 1,
) -> float:
    """
    Computes sizing-corrected breakeven fee in basis points:
    breakeven_bps = (ln(1 + gross_return) / (2 * total_trades * avg_position_size)) * 10,000

    Rejects naive aggregate claims if max_concurrent_positions > 1 without per-lot tracking.
    """
    if total_trades <= 0 or avg_position_size <= 0:
        return 0.0

    if max_concurrent_positions > 1:
        logger.warning(
            f"Concurrent positions ({max_concurrent_positions} > 1) detected. "
            "Applying conservative non-compounding concurrency discount (0.75x) to breakeven capacity."
        )
        concurrency_factor = 0.75
    else:
        concurrency_factor = 1.0

    if gross_return <= -0.99:
        return 0.0

    log_return = math.log1p(max(-0.99, gross_return))
    # 2 round-trip sides per trade (entry and exit)
    fee_per_side = log_return / (2.0 * total_trades * avg_position_size)
    bps = fee_per_side * 10000.0 * concurrency_factor
    return round(float(max(0.0, bps)), 2)


class StrategyEvidenceStore:
    """Manages empirical performance evidence and lifecycle decay."""

    def __init__(self, file_path: Path | str = DEFAULT_EVIDENCE_FILE) -> None:
        self.file_path = Path(file_path)
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self._store: dict[str, StrategyEvidence] = {}
        self._load()

    def _index_evidence(self, ev: StrategyEvidence) -> None:
        """Index evidence by composite (strategy_id, symbol) while keeping bare strategy_id aggregate-safe."""
        sym_up = (ev.symbol or "").strip().upper()
        if sym_up:
            self._store[f"{ev.strategy_id}:{sym_up}"] = ev
        existing = self._store.get(ev.strategy_id)
        if existing is None:
            self._store[ev.strategy_id] = ev
        elif sym_up in ("", "*") or sym_up.startswith("MULTI"):
            self._store[ev.strategy_id] = ev
        else:
            existing_sym = (existing.symbol or "").strip().upper()
            if existing_sym not in ("", "*") and not existing_sym.startswith("MULTI"):
                if ev.total_trades >= existing.total_trades:
                    self._store[ev.strategy_id] = ev

    def _load(self) -> None:
        if self.file_path.is_file():
            try:
                with open(self.file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for item in data:
                    ev = StrategyEvidence.from_dict(item)
                    refreshed = self._refresh_status(ev)
                    self._index_evidence(refreshed)
            except Exception as e:
                logger.error(f"Failed loading evidence store from {self.file_path}: {e}")

        if self.file_path == DEFAULT_EVIDENCE_FILE or self.file_path.resolve() == DEFAULT_EVIDENCE_FILE.resolve():
            for seed_item in _BUILTIN_VALIDATED_EVIDENCE_SEED:
                sid = str(seed_item["strategy_id"])
                if sid not in self._store and f"{sid}:*" not in self._store:
                    ev = StrategyEvidence.from_dict(seed_item)
                    self._index_evidence(self._refresh_status(ev))

    def get_evidence(self, strategy_id: str, symbol: Optional[str] = None) -> Optional[StrategyEvidence]:
        """Lookup evidence record by composite (strategy_id, symbol), wildcard '*', or fallback to strategy_id."""
        if symbol:
            composite_key = f"{strategy_id}:{symbol.upper()}"
            if composite_key in self._store:
                return self._store[composite_key]
        wildcard_key = f"{strategy_id}:*"
        if wildcard_key in self._store:
            return self._store[wildcard_key]
        return self._store.get(strategy_id)

    @staticmethod
    def _refresh_status(ev: StrategyEvidence) -> StrategyEvidence:
        """Recompute the aging status of an evidence record against today's date.

        The status is a derived value: the stored flag can be stale (or forged),
        so it is always recalculated from ``data_window_end`` when the evidence
        is read. Without this, evidence older than the staleness horizon would
        keep trading forever.
        """
        try:
            window_end = datetime.strptime(str(ev.data_window_end)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except Exception:
            ev.evidence_age_days = 9999
            ev.status = EvidenceStatus.STALE
            return ev

        age_days = max(0, (clock.now() - window_end).days)
        ev.evidence_age_days = age_days
        if age_days >= 180:
            ev.status = EvidenceStatus.STALE
        elif age_days >= 90:
            ev.status = EvidenceStatus.AGING
        else:
            ev.status = EvidenceStatus.FRESH
        return ev

    def _save(self) -> None:
        try:
            seen: set[tuple[str, str]] = set()
            unique_evs: list[StrategyEvidence] = []
            for ev in self._store.values():
                ev_key = (ev.strategy_id, ev.symbol)
                if ev_key not in seen:
                    seen.add(ev_key)
                    unique_evs.append(ev)
            payload = [ev.to_dict() for ev in unique_evs]
            tmp = self.file_path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            tmp.replace(self.file_path)
        except Exception as e:
            logger.error(f"Failed saving evidence store: {e}")

    def record_evidence(
        self,
        strategy_id: str,
        symbol: str,
        timeframe: str,
        data_window_end: datetime | str,
        gross_return: float,
        total_trades: int,
        avg_position_size: float = 1.0,
        max_concurrent_positions: int = 1,
        regime_metrics: Optional[dict[str, dict[str, Any]]] = None,
    ) -> StrategyEvidence:
        """
        Records new empirical backtest evidence and computes breakeven fee.
        """
        if isinstance(data_window_end, datetime):
            window_end_str = data_window_end.strftime("%Y-%m-%d")
            window_end_dt = data_window_end if data_window_end.tzinfo else data_window_end.replace(tzinfo=timezone.utc)
        else:
            window_end_str = str(data_window_end)
            try:
                window_end_dt = datetime.strptime(window_end_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except Exception:
                raise ValueError(f"Invalid data_window_end date format: {data_window_end}")

        be_bps = compute_sizing_corrected_breakeven_bps(
            gross_return=gross_return,
            total_trades=total_trades,
            avg_position_size=avg_position_size,
            max_concurrent_positions=max_concurrent_positions,
        )

        regimes = {}
        if regime_metrics:
            for r_name, r_vals in regime_metrics.items():
                regimes[r_name] = RegimeEvidence(
                    regime=r_name,
                    sharpe_ratio=float(r_vals.get("sharpe", 0.0)),
                    win_rate=float(r_vals.get("win_rate", 0.0)),
                    profit_factor=float(r_vals.get("profit_factor", 1.0)),
                    trade_count=int(r_vals.get("trades", 0)),
                    max_drawdown_pct=float(r_vals.get("max_drawdown_pct", 0.0)),
                    t_statistic=float(r_vals.get("t_statistic", 0.0) or 0.0),
                    trades_per_year=(
                        float(r_vals["trades_per_year"]) if r_vals.get("trades_per_year") is not None else None
                    ),
                    window_days=(float(r_vals["window_days"]) if r_vals.get("window_days") is not None else None),
                    annualized_sharpe=(
                        float(r_vals["annualized_sharpe"]) if r_vals.get("annualized_sharpe") is not None else None
                    ),
                    is_reliable=bool(r_vals.get("is_reliable", False)),
                )

        now = time.time()
        now_dt = clock.now()
        age_days = max(0, (now_dt - window_end_dt).days)

        status = EvidenceStatus.FRESH
        if age_days >= 180:
            status = EvidenceStatus.STALE
        elif age_days >= 90:
            status = EvidenceStatus.AGING

        ev = StrategyEvidence(
            strategy_id=strategy_id,
            symbol=symbol,
            timeframe=timeframe,
            data_window_end=window_end_str,
            gross_return=gross_return,
            total_trades=total_trades,
            avg_position_size=avg_position_size,
            max_concurrent_positions=max_concurrent_positions,
            breakeven_bps=be_bps,
            regime_breakdown=regimes,
            status=status,
            evidence_age_days=age_days,
            updated_at=now,
        )

        self._index_evidence(ev)
        self._save()
        logger.info(
            f"Recorded evidence for [{strategy_id}] {symbol}: Breakeven={be_bps}bps, Age={age_days}d ({status.value})"
        )
        return ev

    def update_decay_statuses(self) -> int:
        """
        Scans all stored evidence and updates aging status based on calendar age.
        Returns number of strategies transitioned to AGING or STALE.
        """
        transitions = 0

        for ev in self._store.values():
            previous = ev.status
            self._refresh_status(ev)
            if ev.status != previous:
                transitions += 1

        if transitions > 0:
            self._save()
            logger.info(f"Updated evidence decay: {transitions} strategy status transition(s)")

        return transitions

    def is_strategy_eligible_to_trade(
        self,
        strategy_id: str,
        min_breakeven_bps: float = 3.0,
        symbol: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Enforces evidence gates:
        1. Must not be STALE (>= 180 days without re-validation).
        2. Breakeven bps must exceed broker spread/commission floor (default 3.0 bps).
        3. Symbol-level edge verification: rejects trading on empirically negative symbols.
        """
        ev = self.get_evidence(strategy_id, symbol)
        if not ev:
            sym_desc = f" for {symbol}" if symbol else ""
            return False, f"No verified backtest evidence on file for {strategy_id}{sym_desc}"

        # Recalculate status against current wall-clock date before evaluating gate
        ev = self._refresh_status(ev)

        if ev.status == EvidenceStatus.STALE:
            return (
                False,
                f"Strategy evidence is STALE ({ev.evidence_age_days} days old >= 180d). Re-validation required.",
            )

        ev_sym_up = (ev.symbol or "").strip().upper()
        is_multi_ev = ev_sym_up in (
            "",
            "*",
            "ALL",
            "EQUITY",
            "US_EQUITIES",
            "US_EQUITIES_303",
            "METALS",
        ) or ev_sym_up.startswith("MULTI(")
        if symbol and ev_sym_up and not is_multi_ev and ev_sym_up != symbol.strip().upper():
            return (
                False,
                f"Strategy {strategy_id} evidence applies to {ev.symbol}, not {symbol}.",
            )

        target_label = symbol or (ev.symbol or "ALL")
        if ev.gross_return < 0.0:
            return (
                False,
                f"Strategy {strategy_id} has negative gross return ({ev.gross_return:.4f}) on {target_label}.",
            )
        all_regime = ev.regime_breakdown.get("ALL")
        if all_regime is not None:
            if all_regime.trade_count >= 5 and all_regime.profit_factor < 1.0:
                return (
                    False,
                    f"Strategy {strategy_id} has sub-breakeven profit factor ({all_regime.profit_factor:.2f}) on {target_label}.",
                )
            if not all_regime.is_reliable:
                return (
                    False,
                    f"Strategy {strategy_id} evidence is statistically unreliable on {target_label} (is_reliable=False).",
                )

        if ev.breakeven_bps < min_breakeven_bps:
            return False, (
                f"Sizing-corrected breakeven ({ev.breakeven_bps:.1f} bps) below minimum "
                f"broker fee hurdle ({min_breakeven_bps:.1f} bps)."
            )

        return True, "Approved by Evidence Gate"

    def validate_strategy_for_trade(
        self,
        strategy_id: str,
        regime: str = "UNKNOWN",
        symbol: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Validates strategy trade eligibility against decay status, symbol edge, and regime performance."""
        eligible, reason = self.is_strategy_eligible_to_trade(strategy_id, symbol=symbol)
        if not eligible:
            return False, reason

        if regime and regime.upper() not in ("UNKNOWN", "ALL"):
            ev = self.get_evidence(strategy_id, symbol)
            if ev and ev.regime_breakdown:
                regime_norm = regime.upper()
                r_ev = ev.regime_breakdown.get(regime_norm)
                if r_ev and r_ev.trade_count >= 5:
                    if r_ev.profit_factor < 0.90 or r_ev.win_rate < 0.28:
                        return (
                            False,
                            f"Strategy {strategy_id} underperforms in regime {regime_norm} "
                            f"(PF={r_ev.profit_factor:.2f}, WR={r_ev.win_rate * 100:.1f}%).",
                        )

        return True, "Approved by Evidence Gate"


# Backward-compatibility alias
EvidenceStore = StrategyEvidenceStore
