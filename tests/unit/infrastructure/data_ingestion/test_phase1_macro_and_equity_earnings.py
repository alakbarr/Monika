"""Phase 1 tests: FRED Fed balance sheet normalization, Fixed Income MacroDataPort wiring,
equity earnings blackout (+/-24h), EQ_EARN macro exclusion, and EquityEarningsCalendarFetcher.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.tools.handlers.macro.fixed_income import handle_get_treasury_yields
from monika.application.scheduler.macro_data_scheduler import MacroDataScheduler
from monika.core.container import get_container
from monika.domain.ports import macro_data_port as macro_port_mod
from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.adapters.scheduler_ingestion_adapter import InfrastructureSchedulerIngestionAdapter
from monika.infrastructure.data_ingestion.sources.equity_earnings_calendar import (
    EquityEarningsCalendarFetcher,
    _classify_headline_impact,
    _extract_yf_earnings_sync,
    _parse_earnings_timestamps,
    _parse_entry_published_utc,
    _to_utc_datetime,
)
from monika.infrastructure.data_ingestion.sources.fred_treasury_yield import (
    FREDDataFetcher,
    MACRO_METRIC_SERIES,
)
from monika.infrastructure.database.models import EconomicCalendar, MacroLiquidityCreditMetric, NewsItem
from monika.infrastructure.database.repositories._macro_equity_calendar_helpers import normalize_utc_ts
from monika.infrastructure.database.repositories.macro_data_repository import SqlAlchemyMacroDataRepository
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from sqlalchemy import select


def test_fred_macro_metric_series_normalized_to_usd_billions() -> None:
    assert MACRO_METRIC_SERIES["WALCL"]["metric_type"] == "FED_WALCL"
    assert MACRO_METRIC_SERIES["WALCL"]["unit"] == "USD_BILLIONS"
    assert MACRO_METRIC_SERIES["WALCL"]["divisor"] == 1000.0
    assert MACRO_METRIC_SERIES["WTREGEN"]["metric_type"] == "FED_TGA"
    assert MACRO_METRIC_SERIES["WTREGEN"]["divisor"] == 1000.0
    assert MACRO_METRIC_SERIES["RRPONTSYD"]["metric_type"] == "FED_ON_RRP"
    assert MACRO_METRIC_SERIES["RRPONTSYD"]["divisor"] == 1.0
    assert MACRO_METRIC_SERIES["CLVMNACSCAB1GQEA19"]["unit"] == "EUR_MILLIONS"


@pytest.mark.asyncio
async def test_fred_fetch_macro_metric_divides_walcl_to_billions(db_session) -> None:
    fetcher = FREDDataFetcher(db_session, {}, api_key="test")
    fetcher._call_fred = AsyncMock(return_value=[{"date": "2026-11-18", "value": "6800000.0"}])
    saved = await fetcher._fetch_macro_metric("WALCL", MACRO_METRIC_SERIES["WALCL"])
    assert saved == 1
    row = (
        await db_session.execute(
            select(MacroLiquidityCreditMetric).where(MacroLiquidityCreditMetric.metric_type == "FED_WALCL")
        )
    ).scalar_one()
    assert row.value == pytest.approx(6800.0)
    assert row.unit == "USD_BILLIONS"


@pytest.mark.asyncio
async def test_fixed_income_reads_macro_data_port_direct_and_derived_and_handles_errors() -> None:
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    store = AsyncMock(spec=ToolMarketStorePort)
    store.list_treasury_yields = AsyncMock(return_value=[SimpleNamespace(tenor="10Y", date=now, yield_percent=4.25)])

    class _MacroDirect:
        async def get_macro_metrics_by_type(self, metric_types, per_type_limit=1):
            return {"FED_NET_LIQUIDITY": [{"value": 5812.345}]}

    class _MacroDerived:
        async def get_macro_metrics_by_type(self, metric_types, per_type_limit=1):
            return {
                "FED_WALCL": [{"value": 6800000.0}],
                "FED_TGA": [{"value": 700.0}],
                "FED_ON_RRP": [{"value": 100.0}],
            }

    class _MacroBoom:
        async def get_macro_metrics_by_type(self, metric_types, per_type_limit=1):
            raise RuntimeError("db error")

    class _MacroEmpty:
        async def get_macro_metrics_by_type(self, metric_types, per_type_limit=1):
            return {}

    prev_factory = macro_port_mod._MACRO_DATA_PORT_FACTORY
    container = get_container()
    prev_store = container.resolve("tool_market_store", None)
    try:
        container.register("tool_market_store", store)
        macro_port_mod.register_macro_data_port_factory(lambda _s: _MacroDirect())
        res_direct = await handle_get_treasury_yields({"days_back": 5}, session=object())
        assert res_direct["fed_net_liquidity_billions"] == 5812.35

        macro_port_mod.register_macro_data_port_factory(lambda _s: _MacroDerived())
        res_derived = await handle_get_treasury_yields({"days_back": 5}, session=object())
        assert res_derived["fed_net_liquidity_billions"] == 6000.0

        macro_port_mod.register_macro_data_port_factory(lambda _s: _MacroEmpty())
        res_empty = await handle_get_treasury_yields({"days_back": 5}, session=object())
        assert res_empty["fed_net_liquidity_billions"] is None

        macro_port_mod.register_macro_data_port_factory(lambda _s: _MacroBoom())
        res_err = await handle_get_treasury_yields({"days_back": 5}, session=object())
        assert res_err["fed_net_liquidity_billions"] is None

        macro_port_mod.register_macro_data_port_factory(lambda _s: None)
        res_none = await handle_get_treasury_yields({"days_back": 5}, session=object())
        assert res_none["fed_net_liquidity_billions"] is None

        macro_port_mod.register_macro_data_port_factory(None)
        assert macro_port_mod.get_macro_data_port(object()) is None
    finally:
        if prev_store is not None:
            container.register("tool_market_store", prev_store)
        macro_port_mod.register_macro_data_port_factory(prev_factory)


@pytest.mark.asyncio
async def test_repository_earnings_upsert_blackout_news_and_calendar_exclusion(db_session) -> None:
    repo = SqlAlchemyMacroDataRepository(db_session)
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)

    assert await repo.upsert_equity_earnings_events([]) == 0
    assert await repo.upsert_equity_earnings_events([{"symbol": "", "event_time": None}], now_utc=now) == 0
    assert await repo.has_active_earnings_blackout("", now, window_hours=24.0) is False
    assert await repo.has_active_earnings_blackout("#AAPL.US", now, window_hours=0.0) is False

    # Normalize_utc_ts helper coverage + empty event_time skip + null event_time row preservation
    assert normalize_utc_ts(datetime(2026, 11, 20, 12, 0)) == datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    assert normalize_utc_ts(date(2026, 11, 20)).hour == 23
    assert normalize_utc_ts("2026-11-20T12:00:00") == datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    assert normalize_utc_ts("2026-11-20T12:00:00+00:00") == datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    assert await repo.upsert_equity_earnings_events([{"symbol": "#AAPL.US", "event_time": None}]) == 0

    # Add historical (>2d old) and null-event_time EQ_EARN rows to cover preservation branches
    hist_dt = now - timedelta(days=10)
    db_session.add(
        EconomicCalendar(
            event_name="EARNINGS:AAPL",
            country="AAPL",
            currency="EQ_EARN",
            impact="high",
            event_time=hist_dt,
            fetched_at=hist_dt,
        )
    )
    db_session.add(
        EconomicCalendar(
            event_name="EARNINGS:AAPL_TBD",
            country="AAPL",
            currency="EQ_EARN",
            impact="high",
            event_time=None,
            fetched_at=hist_dt,
        )
    )
    await db_session.commit()

    earn_dt = now + timedelta(hours=10)
    count1 = await repo.upsert_equity_earnings_events(
        [{"symbol": "#AAPL.US", "event_time": earn_dt, "impact": "HIGH"}],
        now_utc=now,
    )
    assert count1 == 1
    assert await repo.has_active_earnings_blackout("#AAPL.US", now, window_hours=24.0) is True
    assert await repo.has_active_earnings_blackout("#MSFT.US", now, window_hours=24.0) is False

    # Update matching event in place and prune shifted future event when date moves
    shifted_dt = now + timedelta(days=3)
    assert (
        await repo.upsert_equity_earnings_events(
            [{"symbol": "AAPL", "event_time": earn_dt, "fetched_at": now + timedelta(hours=1)}],
            now_utc=now,
        )
        == 1
    )
    assert (
        await repo.upsert_equity_earnings_events(
            [{"symbol": "AAPL", "event_time": shifted_dt}],
            now_utc=now,
        )
        == 1
    )
    assert await repo.has_active_earnings_blackout("AAPL", now, window_hours=24.0) is False

    # EQ_EARN row must NEVER mask empty/stale macro economic calendar in RiskMarketContextMixin
    risk_repo = SqlAlchemyRiskRepository(db_session)
    status = await risk_repo.get_economic_calendar_status(
        currencies=["USD"], now=now + timedelta(minutes=1), window_minutes=15, session=db_session
    )
    assert status["total_events"] == 0
    assert status["latest_calendar_fetch"] is None
    assert status["has_future_coverage"] is False

    # Save per-ticker news items with in-batch and DB URL deduplication
    assert await repo.save_ticker_news_items([]) == 0
    assert await repo.save_ticker_news_items([{"url": "", "title": ""}]) == 0
    added1 = await repo.save_ticker_news_items(
        [
            {"url": "https://ex.com/a", "title": "AAPL EPS Beat", "published_at": now, "fetched_at": now},
            {"url": "https://ex.com/a", "title": "AAPL Duplicate Batch", "published_at": now},
        ]
    )
    assert added1 == 1
    assert await repo.save_ticker_news_items([{"url": "https://ex.com/a", "title": "Only Dup"}]) == 0
    added2 = await repo.save_ticker_news_items(
        [
            {"url": "https://ex.com/a", "title": "AAPL Duplicate DB"},
            {"url": "https://ex.com/b", "title": "NVDA New"},
        ]
    )
    assert added2 == 1
    rows = (await db_session.execute(select(NewsItem))).scalars().all()
    assert len(rows) == 2


@pytest.mark.asyncio
async def test_market_checks_blocks_equity_inside_earnings_blackout() -> None:
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    risk_repo = AsyncMock()
    risk_repo.get_economic_calendar_status = AsyncMock(
        return_value={
            "latest_calendar_fetch": now,
            "total_events": 10,
            "has_future_coverage": True,
            "blacklisted_terms": [],
            "blacklist_events": [],
            "upcoming_high_impact": None,
        }
    )
    gate = RiskGate(settings={}, data_provider=risk_repo)
    mc = gate.market_checks

    class _BlackoutMacro:
        def __init__(self, active: bool) -> None:
            self._active = active

        async def has_active_earnings_blackout(
            self, symbol: str, now_utc: datetime, window_hours: float = 24.0
        ) -> bool:
            return self._active

    prev_factory = macro_port_mod._MACRO_DATA_PORT_FACTORY
    try:
        macro_port_mod.register_macro_data_port_factory(lambda _s: _BlackoutMacro(True))
        ok_blk, reason_blk = await mc.check_news_window(object(), "#NVDA", as_of=now)
        assert ok_blk is False
        assert "earnings blackout" in reason_blk.lower()

        macro_port_mod.register_macro_data_port_factory(lambda _s: _BlackoutMacro(False))
        ok_pass, _ = await mc.check_news_window(object(), "#NVDA", as_of=now)
        assert ok_pass is True

        macro_port_mod.register_macro_data_port_factory(lambda _s: None)
        ok_none, _ = await mc.check_news_window(object(), "#NVDA", as_of=now)
        assert ok_none is True
    finally:
        macro_port_mod.register_macro_data_port_factory(prev_factory)


def test_equity_earnings_pure_helpers_all_branches() -> None:
    assert _to_utc_datetime(None) is None
    ts_like = SimpleNamespace(to_pydatetime=lambda: datetime(2026, 11, 20, 10, 0))
    assert _to_utc_datetime(ts_like) == datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    assert _to_utc_datetime(datetime(2026, 11, 20, 10, 0, tzinfo=UTC)) == datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    assert _to_utc_datetime(date(2026, 11, 20)) == datetime(2026, 11, 20, 14, 30, tzinfo=UTC)
    assert _to_utc_datetime("2026-11-20T15:00:00") == datetime(2026, 11, 20, 15, 0, tzinfo=UTC)
    assert _to_utc_datetime("2026-11-20T15:00:00+00:00") == datetime(2026, 11, 20, 15, 0, tzinfo=UTC)
    assert _to_utc_datetime("not-a-date") is None

    assert _parse_earnings_timestamps("bad") == []
    assert _parse_earnings_timestamps({}) == []
    assert len(_parse_earnings_timestamps({"Earnings Date": [date(2026, 11, 21), "bad"]})) == 1
    assert len(_parse_earnings_timestamps({"Earnings Date": date(2026, 11, 21)})) == 1

    assert _classify_headline_impact("Company beats Q3 EPS guidance") == "HIGH"
    assert _classify_headline_impact("Stock opens higher on Tuesday") == "MEDIUM"

    fallback = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    assert _parse_entry_published_utc({}, fallback) == fallback
    assert _parse_entry_published_utc({"published_parsed": (2026, 11, 20, 8, 30, 0, 0, 0, 0)}, fallback) == datetime(
        2026, 11, 20, 8, 30, 0, tzinfo=UTC
    )
    assert _parse_entry_published_utc({"published_parsed": (2026, 99, 99, 0, 0, 0)}, fallback) == fallback

    seen_yf_tickers: list[str] = []

    def _fake_ticker(sym: str) -> SimpleNamespace:
        seen_yf_tickers.append(sym)
        return SimpleNamespace(calendar={"Earnings Date": [date(2026, 11, 22)]})

    fake_yf = SimpleNamespace(Ticker=_fake_ticker)
    with patch.dict("sys.modules", {"yfinance": fake_yf}):
        assert len(_extract_yf_earnings_sync("AAPL")) == 1
        assert len(_extract_yf_earnings_sync("APPLE")) == 1
        assert len(_extract_yf_earnings_sync("#BRKB")) == 1
    assert seen_yf_tickers == ["AAPL", "AAPL", "BRK-B"]

    bad_yf = SimpleNamespace(Ticker=MagicMock(side_effect=RuntimeError("yf down")))
    with patch.dict("sys.modules", {"yfinance": bad_yf}):
        assert _extract_yf_earnings_sync("AAPL") == []


@pytest.mark.asyncio
async def test_equity_earnings_fetcher_full_lifecycle_and_adapter(db_session) -> None:
    adapter = InfrastructureSchedulerIngestionAdapter()
    fetcher_obj = adapter.create_macro_fetcher("equity_earnings_calendar", db_session, settings={"assets": {}})
    assert isinstance(fetcher_obj, EquityEarningsCalendarFetcher)

    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item><title>AAPL Earnings Surprise</title><link>https://news/1</link><description>EPS beat</description></item>
      <item><title></title><link>https://news/skip</link></item>
    </channel></rss>"""

    async def _earn_ok(t: str) -> list[datetime]:
        return [now + timedelta(hours=18)] if t == "AAPL" else []

    async def _rss_ok(t: str) -> str | None:
        return rss_xml if t == "AAPL" else None

    fetcher = EquityEarningsCalendarFetcher(
        db_session,
        settings={"assets": {"active_symbols": ["#AAPL.US", "#AAPL.US", "EURUSD"], "watchlist": ["#NVDA"]}},
        earnings_fn=_earn_ok,
        rss_fetch_fn=_rss_ok,
    )
    with patch(
        "monika.infrastructure.data_ingestion.sources.equity_earnings_calendar.load_curated_equity_universe_file",
        return_value=(frozenset({"#AAPL.US", "#MSFT.US"}), frozenset({"AAPL", "MSFT", "NVDA"})),
    ):
        # Naive now_utc + active settings resolution
        res = await fetcher.fetch_all(now_utc=datetime(2026, 11, 20, 12, 0), max_earnings_tickers=5, max_rss_tickers=2)
        assert res["status"] == "ok"
        assert res["earnings_saved"] == 1
        assert res["news_saved"] == 1

        # Second immediate run hits 12h cooldown cache
        res_cached = await fetcher.fetch_all(now_utc=now + timedelta(hours=2))
        assert res_cached["status"] == "cached_fresh_12h"

        # Empty explicit symbols returns no_equity_symbols
        res_empty = await fetcher.fetch_all(symbols=[], force=True, max_rss_tickers=0)
        assert res_empty["status"] == "no_equity_symbols"

    # Cover default thread + HTTP RSS paths and exception paths
    async def _earn_err(_t: str) -> list[datetime]:
        raise RuntimeError("boom")

    async def _rss_err(_t: str) -> str | None:
        raise RuntimeError("rss boom")

    err_fetcher = EquityEarningsCalendarFetcher(db_session, earnings_fn=_earn_err, rss_fetch_fn=_rss_err)
    sem = asyncio.Semaphore(2)
    assert await err_fetcher._fetch_ticker_earnings("AAPL", sem) == []
    assert await err_fetcher._fetch_ticker_rss_xml("AAPL", sem) is None

    # Naive and tz-aware EconomicCalendar.fetched_at timestamp coverage in is_stale + max_rss_tickers=0 path
    stale_row = (await db_session.execute(select(EconomicCalendar))).scalar_one()
    stale_row.fetched_at = datetime(2026, 11, 20, 11, 0)
    assert await err_fetcher.is_stale(now_utc=datetime(2026, 11, 20, 12, 0), max_age_hours=12.0) is False

    aware_res = MagicMock()
    aware_res.scalar_one_or_none.return_value = datetime(2026, 11, 20, 11, 0, tzinfo=UTC)
    aware_sess = AsyncMock()
    aware_sess.execute = AsyncMock(return_value=aware_res)
    assert (
        await EquityEarningsCalendarFetcher(aware_sess).is_stale(
            now_utc=datetime(2026, 11, 20, 12, 0, tzinfo=UTC), max_age_hours=12.0
        )
        is False
    )

    with patch(
        "monika.infrastructure.data_ingestion.sources.equity_earnings_calendar.load_curated_equity_universe_file",
        return_value=(frozenset({"#AAPL.US", "#MSFT.US"}), frozenset({"AAPL", "MSFT", "NVDA"})),
    ):
        # Cover filling rss_list from curated_tail when active_eq has fewer than max_rss_tickers
        res_fill_rss = await fetcher.fetch_all(
            force=True, max_earnings_tickers=5, max_rss_tickers=5, now_utc=now + timedelta(days=4)
        )
        assert res_fill_rss["rss_scanned"] == 3

        res_capped_rss = await fetcher.fetch_all(
            force=True, max_earnings_tickers=5, max_rss_tickers=1, now_utc=now + timedelta(days=3)
        )
        assert res_capped_rss["rss_scanned"] == 1

    res_no_rss = await EquityEarningsCalendarFetcher(db_session, earnings_fn=_earn_ok).fetch_all(
        symbols=["AAPL"], force=True, max_rss_tickers=0, now_utc=now + timedelta(days=5)
    )
    assert res_no_rss["rss_scanned"] == 0

    # Default yfinance & HttpClientFactory paths (success + HTTP 404 + exceptions)
    default_fetcher = EquityEarningsCalendarFetcher(db_session)
    fake_yf_ok = SimpleNamespace(Ticker=lambda _s: SimpleNamespace(calendar={"Earnings Date": [now]}))
    with patch.dict("sys.modules", {"yfinance": fake_yf_ok}):
        assert await default_fetcher._fetch_ticker_earnings("AAPL", sem) == [now]
    with patch("asyncio.to_thread", side_effect=RuntimeError("thread err")):
        assert await default_fetcher._fetch_ticker_earnings("AAPL", sem) == []

    resp_200 = AsyncMock()
    resp_200.status = 200
    resp_200.text = AsyncMock(return_value="<rss/>")
    ctx_200 = AsyncMock()
    ctx_200.__aenter__ = AsyncMock(return_value=resp_200)
    ctx_200.__aexit__ = AsyncMock(return_value=False)

    resp_404 = AsyncMock()
    resp_404.status = 404
    ctx_404 = AsyncMock()
    ctx_404.__aenter__ = AsyncMock(return_value=resp_404)
    ctx_404.__aexit__ = AsyncMock(return_value=False)

    http_sess = MagicMock()
    http_sess.get = MagicMock(side_effect=[ctx_200, ctx_404, RuntimeError("net err")])
    factory = MagicMock()
    factory.get_public_session = AsyncMock(return_value=http_sess)
    with patch(
        "monika.infrastructure.data_ingestion.sources.equity_earnings_calendar.HttpClientFactory.get_instance",
        return_value=factory,
    ):
        assert await default_fetcher._fetch_ticker_rss_xml("AAPL", sem) == "<rss/>"
        assert await default_fetcher._fetch_ticker_rss_xml("AAPL", sem) is None
        assert await default_fetcher._fetch_ticker_rss_xml("AAPL", sem) is None

    # Broker equity CFD -> Yahoo ticker translation, deduplication, and bidirectional blackout parity
    seen_earn_yf: list[str] = []
    seen_rss_yf: list[str] = []

    async def _mapped_earn(yf_t: str) -> list[datetime]:
        seen_earn_yf.append(yf_t)
        if yf_t in {"AAPL", "KO", "BRK-B", "BNY", "XYZ"}:
            return [now + timedelta(hours=12)]
        return []

    rss_xml_apple = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item><title>APPLE CFD Catalyst</title><link>https://news/apple-2</link><description>Apple EPS beat</description></item>
    </channel></rss>"""

    async def _mapped_rss(yf_t: str) -> str | None:
        seen_rss_yf.append(yf_t)
        if yf_t == "AAPL":
            return rss_xml_apple
        return None

    mapped_fetcher = EquityEarningsCalendarFetcher(
        db_session,
        earnings_fn=_mapped_earn,
        rss_fetch_fn=_mapped_rss,
    )
    mapped_res = await mapped_fetcher.fetch_all(
        symbols=["APPLE", "#AAPL.US", "COCA-COLA", "#BRKB", "BK", "#SQ", "#MSFT"],
        force=True,
        max_earnings_tickers=10,
        max_rss_tickers=10,
        now_utc=now + timedelta(days=10),
    )
    assert mapped_res["status"] == "ok"
    assert mapped_res["empty_earnings_tickers"] == 1
    # AAPL and APPLE deduplicated into a single AAPL Yahoo fetch
    assert seen_earn_yf == ["AAPL", "KO", "BRK-B", "BNY", "XYZ", "MSFT"]
    assert seen_rss_yf == ["AAPL", "KO", "BRK-B", "BNY", "XYZ", "MSFT"]

    repo = SqlAlchemyMacroDataRepository(db_session)
    check_time = now + timedelta(hours=12)
    assert await repo.has_active_earnings_blackout("APPLE", check_time, window_hours=24.0) is True
    assert await repo.has_active_earnings_blackout("COCA-COLA", check_time, window_hours=24.0) is True
    assert await repo.has_active_earnings_blackout("KO", check_time, window_hours=24.0) is True
    assert await repo.has_active_earnings_blackout("BRK-B", check_time, window_hours=24.0) is True
    assert await repo.has_active_earnings_blackout("#BK", check_time, window_hours=24.0) is True
    assert await repo.has_active_earnings_blackout("XYZ", check_time, window_hours=24.0) is True

    # NewsItem keeps both broker symbol and translated Yahoo ticker in currency_tags
    apple_news = (
        (await db_session.execute(select(NewsItem).where(NewsItem.url == "https://news/apple-2"))).scalars().all()
    )
    assert any("APPLE" in (n.currency_tags or "") and "AAPL" in (n.currency_tags or "") for n in apple_news)


@pytest.mark.asyncio
async def test_macro_data_scheduler_handles_equity_earnings_failure() -> None:
    scheduler = MacroDataScheduler({"trading": {"schedule": {"macro_data_refresh_minutes": 30}}})
    wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=UTC)
    fake_ingestion = MagicMock(spec=SchedulerIngestionPort)

    def _create(source_name, _session, settings=None):
        if source_name == "equity_earnings_calendar":
            raise RuntimeError("earnings boom")
        raise RuntimeError("skip")

    fake_ingestion.create_macro_fetcher = MagicMock(side_effect=_create)
    fake_cm = MagicMock()
    fake_cm.__aenter__ = AsyncMock(return_value=object())
    fake_cm.__aexit__ = AsyncMock(return_value=False)

    container = get_container()
    prev_ing = container.resolve("scheduler_ingestion_port", None)
    try:
        container.register("scheduler_ingestion_port", fake_ingestion)
        with (
            patch(
                "monika.application.scheduler.macro_data_scheduler.datetime",
                MagicMock(now=MagicMock(return_value=wed_dt)),
            ),
            patch("monika.application.scheduler.macro_data_scheduler.get_session", return_value=fake_cm),
        ):
            res = await scheduler.refresh_macro_data()
    finally:
        if prev_ing is not None:
            container.register("scheduler_ingestion_port", prev_ing)
    assert res["equity_earnings_calendar"] == {"error": "earnings boom"}
