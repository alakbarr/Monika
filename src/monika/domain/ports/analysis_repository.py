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

    async def upsert_system_config(self, key: str, value: str) -> None: ...

    async def delete_system_config(self, key: str) -> None: ...

    async def get_ohlcv_bars_window(
        self,
        symbol: str,
        timeframe: Optional[str],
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

    async def get_latest_fundamental_brief(self, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]: ...

    async def create_fundamental_brief(self, payload: Dict[str, Any]) -> Dict[str, Any]: ...

    async def get_latest_news_digest(self, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]: ...

    async def get_recent_news_items(self, limit: int = 8, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]: ...

    async def get_recent_symbol_news(
        self,
        symbol: str,
        *,
        since_utc: datetime,
        as_of: Optional[datetime] = None,
        limit: int = 5,
    ) -> List[Dict[str, Any]]: ...

    async def get_latest_telegram_user_message(self) -> Optional[str]: ...

    async def get_closed_trades_with_analyses(
        self, limit: int = 30, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]: ...

    async def get_closed_positions(
        self, symbol: Optional[str] = None, as_of: Optional[datetime] = None, limit: int = 100
    ) -> List[Dict[str, Any]]: ...

    async def get_open_positions(self, limit: int = 100) -> List[Dict[str, Any]]: ...

    async def get_trade_or_position_for_counterfactual(self, trade_id: int) -> Dict[str, Any]: ...

    async def save_pattern_screening_cache(self, payload: Dict[str, Any]) -> None: ...

    async def get_latest_fundamental_brief_entity(self, since: Optional[datetime] = None) -> Optional[Any]: ...

    async def delete_fundamental_brief_by_id(self, brief_id: int) -> None: ...

    async def get_active_user_market_intel(self, now_dt: datetime) -> List[Dict[str, Any]]: ...

    async def get_latest_asset_analysis_entity(
        self, symbol: str, since: Optional[datetime] = None
    ) -> Optional[Any]: ...

    async def create_asset_analysis_entity(self, payload: Dict[str, Any]) -> Any: ...

    async def get_paper_trade_by_analysis_id(self, analysis_id: int) -> Optional[Dict[str, Any]]: ...

    async def log_prescreen_decision(
        self, symbol: str, decision: str, reason: str, price_at_check: Optional[float] = None
    ) -> None: ...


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
