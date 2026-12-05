"""
Strategy Decay Monitor: Automated strategy degradation detection & state machine.
Prevents compounding drawdowns from decaying quantitative alphas.

State transitions:
ACTIVE -> (3 warnings) -> MONITORING -> (2 warnings) -> DECAYED -> (3 warnings) -> DISABLED
"""

import inspect
import json
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from monika.application.analysis.strategies.base_strategy import QUARANTINED_STRATEGY_IDS
from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.StrategyDecayMonitor")


class DecayState(str, Enum):
    ACTIVE = "active"
    MONITORING = "monitoring"
    DECAYED = "decayed"
    DISABLED = "disabled"


_TRANSITIONS = {
    DecayState.ACTIVE: (3, DecayState.MONITORING),
    DecayState.MONITORING: (2, DecayState.DECAYED),
    DecayState.DECAYED: (3, DecayState.DISABLED),
}


QUARANTINED_STRATEGY_IDS: set[str] = set(QUARANTINED_STRATEGY_IDS)


@dataclass
class StrategyHealth:
    strategy_id: str
    state: DecayState = DecayState.ACTIVE
    warning_count: int = 0
    consecutive_losses: int = 0
    rolling_win_rate: float = 0.55
    last_evaluated: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    reason: str = ""
    paper_trades_count: int = 0
    paper_wins_count: int = 0
    is_incubation_passed: bool = False
    paper_gross_profit: float = 0.0
    paper_gross_loss: float = 0.0
    rolling_live_pnls: list[float] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "state": self.state.value if isinstance(self.state, DecayState) else str(self.state),
            "warning_count": self.warning_count,
            "consecutive_losses": self.consecutive_losses,
            "rolling_win_rate": self.rolling_win_rate,
            "last_evaluated": self.last_evaluated.isoformat() if self.last_evaluated else None,
            "reason": self.reason,
            "paper_trades_count": self.paper_trades_count,
            "paper_wins_count": self.paper_wins_count,
            "is_incubation_passed": self.is_incubation_passed,
            "paper_gross_profit": self.paper_gross_profit,
            "paper_gross_loss": self.paper_gross_loss,
            "rolling_live_pnls": list(self.rolling_live_pnls[-20:]),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StrategyHealth":
        raw_state = data.get("state", "active")
        try:
            state = DecayState(raw_state)
        except Exception:
            state = DecayState.ACTIVE

        raw_dt = data.get("last_evaluated")
        if raw_dt:
            try:
                dt = datetime.fromisoformat(raw_dt)
            except Exception:
                dt = datetime.now(timezone.utc)
        else:
            dt = datetime.now(timezone.utc)

        raw_pnls = data.get("rolling_live_pnls") or []
        clean_pnls = [float(x) for x in raw_pnls if isinstance(x, (int, float)) and math.isfinite(float(x))][-20:]

        return cls(
            strategy_id=data.get("strategy_id", "unknown"),
            state=state,
            warning_count=int(data.get("warning_count", 0)),
            consecutive_losses=int(data.get("consecutive_losses", 0)),
            rolling_win_rate=float(data.get("rolling_win_rate", 0.55)),
            last_evaluated=dt,
            reason=str(data.get("reason", "")),
            paper_trades_count=int(data.get("paper_trades_count", 0)),
            paper_wins_count=int(data.get("paper_wins_count", 0)),
            is_incubation_passed=bool(data.get("is_incubation_passed", False)),
            paper_gross_profit=float(data.get("paper_gross_profit", 0.0)),
            paper_gross_loss=float(data.get("paper_gross_loss", 0.0)),
            rolling_live_pnls=clean_pnls,
        )


