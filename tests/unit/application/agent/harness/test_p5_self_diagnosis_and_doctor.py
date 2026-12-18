"""Tests for P5-A closed-loop self-diagnosis, task completion verifier, and expanded SystemDoctor offline probes."""

from __future__ import annotations

from collections import deque
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from monika.application.agent.harness.tool_scheduler import ToolCallOutcome

from monika.application.agent.harness._remediation_playbook import (
    ToolErrorClass,
    classify_tool_error,
    extract_error_message_from_outcome,
    format_unknown_tool_error,
    has_embedded_diagnostic,
    is_security_denial_outcome,
)
from monika.application.agent.harness._task_completion_verifier import (
    enrich_step_error_with_thinking_guidance,
    record_turn_outcome_effect,
    verify_turn_completion_effects,
)
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.diagnostics._doctor_runtime_probes import run_extended_offline_probes
from monika.core.primitives.constants import AI_MAGIC_NUMBER
from monika.core.telemetry.tracing.exporters import global_trace_store


def test_remediation_playbook_helpers_and_10_classes() -> None:
    assert has_embedded_diagnostic('{"_turn_failure_diagnostic": {}}') is True
    assert has_embedded_diagnostic("[TURN FAILURE DIAGNOSTIC]") is True
    assert has_embedded_diagnostic("[SELF-DIAGNOSIS | Class=X]") is True
    assert has_embedded_diagnostic("plain message") is False

    assert extract_error_message_from_outcome("") == "Tool returned empty error output."
    assert extract_error_message_from_outcome("{bad json") == "{bad json"
    assert extract_error_message_from_outcome('{"reason": "blocked"}') == "blocked"
    assert extract_error_message_from_outcome('{"foo": "bar"}') == '{"foo": "bar"}'
    assert extract_error_message_from_outcome("plain failure text") == "plain failure text"

    assert is_security_denial_outcome("RBAC_DENIED", "ok") is True
    assert is_security_denial_outcome(None, "Prompt Injection detected in input") is True
    assert is_security_denial_outcome(None, "HTTP 404 Not Found") is False

    unk = format_unknown_tool_error("get_mt5_price", ["get_market_quote", "get_price_data", "get_positions", "ping"])
    assert unk["error_type"] == "UnknownToolError"
    assert unk["suggestions"]
    unk_empty = format_unknown_tool_error("zzzzzz_nonexistent_xyz", ["alpha"])
    assert unk_empty["suggestions"] == []

    cases = [
        ("bad_tool", "UnknownToolError: bad_tool is not registered", ToolErrorClass.UNKNOWN_OR_UNMOUNTED_TOOL),
        ("execute_code", "Access denied: rpc tool not in default_sandbox_tools", ToolErrorClass.SANDBOX_RPC_DENIED),
        ("exec_shell", "Permission denied / unauthorized action", ToolErrorClass.RBAC_SAFEMODE_OR_ADMIN_ONLY),
        (
            "update_config_parameter",
            "Unknown config key 'foo.bar'",
            ToolErrorClass.INVALID_CONFIG_KEY_OR_PROTECTED_FILE,
        ),
        ("manage_custom_indicator", "Frontmatter linter rejected indicator", ToolErrorClass.SKILL_LINTER_OR_VALIDATION),
        ("web_search", "Cloudflare captcha anti-bot blocked page", ToolErrorClass.WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT),
        ("fetch_pdf", "PDF too large (page limit exceeded)", ToolErrorClass.WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT),
        ("get_price", "Schema ValidationError: missing required symbol", ToolErrorClass.SCHEMA_OR_PARAMETER_ERROR),
        ("place_order", "MT5 terminal disconnected / ea_heartbeat stale", ToolErrorClass.BROKER_MT5_EA_OR_DATA_STALE),
        (
            "run_analysis",
            "Broken pipe stream disconnected while reasoning",
            ToolErrorClass.PROVIDER_QUOTA_OR_THINKING_TIMEOUT,
        ),
        (
            "submit_asset_analysis",
            "RiskGate rejected: R:R below minimum",
            ToolErrorClass.TRADING_DOMAIN_OR_RISKGATE_REJECTION,
        ),
        ("generic_tool", "unexpected misc error occurred", ToolErrorClass.SCHEMA_OR_PARAMETER_ERROR),
    ]
    for t_name, err_txt, expected_cls in cases:
        cls, root_cause, remediation = classify_tool_error(
            t_name, err_txt, model_name="deepseek-r1", elapsed_seconds=65.0
        )
        assert cls == expected_cls
        assert root_cause and remediation

    diag = TurnFailureDiagnosticBuilder.from_tool_execution_error(
        1, "get_market_quote", {"symbol": "EURUSD"}, "429 Too Many Requests"
    )
    assert (
        ToolErrorClass.PROVIDER_QUOTA_OR_THINKING_TIMEOUT.value in diag.format_directive()
        or "Required Remediation" in diag.format_directive()
    )


