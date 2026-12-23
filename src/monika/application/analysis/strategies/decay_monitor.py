"""
Strategy Decay Monitor: Automated strategy degradation detection & state machine.
Prevents compounding drawdowns from decaying quantitative alphas.

State is strictly partitioned by ``(strategy_id, is_paper)`` so paper wins/losses
never bleed into live decay state and live wins/losses never bleed into paper.

State transitions:
ACTIVE -> (3 warnings) -> MONITORING -> (2 warnings) -> DECAYED -> (3 warnings) -> DISABLED
"""

from collections import deque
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

_RISK_MULTIPLIERS = {
    DecayState.ACTIVE: 1.0,
    DecayState.MONITORING: 0.8,
    DecayState.DECAYED: 0.5,
    DecayState.DISABLED: 0.0,
}

_MAX_SEEN_TRADE_KEYS = 5000

QUARANTINED_STRATEGY_IDS: set[str] = set(QUARANTINED_STRATEGY_IDS)
_QUARANTINED_LOWER: frozenset[str] = frozenset(s.strip().lower() for s in QUARANTINED_STRATEGY_IDS)


def _partition_key(strategy_id: str, is_paper: bool = False) -> tuple[str, bool]:
    """Canonical ``(normalized_strategy_id, is_paper)`` partition key."""
    return (str(strategy_id or "").strip().lower(), bool(is_paper))


def _serialize_partition_key(key: tuple[str, bool]) -> str:
    return f"{key[0]}::{'paper' if key[1] else 'live'}"


def _deserialize_partition_key(raw_key: str, data: Dict[str, Any]) -> tuple[str, bool]:
    key_str = str(raw_key or "").strip()
    if key_str.endswith("::paper"):
        return _partition_key(key_str[:-7], True)
    if key_str.endswith("::live"):
        return _partition_key(key_str[:-6], False)
    return _partition_key(key_str, bool(data.get("is_paper", False)))


