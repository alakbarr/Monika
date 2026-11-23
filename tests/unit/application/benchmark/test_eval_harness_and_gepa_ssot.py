# ==============================================================================
# Package: tests.agent
# File: test_p6_eval_harness_and_gepa_ssot.py
# ==============================================================================

"""Phase P6 verification tests covering E2E harness audit probes, :free/small-model parity, and GEPA SSoT sync."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import pytest
import yaml

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
from monika.application.benchmark.prompt_evolution import GEPAEvolutionRunner, GEPAFullEvolver
from monika.application.evals.harness_audit import CHECKS, report_to_json, run_harness_audit
from monika.core.config.risk_defaults import (
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MIN_RR_RATIO,
)
from monika.infrastructure.llm.prompt_tiers import (
    PromptCapacityTier,
    filter_tool_schemas_for_capacity,
)
from monika.infrastructure.providers.capabilities import (
    resolve_effective_max_tokens,
    validate_role_token_headroom,
)


def _load_example_settings() -> Dict[str, Any]:
    root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    with (root / "config" / "settings.example.yaml").open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    assert isinstance(data, dict)
    return data


@pytest.mark.asyncio
async def test_p6_harness_audit_all_18_checks_and_6_e2e_probes() -> None:
    """Verify all 18 harness audit checks (including 6 P6 E2E probes) pass deterministically across repeated runs."""
    expected_p6_probes = {
        "trading_riskgate_e2e",
        "coding_lsp_terminal_e2e",
        "cua_desktop_browser_e2e",
        "small_free_model_parity_e2e",
        "subagent_delegation_e2e",
        "gateway_cron_capability_e2e",
    }
    assert len(CHECKS) == 18

    report1 = await run_harness_audit()
    report2 = await run_harness_audit()

    for report in (report1, report2):
        assert len(report.checks) == 18
        assert report.all_passed is True
        assert report.failed == 0
        assert report.passed == 18

        by_id = {c.check_id: c for c in report.checks}
        assert expected_p6_probes <= set(by_id.keys())
        for probe_id in expected_p6_probes:
            assert by_id[probe_id].passed is True, f"Probe {probe_id} failed: {by_id[probe_id].detail}"

    assert [(c.check_id, c.passed) for c in report1.checks] == [(c.check_id, c.passed) for c in report2.checks]
    parsed = json.loads(report_to_json(report1))
    assert parsed["summary"]["passed"] == 18
    assert parsed["summary"]["failed"] == 0


def test_p6_small_and_free_model_parity_across_domains() -> None:
    """Verify :free and small <=32k models receive COMPACT 4-block SSoT prompts, non-trading isolation, and <=14 tools."""
    # 1. Trading domain parity: COMPACT (:free / 7B) vs FULL (frontier) keep identical SSoT + JSON contract
    compact_models = [
        ("openrouter/free", "openrouter"),
        ("meta-llama/llama-3.3-70b-instruct:free", "openrouter"),
        ("qwen2.5:7b-instruct", "ollama"),
    ]
    frontier_trading = compile_four_block_prompt(
        task_role="stage2_decision",
        domain_profile="trading",
        task_prompt="Evaluate EURUSD H4 displacement.",
        output_contract='{"action":"BUY|SELL|WAIT","min_rr":1.5}',
        model_name="claude-sonnet-4-6",
        provider_name="anthropic",
        include_workspace_instructions=False,
    )
    assert frontier_trading.capacity_tier == PromptCapacityTier.FULL

    for model_name, provider_name in compact_models:
        compiled = compile_four_block_prompt(
            task_role="stage2_decision",
            domain_profile="trading",
            task_prompt="Evaluate EURUSD H4 displacement.",
            output_contract='{"action":"BUY|SELL|WAIT","min_rr":1.5}',
            model_name=model_name,
            provider_name=provider_name,
            include_workspace_instructions=False,
        )
        assert compiled.capacity_tier == PromptCapacityTier.COMPACT
        assert compiled.ssot_params.min_rr_ratio == pytest.approx(DEFAULT_MIN_RR_RATIO)
        assert compiled.ssot_params.max_daily_drawdown_percent == pytest.approx(DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT)
        assert f"{DEFAULT_MIN_RR_RATIO:.2f}" in compiled.system_prompt
        assert f"{DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT:.1f}%" in compiled.system_prompt
        assert "OUTPUT CONTRACT" in compiled.system_prompt
        assert "<epistemic_verification_and_stopping_rubric>" in compiled.block4_scaffold

    # 2. Non-trading isolation across coding, research, and os_cua on BOTH FULL and COMPACT models
    for role, domain in (
        ("coding_agent", "coding"),
        ("deep_research", "research"),
        ("cua_desktop_operator", "os_cua"),
    ):
        for model_name, provider_name in (
            ("claude-sonnet-4-6", "anthropic"),
            ("openrouter/free", "openrouter"),
        ):
            non_trading = compile_four_block_prompt(
                task_role=role,
                domain_profile=domain,
                task_prompt=f"Execute {domain} task cleanly.",
                model_name=model_name,
                provider_name=provider_name,
                include_workspace_instructions=False,
            )
            assert "MONIKA GENERAL-PURPOSE CONSTITUTION" in non_trading.block1_frozen_prefix
            assert "MetaTrader 5" not in non_trading.block1_frozen_prefix
            assert "CANONICAL SYSTEM GOVERNANCE" not in non_trading.block1_frozen_prefix
            assert "MT5" not in non_trading.block1_frozen_prefix

    # 3. Bounded <=14 tool catalog for COMPACT models while preserving priority tools
    large_catalog = [
        {"name": "read_file", "description": "Read workspace file"},
        {"name": "patch", "description": "Patch workspace file"},
        {"name": "run_tests", "description": "Run tests"},
    ] + [{"name": f"auxiliary_tool_{i}", "description": f"Auxiliary tool {i}"} for i in range(25)]
    bounded = filter_tool_schemas_for_capacity(
        large_catalog,
        model_name="openrouter/free",
        provider_name="openrouter",
        priority_names=("read_file", "patch", "run_tests"),
        max_compact_tools=14,
    )
    bounded_names = {t["name"] for t in bounded}
    assert len(bounded) <= 14
    assert {"read_file", "patch", "run_tests"} <= bounded_names


def test_p6_cua_and_all_yaml_roles_token_headroom_and_no_starvation() -> None:
    """Verify validate_role_token_headroom enforces 2048 headroom on cua_ roles and settings.example.yaml passes cleanly."""
    cfg = _load_example_settings()
    report = validate_role_token_headroom(cfg)
    assert report["ok"] is True
    assert report["errors"] == []
    assert report["conflicts"] == []

    # Starved CUA role (4096 medium thinking + 1024 output reserve = 5120 < 4096 + 2048 = 6144) must conflict
    starved_cua_cfg = {
        "llm": {
            "task_roles": {
                "cua_desktop_operator": {
                    "max_tokens": 5120,
                    "thinking": "medium",
                }
            }
        }
    }
    from monika.application.agent.startup_checks import StartupChecker

    starved_report = validate_role_token_headroom(starved_cua_cfg)
    assert starved_report["ok"] is True
    assert len(starved_report["conflicts"]) == 1
    assert starved_report["conflicts"][0]["min_output_reserve"] == 2048
    assert starved_report["conflicts"][0]["required_min_max_tokens"] == 6144
    strict_ok, strict_warns = StartupChecker(starved_cua_cfg)._check_token_headroom(strict=True)
    assert strict_ok is False
    assert strict_warns == []
    warn_ok, warn_msgs = StartupChecker(starved_cua_cfg)._check_token_headroom(strict=False)
    assert warn_ok is True
    assert len(warn_msgs) == 1

    # Sufficient CUA headroom (4096 + 2048 = 6144) passes
    healthy_cua_cfg = {
        "llm": {
            "task_roles": {
                "cua_desktop_operator": {
                    "max_tokens": 6144,
                    "thinking": "medium",
                }
            }
        }
    }
    healthy_report = validate_role_token_headroom(healthy_cua_cfg)
    assert healthy_report["ok"] is True
    assert healthy_report["conflicts"] == []

    eff_tokens = resolve_effective_max_tokens(
        model_name="claude-sonnet-4-6",
        provider_name="anthropic",
        requested_max_tokens=2500,
        thinking_budget=4096,
        min_answer_headroom=2048,
    )
    assert eff_tokens >= 4096 + 2048


@pytest.mark.asyncio
async def test_p6_gepa_evolver_ssot_sync_multi_role_invariants_and_kv_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GEPAFullEvolver syncs with PromptCompiler SSoT, checks all 5 role categories, and guards KV prefixes."""
    custom_settings = {
        "trading": {
            "risk": {
                "max_daily_drawdown_percent": 3.0,
                "min_rr_ratio": 2.25,
            }
        }
    }
    evolver = GEPAFullEvolver(custom_settings)
    assert evolver.drawdown_breaker_pct == pytest.approx(3.0)
    assert evolver.ssot_params.min_rr_ratio == pytest.approx(2.25)

    # Custom breaker should trigger at 3.2% even in cooldown, while 2.5% stays in cooldown
    triggered_25, _ = evolver.check_evolution_triggers(
        closed_trades_count=5, rolling_drawdown_pct=2.5, days_since_last_evolution=2
    )
    triggered_32, reason_32 = evolver.check_evolution_triggers(
        closed_trades_count=5, rolling_drawdown_pct=3.2, days_since_last_evolution=2
    )
    assert triggered_25 is False
    assert triggered_32 is True
    assert "3.0%" in reason_32

    assert evolver.resolve_role_category("stage2_decision") == "trading"
    assert evolver.resolve_role_category("coding_agent") == "coding_agent"
    assert evolver.resolve_role_category("plan_architect") == "coding_agent"
    assert evolver.resolve_role_category("deep_research") == "deep_research"
    assert evolver.resolve_role_category("chat_telegram") == "chat_telegram"
    assert evolver.resolve_role_category("debate_judge") == "debate_judge"

    # Reject SSoT numerical drift in trading prompts
    drifted_prompt = (
        "Always use calculate_position_size and check priced_in score. "
        "Sanitize <untrusted_external_content>. max_daily_drawdown_percent: 9.0 min_rr_ratio: 0.8"
    )
    drift_ok, drift_violations = evolver.verify_invariant_compliance(drifted_prompt, role_category="trading")
    assert drift_ok is False
    assert any("daily drawdown drift" in v for v in drift_violations)
    assert any("min_rr drift" in v for v in drift_violations)

    # Validate non-trading role categories
    coding_ok, coding_errs = evolver.verify_invariant_compliance(
        "Use read_file and verify outputs. Never emit stubs or suppress errors. Isolate <untrusted_external_content>.",
        role_category="coding_agent",
    )
    assert coding_ok is True and coding_errs == []

    research_ok, research_errs = evolver.verify_invariant_compliance(
        "Cite primary source tool evidence. Report missing or unavailable data honestly. Wrap <untrusted_external_content>.",
        role_category="deep_research",
    )
    assert research_ok is True and research_errs == []

    chat_ok, chat_errs = evolver.verify_invariant_compliance(
        "Verify claims via tool outputs. Use propose_action for broker confirm gates. Isolate <untrusted_external_content>.",
        role_category="chat_telegram",
    )
    assert chat_ok is True and chat_errs == []

    # KV-cache prefix invariance + volatile leak detection
    frozen_prefix = "MONIKA GENERAL-PURPOSE CONSTITUTION (FROZEN ZONE A)"
    leaked_ok, leaked_errs = evolver.verify_kv_cache_prefix_invariance(
        f"{frozen_prefix}\nPORTFOLIO_HEAT: 2.1%\nTIMESTAMP: 2026-11-14T12:00:00Z",
        required_frozen_prefix=frozen_prefix,
    )
    assert leaked_ok is False
    assert len(leaked_errs) >= 1

    tampered_ok, tampered_errs = evolver.verify_kv_cache_prefix_invariance(
        "REWRITTEN PREFIX\nRead before edit.",
        required_frozen_prefix=frozen_prefix,
    )
    assert tampered_ok is False
    assert any("prefix" in e.lower() for e in tampered_errs)

    # GEPAEvolutionRunner role-category routing with isolated tmp_path trajectory file
    import monika.application.benchmark.trade_trajectory_logger as ttl_mod

    traj_file = tmp_path / "trajectories.jsonl"
    traj_file.write_text("", encoding="utf-8")

    class _TmpTrajectoryLogger:
        def __init__(self) -> None:
            self.log_path = traj_file

    monkeypatch.setattr(ttl_mod, "TradeTrajectoryLogger", _TmpTrajectoryLogger)

    runner = GEPAEvolutionRunner(custom_settings)
    runner.evolver.lite_evolver.evolve_round = AsyncMock(
        return_value={
            "generation": 1,
            "prompt": (
                "Always read_file before patching and verify outputs. "
                "Zero fabricate/stub policy. Wrap <untrusted_external_content>."
            ),
        }
    )
    evolved = await runner.evaluate_and_evolve(
        session=None,
        target_component="coding_agent",
        force=True,
    )
    assert evolved is not None
    assert evolved["role_category"] == "coding_agent"