def test_task_completion_verifier_and_thinking_guidance() -> None:
    harness = SimpleNamespace(
        llm_client=SimpleNamespace(model_name="deepseek-reasoner"),
        per_turn_timeout_seconds=120.0,
    )
    unchanged = enrich_step_error_with_thinking_guidance(harness, ValueError("plain bug"), elapsed_seconds=2.0)
    assert isinstance(unchanged, ValueError)

    enriched = enrich_step_error_with_thinking_guidance(
        harness, TimeoutError("Broken pipe while reasoning"), elapsed_seconds=95.0
    )
    assert isinstance(enriched, TimeoutError)
    assert "Thinking" in str(enriched) or "timeout" in str(enriched).lower()

    stop_ctx = SimpleNamespace()
    state = SimpleNamespace(stop_gate_context=stop_ctx)

    # Non-mutating tool ignored
    record_turn_outcome_effect(state, "get_market_quote", '{"ok": false}', True)
    assert verify_turn_completion_effects(state, "Done") is None

    # No stop_gate_context safely ignored
    record_turn_outcome_effect(SimpleNamespace(stop_gate_context=None), "bind_skill_to_agents", "err", True)
    assert verify_turn_completion_effects(None, "Done") is None
    assert verify_turn_completion_effects(state, "   ") is None

    # JSON parsing edge cases
    record_turn_outcome_effect(state, "skill_manage", "not json", False)
    record_turn_outcome_effect(state, "skill_manage", "{broken json", False)
    record_turn_outcome_effect(state, "skill_manage", "[1, 2]", False)
    record_turn_outcome_effect(state, "skill_manage", '{"status": "ok"}', False)
    assert verify_turn_completion_effects(state, "Done") is None

    # Record failures (ok=False, status=validation_failed, is_error=True) -> blocks premature claim
    record_turn_outcome_effect(state, "bind_skill_to_agents", '{"ok": false, "error": "frontmatter missing"}', False)
    record_turn_outcome_effect(
        state, "manage_custom_indicator", '{"status": "validation_failed", "reason": "lookahead"}', False
    )
    record_turn_outcome_effect(state, "ui_chart_draw", "timeout error", True)

    msg = verify_turn_completion_effects(state, "All updates completed successfully.")
    assert msg is not None
    assert "POST-ACTION VERIFICATION GATE" in msg
    assert "bind_skill_to_agents" in msg
    assert "manage_custom_indicator" in msg
    assert "ui_chart_draw" in msg

    # Confirmed later success clears each pending failure
    record_turn_outcome_effect(state, "bind_skill_to_agents", '{"ok": true}', False)
    record_turn_outcome_effect(state, "manage_custom_indicator", '{"status": "activated"}', False)
    record_turn_outcome_effect(state, "ui_chart_draw", '{"ok": true}', False)
    assert verify_turn_completion_effects(state, "All updates completed successfully.") is None


