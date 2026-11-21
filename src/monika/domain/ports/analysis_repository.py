"""Domain port for analysis market structure, OHLCV, indicators, and paper/strategy persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class AnalysisDataPort(Protocol):
    """Pure domain repository port for analysis calculators, strategies, and validators."""

    async def get_ohlcv_bars(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 100,
        as_of: Optional[datetime] = None,
        closed_before: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_latest_indicator(
        self,
        symbol: str,
        timeframe: Optional[str],
        indicator_name: str,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]: ...

    async def get_latest_indicators_batch(
        self,
        symbol: str,
        timeframe: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_analysis_by_id(self, analysis_id: int) -> Optional[Dict[str, Any]]: ...

    async def get_smc_zones(
        self,
        symbol: str,
        timeframe: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]: ...

    async def get_paper_trades(
        self,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_trade_outcomes(
        self,
        symbol: Optional[str] = None,
        limit: int = 50,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_latest_swing_point(
        self,
        symbol: str,
        swing_type_like: str = "low",
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]: ...

    async def get_recent_analyses(
        self,
        symbol: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_user_preference(self, key: str) -> Optional[str]: ...

    async def get_system_config(self, key: str) -> Optional[str]: ...

    async def list_system_configs_by_prefix(
        self, prefix: str, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]: ...

    async def set_system_config(self, key: str, value: str) -> None: ...

    async def delete_system_config(self, key: str) -> None: ...

    async def get_ohlcv_bars_window(
        self,
        symbol: str,
        timeframe: str,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        limit: Optional[int] = 100,
        ascending: bool = True,
    ) -> List[Dict[str, Any]]: ...

    async def get_indicator_history(
        self,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_active_smc_zones(
        self,
        symbol: str,
        timeframes: Sequence[str],
        as_of: Optional[datetime] = None,
        formed_after: Optional[datetime] = None,
        direction: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, List[Dict[str, Any]]]: ...

    async def get_sr_zones(
        self,
        symbol: str,
        timeframes: Sequence[str],
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_liquidity_zones(
        self,
        symbol: str,
        timeframes: Sequence[str],
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_swing_points(
        self,
        symbol: str,
        timeframe: Optional[str] = None,
        timeframes: Optional[Sequence[str]] = None,
        limit: int = 24,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_latest_pattern_screening(
        self,
        symbol: str,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]: ...

    async def resolve_chart_workspace_config(self, symbol: str) -> Dict[str, Any]: ...


_ANALYSIS_DATA_PORT_FACTORY: Any = None


def register_analysis_data_port_factory(factory: Any) -> None:
    global _ANALYSIS_DATA_PORT_FACTORY
    _ANALYSIS_DATA_PORT_FACTORY = factory


def get_analysis_data_port(session: Any = None) -> Optional[AnalysisDataPort]:
    if _ANALYSIS_DATA_PORT_FACTORY is None:
        return None
    return _ANALYSIS_DATA_PORT_FACTORY(session)


def get_analysis_port_registry_state() -> Dict[str, Any]:
    return {"analysis_data_port": _ANALYSIS_DATA_PORT_FACTORY}
