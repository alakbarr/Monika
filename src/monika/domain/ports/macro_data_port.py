"""Domain port for macroeconomic, sentiment, calendar, and brief data queries."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, Sequence, runtime_checkable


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
        self,
        cot_code: str,
        limit: int = 10,
        as_of: Optional[datetime] = None,
        publication_lag_days: int = 0,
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
        currencies: Optional[List[str]] = None,
        impacts: Optional[List[str]] = None,
        has_surprise: Optional[bool] = None,
        limit: Optional[int] = None,
        desc_order: bool = False,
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

    async def get_news_items_window(
        self,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: Optional[int] = None,
        impacts: Optional[List[str]] = None,
        currencies: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_unclassified_news_items(self, since: datetime, end_time: datetime, limit: int = 400) -> List[Any]: ...

    async def count_news_items_by_impact(
        self,
        since: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        impact: Optional[str] = None,
        classified_only: bool = False,
        after_time: Optional[datetime] = None,
        currency: Optional[str] = None,
    ) -> int: ...

    async def get_recent_breaking_news_items(
        self, since: datetime, exclude_id: Optional[int] = None
    ) -> List[Dict[str, Any]]: ...

    async def get_latest_breaking_news_item(self) -> Optional[Dict[str, Any]]: ...

    async def get_latest_news_digest_row(
        self, since: Optional[datetime] = None, end_time: Optional[datetime] = None
    ) -> Optional[Dict[str, Any]]: ...

    async def delete_old_news_digests(self, cutoff: datetime) -> None: ...

    async def get_treasury_yield_values(self, tenors: List[str], limit: int = 30) -> List[float]: ...

    async def get_recent_classified_news_titles(self, since: datetime, end_time: datetime) -> List[str]: ...

    async def save_news_digest_slice(self, payload: Dict[str, Any]) -> Dict[str, Any]: ...

    async def get_news_digest_slices(self, since: datetime, end_time: datetime) -> List[Dict[str, Any]]: ...

    async def save_news_digest(self, payload: Dict[str, Any]) -> None: ...

    async def count_high_impact_news_since(self, since: datetime, end_time: datetime, currency: str) -> int: ...

    async def count_high_breaking_news_by_currency(
        self, since: datetime, end_time: datetime, currencies: Sequence[str]
    ) -> Dict[str, int]: ...

    async def get_all_cot_reports_until(self, as_of: Any) -> List[Dict[str, Any]]: ...

    async def get_max_cot_report_date(self, as_of: Any) -> Optional[Any]: ...

    async def count_new_surprise_events_since(self, last_time: datetime, end_time: datetime) -> int: ...

    async def get_latest_cot_fingerprint(self, as_of: Any) -> Dict[str, List[Any]]: ...

    async def get_surprise_fingerprint(self, as_of: datetime) -> List[Any]: ...

    async def get_macro_metrics_by_type(
        self,
        metric_types: Sequence[str],
        per_type_limit: int = 80,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]: ...

    async def get_vix_series(
        self,
        limit: int = 30,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_fear_greed_series(
        self,
        limit: int = 15,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def has_upcoming_high_impact_event(
        self,
        currencies: Sequence[str],
        now_utc: datetime,
        horizon_hours: float = 4.0,
    ) -> bool: ...

    async def has_active_earnings_blackout(
        self,
        symbol: str,
        now_utc: datetime,
        window_hours: float = 24.0,
    ) -> bool: ...

    async def upsert_equity_earnings_events(
        self,
        events: Sequence[Dict[str, Any]],
        now_utc: Optional[datetime] = None,
    ) -> int: ...

    async def save_ticker_news_items(
        self,
        items: Sequence[Dict[str, Any]],
    ) -> int: ...


_MACRO_DATA_PORT_FACTORY: Any = None


def register_macro_data_port_factory(factory: Any) -> None:
    global _MACRO_DATA_PORT_FACTORY
    _MACRO_DATA_PORT_FACTORY = factory


def get_macro_data_port(session: Any = None) -> Optional[MacroDataPort]:
    if _MACRO_DATA_PORT_FACTORY is None:
        return None
    return _MACRO_DATA_PORT_FACTORY(session)