def test_tool_outcome_processor_dict_and_str_injection() -> None:
    appended: list[dict] = []

    class _Surface:
        def append_event(self, **kwargs) -> None:
            appended.append(kwargs)

    harness = SimpleNamespace(
        llm_client=SimpleNamespace(model="gemini-3-flash"),
        session_id="s1",
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
        general_tool_pruner=SimpleNamespace(prune_by_tool_type=lambda _n, content, **_kw: str(content)),
        guard_context={},
    )
    outcomes = [
        ToolCallOutcome(
            call_id="c1",
            name="unknown_xyz",
            content=json.dumps({"ok": False, "error": "Unknown tool 'unknown_xyz'"}),
            is_error=True,
        ),
        ToolCallOutcome(
            call_id="c2",
            name="web_search",
            content="Error: captcha verification required",
            is_error=True,
        ),
    ]
    calls, esc = ToolOutcomeProcessor.process_and_append_tool_outcomes(
        harness,
        outcomes=outcomes,
        active_surface=_Surface(),
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={"c1": {}, "c2": {"q": "xau"}},
        max_tool_result_chars=4000,
        tool_calls_made=0,
        escalation_steps=0,
        turn_state=SimpleNamespace(stop_gate_context=SimpleNamespace()),
    )
    assert calls == 2 and esc == 2
    assert len(appended) == 2
    assert "[SELF-DIAGNOSIS |" in str(appended[0]["message"]["content"])
    assert "[SELF-DIAGNOSIS |" in str(appended[1]["message"]["content"])


class _SpyDoctor:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, str, str]] = []

    def _record(self, cat: str, name: str, status: str, msg: str) -> None:
        self.records.append((cat, name, status, msg))


