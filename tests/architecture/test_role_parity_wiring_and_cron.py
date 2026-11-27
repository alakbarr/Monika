from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.graph.nodes.debate.subgraph import DebateOrchestrator
from monika.application.analysis.tools.handlers.pattern_similarity_tools import ScanPatternSimilarityHandler
from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
from monika.application.scheduler.unified_cron_engine import UnifiedCronEngine
from monika.application.agent.startup_checks import StartupChecker
from monika.core.config.profile_applicator import ALL_TASK_ROLES, PROFILE_METADATA, ProfileApplicator
from monika.core.config.role_profiles import resolve_canonical_task_role
from monika.infrastructure.database.models import DebateTranscript
from monika.infrastructure.providers.capabilities import validate_role_token_headroom
from monika.infrastructure.providers.llm_factory import resolve_task_client_or_fallback
from tests.conftest import create_mock_async_session


@pytest.mark.asyncio
async def test_session_trigger_reaches_dst_check_when_enabled():
    """When session_trigger_enabled is True, _should_run_session_trigger must not unconditionally abort."""
    settings = {"trading": {"schedule": {"session_trigger_enabled": False}}}
    scheduler_off = GraphCycleScheduler(settings)
    ok_off, reason_off = await scheduler_off._should_run_session_trigger()
    assert (ok_off, reason_off) == (False, "session_trigger_disabled_by_config")

    settings["trading"]["schedule"]["session_trigger_enabled"] = True
    scheduler_on = GraphCycleScheduler(settings)
    saturday_utc = datetime(2026, 11, 14, 10, 0, tzinfo=timezone.utc)
    with patch("monika.application.scheduler.graph_cycle_scheduler.datetime") as mock_dt:
        mock_dt.now.return_value = saturday_utc
        ok_on, reason_on = await scheduler_on._should_run_session_trigger()
    assert ok_on is False
    assert reason_on == "weekend"


@pytest.mark.asyncio
async def test_pattern_context_verifier_routes_to_role_client_with_executor_fallback():
    """Pattern similarity handler uses pattern_context_verifier when task_roles is configured."""
    dedicated_client = MagicMock(name="dedicated_pattern_client")
    executor_client = MagicMock(name="executor_fallback_client")
    cfg_with_roles = {"llm": {"task_roles": {"pattern_context_verifier": {"primary": "jev-latest"}}}}

    with patch(
        "monika.infrastructure.providers.llm_factory.get_client_for_task",
        return_value=dedicated_client,
    ) as mock_get:
        resolved = resolve_task_client_or_fallback(
            "pattern_context_verifier",
            cfg_with_roles,
            fallback=executor_client,
        )
        assert resolved is dedicated_client
        mock_get.assert_called_once_with("pattern_context_verifier", cfg_with_roles)

    assert resolve_task_client_or_fallback("pattern_context_verifier", {}, fallback=executor_client) is executor_client

    mock_exec = MagicMock()
    mock_exec.settings = cfg_with_roles
    mock_exec.llm_client = executor_client
    fake_screen_res = MagicMock()
    fake_screen_res.format_for_prompt.return_value = "PATTERN_OK"

    handler = ScanPatternSimilarityHandler()
    with (
        patch(
            "monika.infrastructure.providers.llm_factory.get_client_for_task",
            return_value=dedicated_client,
        ),
        patch("monika.application.services.pattern_similarity.PatternSimilarityEngine") as mock_engine_cls,
    ):
        mock_engine = mock_engine_cls.return_value
        mock_engine.screen = AsyncMock(return_value=fake_screen_res)
        out = await handler.execute({"symbol": "EURUSD"}, session=create_mock_async_session(), executor=mock_exec)

    assert out == "PATTERN_OK"
    mock_engine.screen.assert_awaited_once()
    assert mock_engine.screen.call_args.kwargs["llm_client"] is dedicated_client


@pytest.mark.asyncio
async def test_debate_orchestrator_wires_decision_debate_evaluator():
    """DebateOrchestrator calls decision_debate_evaluator before judge adjudication and persists output."""
    session = create_mock_async_session()
    orchestrator = DebateOrchestrator()

    bull_mock = MagicMock()
    bull_mock.generate_content = AsyncMock(
        return_value='{"bull_thesis": "Breakout confirmed", "strength_score": 8, "evidence_cited": ["BOS"]}'
    )
    bear_mock = MagicMock()
    bear_mock.generate_content = AsyncMock(
        return_value='{"bear_dissent": "DXY resistance nearby", "risk_severity": 4, "evidence_cited": ["DXY"]}'
    )
    decision_mock = MagicMock()
    decision_eval_payload = {"consensus_reached": True, "dominant_stance": "BULLISH", "debate_quality": 4}
    decision_mock.classify_json = AsyncMock(return_value=decision_eval_payload)
    judge_mock = MagicMock()
    del judge_mock.classify_json
    judge_mock.generate_content = AsyncMock(
        return_value='{"reason": "Bullish edge", "risk_multiplier": 1.0, "final_decision": "buy", "confidence": 0.8}'
    )

    role_clients = {
        "debate_bull": bull_mock,
        "debate_bear": bear_mock,
        "debate_judge": judge_mock,
        "decision_debate_evaluator": decision_mock,
    }
    captured_contexts: list[dict] = []

    async def fake_eval_debate(**kwargs):
        captured_contexts.append(dict(kwargs["original_context"]))
        return {
            "final_decision": "BUY",
            "confidence": 0.8,
            "synthesis_rationale": "Bullish edge",
            "confluence_score": 8.0,
            "risk_multiplier": 1.0,
        }

    with (
        patch(
            "monika.application.graph.nodes.debate.subgraph.get_client_for_task",
            side_effect=lambda role, _settings=None: role_clients[role],
        ),
        patch(
            "monika.application.graph.nodes.debate.subgraph.evaluate_debate",
            side_effect=fake_eval_debate,
        ),
    ):
        res = await orchestrator.run_symbol_debate("EURUSD", market_data={"vix": 17.0}, session=session)

    decision_mock.classify_json.assert_awaited_once()
    assert res["decision_evaluation"] == decision_eval_payload
    assert captured_contexts and captured_contexts[0]["decision_evaluation"] == decision_eval_payload
    added_record = session.add.call_args[0][0]
    assert isinstance(added_record, DebateTranscript)
    assert added_record.meta["decision_evaluation"] == decision_eval_payload


