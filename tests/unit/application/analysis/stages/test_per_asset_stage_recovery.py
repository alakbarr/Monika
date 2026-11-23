from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from monika.application.analysis.stages.per_asset import PerAssetStage
from monika.infrastructure.database.models import (
    AssetAnalysis,
    FundamentalBrief,
    PriceOHLCV,
    TechnicalIndicator,
    VIXData,
)


@pytest.fixture
def stage_settings():
    return {
        "trading": {"pairs": ["EURUSD", "BTCUSD"], "risk": {"max_risk_per_trade_pct": 1.0}},
        "analysis": {"enable_preflight_gate": False},
        "agent_architecture": {"specialist_decomposition": False},
        "llm": {
            "task_roles": {
                "stage2_per_asset_primary": {"primary": "gemini-3.5-flash"},
                "stage2_per_asset_secondary": {"primary": "gemini-3.5-flash"},
                "stage2_session_trigger": {"primary": "gemini-3.5-flash"},
            }
        },
        "data_quality": {"max_brief_age_analysis_hours": 5.0},
    }


@pytest.fixture
def mock_llm_factory():
    mock_c = MagicMock()
    mock_c.model = "mock-model"
    mock_c.close = AsyncMock()
    with (
        patch("monika.application.analysis.stages.per_asset.runner.get_client_for_task", return_value=mock_c),
        patch("monika.application.analysis.stages.per_asset.runner.create_client", return_value=mock_c),
        patch(
            "monika.application.analysis.stages.per_asset.specialist_pipeline.get_client_for_task", return_value=mock_c
        ),
        patch("monika.infrastructure.providers.llm_factory.get_client_for_task", return_value=mock_c),
        patch("monika.infrastructure.providers.llm_factory.create_client", return_value=mock_c),
    ):
        yield mock_c


async def _seed_stage_prerequisites(db_session, now_utc: datetime) -> None:
    db_session.add_all(
        [
            FundamentalBrief(generated_at=now_utc, structured_json="{}"),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H4",
                timestamp=now_utc - timedelta(minutes=30),
                open=1.0850,
                high=1.0870,
                low=1.0840,
                close=1.0860,
                volume=100.0,
            ),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="D1",
                timestamp=now_utc - timedelta(hours=2),
                open=1.0820,
                high=1.0880,
                low=1.0800,
                close=1.0860,
                volume=500.0,
            ),
            VIXData(date=now_utc - timedelta(hours=1), close=18.0),
            TechnicalIndicator(
                symbol="EURUSD",
                timeframe="D1",
                indicator_name="RSI_14",
                timestamp=now_utc - timedelta(hours=1),
                value_json='{"rsi": 55.0}',
            ),
            TechnicalIndicator(
                symbol="EURUSD",
                timeframe="H4",
                indicator_name="ATR_14",
                timestamp=now_utc - timedelta(hours=1),
                value_json='{"atr": 0.0020}',
            ),
        ]
    )
    await db_session.commit()


class TestPerAssetStageRecovery:
    def test_user_messages_contain_mandatory_tool_instruction(self, stage_settings, mock_llm_factory):
        stage = PerAssetStage(stage_settings)
        msg1 = stage._build_user_message("EURUSD")
        assert "CRITICAL MANDATORY REQUIREMENT" in msg1
        assert "submit_asset_analysis" in msg1

        msg2 = stage._build_trimmed_user_message("EURUSD")
        assert "CRITICAL MANDATORY REQUIREMENT" in msg2
        assert "submit_asset_analysis" in msg2

    @pytest.mark.asyncio
    async def test_recovery_tier2_heuristic_text_extraction(self, db_session, stage_settings, mock_llm_factory):
        now_utc = datetime.now(timezone.utc)
        await _seed_stage_prerequisites(db_session, now_utc)

        stage = PerAssetStage(stage_settings)
        mock_client = MagicMock()
        mock_client.model = "gemini-3.5-flash"
        mock_client.run_agent = AsyncMock(
            return_value={
                "success": True,
                "final_text": "### Technical Analysis\nTrend is strongly bullish.\n**Decision**: BUY\nConfidence: 0.8\nRationale: Clean breakout above H4 resistance.",
                "tool_calls_made": 0,
                "turns": 1,
                "input_tokens": 100,
                "output_tokens": 50,
                "thinking_tokens": 20,
            }
        )
        mock_client.run_agent_from_messages = AsyncMock(return_value={"success": False})
        stage.primary_client = mock_client

        with (
            patch(
                "monika.application.analysis.prefetch.stage2_prefetcher.Stage2DataBundler.fetch_bundle",
                new_callable=AsyncMock,
                return_value=("A" * 600, {"EURUSD": {}}),
            ),
            patch(
                "monika.application.analysis.validators.output_verifier.OutputVerifier.verify_and_correct",
                new_callable=AsyncMock,
                return_value=({"decision": "wait"}, []),
            ),
            patch(
                "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
                new_callable=AsyncMock,
                return_value=(7, "default"),
            ),
            patch(
                "monika.infrastructure.llm.rate_limiting.claude_rate_limiter.ClaudeRateLimiter.acquire_session_slot",
                new_callable=AsyncMock,
            ),
        ):
            res = await stage.run_one(db_session, "EURUSD", bypass_prescreen=True)

        assert res["success"] is True
        # Fail-closed safety policy downgrades heuristic directional text to wait
        assert res["decision"] == "wait"

        saved_rows = (
            (await db_session.execute(select(AssetAnalysis).where(AssetAnalysis.symbol == "EURUSD"))).scalars().all()
        )
        assert len(saved_rows) >= 1
        assert all(row.decision == "wait" and row.confidence == 0.0 for row in saved_rows)
        assert any("[HEURISTIC DOWNGRADE]" in (row.rationale or "") for row in saved_rows)

    @pytest.mark.asyncio
    async def test_recovery_tier3_deterministic_wait_record(self, db_session, stage_settings, mock_llm_factory):
        now_utc = datetime.now(timezone.utc)
        await _seed_stage_prerequisites(db_session, now_utc)

        stage = PerAssetStage(stage_settings)
        mock_client = MagicMock()
        mock_client.model = "gemini-3.5-flash"
        mock_client.run_agent = AsyncMock(
            return_value={
                "success": True,
                "final_text": "Market is choppy and unreadable today.",
                "tool_calls_made": 0,
                "turns": 1,
                "input_tokens": 100,
                "output_tokens": 50,
                "thinking_tokens": 20,
            }
        )
        mock_client.run_agent_from_messages = AsyncMock(return_value={"success": False})
        stage.primary_client = mock_client

        with (
            patch(
                "monika.application.analysis.prefetch.stage2_prefetcher.Stage2DataBundler.fetch_bundle",
                new_callable=AsyncMock,
                return_value=("A" * 600, {"EURUSD": {}}),
            ),
            patch(
                "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
                new_callable=AsyncMock,
                return_value=(7, "default"),
            ),
            patch(
                "monika.infrastructure.llm.rate_limiting.claude_rate_limiter.ClaudeRateLimiter.acquire_session_slot",
                new_callable=AsyncMock,
            ),
        ):
            res = await stage.run_one(db_session, "EURUSD", bypass_prescreen=True)

        assert res["success"] is True
        assert res["decision"] == "wait"

        saved_rows = (
            (await db_session.execute(select(AssetAnalysis).where(AssetAnalysis.symbol == "EURUSD"))).scalars().all()
        )
        assert len(saved_rows) == 1
        assert saved_rows[0].decision == "wait"
        assert saved_rows[0].confidence == 0.0
        assert "Fallback record" in (saved_rows[0].rationale or "")