def test_doctor_extended_offline_probes_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    repo_dir = tmp_path / "repo"
    (data_dir / "missions").mkdir(parents=True)
    (repo_dir / "data" / "mt5_common").mkdir(parents=True)

    monkeypatch.setattr("monika.application.diagnostics._doctor_runtime_probes.get_data_dir", lambda: data_dir)
    monkeypatch.setattr("monika.application.diagnostics._doctor_runtime_probes.get_repo_root", lambda: repo_dir)
    monkeypatch.setattr("monika.core.paths.get_default_mt5_common_dir", lambda: tmp_path / "mt5_common")

    # 1. Missing settings, missing missions/cron DBs, missing EA heartbeat, low trace errors
    doc1 = _SpyDoctor()
    run_extended_offline_probes(doc1, None)
    by_name1 = {name: (st, msg) for _, name, st, msg in doc1.records}
    assert by_name1["Provider-Health"][0] == "WARN"
    assert by_name1["Model-Role-Parity"][0] == "INFO"
    assert by_name1["Missions-Cron"][0] == "INFO"
    assert by_name1["EA-Magic-Parity"][0] == "INFO"
    assert by_name1["Recent-Tool-Errors"][0] == "OK"

    # 2. Roles empty + uncataloged + bad magic + bad skills/plugins + bad sqlite DB
    with open(data_dir / "missions" / "missions.db", "wb") as f:
        f.write(b"not a valid sqlite file")
    hb_file = tmp_path / "custom_common" / "ea_heartbeat.txt"
    hb_file.parent.mkdir(parents=True)
    hb_file.write_text("1700000000|magic=999999", encoding="utf-8")

    monkeypatch.setattr(
        "monika.application.skills.unified_runtime.get_skills_runtime",
        lambda: (_ for _ in ()).throw(RuntimeError("skills broken")),
    )
    monkeypatch.setattr(
        "monika.application.plugins.engine.hooks.get_plugin_manager",
        lambda: (_ for _ in ()).throw(RuntimeError("plugins broken")),
    )
    monkeypatch.setattr(
        global_trace_store,
        "search_spans",
        lambda **_kw: [SimpleNamespace(id=i) for i in range(12)],
    )

    doc2 = _SpyDoctor()
    run_extended_offline_probes(
        doc2,
        {
            "llm": {
                "task_roles": {
                    "bad_entry": "not-dict",
                    "empty_primary": {"primary": ""},
                    "trading_core": {"primary": "uncataloged-model-xyz"},
                },
                "model_catalog": {"gpt-5": {"provider": "openai"}},
            },
            "trading": {"mt5": {"common_path": str(hb_file.parent)}},
        },
    )
    by_name2 = {name: (st, msg) for _, name, st, msg in doc2.records}
    assert by_name2["Provider-Health"][0] == "OK"
    assert by_name2["Model-Role-Parity"][0] == "FAIL"
    assert by_name2["Skill-Integrity"][0] == "WARN"
    assert by_name2["Plugins-MCP"][0] == "WARN"
    assert by_name2["Missions-Cron"][0] == "WARN"
    assert by_name2["EA-Magic-Parity"][0] == "FAIL"
    assert by_name2["Recent-Tool-Errors"][0] == "WARN"

    # 3. universal_cron.db only (no missions.db) -> covers 110->118 branch
    (data_dir / "missions" / "missions.db").unlink()
    (data_dir / "universal_cron.db").write_text("", encoding="utf-8")
    doc_cron = _SpyDoctor()
    run_extended_offline_probes(doc_cron, {"llm": {"other": 1}})
    assert dict((n, s) for _, n, s, _ in doc_cron.records)["Missions-Cron"] == "OK"

    # 4. Empty task_roles + valid sqlite missions DB + matching magic + non-int magic + missing magic tag + unreadable heartbeat
    conn = sqlite3.connect(str(data_dir / "missions" / "missions.db"))
    try:
        conn.execute("CREATE TABLE missions (id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO missions (status) VALUES ('running')")
        conn.commit()
    finally:
        conn.close()

    doc3 = _SpyDoctor()
    run_extended_offline_probes(doc3, {"llm": {"other": 1}})
    assert dict((n, s) for _, n, s, _ in doc3.records)["Provider-Health"] == "WARN"
    assert dict((n, s) for _, n, s, _ in doc3.records)["Missions-Cron"] == "OK"

    # Valid cataloged roles passing Model-Role-Parity OK (56->49, 66) & empty task_roles WARN (30-31)
    monkeypatch.setattr(
        "monika.application.diagnostics._doctor_runtime_probes.validate_model_role_compatibility",
        lambda *_a, **_kw: SimpleNamespace(ok=True, reason_code="ok"),
    )
    doc_ok = _SpyDoctor()
    run_extended_offline_probes(
        doc_ok,
        {
            "llm": {
                "task_roles": {"agent": {"primary": "m1"}},
                "model_catalog": {"m1": {"provider": "openai"}},
            }
        },
    )
    assert dict((n, s) for _, n, s, _ in doc_ok.records)["Model-Role-Parity"] == "OK"

    doc_empty_roles = _SpyDoctor()
    run_extended_offline_probes(doc_empty_roles, {"llm": {"task_roles": {}, "extra": 1}})
    assert dict((n, s) for _, n, s, _ in doc_empty_roles.records)["Provider-Health"] == "WARN"

    # Repo default path + valid magic
    default_hb = repo_dir / "data" / "mt5_common" / "ea_heartbeat.txt"
    default_hb.write_text(f"1700000000|magic={AI_MAGIC_NUMBER}", encoding="utf-8")
    doc4 = _SpyDoctor()
    run_extended_offline_probes(doc4, {"llm": {"task_roles": {"agent": {"primary": "m1"}}}})
    assert dict((n, s) for _, n, s, _ in doc4.records)["EA-Magic-Parity"] == "OK"

    # Bad int magic + no magic tag + unreadable heartbeat
    hb_file.write_text("1700000000|magic=notanint", encoding="utf-8")
    doc5 = _SpyDoctor()
    run_extended_offline_probes(doc5, {"trading": {"mt5": {"common_path": str(hb_file.parent)}}})
    assert dict((n, s) for _, n, s, _ in doc5.records)["EA-Magic-Parity"] == "FAIL"

    hb_file.write_text("1700000000", encoding="utf-8")
    doc6 = _SpyDoctor()
    run_extended_offline_probes(doc6, {"trading": {"mt5": {"common_path": str(hb_file.parent)}}})
    assert dict((n, s) for _, n, s, _ in doc6.records)["EA-Magic-Parity"] == "WARN"

    hb_file.write_bytes(b"\xff\xfe\xfd")
    doc7 = _SpyDoctor()
    run_extended_offline_probes(doc7, {"trading": {"mt5": {"common_path": str(hb_file.parent)}}})
    assert dict((n, s) for _, n, s, _ in doc7.records)["EA-Magic-Parity"] == "WARN"