def test_profile_applicator_61_roles_and_standalone_provider_configs():
    """ProfileApplicator has 61 canonical roles and supports ollama, zai, openai, deepseek, openai_compatible."""
    assert len(ALL_TASK_ROLES) == 61
    for removed in ("jev_confluence_gate", "jev_session_timing_gate", "jev_thinking_router"):
        assert removed not in ALL_TASK_ROLES

    detected = ProfileApplicator.detect_available_providers(
        {
            "OLLAMA_HOST": "http://localhost:11434",
            "ZAI_API_KEY": "test-zai-key",
            "OPENAI_COMPATIBLE_BASE_URL": "http://localhost:8000/v1",
        }
    )
    assert detected["ollama"] is True
    assert detected["zai"] is True
    assert detected["openai_compatible"] is True

    for prov_key, expected_prefix in (
        ("ollama", "ollama:"),
        ("zai", "zai:"),
        ("openai", "gpt-"),
        ("deepseek", "deepseek-"),
        ("openai_compatible", "openai_compatible:"),
    ):
        built = ProfileApplicator.build_task_roles_config("low_latency_smart", {prov_key: True})
        assert set(built.keys()) == set(ALL_TASK_ROLES)
        assert "gemini-3.5-flash-lite" not in built["stage1_fundamental"]["primary"]
        assert built["coding_agent"]["primary"].startswith(expected_prefix)
        assert built["coding_agent"]["max_tokens"] == 16384
        report = validate_role_token_headroom({"llm": {"task_roles": built}})
        assert report["ok"] is True
        assert report["conflicts"] == []

    assert len(PROFILE_METADATA) == 6


def test_unified_cron_engine_canonicalizes_legacy_roles(tmp_path):
    """UnifiedCronEngine defaults to chat_interactive_balanced and canonicalizes legacy cron/devops aliases."""
    db_path = tmp_path / "cron_test.db"
    engine = UnifiedCronEngine(db_path=str(db_path))

    job_default = engine.register_job(
        job_id="cron_default",
        schedule_expression="every 1h",
        prompt="Summarize open exposure.",
    )
    assert job_default.task_role == "chat_interactive_balanced"

    job_legacy = engine.register_job(
        job_id="cron_legacy_alias",
        schedule_expression="every 1h",
        prompt="Check config health.",
        task_role="devops_agent",
    )
    assert job_legacy.task_role == "coding_agent"
    assert resolve_canonical_task_role("cron_assistant", warn=False) == "chat_interactive_balanced"


def test_startup_checks_derives_tool_roles_and_accepts_ollama_tools():
    """_check_model_roles derives tool roles from ROLE_CAPABILITY_PROFILES and allows tool-capable Ollama models."""
    cfg = {
        "llm": {
            "providers": {
                "ollama": {"enabled": True, "base_url": "http://localhost:11434"},
            },
            "model_catalog": {
                "ollama:qwen3:14b": {
                    "provider": "ollama",
                    "context_window": 32768,
                    "supports_tool_calling": True,
                },
                "ollama:llama3.2": {
                    "provider": "ollama",
                    "context_window": 128000,
                    "supports_tool_calling": False,
                },
                "whisper-large-v3": {
                    "provider": "groq",
                    "context_window": 32000,
                    "supports_tool_calling": False,
                },
            },
            "task_roles": {
                "coding_agent": {"primary": "ollama:qwen3:14b"},
            },
        }
    }
    checker = StartupChecker(cfg)
    ok, warnings = checker._check_model_roles()
    assert ok is True
    assert warnings == []

    cfg["llm"]["task_roles"]["coding_agent"] = {"primary": "ollama:llama3.2"}
    ok_warn, warns = StartupChecker(cfg)._check_model_roles()
    assert ok_warn is True
    assert any("supports_tool_calling=false" in w for w in warns)

    cfg["llm"]["task_roles"]["coding_agent"] = {"primary": "whisper-large-v3"}
    ok_fail, _ = StartupChecker(cfg)._check_model_roles()
    assert ok_fail is False
