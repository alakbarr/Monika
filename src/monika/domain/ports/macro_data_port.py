"""Domain port for macroeconomic, sentiment, calendar, and brief data queries."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class MacroDataPort(Protocol):
    """Pure domain port for macro rates, yields, VIX, DXY, COT, FedWatch, calendar, and news."""

    async def get_interest_rates(
        self,
        currencies: Optional[List[str]] = None,
        as_of: Optional[Any] = None,
        bank: Optional[str] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_treasury_yields(
        self,
        limit: int = 10,
        as_of: Optional[Any] = None,
        tenor: Optional[str] = None,
        since: Optional[Any] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_latest_vix(self, as_of: Optional[Any] = None) -> Optional[Dict[str, Any]]: ...

    async def get_latest_dxy(self, limit: int = 5, as_of: Optional[Any] = None) -> List[Dict[str, Any]]: ...

    async def get_cot_reports(
        self, cot_code: str, limit: int = 10, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]: ...

    async def get_fedwatch_probabilities(
        self, limit: int = 5, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]: ...

    async def get_news_digests(self, limit: int = 10, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]: ...

    async def get_economic_calendar(
        self,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_unscored_economic_events(self) -> List[Dict[str, Any]]: ...

    async def update_economic_surprise_score(self, event_id: int, surprise_score: float) -> None: ...

    async def get_central_bank_documents(
        self,
        bank: str = "FED",
        doc_type: Optional[str] = None,
        limit: int = 10,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_macro_liquidity_metrics(
        self,
        metric_types: List[str],
        limit: int = 15,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_macro_indicators(
        self,
        country: Optional[str] = None,
        indicator_names: Optional[List[str]] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_latest_fundamental_brief(self, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]: ...

    async def get_economic_report_decompositions(
        self,
        report_type: str,
        period: str,
        country: Optional[str] = None,
    ) -> List[Dict[str, Any]]: ...


_MACRO_DATA_PORT_FACTORY: Any = None


def register_macro_data_port_factory(factory: Any) -> None:
    global _MACRO_DATA_PORT_FACTORY
    _MACRO_DATA_PORT_FACTORY = factory


def get_macro_data_port(session: Any = None) -> Optional[MacroDataPort]:
    if _MACRO_DATA_PORT_FACTORY is None:
        return None
    return _MACRO_DATA_PORT_FACTORY(session)