def safe_call_decay(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Call a decay/registry method with optional partition kwargs, falling back for legacy stubs."""
    try:
        return fn(*args, **kwargs)
    except TypeError:
        trimmed = dict(kwargs)
        for opt_key in ("trade_key", "profit", "is_paper"):
            if opt_key in trimmed:
                trimmed.pop(opt_key)
                try:
                    return fn(*args, **trimmed)
                except TypeError:
                    continue
        raise


def _is_quarantined(strategy_id: str) -> bool:
    return strategy_id in QUARANTINED_STRATEGY_IDS or str(strategy_id or "").strip().lower() in _QUARANTINED_LOWER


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
    is_paper: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "is_paper": self.is_paper,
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
            is_paper=bool(data.get("is_paper", False)),
        )


class StrategyDecayMonitor(metaclass=ContainerSingletonMeta):
    """
    In-memory and stateful monitor for tracking per-(strategy_id, is_paper) degradation
    and paper incubation. Enforces minimum 15 paper trades with WR >= 55% and PF >= 1.30.
    """

    _singleton_key = "singleton:strategy_decay_monitor"
    MIN_INCUBATION_TRADES: int = 15
    MIN_INCUBATION_WIN_RATE: float = 0.55
    MIN_INCUBATION_PROFIT_FACTOR: float = 1.30

    def __init__(self, min_incubation_trades: Optional[int] = None):
        self.min_incubation_trades = min_incubation_trades or self.MIN_INCUBATION_TRADES
        self._health_map: Dict[tuple[str, bool], StrategyHealth] = {}
        self._sprt_states: Dict[tuple[str, bool], Any] = {}
        self._seen_trade_keys: set[tuple[str, bool, str]] = set()
        self._seen_trade_order: deque[tuple[str, bool, str]] = deque()
        self._db_loaded: bool = False
        self._db_load_failed: bool = False

    @property
    def strategies(self) -> list[str]:
        """Return sorted unique strategy IDs currently tracked across partitions."""
        return sorted({sid for sid, _ in self._health_map.keys()})

    def is_monitored(self, strategy_id: str, is_paper: Optional[bool] = None) -> bool:
        """Check if ``strategy_id`` (or specific ``is_paper`` partition) has explicit health tracking."""
        if is_paper is None:
            return _partition_key(strategy_id, False) in self._health_map or (
                _partition_key(strategy_id, True) in self._health_map
            )
        return _partition_key(strategy_id, is_paper) in self._health_map

    def _lookup_partition(self, strategy_id: str, is_paper: Optional[bool] = None) -> Optional[StrategyHealth]:
        """Resolve tracked partition health: strict on live (0 paper->live bleed), legacy fallback when unscoped."""
        if is_paper is None:
            live_h = self._health_map.get(_partition_key(strategy_id, False))
            if live_h is not None:
                return live_h
            return self._health_map.get(_partition_key(strategy_id, True))
        if is_paper:
            paper_h = self._health_map.get(_partition_key(strategy_id, True))
            if paper_h is not None:
                return paper_h
            return self._health_map.get(_partition_key(strategy_id, False))
        return self._health_map.get(_partition_key(strategy_id, False))

    def peek_health(self, strategy_id: str, is_paper: Optional[bool] = None) -> Optional[StrategyHealth]:
        """Read-only lookup of tracked partition health without mutating ``_health_map``."""
        return self._lookup_partition(strategy_id, is_paper=is_paper)

    def get_health(self, strategy_id: str, is_paper: Optional[bool] = None) -> StrategyHealth:
        if is_paper is None:
            existing = self._lookup_partition(strategy_id, is_paper=None)
            if existing is not None:
                health = existing
            else:
                key = _partition_key(strategy_id, False)
                health = StrategyHealth(
                    strategy_id=strategy_id,
                    state=DecayState.ACTIVE,
                    is_incubation_passed=False,
                    is_paper=False,
                    reason=f"Incubating in paper trading (min {self.min_incubation_trades} trades required)",
                )
                self._health_map[key] = health
        else:
            key = _partition_key(strategy_id, is_paper)
            health = self._health_map.get(key)
            if health is None:
                health = StrategyHealth(
                    strategy_id=strategy_id,
                    state=DecayState.ACTIVE,
                    is_incubation_passed=False,
                    is_paper=bool(is_paper),
                    reason=f"Incubating in paper trading (min {self.min_incubation_trades} trades required)",
                )
                self._health_map[key] = health

        # Quarantine always wins over any cached or persisted state.
        if _is_quarantined(strategy_id):
            health.state = DecayState.DISABLED
            health.is_incubation_passed = False
            health.reason = "Quarantined due to empirical negative expectancy (WR < 30% / PF < 1.0)"
            return health

        # Stale persisted incubation flags without real paper trades are always sanitized.
        if (
            health.is_incubation_passed
            and health.paper_trades_count < self.min_incubation_trades
            and "Seeded certified" not in health.reason
        ):
            health.is_incubation_passed = False
            health.reason = (
                f"Incubation reset: {health.paper_trades_count} paper trades < minimum {self.min_incubation_trades}"
            )
        return health

    def get_state(self, strategy_id: str, is_paper: Optional[bool] = None) -> DecayState:
        """Return current DecayState for ``(strategy_id, is_paper)`` without mutating state."""
        if _is_quarantined(strategy_id):
            return DecayState.DISABLED
        health = self._lookup_partition(strategy_id, is_paper=is_paper)
        return health.state if health is not None else DecayState.ACTIVE

    def get_risk_multiplier(self, strategy_id: str, is_paper: Optional[bool] = None) -> float:
        """Return position risk multiplier implied by ``(strategy_id, is_paper)`` health."""
        return _RISK_MULTIPLIERS.get(self.get_state(strategy_id, is_paper=is_paper), 0.0)

    def register_incubating_strategy(self, strategy_id: str, is_paper: bool = True) -> StrategyHealth:
        """Register a new alpha/synthesized strategy for paper trading incubation."""
        health = self.get_health(strategy_id, is_paper=is_paper)
        if _is_quarantined(strategy_id):
            return health
        health.state = DecayState.ACTIVE
        health.is_incubation_passed = False
        health.paper_trades_count = 0
        health.paper_wins_count = 0
        health.paper_gross_profit = 0.0
        health.paper_gross_loss = 0.0
        health.reason = f"Incubating in paper trading (min {self.min_incubation_trades} trades required)"
        return health

    def is_tradeable(self, strategy_id: str, is_paper: Optional[bool] = None) -> bool:
        """
        ACTIVE and MONITORING states are allowed to emit signals.
        DECAYED, DISABLED, and QUARANTINED states are suppressed from execution.
        Live and paper partitions are strictly isolated so paper losses never disable live.
        """
        if self._db_load_failed or _is_quarantined(strategy_id):
            return False
        health = self._lookup_partition(strategy_id, is_paper=is_paper)
        if health is None:
            if is_paper is False:
                paper_h = self._health_map.get(_partition_key(strategy_id, True))
                if paper_h is not None and paper_h.is_incubation_passed:
                    return True
            from monika.application.analysis.strategies.base_strategy import StrategyTier
            from monika.application.analysis.strategies.registry import StrategyRegistry

            return StrategyRegistry.get_tier(strategy_id) == StrategyTier.VALIDATED
        return health.state in (DecayState.ACTIVE, DecayState.MONITORING)

    def is_live_ready(self, strategy_id: str, is_paper: Optional[bool] = None) -> bool:
        """Check if strategy is healthy, unquarantined, and graduated or live-certified."""
        if _is_quarantined(strategy_id):
            return False
        live_h = self._health_map.get(_partition_key(strategy_id, False))
        paper_h = self._health_map.get(_partition_key(strategy_id, True))
        if live_h is None and paper_h is None:
            return False
        if not self.is_tradeable(strategy_id, is_paper=is_paper):
            return False
        if live_h is not None and live_h.is_incubation_passed:
            return True
        return bool(paper_h is not None and paper_h.is_incubation_passed)

    def _register_trade_key(self, sid_norm: str, is_paper: bool, trade_key: Optional[str]) -> bool:
        """Return False if ``trade_key`` was already processed for this partition."""
        if not trade_key:
            return True
        dedupe_key = (sid_norm, bool(is_paper), str(trade_key))
        if dedupe_key in self._seen_trade_keys:
            return False
        self._seen_trade_keys.add(dedupe_key)
        self._seen_trade_order.append(dedupe_key)
        while len(self._seen_trade_order) > _MAX_SEEN_TRADE_KEYS:
            evicted = self._seen_trade_order.popleft()
            self._seen_trade_keys.discard(evicted)
        return True

    def record_trade_outcome(
        self,
        strategy_id: str,
        win: bool,
        is_paper: bool = False,
        profit: Optional[float] = None,
        trade_key: Optional[str] = None,
    ) -> StrategyHealth:
        """Update state for ``(strategy_id, is_paper)`` with optional idempotent ``trade_key``."""
        if _is_quarantined(strategy_id):
            health = self.get_health(strategy_id, is_paper=is_paper)
            health.state = DecayState.DISABLED
            health.is_incubation_passed = False
            health.reason = "Quarantined strategy cannot record trade outcomes or pass incubation"
            return health

        sid_norm, mode_flag = _partition_key(strategy_id, is_paper)
        if not self._register_trade_key(sid_norm, mode_flag, trade_key):
            return self.get_health(strategy_id, is_paper=mode_flag)

        health = self.get_health(strategy_id, is_paper=mode_flag)
        if mode_flag:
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
                        f"WR {paper_wr:.1%} [min {self.MIN_INCUBATION_WIN_RATE:.0%}], "
                        f"PF {pf:.2f} [min {self.MIN_INCUBATION_PROFIT_FACTOR:.2f}])"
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
            from monika.application.analysis.strategies.sprt_remediation import (
                SprtStrategyState,
                update_trend_aware_sprt,
            )

            sprt_key = (sid_norm, mode_flag)
            sprt_st = self._sprt_states.get(sprt_key)
            if sprt_st is None:
                sprt_st = SprtStrategyState(strategy_id=sid_norm)
                self._sprt_states[sprt_key] = sprt_st
            update_trend_aware_sprt(sprt_st, float(profit))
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

    def seed_certified_strategy(
        self,
        strategy_id: str,
        *,
        live_certified: bool = False,
        is_paper: Optional[bool] = None,
    ) -> StrategyHealth:
        """Seed StrategyDecayMonitor state for an HITL-approved custom strategy (Paper or Live-certified)."""
        mode_flag = (not live_certified) if is_paper is None else bool(is_paper)
        health = self.get_health(strategy_id, is_paper=mode_flag)
        if _is_quarantined(strategy_id):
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

    def seed_custom_strategy(
        self,
        strategy_id: str,
        *,
        is_paper: bool = False,
        live_certified: bool = False,
    ) -> StrategyHealth:
        """Alias for seeding custom strategy partitions explicitly."""
        return self.seed_certified_strategy(strategy_id, live_certified=live_certified, is_paper=is_paper)

    def evaluate(
        self,
        strategy_id: str,
        recent_trades: List[Any],
        baseline_win_rate: float = 0.55,
        is_paper: bool = False,
    ) -> StrategyHealth:
        """
        Evaluate strategy partition against a window of recent trades.
        Triggers warning if win rate drops >= 30% below baseline or below 35% absolute floor.
        """
        health = self.get_health(strategy_id, is_paper=is_paper)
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
            mode_label = "paper" if health.is_paper else "live"
            logger.warning(
                f"[StrategyDecay] Strategy {health.strategy_id} [{mode_label}] transitioned: "
                f"{prev_state.value} -> {next_state.value}. Reason: {health.reason}"
            )

    def to_dict(self) -> Dict[str, Dict[str, Any]]:
        counts_by_sid: Dict[str, int] = {}
        for sid, _ in self._health_map:
            counts_by_sid[sid] = counts_by_sid.get(sid, 0) + 1
        out: Dict[str, Dict[str, Any]] = {}
        for (sid, is_p), health in self._health_map.items():
            if counts_by_sid[sid] == 1 or not is_p:
                out[sid] = health.to_dict()
            else:
                out[_serialize_partition_key((sid, is_p))] = health.to_dict()
        return out

    def from_dict(self, data: Dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        for k, v in data.items():
            if isinstance(v, dict):
                pkey = _deserialize_partition_key(k, v)
                health = StrategyHealth.from_dict(v)
                health.is_paper = pkey[1]
                self._health_map[pkey] = health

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
                logger.info(
                    f"[StrategyDecay] Loaded decay state for {len(self._health_map)} strategy partitions from DB."
                )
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


def evaluate_sprt_decay_and_remediation_gate(
    state: Any,
    realized_r: float,
) -> tuple[bool, str]:
    """Delegate trend-aware two-speed Page-CUSUM/SPRT evaluation to sprt_remediation SSOT."""
    from monika.application.analysis.strategies.sprt_remediation import update_trend_aware_sprt

    return update_trend_aware_sprt(state, realized_r)
