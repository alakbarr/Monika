"""Domain port and pure record dataclasses for backtest data access and persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Collection, Dict, List, Optional, Protocol, Sequence, runtime_checkable


@dataclass
class BacktestRunRecord:
    """Pure domain representation of a backtest execution run."""

    id: Optional[int] = None
    mode: str = "replay"
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
    step_hours: float = 4.0
    initial_equity: float = 10000.0
    final_equity: Optional[float] = None
    total_trades: int = 0
    win_rate: Optional[float] = None
    profit_factor: Optional[float] = None
    sharpe_ratio: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    settings_snapshot: Optional[Dict[str, Any]] = None
    equity_curve: Optional[List[Dict[str, Any]]] = None


@dataclass
class BacktestTradeRecord:
    """Pure domain representation of a simulated backtest trade."""

    id: Optional[int] = None
    run_id: Optional[int] = None
    symbol: str = ""
    direction: str = "buy"
    entry_time: Optional[datetime] = None
    entry_price: float = 0.0
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    exit_time: Optional[datetime] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    pnl_pips: Optional[float] = None
    pnl_pct: Optional[float] = None
    pnl_usd: Optional[float] = None
    confluence_score: Optional[int] = None
    decision_mode: Optional[str] = None
    source_strategy_id: Optional[str] = None
    lot_size: Optional[float] = None
    executed_lots: Optional[float] = None
    slippage_pips: Optional[float] = None
    spread_pips: Optional[float] = None
    commission_usd: Optional[float] = None
    swap_usd: Optional[float] = None
    analysis_id: Optional[int] = None
    confidence: Optional[float] = None
    rationale: Optional[str] = None
    model_used: Optional[str] = None
    decision_source: Optional[str] = None


@runtime_checkable
class BacktestDataPort(Protocol):
    """Pure domain repository port for backtest OHLCV loading, replay queries, and persistence."""

    async def get_ohlcv_bars(
        self,
        symbols: Collection[str],
        timeframe: str,
        *,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        limit: Optional[int] = None,
        ascending: bool = True,
        use_canonical_ts: bool = False,
    ) -> List[Dict[str, Any]]: ...

    async def get_closed_paper_trades(
        self,
        since: datetime,
        as_of: datetime,
    ) -> List[Dict[str, Any]]: ...

    async def get_replay_analyses(
        self,
        start_date: datetime,
        end_date: datetime,
        *,
        symbols: Optional[Sequence[str]] = None,
        strategies: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]: ...

    async def create_backtest_run(self, run_record: BacktestRunRecord) -> int: ...

    async def save_backtest_run_and_trades(
        self, run_record: BacktestRunRecord, trades: Sequence[BacktestTradeRecord]
    ) -> None: ...

    async def query_point_in_time_records(
        self,
        model_cls: Any,
        start_win: datetime,
        effective_cutoff: datetime,
        symbol: Optional[str] = None,
    ) -> List[Any]: ...


_BACKTEST_DATA_PORT_FACTORY: Any = None


def register_backtest_data_port_factory(factory: Any) -> None:
    global _BACKTEST_DATA_PORT_FACTORY
    _BACKTEST_DATA_PORT_FACTORY = factory


def get_backtest_data_port(session: Any = None) -> Optional[BacktestDataPort]:
    if _BACKTEST_DATA_PORT_FACTORY is None:
        return None
    return _BACKTEST_DATA_PORT_FACTORY(session)
