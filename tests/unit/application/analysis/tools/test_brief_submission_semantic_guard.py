import contextlib
import datetime
from unittest.mock import AsyncMock, MagicMock
import pytest
from sqlalchemy.exc import SQLAlchemyError

from tests.conftest import create_mock_async_session
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.analysis.tools.definitions.groups import MACRO_BUNDLED_TOOLS, GET_MARKET_QUOTE
from monika.application.analysis.tools.composite_tools import execute_macro_sentiment
from monika.infrastructure.database.models import PriceOHLCV


@pytest.mark.asyncio
async def test_invalidation_conditions_hallucinated_gold_price_rejected():
    """Verify that citing historical pre-training Gold price ($2,640) in invalidation_conditions is rejected."""
    mock_session = create_mock_async_session()
    executor = ToolExecutor(mock_session)
    executor.called_tools.add("get_dxy")
    executor.called_tools.add("get_vix")

    # Mock DB query for PriceOHLCV to return current Gold price of 4029.50
    def mock_exec(stmt):
        mock_r = MagicMock()
        stmt_str = str(stmt)
        if "price_ohlcv" in stmt_str or "PriceOHLCV" in stmt_str:
            sym = None
            with contextlib.suppress(AttributeError, TypeError, SQLAlchemyError):
                compiled = stmt.compile()
                sym = next(iter(compiled.params.values())) if compiled.params else None

            if sym == "XAUUSD":
                mock_r.scalar_one_or_none.return_value = 4029.50
            elif sym in ("XTIUSD", "XBRUSD"):
                mock_r.scalar_one_or_none.return_value = 75.00
            elif sym == "BTCUSD":
                mock_r.scalar_one_or_none.return_value = 90000.00
            elif sym == "EURUSD":
                mock_r.scalar_one_or_none.return_value = 1.1200
            elif sym == "GBPUSD":
                mock_r.scalar_one_or_none.return_value = 1.3300
            elif sym == "USDJPY":
                mock_r.scalar_one_or_none.return_value = 158.00
            elif sym == "AUDUSD":
                mock_r.scalar_one_or_none.return_value = 0.6500
            else:
                mock_r.scalar_one_or_none.return_value = 4029.50
        else:
            mock_r.scalar_one_or_none.return_value = None
            mock_r.scalar.return_value = 0
            mock_r.scalars.return_value.all.return_value = []
        return mock_r

    mock_session.execute = AsyncMock(side_effect=mock_exec)

    payload = {
        "macro_narrative": "test narrative citing DXY at 104.2 and VIX at 15.5 with deep macro causality.",
        "currency_bias": {
            "USD": "bullish",
            "EUR": "bearish",
            "GBP": "neutral",
            "JPY": "neutral",
            "AUD": "neutral",
            "XAU": "bullish",
            "OIL": "bearish",
            "BTC": "bullish",
        },
        "key_upcoming_risks": [],
        "risk_sentiment": "risk-on",
        "macro_regime": "mixed",
        "confidence": 0.8,
        "invalidation_conditions": {
            "USD": "dxy drops below 103 level and stays there for more than 2 days",
            "EUR": "ecb cuts rates by 50bps and indicates more cuts are coming",
            "XAU": "Bullish XAU thesis invalidated if price closes below $2,640/oz on H4 bar",
            "OIL": "Bearish OIL thesis invalidated if WTI closes above $78.50 with inventory draw",
            "BTC": "etf outflows > 1B and regulatory scrutiny increases significantly",
        },
        "currency_confidence": {"USD": 0.8, "EUR": 0.7, "XAU": 0.9, "OIL": 0.6, "BTC": 0.75},
        "strongest_counter_thesis": "Counter thesis with 50+ chars: yields could spike by 25bps invalidating gold thesis.",
        "checklist": {"bias_vs_narrative_match": True, "contradiction_existed": False},
        "key_data_points_used": {
            "dxy_trend_5d": "strengthening +0.8%",
            "vix_close": 15.5,
            "fedwatch_dominant_pct": 85.0,
        },
        "priced_in_assessment": {
            "dominant_driver": "Fed rate cut expectations",
            "priced_in_score": 5,
            "sell_the_news_risk": "low",
            "cot_positioning_percentile": 50,
            "retail_sentiment_percentile": 50,
        },
    }

    res = await executor._tool_submit_fundamental_brief(payload)
    assert res["status"] == "rejected"
    assert any("INVALIDATION_PRICE_HALLUCINATION" in err for err in res["errors"])
    assert any("2640.00" in err for err in res["errors"])
    assert any("4029.50" in err for err in res["errors"])


