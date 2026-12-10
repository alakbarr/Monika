"""Unit & integration tests for Fase 3 Macro-Regime Council infrastructure components."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import sys
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from monika.core.risk.quant_scorecard import MACRO_COUNCIL_SLOT, build_macro_council_scorecard
from monika.domain.entities.order_status import OrderStatus
from monika.infrastructure.adapters.scheduler_ingestion_adapter import InfrastructureSchedulerIngestionAdapter
from monika.infrastructure.brokers.mt5 import constants as mt5_constants
from monika.infrastructure.data_ingestion.sources import cftc_cot
from monika.infrastructure.data_ingestion.sources.cross_asset_macro_fetcher import (
    CROSS_ASSET_YAHOO_SERIES,
    CrossAssetMacroFetcher,
)
from monika.infrastructure.data_ingestion.sources.fear_greed import FearGreedFetcher
from monika.infrastructure.data_ingestion.sources.fed_liquidity_h41_fetcher import FedLiquidityH41Fetcher
from monika.infrastructure.data_ingestion.sources.fred_treasury_yield import FREDDataFetcher
from monika.infrastructure.database.models import (
    AssetAnalysis,
    COTReport,
    EconomicCalendar,
    MacroLiquidityCreditMetric,
    Order,
    PaperTradeRecord,
    Position,
    VIXData,
)
from monika.infrastructure.database.repositories.macro_data_repository import SqlAlchemyMacroDataRepository
from monika.infrastructure.database.repositories.memory_store_repository import SqlAlchemyMemoryStoreRepository
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.infrastructure.network.http_client_factory import HttpClientFactory


def _make_yahoo_chart(timestamps: list[int], closes: list[float | None]) -> dict[str, Any]:
    return {
        "chart": {
            "result": [
                {
                    "timestamp": timestamps,
                    "indicators": {"quote": [{"close": closes}]},
                }
            ]
        }
    }


@pytest.mark.asyncio
async def test_cross_asset_macro_fetcher_persists_idempotently_and_handles_edge_cases(db_session: Any) -> None:
    d1 = int(datetime(2026, 4, 1, 20, 0, tzinfo=UTC).timestamp())
    d1_dup = int(datetime(2026, 4, 1, 21, 0, tzinfo=UTC).timestamp())
    d2 = int(datetime(2026, 4, 2, 20, 0, tzinfo=UTC).timestamp())
    d3 = int(datetime(2026, 4, 3, 20, 0, tzinfo=UTC).timestamp())

    db_session.add(
        MacroLiquidityCreditMetric(
            metric_type="YAHOO_VIX3M",
            country="US",
            record_date=datetime(2026, 4, 1, 0, 0),
            value=19.5,
            unit="INDEX",
            regime="NORMAL",
        )
    )
    await db_session.flush()

    async def _fake_fetch(url: str, **_kwargs: Any) -> dict[str, Any] | None:
        if "%5EVIX3M" in url or "^VIX3M" in url:
            return _make_yahoo_chart([d1, d1_dup, d2, d3], [19.5, 19.8, float("nan"), 21.25])
        if "%5EVVIX" in url or "^VVIX" in url:
            return None
        if "%5EMOVE" in url or "^MOVE" in url:
            return _make_yahoo_chart([d1, d2], [98.5, 102.0])
        if "/TLT" in url:
            return _make_yahoo_chart([d1, d2], [0.0, -5.0])
        if "/SPY" in url:
            return _make_yahoo_chart([d1, d1_dup, d2], [510.0, 511.0, 515.5])
        if "/HYG" in url:
            return _make_yahoo_chart([], [])
        if "GC%3DF" in url or "GC=F" in url:
            return _make_yahoo_chart([d1, d2], [2700.0, 2750.0])
        if "SI%3DF" in url or "SI=F" in url:
            return _make_yahoo_chart([d1, d2], [30.0, 31.25])
        if "HG%3DF" in url or "HG=F" in url:
            return _make_yahoo_chart([d1, d2], [4.15, 4.25])
        return _make_yahoo_chart([d1, d2], [220.0, 225.0])

    fetcher = CrossAssetMacroFetcher(db_session, fetch_fn=_fake_fetch)
    assert len(CROSS_ASSET_YAHOO_SERIES) == 10
    saved = await fetcher.fetch_all(range_param="4mo")

    assert saved["YAHOO_VIX3M"] == 1
    assert saved["YAHOO_VVIX"] == 0
    assert saved["YAHOO_MOVE"] == 2
    assert saved["YAHOO_TLT"] == 0
    assert saved["YAHOO_SPY"] == 2
    assert saved["YAHOO_HYG"] == 0
    assert saved["YAHOO_SMH"] == 2
    assert saved["YAHOO_GOLD_FUT"] == 2
    assert saved["YAHOO_SILVER_FUT"] == 2
    assert saved["YAHOO_COPPER_FUT"] == 2
    assert saved["GOLD_SILVER_RATIO"] == 2
    assert saved["COPPER_GOLD_RATIO"] == 2

    saved_again = await fetcher.fetch_all(range_param="4mo")
    assert sum(saved_again.values()) == 0

    # Incremental follow-up day tests existing_map carry-over branch in _persist_derived_ratio
    db_session.add_all(
        [
            MacroLiquidityCreditMetric(
                metric_type="YAHOO_GOLD_FUT",
                country="US",
                record_date=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
                value=2790.0,
                unit="USD",
                regime="NORMAL",
            ),
            MacroLiquidityCreditMetric(
                metric_type="YAHOO_SILVER_FUT",
                country="US",
                record_date=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
                value=31.0,
                unit="USD",
                regime="NORMAL",
            ),
        ]
    )
    await db_session.flush()
    inc_saved = await fetcher._persist_derived_ratio(
        ratio_metric="GOLD_SILVER_RATIO",
        num_metric="YAHOO_GOLD_FUT",
        den_metric="YAHOO_SILVER_FUT",
        scale=1.0,
        unit="RATIO",
    )
    assert inc_saved == 1

    gs_rows = (
        (
            await db_session.execute(
                select(MacroLiquidityCreditMetric)
                .where(MacroLiquidityCreditMetric.metric_type == "GOLD_SILVER_RATIO")
                .order_by(MacroLiquidityCreditMetric.record_date.asc())
            )
        )
        .scalars()
        .all()
    )
    assert len(gs_rows) == 3
    assert gs_rows[0].value == pytest.approx(90.0, abs=1e-4)
    assert gs_rows[1].value == pytest.approx(88.0, abs=1e-4)
    assert gs_rows[2].value == pytest.approx(90.0, abs=1e-4)

    # Edge cases: empty common days & non-positive stored numerator filtered cleanly
    db_session.add(
        MacroLiquidityCreditMetric(
            metric_type="YAHOO_TEST_NUM",
            country="US",
            record_date=datetime(2026, 4, 5, 0, 0, tzinfo=UTC),
            value=-10.0,
            unit="USD",
            regime="NORMAL",
        )
    )
    await db_session.flush()
    assert (
        await fetcher._persist_derived_ratio(
            ratio_metric="EMPTY_RATIO",
            num_metric="YAHOO_TEST_NUM",
            den_metric="YAHOO_SILVER_FUT",
            scale=1.0,
            unit="RATIO",
        )
        == 0
    )

    rows = (
        (
            await db_session.execute(
                select(MacroLiquidityCreditMetric).where(MacroLiquidityCreditMetric.metric_type == "YAHOO_SPY")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2

    custom_fetcher = CrossAssetMacroFetcher(
        db_session,
        series_map={"SPY": ("YAHOO_SPY", "USD")},
        fetch_fn=_fake_fetch,
    )
    with (
        patch(
            "monika.infrastructure.data_ingestion.sources.cross_asset_macro_fetcher.fetch_yahoo_chart_result",
            new=AsyncMock(return_value={"timestamp": [], "indicators": {"quote": [{"close": []}]}}),
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.cross_asset_macro_fetcher.chart_result_to_close_records",
            return_value=[],
        ),
    ):
        assert await custom_fetcher.fetch_all() == {"YAHOO_SPY": 0}


def test_scheduler_adapter_and_cftc_silver_and_mt5_global_aliases() -> None:
    adapter = InfrastructureSchedulerIngestionAdapter()
    fake_session = MagicMock()
    fetcher = adapter.create_macro_fetcher("cross_asset_macro", fake_session)
    assert isinstance(fetcher, CrossAssetMacroFetcher)
    assert "084691" in cftc_cot.COMMODITY_CODES

    class _FakeMT5:
        def __init__(self, known: set[str]) -> None:
            self._known = known

        def symbol_info(self, name: str) -> object | None:
            return {"name": name} if name in self._known else None

        def symbols_get(self) -> list[Any]:
            return []

    mt5_constants._BROKER_SYMBOL_CACHE.clear()
    with (
        patch("monika.infrastructure.brokers.mt5_compat.ensure_mt5_module"),
        patch.dict(sys.modules, {"MetaTrader5": _FakeMT5({"NAS100", "GER40", "SPX500", "JPN225"})}),
    ):
        assert mt5_constants._resolve_broker_symbol("US100") == "NAS100"
        assert mt5_constants._resolve_broker_symbol("USTEC") == "NAS100"
        assert mt5_constants._resolve_broker_symbol("DE30") == "GER40"
        assert mt5_constants._resolve_broker_symbol("DE40") == "GER40"
        assert mt5_constants._resolve_broker_symbol("US500") == "SPX500"
        assert mt5_constants._resolve_broker_symbol("JP225") == "JPN225"
    mt5_constants._BROKER_SYMBOL_CACHE.clear()


@pytest.mark.asyncio
async def test_fear_greed_fetcher_persists_daily_history_to_macro_metrics(db_session: Any) -> None:
    t1 = int(datetime(2026, 4, 10, 12, 0, tzinfo=UTC).timestamp())
    t2 = int(datetime(2026, 4, 11, 12, 0, tzinfo=UTC).timestamp())

    db_session.add(
        MacroLiquidityCreditMetric(
            metric_type="CRYPTO_FEAR_GREED",
            country="GLOBAL",
            record_date=datetime(2026, 4, 10, 0, 0),
            value=25.0,
            unit="INDEX",
            regime="Extreme Fear",
        )
    )
    await db_session.flush()

    payload = {
        "data": [
            {"value": "30", "value_classification": "Fear", "timestamp": str(t2)},
            {"value": "31", "value_classification": "Fear", "timestamp": str(t2)},
            {"value": "25", "value_classification": "Extreme Fear", "timestamp": str(t1)},
            {"value": "40", "value_classification": "Neutral", "timestamp": "999999999999999999999"},
            {"value": "42", "value_classification": "Neutral", "timestamp": "not-a-ts"},
        ]
    }

    fetcher = FearGreedFetcher(db_session)
    with patch(
        "monika.infrastructure.data_ingestion.sources.fear_greed.fetch_with_retry",
        new=AsyncMock(return_value=payload),
    ):
        res = await fetcher.fetch()

    assert res["current_value"] == 30
    rows = (
        (
            await db_session.execute(
                select(MacroLiquidityCreditMetric).where(MacroLiquidityCreditMetric.metric_type == "CRYPTO_FEAR_GREED")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 3


@pytest.mark.asyncio
async def test_fed_liquidity_h41_fetcher_backfills_weekly_series(db_session: Any) -> None:
    fred_responses = {
        "WALCL": {
            "observations": [
                {"date": "2026-04-08", "value": "7000000"},
                {"date": "2026-04-01", "value": "6950000"},
                {"date": "", "value": "6900000"},
                {"date": "bad-date", "value": "6850000"},
                {"date": "2026-03-25", "value": "."},
            ]
        },
        "WTREGEN": {
            "observations": [
                {"date": "2026-04-08", "value": "500000"},
                {"date": "2026-04-01", "value": "480000"},
            ]
        },
        "RRPONTSYD": {
            "observations": [
                {"date": "2026-04-08", "value": "100.0"},
                {"date": "2026-04-01", "value": "120.0"},
            ]
        },
    }

    def _make_get_ctx(url: str, **_kwargs: Any) -> AsyncMock:
        series = next(s for s in fred_responses if f"series_id={s}" in url)
        assert "limit=12" in url
        resp = AsyncMock()
        resp.status = 200
        resp.json = AsyncMock(return_value=fred_responses[series])
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=resp)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    mock_http = MagicMock()
    mock_http.get = MagicMock(side_effect=_make_get_ctx)
    mock_factory = MagicMock()
    mock_factory.get_public_session = AsyncMock(return_value=mock_http)

    fetcher = FedLiquidityH41Fetcher(db_session, api_key="test_key")
    with patch.object(HttpClientFactory, "get_instance", return_value=mock_factory):
        result = await fetcher.fetch_and_store_liquidity()

    assert result["status"] == "available"
    rows = (
        (
            await db_session.execute(
                select(MacroLiquidityCreditMetric).where(MacroLiquidityCreditMetric.metric_type == "FED_NET_LIQUIDITY")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) >= 2
    assert any(r.regime == "BACKFILL" for r in rows)


@pytest.mark.asyncio
async def test_fred_fetcher_uses_extended_limits_for_council_windows(db_session: Any) -> None:
    seen_limits: dict[str, int] = {}

    async def _fake_fetch_with_retry(
        _url: str, *, params: dict[str, Any] | None = None, **_kwargs: Any
    ) -> dict[str, Any]:
        p = params or {}
        if "series_id" in p:
            seen_limits[str(p["series_id"])] = int(p.get("limit", 0))
        return {"observations": []}

    mock_http = MagicMock()
    mock_factory = MagicMock()
    mock_factory.get_public_session = AsyncMock(return_value=mock_http)

    cfg = {
        "series": {
            "us_10y": "DGS10",
            "hy_oas": "BAMLH0A0HYM2",
            "fed_assets": "WALCL",
            "fed_rate": "FEDFUNDS",
        }
    }
    fetcher = FREDDataFetcher(db_session, config=cfg, api_key="dummy")
    with (
        patch.object(HttpClientFactory, "get_instance", return_value=mock_factory),
        patch(
            "monika.infrastructure.data_ingestion.sources.fred_treasury_yield.fetch_with_retry",
            side_effect=_fake_fetch_with_retry,
        ),
    ):
        await fetcher.fetch_all()

    assert seen_limits["DGS10"] == 45
    assert seen_limits["BAMLH0A0HYM2"] == 45
    assert seen_limits["WALCL"] == 12
    assert seen_limits["FEDFUNDS"] == 1


@pytest.mark.asyncio
async def test_macro_data_repository_council_queries_and_cot_lag(db_session: Any) -> None:
    repo = SqlAlchemyMacroDataRepository(db_session)
    tuesday = datetime(2026, 4, 7, 0, 0, tzinfo=UTC)
    prev_tuesday = datetime(2026, 3, 31, 0, 0, tzinfo=UTC)

    db_session.add_all(
        [
            COTReport(
                report_date=tuesday,
                market_code="088691",
                dealer_long=100,
                dealer_short=50,
                asset_mgr_long=300,
                asset_mgr_short=120,
                leveraged_long=200,
                leveraged_short=80,
            ),
            COTReport(
                report_date=prev_tuesday,
                market_code="088691",
                dealer_long=90,
                dealer_short=60,
                asset_mgr_long=280,
                asset_mgr_short=130,
                leveraged_long=190,
                leveraged_short=95,
            ),
            MacroLiquidityCreditMetric(
                metric_type="YAHOO_VIX3M",
                country="US",
                record_date=datetime(2026, 4, 8, tzinfo=UTC),
                value=18.5,
                unit="INDEX",
            ),
            MacroLiquidityCreditMetric(
                metric_type="YAHOO_VIX3M",
                country="US",
                record_date=datetime(2026, 4, 9, tzinfo=UTC),
                value=19.2,
                unit="INDEX",
            ),
            MacroLiquidityCreditMetric(
                metric_type="HY_OAS",
                country="US",
                record_date=datetime(2026, 4, 8, tzinfo=UTC),
                value=3.4,
                unit="PERCENT",
            ),
            MacroLiquidityCreditMetric(
                metric_type="CRYPTO_FEAR_GREED",
                country="GLOBAL",
                record_date=datetime(2026, 4, 8, tzinfo=UTC),
                value=22.0,
                unit="INDEX",
                regime="Extreme Fear",
            ),
            VIXData(date=datetime(2026, 4, 8, tzinfo=UTC), close=16.5),
            VIXData(date=datetime(2026, 4, 9, tzinfo=UTC), close=17.8),
            EconomicCalendar(
                event_name="US CPI",
                currency="USD",
                impact="HIGH",
                event_time=datetime(2026, 4, 10, 12, 30, tzinfo=UTC),
            ),
            EconomicCalendar(
                event_name="EUR Retail",
                currency="EUR",
                impact="medium",
                event_time=datetime(2026, 4, 10, 11, 0, tzinfo=UTC),
            ),
        ]
    )
    await db_session.flush()

    assert len(await repo.get_cot_reports("088691", limit=5)) == 2
    thursday = datetime(2026, 4, 9, 18, 0, tzinfo=UTC)
    friday = datetime(2026, 4, 10, 20, 0, tzinfo=UTC)
    cot_thu = await repo.get_cot_reports("088691", limit=5, as_of=thursday, publication_lag_days=3)
    assert len(cot_thu) == 1
    assert cot_thu[0]["dealer_long"] == 90
    assert cot_thu[0]["asset_mgr_long"] == 280

    cot_fri = await repo.get_cot_reports("088691", limit=5, as_of=friday, publication_lag_days=3)
    assert len(cot_fri) == 2
    assert cot_fri[0]["dealer_long"] == 100

    by_type_all = await repo.get_macro_metrics_by_type(["YAHOO_VIX3M", "HY_OAS"], per_type_limit=10)
    assert len(by_type_all["YAHOO_VIX3M"]) == 2
    assert len(by_type_all["HY_OAS"]) == 1
    by_type_asof = await repo.get_macro_metrics_by_type(
        ["YAHOO_VIX3M"], per_type_limit=10, as_of=datetime(2026, 4, 8, 12, 0, tzinfo=UTC)
    )
    assert len(by_type_asof["YAHOO_VIX3M"]) == 1

    assert len(await repo.get_vix_series(limit=5)) == 2
    assert len(await repo.get_vix_series(limit=5, as_of=datetime(2026, 4, 8, 12, 0, tzinfo=UTC))) == 1
    assert len(await repo.get_fear_greed_series(limit=5)) == 1
    assert len(await repo.get_fear_greed_series(limit=5, as_of=datetime(2026, 4, 7, 0, 0, tzinfo=UTC))) == 0

    now_check = datetime(2026, 4, 10, 10, 0, tzinfo=UTC)
    assert await repo.has_upcoming_high_impact_event(["usd"], now_check, horizon_hours=4.0) is True
    assert await repo.has_upcoming_high_impact_event(["EUR"], now_check, horizon_hours=4.0) is False
    assert await repo.has_upcoming_high_impact_event(["USD"], now_check, horizon_hours=1.0) is False
    assert await repo.has_upcoming_high_impact_event([], now_check, horizon_hours=4.0) is False
    assert await repo.has_upcoming_high_impact_event(["USD"], now_check, horizon_hours=0.0) is False


@pytest.mark.asyncio
async def test_memory_store_council_precedents_and_risk_exposure_tags(db_session: Any) -> None:
    mem_repo = SqlAlchemyMemoryStoreRepository(db_session)
    risk_repo = SqlAlchemyRiskRepository(db_session)

    now = datetime(2026, 4, 15, 12, 0, tzinfo=UTC)
    sc_match = build_macro_council_scorecard(
        asset_class="indices",
        archetype_id="A1_TREND_PB_BUY",
        direction="BUY",
        judge_decision="APPROVE",
        judge_tier="HIGH",
        judge_tier_mult=1.0,
        entry_price=20000.0,
        stop_loss=19800.0,
        take_profit=20140.0,
        hard_veto=False,
        hallucination_count=0,
        score_drift=0,
        ev_positive=True,
    )
    sc_other_ac = dict(sc_match, asset_class="metals")
    sc_other_arch = dict(sc_match, archetype_id="A2_RSI2_EXT_BUY")

    a1 = AssetAnalysis(
        symbol="DE40",
        decision="BUY",
        confidence=0.85,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confluence_factors_json=json.dumps({"macro_council_scorecard": sc_match}),
    )
    a2 = AssetAnalysis(
        symbol="XAUUSD",
        decision="BUY",
        confidence=0.80,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confluence_factors_json=json.dumps({"macro_council_scorecard": sc_other_ac}),
    )
    a3 = AssetAnalysis(
        symbol="JP225",
        decision="BUY",
        confidence=0.80,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confluence_factors_json=json.dumps({"macro_council_scorecard": sc_other_arch}),
    )
    a_no_sc = AssetAnalysis(
        symbol="US500",
        decision="BUY",
        confidence=0.75,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confluence_factors_json="{}",
    )
    db_session.add_all([a1, a2, a3, a_no_sc])
    await db_session.flush()

    db_session.add_all(
        [
            PaperTradeRecord(
                symbol="DE40",
                direction="BUY",
                entry_price=20000.0,
                stop_loss=19800.0,
                take_profit=20140.0,
                volume=0.1,
                status="closed",
                pnl_pct=0.70,
                exit_reason="tp_hit",
                source_strategy_id=MACRO_COUNCIL_SLOT,
                decision_source=MACRO_COUNCIL_SLOT,
                analysis_id=a1.id,
                closed_at=now - timedelta(days=2),
            ),
            PaperTradeRecord(
                symbol="DE40",
                direction="BUY",
                entry_price=20100.0,
                stop_loss=19900.0,
                take_profit=20240.0,
                volume=0.1,
                status="closed",
                pnl_pct=-0.30,
                exit_reason="time_exit",
                source_strategy_id=MACRO_COUNCIL_SLOT,
                decision_source=MACRO_COUNCIL_SLOT,
                analysis_id=a1.id,
                closed_at=now - timedelta(days=1),
            ),
            PaperTradeRecord(
                symbol="DE40",
                direction="BUY",
                entry_price=20200.0,
                stop_loss=20000.0,
                take_profit=20340.0,
                volume=0.1,
                status="closed",
                pnl_pct=0.70,
                exit_reason="tp_hit",
                source_strategy_id=MACRO_COUNCIL_SLOT,
                decision_source=MACRO_COUNCIL_SLOT,
                analysis_id=a1.id,
                closed_at=now + timedelta(hours=1),
            ),
            PaperTradeRecord(
                symbol="XAUUSD",
                direction="BUY",
                entry_price=2300.0,
                stop_loss=2250.0,
                take_profit=2335.0,
                volume=0.1,
                status="closed",
                pnl_pct=0.5,
                source_strategy_id=MACRO_COUNCIL_SLOT,
                analysis_id=a2.id,
                closed_at=now - timedelta(days=3),
            ),
            PaperTradeRecord(
                symbol="JP225",
                direction="BUY",
                entry_price=38000.0,
                stop_loss=37500.0,
                take_profit=38350.0,
                volume=0.1,
                status="closed",
                pnl_pct=0.5,
                source_strategy_id=MACRO_COUNCIL_SLOT,
                analysis_id=a3.id,
                closed_at=now - timedelta(days=3),
            ),
            PaperTradeRecord(
                symbol="US500",
                direction="BUY",
                entry_price=5000.0,
                stop_loss=4950.0,
                take_profit=5035.0,
                volume=0.1,
                status="closed",
                pnl_pct=0.5,
                source_strategy_id=MACRO_COUNCIL_SLOT,
                analysis_id=a_no_sc.id,
                closed_at=now - timedelta(days=3),
            ),
            PaperTradeRecord(
                symbol="DE40",
                direction="BUY",
                entry_price=20000.0,
                stop_loss=19800.0,
                take_profit=20140.0,
                volume=0.1,
                status="open",
                source_strategy_id=MACRO_COUNCIL_SLOT,
                decision_source=MACRO_COUNCIL_SLOT,
            ),
            Position(
                symbol="US500",
                direction="BUY",
                volume=0.2,
                entry_price=5000.0,
                status="open",
                is_paper=False,
                source_strategy_id="index_ibs_pullback",
                decision_source="quant_rule",
            ),
            Order(
                symbol="XAUUSD",
                direction="BUY",
                order_type="LIMIT",
                requested_volume=0.1,
                requested_price=2300.0,
                status=OrderStatus.SUBMITTED,
                is_paper=True,
                source_strategy_id=MACRO_COUNCIL_SLOT,
                decision_source=MACRO_COUNCIL_SLOT,
            ),
        ]
    )
    await db_session.flush()

    matched_all = await mem_repo.list_settled_council_precedents(
        asset_class="indices",
        archetype="A1_TREND_PB_BUY",
        closed_before_utc=now,
        limit=10,
    )
    assert len(matched_all) == 2
    assert matched_all[0]["was_profitable"] is False
    assert matched_all[1]["was_profitable"] is True

    matched_one = await mem_repo.list_settled_council_precedents(
        asset_class="indices",
        archetype="A1_TREND_PB_BUY",
        closed_before_utc=now,
        limit=1,
    )
    assert len(matched_one) == 1

    wildcard = await mem_repo.list_settled_council_precedents(
        asset_class="",
        archetype="",
        closed_before_utc=now,
        limit=10,
    )
    assert len(wildcard) == 4

    paper_open = await risk_repo.get_open_positions(is_paper=True, session=db_session)
    assert any(p["symbol"] == "DE40" and p["source_strategy_id"] == MACRO_COUNCIL_SLOT for p in paper_open)

    live_open = await risk_repo.get_open_positions(is_paper=False, session=db_session)
    assert any(p["symbol"] == "US500" and p["source_strategy_id"] == "index_ibs_pullback" for p in live_open)

    paper_exp = await risk_repo.get_open_exposure_positions(is_paper=True, session=db_session)
    assert any(
        p["symbol"] == "XAUUSD" and p.get("is_pending") and p["source_strategy_id"] == MACRO_COUNCIL_SLOT
        for p in paper_exp
    )

    live_exp = await risk_repo.get_open_exposure_positions(is_paper=False, session=db_session)
    assert any(p["symbol"] == "US500" and p["source_strategy_id"] == "index_ibs_pullback" for p in live_exp)