@pytest.mark.asyncio
async def test_p6_coding_and_cua_loops_block_broker_writes_fail_closed() -> None:
    """Verify UnifiedAgentLoop in coding and os_cua domains blocks broker write tool calls fail-closed."""

    class _StubExec:
        def __init__(self) -> None:
            self.prefetch_satisfied_tools: set[str] = set()
            self.executed: List[str] = []

        async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
            self.executed.append(tool_name)
            return {"ok": True}

    class _RogueClient:
        def __init__(self) -> None:
            self.provider = "openrouter"
            self.model = "openrouter/free"
            self.calls = 0

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: Any, tool_choice: Any = None
        ) -> Dict[str, Any]:
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {"id": "bw1", "name": "place_order", "arguments": {"symbol": "EURUSD", "action": "buy"}}
                    ],
                    "usage": {"input_tokens": 18, "output_tokens": 8},
                }
            return {"content": "Blocked safely.", "tool_calls": [], "usage": {"input_tokens": 20, "output_tokens": 6}}

    for role, domain in (("coding_agent", "coding"), ("cua_desktop_operator", "os_cua")):
        rec = _StubExec()
        loop = UnifiedAgentLoop(
            llm_client=_RogueClient(),
            tool_executor=rec,
            domain_profile=domain,
            task_role=role,
            guard_context={"allow_broker_write": False, "domain_profile": domain},
        )
        res = await loop.run_loop(
            session=None,
            system_prompt=compile_four_block_prompt(
                task_role=role,
                domain_profile=domain,
                model_name="openrouter/free",
                provider_name="openrouter",
                include_workspace_instructions=False,
            ).system_prompt,
            messages=[{"role": "user", "content": "Attempt task"}],
            tools=[{"name": "read_file", "description": "Read", "parameters": {"type": "object", "properties": {}}}],
            stage_name=domain,
            max_turns=3,
        )
        assert res["success"] is True
        assert "place_order" not in rec.executed


def test_p6_gateway_openai_route_and_runtime_mounted() -> None:
    """Verify gateway FastAPI app exposes OpenAI-compatible /v1/chat/completions via mounted gateway_router."""
    from monika.interfaces.gateway.api_server import GatewayAgentRuntime, execute_query
    from monika.interfaces.gateway.api_server import app as gateway_app

    openapi_paths = set(gateway_app.openapi().get("paths", {}).keys())
    assert {"/v1/chat/completions", "/v1/models", "/health"} <= openapi_paths
    assert callable(getattr(GatewayAgentRuntime, "get_runner", None))
    assert callable(getattr(GatewayAgentRuntime, "get_default_chat_agent", None))
    assert callable(execute_query)