@pytest.mark.asyncio
async def test_invalidation_conditions_grounded_gold_price_accepted():
    """Verify that citing live-grounded Gold price ($3,980 when spot is $4,029) passes semantic price validation."""
    mock_session = create_mock_async_session()
    executor = ToolExecutor(mock_session)
    executor.called_tools.add("get_dxy")
    executor.called_tools.add("get_vix")

    def mock_exec(stmt):
        mock_r = MagicMock()
        stmt_str = str(stmt)
        if "price_ohlcv" in stmt_str or "PriceOHLCV" in stmt_str:
            sym = None
            with contextlib.suppress(AttributeError, TypeError, SQLAlchemyError):
                compiled = stmt.compile()
                sym = next(iter(compiled.params.values())) if compiled.params else None

            if sym == "XAUUSD":
                mock_r.scalar_one_or_none.return_value = 4029.50
            elif sym in ("XTIUSD", "XBRUSD"):
                mock_r.scalar_one_or_none.return_value = 75.00
            elif sym == "BTCUSD":
                mock_r.scalar_one_or_none.return_value = 90000.00
            elif sym == "EURUSD":
                mock_r.scalar_one_or_none.return_value = 1.1200
            elif sym == "GBPUSD":
                mock_r.scalar_one_or_none.return_value = 1.3300
            elif sym == "USDJPY":
                mock_r.scalar_one_or_none.return_value = 158.00
            elif sym == "AUDUSD":
                mock_r.scalar_one_or_none.return_value = 0.6500
            else:
                mock_r.scalar_one_or_none.return_value = 4029.50
        else:
            mock_r.scalar_one_or_none.return_value = None
            mock_r.scalar.return_value = 0
            mock_r.scalars.return_value.all.return_value = []
        return mock_r

    mock_session.execute = AsyncMock(side_effect=mock_exec)

    payload = {
        "macro_narrative": "test narrative citing DXY at 104.2 and VIX at 15.5 with deep macro causality.",
        "currency_bias": {
            "USD": "bullish",
            "EUR": "bearish",
            "GBP": "neutral",
            "JPY": "neutral",
            "AUD": "neutral",
            "XAU": "bullish",
            "OIL": "bearish",
            "BTC": "bullish",
        },
        "key_upcoming_risks": [],
        "risk_sentiment": "risk-on",
        "macro_regime": "mixed",
        "confidence": 0.8,
        "invalidation_conditions": {
            "USD": "dxy drops below 103 level and stays there for more than 2 days",
            "EUR": "ecb cuts rates by 50bps and indicates more cuts are coming",
            "XAU": "Bullish XAU thesis invalidated if price closes below $3,980/oz on H4 bar",
            "OIL": "Bearish OIL thesis invalidated if WTI closes above $78.50 with inventory draw",
            "BTC": "etf outflows > 1B and regulatory scrutiny increases significantly",
        },
        "currency_confidence": {"USD": 0.8, "EUR": 0.7, "XAU": 0.9, "OIL": 0.6, "BTC": 0.75},
        "strongest_counter_thesis": "Counter thesis with 50+ chars: yields could spike by 25bps invalidating gold thesis.",
        "checklist": {"bias_vs_narrative_match": True, "contradiction_existed": False},
        "key_data_points_used": {
            "dxy_trend_5d": "strengthening +0.8%",
            "vix_close": 15.5,
            "fedwatch_dominant_pct": 85.0,
        },
        "priced_in_assessment": {
            "dominant_driver": "Fed rate cut expectations",
            "priced_in_score": 5,
            "sell_the_news_risk": "low",
            "cot_positioning_percentile": 50,
            "retail_sentiment_percentile": 50,
        },
    }

    res = await executor._tool_submit_fundamental_brief(payload)
    # Price validation passes, no INVALIDATION_PRICE_HALLUCINATION error
    errors = res.get("errors", [])
    assert not any("INVALIDATION_PRICE_HALLUCINATION" in err for err in errors)


def test_macro_bundled_tools_includes_market_quote():
    """Verify that Stage 1 Agentic bundled tools collection includes GET_MARKET_QUOTE."""
    assert GET_MARKET_QUOTE in MACRO_BUNDLED_TOOLS


@pytest.mark.asyncio
async def test_execute_macro_sentiment_returns_spot_quotes():
    """Verify that execute_macro_sentiment returns spot_quotes for cross-asset grounding."""
    mock_executor = MagicMock()

    async def mock_exec_tool(tool_name, args):
        if tool_name == "get_market_quote":
            sym = args.get("symbol")
            prices = {
                "EURUSD": 1.1215,
                "GBPUSD": 1.3320,
                "USDJPY": 158.80,
                "XAUUSD": 4029.50,
                "XTIUSD": 68.50,
                "BTCUSD": 91250.0,
            }
            return {"symbol": sym, "price": prices.get(sym, 1.0)}
        elif tool_name == "get_vix":
            return {"vix": 16.5}
        elif tool_name == "get_volatility_regime":
            return {"regime": "normal"}
        elif tool_name == "get_market_correlations":
            return {"correlations": {}}
        elif tool_name == "get_precomputed_cot_signals":
            return {"signals": {}}
        elif tool_name == "get_retail_sentiment":
            return {"sentiment": "neutral"}
        elif tool_name == "get_fear_greed_index":
            return {"score": 55}
        return {}

    mock_executor.execute = MagicMock(side_effect=mock_exec_tool)
    mock_executor.called_tools = set()

    res = await execute_macro_sentiment(mock_executor)

    assert "spot_quotes" in res
    assert res["spot_quotes"]["XAUUSD"] == 4029.50
    assert res["spot_quotes"]["XTIUSD"] == 68.50
    assert res["spot_quotes"]["BTCUSD"] == 91250.0
    assert res["spot_quotes"]["EURUSD"] == 1.1215


