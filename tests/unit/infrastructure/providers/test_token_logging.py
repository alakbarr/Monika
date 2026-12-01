"""
Unit test untuk verifikasi pencatatan komprehensif token_usage_log.
"""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from tests.conftest import create_mock_async_session
from monika.infrastructure.providers.base_provider import BaseLLMClient


class DummyClient(BaseLLMClient):
    async def generate(self, prompt: str, system: str = "", temperature=None):
        return "response"

    async def classify_json(self, prompt: str, system_prompt=None, schema=None, temperature=None):
        return {"result": "ok"}

    async def run_tool_agent(self, messages, tools, system_prompt):
        return None

    async def run_agent(
        self,
        session,
        system_prompt,
        user_message,
        tools,
        stage_name="unknown",
        extra_context=None,
        prefetch_satisfied_tools=None,
    ):
        return {"success": True}

    async def run_agent_from_messages(self, session, system_prompt, messages, tools, max_tool_turns=15):
        return {"success": True}


@pytest.mark.asyncio
async def test_subsystem_inference():
    assert BaseLLMClient._infer_subsystem("stage1_fundamental", "generate") == "stage1"
    assert BaseLLMClient._infer_subsystem("stage2_per_asset_primary", "generate") == "stage2"
    assert BaseLLMClient._infer_subsystem("debate_bull", "generate") == "debate"
    assert BaseLLMClient._infer_subsystem("news_classification", "generate") == "news"
    assert BaseLLMClient._infer_subsystem("risk_gate_conservative", "generate") == "risk_gate"
    assert BaseLLMClient._infer_subsystem("chat_telegram", "generate") == "telegram"
    assert BaseLLMClient._infer_subsystem("trade_reflection", "generate") == "memory"
    assert BaseLLMClient._infer_subsystem("unknown", "unknown") == "system"


@pytest.mark.asyncio
async def test_save_token_usage_records_comprehensive_fields():
    client = DummyClient(
        model="claude-sonnet-5",
        role="stage1_fundamental",
        subsystem="stage1",
        symbol=None,
        cycle_id="cycle-20260827-01",
    )

    mock_session = create_mock_async_session()

    with (
        patch("monika.infrastructure.database.models.TokenUsageLog") as MockTokenUsageLog,
        patch("monika.core.analytics.pricing.cost_usd_decimal", return_value=0.005) as mock_cost,
    ):
        await client._save_token_usage(
            model_name="claude-sonnet-5",
            task_name="generate",
            input_tokens=1000,
            output_tokens=200,
            session=mock_session,
            cached_tokens=400,
            cache_creation_tokens=100,
            thinking_tokens=50,
            execution_time_ms=350,
            status="success",
            slot_name="primary",
        )

        assert MockTokenUsageLog.call_count == 1
        rec_kwargs = MockTokenUsageLog.call_args.kwargs
        assert rec_kwargs["provider"] == "dummy"
        assert rec_kwargs["model_name"] == "claude-sonnet-5"
        assert rec_kwargs["total_tokens"] == 1200
        assert rec_kwargs["cached_tokens"] == 400
        assert rec_kwargs["cache_creation_tokens"] == 100
        assert rec_kwargs["thinking_tokens"] == 50
        assert rec_kwargs["cost_estimate"] == 0.005
        assert rec_kwargs["is_paid"] is True
        assert mock_session.add.call_count == 1
        assert mock_cost.call_count == 1
        mock_cost.assert_called_once_with(
            model_name="claude-sonnet-5",
            input_tokens=500,
            output_tokens=200,
            cached_tokens=400,
            cache_creation_tokens=100,
            provider="dummy",
            is_already_uncached=True,
        )


@pytest.mark.asyncio
async def test_gemini_thinking_tokens_included_in_total_and_paid_billing_only():
    """Gemini candidatesTokenCount excludes thoughtsTokenCount; include thinking in total_tokens & paid billing."""
    from decimal import Decimal

    gemini_client = DummyClient(model="gemini-2.5-pro", role="stage2_per_asset_primary", subsystem="stage2")
    gemini_client.provider_name = "gemini"
    mock_session = create_mock_async_session()

    with (
        patch("monika.infrastructure.database.models.TokenUsageLog") as MockLog,
        patch("monika.core.analytics.pricing.cost_usd_decimal", return_value=Decimal("0.012300")) as mock_cost,
    ):
        await gemini_client._save_token_usage(
            model_name="gemini-2.5-pro",
            task_name="generate",
            input_tokens=1000,
            output_tokens=200,
            thinking_tokens=300,
            is_paid=True,
            session=mock_session,
        )
        rec = MockLog.call_args.kwargs
        assert rec["output_tokens"] == 200
        assert rec["thinking_tokens"] == 300
        assert rec["total_tokens"] == 1500
        assert rec["cost_estimate"] == 0.0123
        mock_cost.assert_called_once_with(
            model_name="gemini-2.5-pro",
            input_tokens=1000,
            output_tokens=500,  # 200 candidates + 300 thoughts billed as output
            cached_tokens=0,
            cache_creation_tokens=0,
            provider="gemini",
            is_already_uncached=True,
        )

    # Free-tier Gemini still logs total_tokens accurately with $0.00 cost
    with patch("monika.infrastructure.database.models.TokenUsageLog") as MockLogFree:
        await gemini_client._save_token_usage(
            model_name="gemini-3.5-flash-lite",
            task_name="generate",
            input_tokens=0,
            output_tokens=0,
            thinking_tokens=40,
            is_paid=False,
            is_direct_free_tier=True,
            session=mock_session,
        )
        rec_free = MockLogFree.call_args.kwargs
        assert rec_free["total_tokens"] == 40
        assert rec_free["cost_estimate"] == 0.0