class StrategyDecayMonitor(metaclass=ContainerSingletonMeta):
    """
    In-memory and stateful monitor for tracking per-strategy degradation and incubation.
    Throttles or disables strategies showing statistical breakdown in live/paper trading.
    Enforces minimum 15 paper trades incubation gate with WR >= 55% and PF >= 1.30.
    """

    _singleton_key = "singleton:strategy_decay_monitor"
    MIN_INCUBATION_TRADES: int = 15
    MIN_INCUBATION_WIN_RATE: float = 0.55
    MIN_INCUBATION_PROFIT_FACTOR: float = 1.30

    def __init__(self, min_incubation_trades: Optional[int] = None):
        self.min_incubation_trades = min_incubation_trades or self.MIN_INCUBATION_TRADES
        self._health_map: Dict[str, StrategyHealth] = {}
        self._db_loaded: bool = False
        self._db_load_failed: bool = False

    @property
    def strategies(self) -> list[str]:
        """Return list of strategy IDs currently tracked."""
        return list(self._health_map.keys())

    def is_monitored(self, strategy_id: str) -> bool:
        """Check if strategy has explicit health tracking registered."""
        return strategy_id in self._health_map

    def peek_health(self, strategy_id: str) -> Optional[StrategyHealth]:
        """Read-only lookup of tracked strategy health without mutating _health_map."""
        return self._health_map.get(strategy_id)

    def get_health(self, strategy_id: str) -> StrategyHealth:
        health = self._health_map.get(strategy_id)
        if health is None:
            health = StrategyHealth(
                strategy_id=strategy_id,
                state=DecayState.ACTIVE,
                is_incubation_passed=False,
                reason=f"Incubating in paper trading (min {self.min_incubation_trades} trades required)",
            )
            self._health_map[strategy_id] = health

        # Quarantine always wins over any cached or persisted state.
        if strategy_id in QUARANTINED_STRATEGY_IDS:
            health.state = DecayState.DISABLED
            health.is_incubation_passed = False
            health.reason = "Quarantined due to empirical negative expectancy (WR < 30% / PF < 1.0)"
            return health

        # A strategy can only be live-ready after real paper-trade results.
        if health.is_incubation_passed and health.paper_trades_count < self.min_incubation_trades:
            health.is_incubation_passed = False
            health.reason = (
                f"Incubation reset: {health.paper_trades_count} paper trades < minimum {self.min_incubation_trades}"
            )
        return health

    def register_incubating_strategy(self, strategy_id: str) -> StrategyHealth:
        """Register a new alpha/synthesized strategy for paper trading incubation."""
        health = self.get_health(strategy_id)
        health.is_incubation_passed = False
        health.paper_trades_count = 0
        health.paper_wins_count = 0
        health.paper_gross_profit = 0.0
        health.paper_gross_loss = 0.0
        health.reason = f"Incubating in paper trading (min {self.min_incubation_trades} trades required)"
        return health

    def is_tradeable(self, strategy_id: str) -> bool:
        """
        ACTIVE and MONITORING states are allowed to emit signals.
        DECAYED, DISABLED, and QUARANTINED states are suppressed from execution.
        Fail-closed: blocks all strategies if DB load failed, and blocks unknown
        strategies without an explicit health record unless VALIDATED in StrategyRegistry.
        """
        if self._db_load_failed:
            return False
        if strategy_id in QUARANTINED_STRATEGY_IDS:
            return False
        health = self._health_map.get(strategy_id)
        if health is None:
            from monika.application.analysis.strategies.base_strategy import StrategyTier
            from monika.application.analysis.strategies.registry import StrategyRegistry

            if StrategyRegistry.get_tier(strategy_id) == StrategyTier.VALIDATED:
                return True
            return False
        if health.state in (DecayState.ACTIVE, DecayState.MONITORING):
            return True
        return False

    def is_live_ready(self, strategy_id: str) -> bool:
        """Check if strategy is healthy, unquarantined, and has passed the paper incubation gate."""
        if strategy_id in QUARANTINED_STRATEGY_IDS:
            return False
        health = self._health_map.get(strategy_id)
        if health is None:
            return False
        return self.is_tradeable(strategy_id) and health.is_incubation_passed

    def record_trade_outcome(
        self, strategy_id: str, win: bool, is_paper: bool = False, profit: Optional[float] = None
    ) -> StrategyHealth:
        """Update state upon individual trade completion (paper or live)."""
        if strategy_id in QUARANTINED_STRATEGY_IDS:
            health = self.get_health(strategy_id)
            health.state = DecayState.DISABLED
            health.is_incubation_passed = False
            health.reason = "Quarantined strategy cannot record trade outcomes or pass incubation"
            return health

        health = self.get_health(strategy_id)
        if is_paper:
            health.paper_trades_count += 1
            if win:
                health.paper_wins_count += 1
                gain = float(profit) if (profit is not None and profit > 0) else 0.0
                health.paper_gross_profit += gain
            else:
                loss = abs(float(profit)) if (profit is not None and profit < 0) else 0.0
                health.paper_gross_loss += loss

            if not health.is_incubation_passed and health.paper_trades_count >= self.min_incubation_trades:
                paper_wr = health.paper_wins_count / max(1, health.paper_trades_count)
                if health.paper_gross_loss > 0:
                    pf = health.paper_gross_profit / health.paper_gross_loss
                elif health.paper_gross_profit > 0:
                    pf = 999.0
                else:
                    pf = 1.0

                if paper_wr >= self.MIN_INCUBATION_WIN_RATE and pf >= self.MIN_INCUBATION_PROFIT_FACTOR:
                    health.is_incubation_passed = True
                    health.reason = (
                        f"Passed paper incubation ({health.paper_wins_count}/{health.paper_trades_count} wins, "
                        f"WR {paper_wr:.1%}, PF {pf:.2f})"
                    )
                    logger.info(
                        f"[StrategyDecay] Strategy {strategy_id} PASSED paper incubation "
                        f"({health.paper_trades_count} trades, WR {paper_wr:.1%}, PF {pf:.2f})! Promoted to live."
                    )
                else:
                    health.reason = (
                        f"Incubation criteria pending ({health.paper_wins_count}/{health.paper_trades_count} wins, "
                        f"WR {paper_wr:.1%} [min {self.MIN_INCUBATION_WIN_RATE:.0%}], PF {pf:.2f} [min {self.MIN_INCUBATION_PROFIT_FACTOR:.2f}])"
                    )

        if not win:
            health.consecutive_losses += 1
            if health.consecutive_losses >= 4:
                health.warning_count += 1
                health.reason = f"Consecutive losses reached {health.consecutive_losses}"
                self._check_transition(health)
        else:
            health.consecutive_losses = 0
            if health.warning_count > 0:
                health.warning_count = max(0, health.warning_count - 1)

        if profit is not None and math.isfinite(float(profit)):
            health.rolling_live_pnls.append(float(profit))
            if len(health.rolling_live_pnls) > 20:
                health.rolling_live_pnls = health.rolling_live_pnls[-20:]
            if len(health.rolling_live_pnls) >= 10:
                gross_profit = sum(p for p in health.rolling_live_pnls if p > 0)
                gross_loss = abs(sum(p for p in health.rolling_live_pnls if p < 0))
                rolling_pf = (gross_profit / gross_loss) if gross_loss > 0 else 99.0
                rolling_wr = sum(1 for p in health.rolling_live_pnls if p > 0) / len(health.rolling_live_pnls)
                if rolling_pf < 0.85 or rolling_wr < 0.35:
                    health.warning_count += 1
                    health.reason = (
                        f"Rolling drift: PF={rolling_pf:.2f}, WR={rolling_wr:.1%} "
                        f"over last {len(health.rolling_live_pnls)} trades"
                    )
                    self._check_transition(health)

        health.last_evaluated = datetime.now(timezone.utc)
        return health

    def seed_certified_strategy(self, strategy_id: str, *, live_certified: bool = False) -> StrategyHealth:
        """Seed StrategyDecayMonitor state for an HITL-approved custom strategy (Paper or Live-certified)."""
        health = self.get_health(strategy_id)
        if strategy_id in QUARANTINED_STRATEGY_IDS:
            health.state = DecayState.DISABLED
            health.is_incubation_passed = False
            health.reason = "Quarantined strategy cannot be seeded"
            return health
        health.state = DecayState.ACTIVE
        health.warning_count = 0
        health.consecutive_losses = 0
        health.is_incubation_passed = bool(live_certified)
        health.reason = (
            "Seeded certified custom strategy (live)" if live_certified else "Seeded certified custom strategy (paper)"
        )
        health.last_evaluated = datetime.now(timezone.utc)
        return health

    def evaluate(
        self,
        strategy_id: str,
        recent_trades: List[Any],
        baseline_win_rate: float = 0.55,
    ) -> StrategyHealth:
        """
        Evaluate strategy against a window of recent trades.
        Triggers warning if win rate drops >= 30% below baseline or below 35% absolute floor.
        """
        health = self.get_health(strategy_id)
        if not recent_trades or len(recent_trades) < 5:
            return health

        wins = 0
        for t in recent_trades:
            pnl = getattr(t, "pnl_pct", None)
            if pnl is None and hasattr(t, "pnl"):
                pnl = getattr(t, "pnl", None)
            if pnl is None and isinstance(t, dict):
                pnl = t.get("pnl_pct", t.get("pnl", 0.0))
            if float(pnl or 0.0) > 0.0:
                wins += 1

        win_rate = round(wins / len(recent_trades), 3)
        health.rolling_win_rate = win_rate

        is_warning = bool(win_rate < (baseline_win_rate * 0.70) or win_rate < 0.35)

        if is_warning:
            health.warning_count += 1
            health.reason = f"Rolling win rate {win_rate:.1%} fell below threshold ({baseline_win_rate:.1%})"
            self._check_transition(health)
        else:
            # Recovery
            health.warning_count = max(0, health.warning_count - 1)
            if health.state == DecayState.MONITORING and health.warning_count == 0:
                health.state = DecayState.ACTIVE
                health.reason = "Recovered to ACTIVE via healthy performance"

        health.last_evaluated = datetime.now(timezone.utc)
        return health

    def _check_transition(self, health: StrategyHealth) -> None:
        threshold, next_state = _TRANSITIONS.get(health.state, (999, health.state))
        if health.warning_count >= threshold:
            prev_state = health.state
            health.state = next_state
            health.warning_count = 0
            logger.warning(
                f"[StrategyDecay] Strategy {health.strategy_id} transitioned: "
                f"{prev_state.value} -> {next_state.value}. Reason: {health.reason}"
            )

    def to_dict(self) -> Dict[str, Dict[str, Any]]:
        return {k: v.to_dict() for k, v in self._health_map.items()}

    def from_dict(self, data: Dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        for k, v in data.items():
            if isinstance(v, dict):
                self._health_map[k] = StrategyHealth.from_dict(v)

    async def save_to_db(self, session: Any) -> None:
        """Persist decay health state to PostgreSQL SystemConfig via AnalysisDataPort."""
        if not session:
            return
        try:
            from monika.domain.ports.analysis_repository import get_analysis_data_port

            port = get_analysis_data_port(session)
            if port is not None:
                await port.set_system_config("strategy_decay_health", json.dumps(self.to_dict()))
            if hasattr(session, "commit"):
                c = session.commit()
                if inspect.isawaitable(c):
                    await c
        except Exception as e:
            logger.debug(f"[StrategyDecay] Failed to persist decay state to DB: {e}")

    async def load_from_db(self, session: Any) -> None:
        """Load decay health state from PostgreSQL SystemConfig via AnalysisDataPort."""
        if not session:
            return
        try:
            from monika.domain.ports.analysis_repository import get_analysis_data_port

            port = get_analysis_data_port(session)
            raw_val = await port.get_system_config("strategy_decay_health") if port is not None else None
            if raw_val:
                data = json.loads(raw_val)
                self.from_dict(data)
                logger.info(f"[StrategyDecay] Loaded decay state for {len(self._health_map)} strategies from DB.")
            self._db_loaded = True
            self._db_load_failed = False
        except Exception as e:
            self._db_loaded = False
            self._db_load_failed = True
            logger.debug(f"[StrategyDecay] Failed to load decay state from DB: {e}")

    @classmethod
    def get_instance(cls) -> "StrategyDecayMonitor":
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_strategy_decay_monitor() -> StrategyDecayMonitor:
    return StrategyDecayMonitor.get_instance()