@pytest.mark.asyncio
async def test_invalidation_conditions_multi_metric_macro_indicators_accepted():
    """Verify that multi-metric invalidation conditions (VIX levels, oil barrels, cut odds)

    do not trigger false INVALIDATION_PRICE_HALLUCINATION errors.
    """
    mock_session = create_mock_async_session()
    executor = ToolExecutor(mock_session)
    executor.called_tools.add("get_dxy")
    executor.called_tools.add("get_vix")

    def mock_exec(stmt):
        mock_r = MagicMock()
        stmt_str = str(stmt)
        if "price_ohlcv" in stmt_str or "PriceOHLCV" in stmt_str:
            sym = None
            with contextlib.suppress(AttributeError, TypeError, SQLAlchemyError):
                compiled = stmt.compile()
                sym = next(iter(compiled.params.values())) if compiled.params else None

            prices = {
                "XAUUSD": 4029.50,
                "XTIUSD": 85.27,
                "BTCUSD": 73772.00,
                "EURUSD": 1.1200,
                "GBPUSD": 1.3300,
                "USDJPY": 158.91,
                "AUDUSD": 0.6500,
            }
            mock_r.scalar_one_or_none.return_value = prices.get(sym, 100.0)
        else:
            mock_r.scalar_one_or_none.return_value = None
            mock_r.scalar.return_value = 0
            mock_r.scalars.return_value.all.return_value = []
        return mock_r

    mock_session.execute = AsyncMock(side_effect=mock_exec)

    payload = {
        "macro_narrative": "Detailed macro narrative testing non-price metric robustness citing DXY at 104.2 and VIX at 15.5.",
        "currency_bias": {
            "USD": "bullish",
            "EUR": "bearish",
            "GBP": "bearish",
            "JPY": "bearish",
            "AUD": "neutral",
            "XAU": "bullish",
            "OIL": "bearish",
            "BTC": "bullish",
        },
        "key_upcoming_risks": [],
        "risk_sentiment": "risk-on",
        "macro_regime": "mixed",
        "confidence": 0.8,
        "invalidation_conditions": {
            "USD": "dxy drops below 103 level and stays there for more than 2 days",
            "EUR": "ecb cuts rates by 50bps and indicates more cuts are coming",
            "XAU": "Bullish XAU thesis invalidated if price closes below $3,980/oz on H4 bar",
            "OIL": "Bearish OIL thesis invalidated if inventory build exceeds 3.00M barrels or price drops below 82.00",
            "JPY": "VIX close above 25.0 triggering global carry unwind or BoJ hiking above 1.50% unexpected rate shock",
            "GBP": "Invalidated if BoE rate cut probability exceeds 85.0% or price breaks 1.3100 level",
            "BTC": "Invalidated if daily RSI drops below 50.00 or CME cut odds fall below 40.0%",
        },
        "currency_confidence": {
            "USD": 0.8,
            "EUR": 0.7,
            "GBP": 0.75,
            "JPY": 0.7,
            "XAU": 0.9,
            "OIL": 0.6,
            "BTC": 0.75,
        },
        "strongest_counter_thesis": "Counter thesis with 50+ chars: yields could spike by 25bps invalidating gold thesis.",
        "checklist": {"bias_vs_narrative_match": True, "contradiction_existed": False},
        "key_data_points_used": {
            "dxy_trend_5d": "strengthening +0.8%",
            "vix_close": 15.5,
            "fedwatch_dominant_pct": 85.0,
        },
        "priced_in_assessment": {
            "dominant_driver": "Fed rate cut expectations",
            "priced_in_score": 5,
            "sell_the_news_risk": "low",
            "cot_positioning_percentile": 50,
            "retail_sentiment_percentile": 50,
        },
    }

    res = await executor._tool_submit_fundamental_brief(payload)
    errors = res.get("errors", [])
    # Must NOT have any INVALIDATION_PRICE_HALLUCINATION errors
    assert not any("INVALIDATION_PRICE_HALLUCINATION" in err for err in errors), f"Unexpected price errors: {errors}"
    assert res.get("status") == "saved"
