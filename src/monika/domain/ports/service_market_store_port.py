# ==============================================================================
# File: domain/ports/service_market_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Ports for Market, Portfolio, Workspace, Backtest & Benchmark Services.

Isolates `system_status_service`, `portfolio_service`, `market_intel_service`,
`market_data_service`, `order_flow_service`, `backtest_service`, `benchmark_query_service`,
and `market_workspace_service` from SQLAlchemy, ORM models, and concrete infrastructure
(PR R3.2 Wave A).
"""

from __future__ import annotations

from datetime import datetime
from typing import Mapping, Optional, Protocol, Sequence, runtime_checkable

from monika.domain.entities.order import OrderEntity
from monika.domain.entities.position import PositionEntity


@runtime_checkable
class ServiceMarketStorePort(Protocol):
    """Typed store port for market data, order flow, portfolio, and chart workspace services."""

    async def probe_db_connectivity(self, *, tx: Optional[object] = None) -> bool:
        """Execute a lightweight connectivity probe (`SELECT 1`); returns True when healthy."""
        ...

    async def get_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> list[PositionEntity]: ...

    async def get_closed_positions(
        self,
        *,
        limit: int = 50,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> list[PositionEntity]: ...

    async def get_portfolio_metrics(
        self,
        *,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def get_active_orders(
        self,
        *,
        symbol: Optional[str] = None,
        limit: int = 50,
        tx: Optional[object] = None,
    ) -> list[OrderEntity]: ...

    async def get_recent_order_logs(
        self,
        *,
        limit: int = 50,
        action: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> list[object]: ...

    async def list_ohlcv_bars(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int = 100,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]:
        """Return chronologically ordered OHLCV bar dicts from persistence."""
        ...

    async def list_upcoming_calendar_events(
        self,
        *,
        as_of: datetime,
        currencies: Optional[Sequence[str]] = None,
        impact_levels: Optional[Sequence[str]] = None,
        limit: int = 20,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def fetch_dom_books_for_client(
        self,
        symbol: str,
        *,
        broker_client: object,
    ) -> list[object]:
        """Fetch raw DOM book levels using an explicit broker client instance."""
        ...

    async def get_latest_order_flow_json(
        self,
        symbol: str,
        *,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> Optional[str]: ...

    async def get_technical_indicators_snapshot_rows(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int = 20,
        tx_opener: Optional[object] = None,
    ) -> tuple[dict[str, object], bool]:
        """Return `(indicators_map, fetched_any)` for `(symbol, timeframe)`."""
        ...

    async def get_market_structure_snapshot(
        self,
        symbol: str,
        timeframe: str,
        *,
        include_liquidity: bool = False,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        """Return serialized SMC order blocks, breaks, FVGs, optional liquidity zones, and TimesFM cone."""
        ...

    async def get_chart_workspace_bundle(
        self,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def resolve_chart_workspace_config(
        self,
        symbol: str,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def save_chart_workspace_preference(
        self,
        key: str,
        config: Mapping[str, object],
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> None: ...

    async def delete_chart_workspace_preference(
        self,
        key: str,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> None: ...

    async def load_chart_workspace_db_bundle(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        fetch_count: int = 470,
        need_candles: bool = True,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        """Load workspace config, optional DB candles, SMC, active positions, and latest AI proposal."""
        ...


@runtime_checkable
class ServiceBenchmarkStorePort(Protocol):
    """Typed store port for BacktestService and BenchmarkQueryService."""

    async def list_backtest_runs(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def get_backtest_run_details(
        self,
        *,
        run_id: int,
        limit: Optional[int] = None,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def list_custom_strategies(
        self,
        *,
        active_only: bool = False,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def get_custom_strategy(
        self,
        strategy_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def create_custom_strategy(
        self,
        payload: Mapping[str, object],
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def update_custom_strategy(
        self,
        strategy_id: str,
        payload: Mapping[str, object],
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def delete_custom_strategy(
        self,
        strategy_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> bool: ...

    async def update_custom_strategy_validation(
        self,
        strategy_id: str,
        *,
        status: str,
        error: Optional[str] = None,
        compiled_code: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def save_custom_backtest_result(
        self,
        *,
        strategy_id: str,
        start_date: datetime,
        end_date: datetime,
        step_hours: int,
        initial_equity: float,
        final_equity: float,
        total_trades: int,
        win_rate: float,
        profit_factor: float,
        sharpe_ratio: float,
        max_drawdown_pct: float,
        settings_snapshot: Mapping[str, object],
        trades: Sequence[Mapping[str, object]],
        tx_opener: Optional[object] = None,
    ) -> int: ...

    def get_runtime_model_registry_bundle(self) -> dict[str, object]:
        """Return runtime candidate model registry callables and constants."""
        ...

    def list_candidate_models_and_router_matrix(
        self, settings: Mapping[str, object]
    ) -> tuple[list[str], dict[str, list[str]]]: ...

    def get_tier_models(self, tier: str, settings: Mapping[str, object]) -> list[str]: ...

    async def list_benchmark_runs(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def get_benchmark_run_detail_rows(
        self,
        *,
        run_id: int,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def compare_benchmark_task(
        self,
        *,
        task_id: str,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def get_benchmark_quadrant(
        self,
        *,
        run_id: int,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def get_benchmark_leaderboard(
        self,
        *,
        run_id: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...


__all__ = [
    "ServiceBenchmarkStorePort",
    "ServiceMarketStorePort",
]
