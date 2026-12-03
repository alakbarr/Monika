"""Unit tests for modular domain tool handlers and new utilities."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone
import pandas as pd
from tests.conftest import create_mock_async_session

from monika.application.analysis.tools.domain.pretrade_math_handlers import ExecutionToolHandlers
from monika.application.analysis.tools.domain.position_handlers import PositionToolHandlers
from monika.application.analysis.tools.domain.macro_handlers import MacroToolHandlers
from monika.application.analysis.tools.domain.sentiment_handlers import SentimentToolHandlers
from monika.application.analysis.tools.domain.technical_handlers import TechnicalToolHandlers
from monika.domain.market.session_info import get_current_market_session
from monika.domain.risk.position_sizing import calculate_lot_size
from monika.domain.risk.risk_gate import get_current_risk_state


@pytest.mark.asyncio
async def test_execution_handlers():
    handlers = ExecutionToolHandlers()
    with patch("monika.domain.risk.position_sizing.calculate_lot_size", new_callable=AsyncMock) as mock_calc:
        mock_calc.return_value = {"recommended_lots": 0.5, "is_valid": True}
        res = await handlers.calculate_position_size("EURUSD", 1.1000, 1.0950, risk_pct=1.0)
        assert res["recommended_lots"] == 0.5

    with patch("monika.infrastructure.brokers.mt5.client.get_mt5_client") as mock_get_client:
        mock_client = MagicMock()
        mock_client.get_spread = AsyncMock(return_value={"symbol": "EURUSD", "spread_points": 12})
        mock_get_client.return_value = mock_client
        spread = await handlers.get_spread_snapshot("EURUSD")
        assert spread["spread_points"] == 12


@pytest.mark.asyncio
async def test_position_handlers():
    handlers = PositionToolHandlers()
    with patch("monika.infrastructure.brokers.mt5.client.get_mt5_client") as mock_get_client:
        mock_client = MagicMock()
        mock_client.get_open_positions = AsyncMock(return_value=[{"ticket": 12345}])
        mock_client.get_account_info = AsyncMock(return_value={"equity": 10500.0})
        mock_get_client.return_value = mock_client

        pos = await handlers.get_open_positions()
        assert len(pos) == 1
        assert pos[0]["ticket"] == 12345

        acc = await handlers.get_account_info()
        assert acc["equity"] == 10500.0

    with patch("monika.domain.risk.risk_gate.get_current_risk_state", new_callable=AsyncMock) as mock_risk:
        mock_risk.return_value = {"current_drawdown_pct": 0.5, "is_trading_paused": False}
        r_state = await handlers.get_risk_state()
        assert r_state["is_trading_paused"] is False


@pytest.mark.asyncio
async def test_macro_handlers_and_session_info():
    handlers = MacroToolHandlers()

    # Test session info
    dt_overlap = datetime(2026, 9, 3, 14, 30, tzinfo=timezone.utc)
    sess_overlap = get_current_market_session(dt_overlap)
    assert sess_overlap["is_london_ny_overlap"] is True
    assert sess_overlap["session_modifier"] == 1
    assert "London" in sess_overlap["active_sessions"]
    assert "New York" in sess_overlap["active_sessions"]

    dt_offpeak = datetime(2026, 9, 3, 22, 0, tzinfo=timezone.utc)
    sess_offpeak = get_current_market_session(dt_offpeak)
    assert sess_offpeak["is_off_peak"] is True
    assert sess_offpeak["session_modifier"] == -2

    # Test macro handlers
    sess = await handlers.get_market_session()
    assert "active_sessions" in sess

    with patch(
        "monika.infrastructure.data_ingestion.sources.cftc_cot.CFTCCOTFetcher.fetch_all", new_callable=AsyncMock
    ) as mock_cot:
        mock_cot.return_value = 5
        mock_session = create_mock_async_session()
        cot_res = await handlers.get_cot_report(session=mock_session, fetch=True)
        assert cot_res["status"] == "success"
        assert cot_res["new_records"] == 5

    with patch(
        "monika.infrastructure.data_ingestion.sources.vix_yfinance.VIXFetcher.fetch", new_callable=AsyncMock
    ) as mock_vix:
        mock_vix.return_value = 3
        mock_session = create_mock_async_session()
        vix_res = await handlers.get_vix(session=mock_session, fetch=True)
        assert vix_res["new_records"] == 3


@pytest.mark.asyncio
async def test_sentiment_handlers():
    handlers = SentimentToolHandlers()
    mock_session = create_mock_async_session()

    # get_fear_greed
    with patch(
        "monika.infrastructure.data_ingestion.sources.fear_greed.FearGreedFetcher.fetch", new_callable=AsyncMock
    ) as mock_fg:
        mock_fg.return_value = {"current_value": 45, "classification": "Neutral"}
        res = await handlers.get_fear_greed(session=mock_session)
        assert res["current_value"] == 45

    # get_retail_sentiment
    with patch(
        "monika.infrastructure.data_ingestion.scrapers.sentiment.myfxbook_sentiment.MyFxBookSentimentFetcher.fetch",
        new_callable=AsyncMock,
    ) as mock_myfx:
        mock_myfx.return_value = {"symbol": "EURUSD", "long_pct": 40.0, "short_pct": 60.0}
        ret_res = await handlers.get_retail_sentiment("EURUSD", session=mock_session)
        assert ret_res["long_pct"] == 40.0

    # get_funding_rate
    with patch(
        "monika.infrastructure.data_ingestion.sources.coinglass_funding.fetch_with_retry",
        new_callable=AsyncMock,
    ) as mock_retry:
        mock_retry.return_value = [{"fundingRate": "0.0001", "fundingTime": 1720000000}]
        fund_res = await handlers.get_funding_rate("BTCUSD")
        assert fund_res["funding_rate"] == 0.0001


@pytest.mark.asyncio
async def test_technical_handlers():
    handlers = TechnicalToolHandlers()
    mock_session = create_mock_async_session()

    with patch("monika.infrastructure.brokers.mt5.client.get_mt5_client") as mock_get_client:
        mock_client = MagicMock()
        mock_client.get_rates = AsyncMock(return_value=[{"time": 1, "close": 1.1000}])
        mock_get_client.return_value = mock_client
        rates = await handlers.get_price_history("EURUSD", "H4", 50)
        assert len(rates) == 1

    with patch(
        "monika.application.services.technical_indicator_service.TechnicalIndicatorService.get_snapshot",
        new_callable=AsyncMock,
    ) as mock_snap:
        mock_snap.return_value = {"ATR": {"value": 0.0045}, "RSI": {"value": 55.0}}
        tech_res = await handlers.get_technical_indicators("EURUSD", "H4", session=mock_session)
        assert "indicators" in tech_res
        assert tech_res["indicators"]["RSI"]["value"] == 55.0

        atr_res = await handlers.get_atr("EURUSD", "H4", session=mock_session)
        assert atr_res["atr"] == 0.0045


@pytest.mark.asyncio
async def test_sentiment_tool_handlers_no_symbol_collision():
    """Verify handle_get_retail_sentiment and handle_get_funding_rate do not raise TypeError when passed symbol in args."""
    from monika.application.analysis.tools.handlers.sentiment_tools import (
        handle_get_retail_sentiment,
        handle_get_funding_rate,
    )

    mock_session = create_mock_async_session()

    with patch(
        "monika.infrastructure.data_ingestion.scrapers.sentiment.myfxbook_sentiment.MyFxBookSentimentFetcher.fetch",
        new_callable=AsyncMock,
    ) as mock_myfx:
        mock_myfx.return_value = {"symbol": "EURUSD", "long_pct": 40.0, "short_pct": 60.0}
        ret_res = await handle_get_retail_sentiment({"symbol": "EURUSD"}, session=mock_session)
        assert ret_res["long_pct"] == 40.0

    with patch(
        "monika.infrastructure.data_ingestion.sources.coinglass_funding.fetch_with_retry",
        new_callable=AsyncMock,
    ) as mock_retry:
        mock_retry.return_value = [{"fundingRate": "0.0001", "fundingTime": 1720000000}]
        fund_res = await handle_get_funding_rate({"symbol": "BTCUSD"}, session=mock_session)
        assert fund_res["funding_rate"] == 0.0001


@pytest.mark.asyncio
async def test_macro_calendar_and_sentiment_news_filter_propagation():
    """Verify event_name, query, currency_filter, min_impact, and source_filter reach the market store."""
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from monika.application.analysis.tools.handlers.news_tools import handle_get_news_items

    mock_session = create_mock_async_session()
    cal_row = SimpleNamespace(
        event_time=datetime(2026, 12, 3, 13, 30, tzinfo=timezone.utc),
        currency="USD",
        event_name="Non-Farm Payrolls",
        impact="HIGH",
        forecast="180K",
        previous="170K",
        actual=None,
    )
    news_row = SimpleNamespace(
        id=1,
        title="Fed signals cautious path",
        summary="Inflation stays sticky.",
        source="Reuters",
        url="https://reuters.com/1",
        published_at=datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc),
        sentiment_score=-0.2,
        impact="HIGH",
    )
    fake_store = SimpleNamespace(
        list_economic_calendar_events=AsyncMock(return_value=[cal_row]),
        list_news_items=AsyncMock(return_value=[news_row]),
        list_recent_news_items_for_symbol=AsyncMock(return_value=[news_row]),
    )

    with patch("monika.application.bootstrap.resolve_port", return_value=fake_store):
        macro_h = MacroToolHandlers()
        cal_res = await macro_h.get_economic_calendar(session=mock_session, event_name="Non-Farm")
        assert cal_res["count"] == 1
        cal_call = fake_store.list_economic_calendar_events.call_args.kwargs
        assert cal_call["impact_filter"] == "all"
        assert cal_call["event_name_like"] == "Non-Farm"
        assert round((cal_call["until"] - cal_call["since"]).total_seconds() / 3600) == 48 + 168

        await macro_h.get_economic_calendar(session=mock_session, impact_filter="high", hours_behind=12)
        cal_call_exp = fake_store.list_economic_calendar_events.call_args.kwargs
        assert cal_call_exp["impact_filter"] == "high"
        assert cal_call_exp["event_name_like"] is None
        assert round((cal_call_exp["until"] - cal_call_exp["since"]).total_seconds() / 3600) == 48 + 12

        sent_h = SentimentToolHandlers()
        filtered_news = await sent_h.get_news_items(
            session=mock_session,
            query="inflation",
            currency_filter="USD,XAU",
            min_impact="HIGH",
            source_filter="Reuters",
        )
        assert filtered_news["count"] == 1
        assert filtered_news["hours_back"] == 168
        assert filtered_news["items"] == filtered_news["news_items"]
        news_kw = fake_store.list_news_items.call_args.kwargs
        assert news_kw["query_text"] == "inflation"
        assert news_kw["currency"] == "USD,XAU"
        assert news_kw["allowed_impacts"] == ["HIGH", "BREAKING"]
        assert news_kw["source_filter"] == "Reuters"

        no_impact_news = await sent_h.get_news_items(session=mock_session, currency="USD", hours_back=6)
        assert no_impact_news["hours_back"] == 6
        assert fake_store.list_news_items.call_args.kwargs["allowed_impacts"] is None

        sym_news = await sent_h.get_news_items(symbol="EURUSD", session=mock_session)
        assert sym_news["count"] == 1
        fake_store.list_recent_news_items_for_symbol.assert_awaited_once()

        fn_res = await handle_get_news_items(
            {"query": "Fed", "source_filter": "Bloomberg"},
            session=mock_session,
        )
        assert fn_res["count"] == 1
        assert fake_store.list_news_items.call_args.kwargs["source_filter"] == "Bloomberg"

    with patch(
        "monika.application.analysis.tools.handlers.macro_tools.handle_get_stablecoin_liquidity",
        new=AsyncMock(return_value={"status": "ok"}),
    ):
        assert (await macro_h.get_stablecoin_liquidity(session=mock_session))["status"] == "ok"
