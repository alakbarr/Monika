# ==============================================================================
# File: domain/ports/tool_market_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for Market Data, SMC, Macro, News, Quant, and System
Info Tool Handlers (PR R3.4 Slice D).

Isolates `application/analysis/tools/handlers/*` and `application/analysis/tools/domain/*`
from SQLAlchemy and concrete ORM models. Resolved via
`resolve_port("tool_market_store", ToolMarketStorePort)`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class ToolMarketStorePort(Protocol):
    """Typed store port backing market data, SMC, macro, news, quant, and system-info tool handlers."""

    async def list_ohlcv_bars(
        self,
        *,
        symbol: str,
        timeframe: str,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        ascending: bool = False,
        limit: Optional[int] = None,
        tx: object,
    ) -> list[object]:
        """Return OHLCV bar rows for `(symbol, timeframe)` with optional time window and ordering."""
        ...

    async def get_latest_ohlcv_bar(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        until: Optional[datetime] = None,
        tx: object,
    ) -> Optional[object]:
        """Return the single most recent OHLCV bar row for `symbol` (optionally scoped by `timeframe`/`until`)."""
        ...

    async def get_latest_ohlcv_close(
        self,
        *,
        symbol: str,
        timeframes: Optional[Sequence[str]] = None,
        until: Optional[datetime] = None,
        tx: object,
    ) -> Optional[float]:
        """Return the latest OHLCV close price for `symbol`, if available."""
        ...

    async def list_ohlcv_closes(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int = 100,
        tx: object,
    ) -> list[float]:
        """Return recent close prices in descending timestamp order."""
        ...

    async def list_ohlcv_timestamp_closes(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int = 100,
        tx: object,
    ) -> list[tuple[object, float]]:
        """Return recent `(timestamp, close)` pairs in descending timestamp order."""
        ...

    async def list_swing_points(
        self,
        *,
        symbol: str,
        timeframe: str,
        until: Optional[datetime] = None,
        limit: int = 20,
        tx: object,
    ) -> list[object]:
        """Return recent SwingPoint rows ordered descending by timestamp."""
        ...

    async def list_structure_breaks(
        self,
        *,
        symbol: str,
        timeframe: str,
        until: Optional[datetime] = None,
        limit: int = 5,
        tx: object,
    ) -> list[object]:
        """Return recent StructureBreak rows ordered descending by `formed_at`."""
        ...

    async def list_sr_zones(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        as_of: Optional[datetime] = None,
        order_by: Optional[str] = None,
        limit: int = 10,
        tx: object,
    ) -> list[object]:
        """Return Support/Resistance zone rows with optional point-in-time and sort order."""
        ...

    async def list_order_blocks(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        since: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        unmitigated_only: bool = False,
        limit: int = 10,
        tx: object,
    ) -> list[object]:
        """Return OrderBlock rows ordered descending by `formed_at`."""
        ...

    async def list_fvg_zones(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        as_of: Optional[datetime] = None,
        unfilled_only: bool = False,
        order_desc: bool = True,
        limit: int = 30,
        tx: object,
    ) -> list[object]:
        """Return Fair Value Gap rows with optional point-in-time and fill filtering."""
        ...

    async def list_liquidity_zones(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int = 20,
        tx: object,
    ) -> list[object]:
        """Return LiquidityZone rows ordered descending by `identified_at`."""
        ...

    async def get_latest_technical_indicator(
        self,
        *,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        until: datetime,
        tx: object,
    ) -> Optional[object]:
        """Return the latest TechnicalIndicator row for `(symbol, timeframe, indicator_name)` up to `until`."""
        ...

    async def list_economic_calendar_events(
        self,
        *,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        event_name_like: Optional[str] = None,
        impact_filter: Optional[str] = None,
        currencies: Optional[Sequence[str]] = None,
        require_surprise_score: bool = False,
        ascending: bool = True,
        limit: Optional[int] = 100,
        synchronized: bool = False,
        tx: object,
    ) -> list[object]:
        """Return EconomicCalendar rows matching the given time, impact, currency, and name filters."""
        ...

    async def list_treasury_yields(
        self,
        *,
        since: datetime,
        until: datetime,
        tenor: Optional[str] = None,
        tx: object,
    ) -> list[object]:
        """Return TreasuryYield rows within `[since, until]` (optionally filtered by `tenor`)."""
        ...

    async def list_bond_yields(
        self,
        *,
        until: datetime,
        since: Optional[datetime] = None,
        country_tenor: Optional[str] = None,
        limit: Optional[int] = None,
        tx: object,
    ) -> list[object]:
        """Return BondYieldData rows up to `until`, optionally filtered by `since` or `country_tenor`."""
        ...

    async def list_interest_rates(
        self,
        *,
        until: datetime,
        tx: object,
    ) -> list[object]:
        """Return InterestRate rows effective at or before `until`, ordered by bank and descending date."""
        ...

    async def list_central_bank_expectations(
        self,
        *,
        bank: Optional[str] = None,
        order_by_bank: bool = True,
        limit: Optional[int] = None,
        synchronized: bool = True,
        tx: object,
    ) -> list[object]:
        """Return CentralBankRateExpectation rows ordered most-recent first."""
        ...

    async def list_fedwatch_probabilities(
        self,
        *,
        until: datetime,
        meeting_filter: Optional[str] = None,
        limit: int = 200,
        tx: object,
    ) -> list[object]:
        """Return FedWatchProbability rows fetched at or before `until`."""
        ...

    async def list_cot_reports(
        self,
        *,
        until: datetime,
        market_codes: Optional[Sequence[str]] = None,
        tx: object,
    ) -> list[object]:
        """Return COTReport rows at or before `until`, optionally filtered by CFTC `market_codes`."""
        ...

    async def list_vix_data(
        self,
        *,
        since: datetime,
        until: datetime,
        tx: object,
    ) -> list[object]:
        """Return VIXData rows within `[since, until]` ordered descending by date."""
        ...

    async def list_dxy_data(
        self,
        *,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        limit: Optional[int] = None,
        synchronized: bool = False,
        tx: object,
    ) -> list[object]:
        """Return DXYData rows ordered descending by date."""
        ...

    async def list_news_items(
        self,
        *,
        cutoff: datetime,
        until: datetime,
        query_text: Optional[str] = None,
        currency: Optional[str] = None,
        allowed_impacts: Optional[Sequence[str]] = None,
        source_filter: Optional[str] = None,
        limit: int = 20,
        tx: object,
    ) -> list[object]:
        """Return filtered NewsItem rows ordered by coalesced publication/fetch timestamp descending."""
        ...

    async def list_recent_news_items_for_symbol(
        self,
        *,
        since: datetime,
        symbol: Optional[str] = None,
        limit: int = 10,
        tx: object,
    ) -> list[object]:
        """Return recent NewsItem rows fetched since `since`, optionally matching `symbol`."""
        ...

    async def get_latest_news_digest(
        self,
        *,
        until: datetime,
        since: Optional[datetime] = None,
        tx: object,
    ) -> Optional[object]:
        """Return the latest NewsDigest row up to `until` (optionally at or after `since`)."""
        ...

    async def get_latest_news_digest_slice(self, *, tx: object) -> Optional[object]:
        """Return the latest NewsDigestSlice row ordered descending by `generated_at`."""
        ...

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        """Read a single SystemConfig value string by exact `key`."""
        ...

    async def get_first_system_config_value(
        self,
        *,
        keys: Sequence[str],
        tx: object,
    ) -> Optional[str]:
        """Read the first matching SystemConfig value string from `keys`."""
        ...

    async def list_system_config_values(
        self,
        *,
        keys: Sequence[str],
        synchronized: bool = True,
        tx: object,
    ) -> list[str]:
        """Read all non-empty SystemConfig value strings matching `keys`."""
        ...

    async def get_latest_risk_state(self, *, since: datetime, tx: object) -> Optional[object]:
        """Return the latest RiskState row with `date >= since`."""
        ...

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[object]:
        """Return the latest FundamentalBrief row ordered descending by `generated_at`."""
        ...

    async def list_recent_error_logs(
        self,
        *,
        since: datetime,
        categories: Sequence[str],
        limit: int = 5,
        tx: object,
    ) -> list[object]:
        """Return recent ActivityLog error rows matching `categories` since `since`."""
        ...

    async def list_token_usage_by_model(self, *, since: datetime, tx: object) -> list[object]:
        """Return aggregated token usage rows grouped by model name since `since`."""
        ...

    async def list_token_usage_by_task(self, *, since: datetime, tx: object) -> list[object]:
        """Return aggregated token usage rows grouped by task name since `since`."""
        ...

    async def list_paper_trades(
        self,
        *,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        closed_since: Optional[datetime] = None,
        ascending_closed: bool = False,
        tx: object,
    ) -> list[object]:
        """Return PaperTradeRecord rows filtered by optional status, symbol, and closed timestamp."""
        ...

    async def list_closed_positions_since(
        self,
        *,
        closed_since: datetime,
        tx: object,
    ) -> list[object]:
        """Return Position rows with `closed_at >= closed_since` ordered ascending by `closed_at`."""
        ...

    async def list_asset_analyses_since(
        self,
        *,
        generated_since: datetime,
        tx: object,
    ) -> list[object]:
        """Return AssetAnalysis rows with `generated_at >= generated_since`."""
        ...


__all__ = ["ToolMarketStorePort"]
