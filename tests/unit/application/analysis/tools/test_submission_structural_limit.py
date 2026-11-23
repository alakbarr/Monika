"""Unit tests verifying structural limit orders during squeeze and multi-key price parsing in analysis_submission.py."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from monika.application.analysis.tools.executor import ToolExecutor
from monika.infrastructure.database.models import AssetAnalysis, PriceOHLCV, TechnicalIndicator


@pytest.mark.asyncio
async def test_submission_allows_structural_limit_during_chop_squeeze(db_session):
    """Verify that during a Bollinger squeeze/chop block, structural limit orders are allowed without GATE error."""
    now_utc = datetime.now(timezone.utc)
    db_session.add(
        PriceOHLCV(
            symbol="EURUSD",
            timeframe="H4",
            timestamp=now_utc - timedelta(hours=1),
            open=1.0850,
            high=1.0865,
            low=1.0845,
            close=1.0855,
            volume=100.0,
        )
    )
    for idx in range(5):
        db_session.add(
            TechnicalIndicator(
                symbol="EURUSD",
                timeframe="H4",
                indicator_name="ATR_14",
                timestamp=now_utc - timedelta(hours=4 * (idx + 1)),
                value_json='{"atr": 0.0020}',
            )
        )
    await db_session.commit()

    settings = {
        "trading": {
            "edge_strategy": {
                "macro_bias": {"enabled": False},
                "volatility_regime": {"enabled": True},
            },
            "risk": {
                "min_rr_ratio": 1.3,
                "intraday_range_strategy_enabled": False,
            },
        }
    }

    tool = ToolExecutor(session=db_session, settings=settings, symbol="EURUSD")
    # Satisfy monotonic read-before-act & mandatory calculation guards
    tool.called_tools.add("get_price_history")
    tool.called_tools.add("calculate_position_size")

    # Mock compute_bollinger_donchian_chop returning chop_block = True
    mock_chop = {
        "chop_block": True,
        "reason": "Bollinger squeeze 18th percentile (compression)",
    }

    inp = {
        "symbol": "EURUSD",
        "decision": "buy",
        "confluence_score": 7,
        "confluence_factors": ["fundamental_bias", "dxy_confirms", "d1_trend", "near_fvg"],
        "confidence": 0.75,
        "priced_in_score": 2,
        "invalidation_price": 1.0800,
        "invalidation_direction": "below",
        "entry_condition": {
            "type": "limit_order",
            "price_low": 1.0850,
            "description": "Pending limit at unmitigated FVG",
        },
        "entry_price": 1.0850,
        "stop_loss": 1.0800,
        "take_profit": 1.0950,
        "invalidation": "H4 candle closes below 1.0800",
        "rationale": "High-confluence structural limit setup at unmitigated FVG with DXY alignment.",
    }

    with (
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.compute_bollinger_donchian_chop",
            AsyncMock(return_value=mock_chop),
        ),
        patch(
            "monika.application.analysis.calculators.unified_threshold_calculator.compute_unified_confluence_threshold",
            AsyncMock(return_value=(6, "Normal session")),
        ),
        patch(
            "monika.application.analysis.calculators.confluence_calculator.calculate_confluence",
            AsyncMock(return_value={"computed_score": 7}),
        ),
    ):
        res = await tool.execute("submit_asset_analysis", inp)

    assert res.get("decision") == "buy"
    assert res.get("status") == "saved"
    assert res.get("symbol") == "EURUSD"


@pytest.mark.asyncio
async def test_submission_allows_wait_decision_during_chop_squeeze(db_session):
    """Verify that during a Bollinger squeeze/chop block, submitting decision='wait' succeeds without GATE error."""
    now_utc = datetime.now(timezone.utc)
    db_session.add(
        PriceOHLCV(
            symbol="EURUSD",
            timeframe="H4",
            timestamp=now_utc - timedelta(hours=1),
            open=1.0850,
            high=1.0865,
            low=1.0845,
            close=1.0855,
            volume=100.0,
        )
    )
    await db_session.commit()

    settings = {
        "trading": {
            "edge_strategy": {
                "macro_bias": {"enabled": False},
                "volatility_regime": {"enabled": True},
            },
            "risk": {
                "min_rr_ratio": 1.3,
                "intraday_range_strategy_enabled": False,
            },
        }
    }

    tool = ToolExecutor(session=db_session, settings=settings, symbol="EURUSD")
    # Satisfy monotonic read-before-act guard (reading price/volatility data)
    tool.called_tools.add("get_price_history")

    # Mock compute_bollinger_donchian_chop returning chop_block = True
    mock_chop = {
        "chop_block": True,
        "reason": "Bollinger squeeze 15th percentile (compression)",
    }

    inp = {
        "symbol": "EURUSD",
        "decision": "wait",
        "confidence": 0.40,
        "rationale": "Market is consolidating in tight Bollinger squeeze. Waiting for breakout or expansion.",
        "invalidation": "H4 candle closes above 1.0900 or below 1.0800",
        "reevaluation_trigger": {
            "type": "time",
            "hours": 4,
            "detail": "Re-evaluate when volatility expands",
        },
    }

    mock_chop_fn = AsyncMock(return_value=mock_chop)
    with patch(
        "monika.application.analysis.calculators.technical_regime_calculator.compute_bollinger_donchian_chop",
        mock_chop_fn,
    ):
        res = await tool.execute("submit_asset_analysis", inp)

    assert res.get("status") == "saved"
    assert res.get("decision") == "wait"
    assert res.get("symbol") == "EURUSD"
    assert "errors" not in res
    assert "Analysis saved successfully." in res.get("message", "")
    # UnifiedThresholdCalculator may call chop once for regime context, while the wait decision itself is never blocked
    assert mock_chop_fn.call_count <= 1


@pytest.mark.asyncio
async def test_submission_cleans_and_bounds_long_playbook_id(db_session):
    """Verify that submit_asset_analysis cleans commentary and bounds long playbook_id/source_strategy_id."""
    settings = {"trading": {"risk": {}}}

    tool = ToolExecutor(session=db_session, settings=settings, symbol="USDJPY")
    tool.called_tools.add("get_price_history")

    long_commentary_id = (
        "usdjpy_jpy_tokyo_ema25_bounce_playbook (triggered but REJECTED - its SL 157.862 is only 0.43x H4 ATR, "
        "violating the mandatory 1.0x ATR buffer)"
    )

    inp = {
        "symbol": "USDJPY",
        "decision": "wait",
        "confidence": 0.65,
        "priced_in_score": 5,
        "invalidation": "Long-side thesis invalidated by H4 close below 157.698",
        "rationale": "USDJPY waiting for compliant bracket.",
        "playbook_id": long_commentary_id,
    }

    res = await tool.execute("submit_asset_analysis", inp)

    assert res.get("status") == "saved"
    assert res.get("decision") == "wait"
    saved_analysis = (
        await db_session.execute(select(AssetAnalysis).where(AssetAnalysis.symbol == "USDJPY"))
    ).scalar_one()
    assert saved_analysis.source_strategy_id == "usdjpy_jpy_tokyo_ema25_bounce_playbook"
    assert len(saved_analysis.source_strategy_id) <= 50

    # Also test none_executed pattern
    tool2 = ToolExecutor(session=db_session, settings=settings, symbol="AUDUSD")
    tool2.called_tools.add("get_price_history")

    inp2 = {
        "symbol": "AUDUSD",
        "decision": "wait",
        "confidence": 0.72,
        "priced_in_score": 2,
        "invalidation": "H4 close < 0.70457",
        "rationale": "AUDUSD waiting.",
        "playbook_id": "none_executed__audusd_sydney_fade_bb15_playbook_rejected",
    }
    res2 = await tool2.execute("submit_asset_analysis", inp2)

    assert res2.get("status") == "saved"
    saved_analysis2 = (
        await db_session.execute(select(AssetAnalysis).where(AssetAnalysis.symbol == "AUDUSD"))
    ).scalar_one()
    assert saved_analysis2.source_strategy_id is None


@pytest.mark.asyncio
async def test_submission_prunes_contradictory_and_conflicting_regime_factors(db_session):
    """Verify that submit_asset_analysis prunes contradictory factors and conflicting regime claims."""
    settings = {
        "trading": {
            "edge_strategy": {"macro_bias": {"enabled": False}},
            "risk": {"min_rr_ratio": 1.3, "intraday_range_strategy_enabled": False},
        }
    }
    tool = ToolExecutor(session=db_session, settings=settings, symbol="GBPUSD")
    tool.called_tools.add("get_price_history")

    inp = {
        "symbol": "GBPUSD",
        "decision": "wait",
        "confluence_score": 6,
        "confluence_factors": [
            "fundamental_bias",
            "rsi_neutral",
            "momentum_expansion",
            "breakout_expansion",
        ],
        "adopted_bracket": "SHORT_OPTION_B",
        "confidence": 0.70,
        "priced_in_score": 3,
        "invalidation": "H4 close > 1.3450",
        "rationale": "GBPUSD test pruning.",
    }

    res = await tool.execute("submit_asset_analysis", inp)

    assert res.get("status") == "saved"
    saved = (await db_session.execute(select(AssetAnalysis).where(AssetAnalysis.symbol == "GBPUSD"))).scalar_one()
    saved_factors = json.loads(saved.confluence_factors_json)
    # rsi_neutral must be pruned because momentum_expansion is present
    assert "rsi_neutral" not in saved_factors
    assert "momentum_expansion" in saved_factors
    # breakout_expansion must be pruned because adopted_bracket is SHORT_OPTION_B (pullback bracket)
    assert "breakout_expansion" not in saved_factors
