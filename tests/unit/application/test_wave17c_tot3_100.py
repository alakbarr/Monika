"""Wave 17C tests closing residual tot=3 gaps in agent/chat/harness/missions/startup/evt."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from monika.application.agent.chat import action_state as act_mod
from monika.application.agent.harness import _compaction_state_restoration as csr_mod
from monika.application.agent.harness import _remediation_playbook as rp_mod
from monika.application.agent.harness import dynamic_tool_loader as dtl_mod
from monika.application.agent.harness import path_policy as pp_mod
from monika.application.agent.missions import mission_service as ms_mod
from monika.application.agent import startup_checks as sc_mod
from monika.application.analysis.calculators import evt_tail_calculator as evt_mod
from monika.core import container as container_mod
from monika.core.security.terminal_guard import SecurityViolationError
from monika.domain.ports.agent_chat_store_port import AgentChatStorePort


def test_action_state_get_session_and_assign_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers action_state.py: 23 (get_session), 471 (assign_roles line)
    sentinel_cm = SimpleNamespace(tag="tx")
    fake_store = SimpleNamespace(open_tx=lambda: sentinel_cm)
    monkeypatch.setattr(
        container_mod, "resolve_port", lambda name, _tp: fake_store if name == "agent_chat_store" else None
    )
    assert act_mod.get_session() is sentinel_cm
    assert AgentChatStorePort is not None
    txt = act_mod.format_model_catalog_hitl_description(
        "register_ai_model",
        {"model_id": "m1", "provider": "p1", "assign_roles": ["chat"]},
    )
    assert "Role Target" in txt


@pytest.mark.asyncio
async def test_compaction_state_restoration_emergency_compact() -> None:
    # Covers _compaction_state_restoration.py: 239-244 (emergency_compact fallback)
    msgs = [{"role": "user", "content": "x" * 2000}]
    compacted_msgs = [{"role": "user", "content": "short"}]
    compactor = SimpleNamespace(
        check_and_compact=lambda m, **_k: m,
        emergency_compact=lambda _m, **_k: compacted_msgs,
    )
    surface = SimpleNamespace(
        derive_messages=lambda include_system=False: msgs,
        replace_messages=lambda *_a, **_k: None,
        append_event=lambda *_a, **_k: None,
    )
    ctx = SimpleNamespace(
        active_surface=surface,
        active_tools=[],
        run_id="r1",
        session_id="s1",
        compaction_events=[],
    )
    harness = SimpleNamespace(
        compactor=compactor,
        context_window=100,
        llm_client=SimpleNamespace(model_name="m1", context_window=100),
    )
    out = await csr_mod.proactively_compact_surface(harness, ctx, system_prompt="")
    assert isinstance(out, list)


@pytest.mark.asyncio
async def test_remediation_playbook_invalid_enum_and_plain_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _remediation_playbook.py: 382 (invalid enum ValueError fallback), 422->400 (non-list outcomes)
    from monika.domain.ports import runtime_ports as rp_ports

    bad_client = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"error_class": "NOT_A_REAL_ENUM"}),
    )
    monkeypatch.setattr(rp_ports, "resolve_native_decision_client", lambda **_k: bad_client)
    res_cls, _rc, _hint = await rp_mod.classify_tool_error_async(
        "weird_tool",
        "some ambiguous glitch",
        client=bad_client,
        settings={"typesafe": {"enabled": True}},
    )
    assert isinstance(res_cls, rp_mod.ToolErrorClass)

    # Empty dict response hits line 382 (if not isinstance(res, Mapping) or not res: return det_fallback)
    empty_client = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    monkeypatch.setattr(rp_ports, "resolve_native_decision_client", lambda **_k: empty_client)
    res_cls2, _rc2, _hint2 = await rp_mod.classify_tool_error_async(
        "weird_tool",
        "some ambiguous glitch",
        client=empty_client,
        settings={"typesafe": {"enabled": True}},
    )
    assert isinstance(res_cls2, rp_mod.ToolErrorClass)

    outcomes_tuple = (SimpleNamespace(is_error=True, content="some ambiguous glitch", name="weird_tool"),)
    harness = SimpleNamespace(
        settings={"typesafe": {"enabled": True}},
        faithfulness_client=bad_client,
        llm_client=SimpleNamespace(model="m1"),
    )
    out = await rp_mod.enrich_unknown_tool_errors_async(outcomes_tuple, harness)
    assert len(out) == 1 and "[SELF-DIAGNOSIS" in out[0].content


def test_dynamic_tool_loader_spilled_context_deadlock_breaker(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers dynamic_tool_loader.py: 293->306, 301 (skip protected candidate inside retrieve_spilled_context eviction)
    monkeypatch.setattr(dtl_mod.DynamicToolLoader, "resolve_compact_tool_cap", classmethod(lambda _c, _s, _st: 2))
    active = [
        {"function": {"name": "submit_trade"}},
        {"function": {"name": "alpha_tool"}},
    ]
    active_set = {"submit_trade", "alpha_tool"}
    lru = deque(["submit_trade", "alpha_tool"])
    cands = [{"function": {"name": "retrieve_spilled_context"}}]
    promoted = dtl_mod.DynamicToolLoader.promote_dynamic_tools_with_lru(
        SimpleNamespace(), {}, active, active_set, cands, lru
    )
    assert len(promoted) == 1
    assert "retrieve_spilled_context" in active_set


def test_path_policy_extract_error_and_non_matching_deliverable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Covers path_policy.py: 89-90 (SecurityViolationError on extract_target_paths), 126->114 (unmatched deliverable dir)
    monkeypatch.setattr(
        pp_mod.PathPolicy,
        "extract_target_paths",
        classmethod(lambda _c, _t, _a: (_ for _ in ()).throw(SecurityViolationError("blocked"))),
    )
    assert pp_mod.PathPolicy.is_scoped_deliverable_write_allowed("write_file", {}, {}) is False

    target = tmp_path / "other" / "note.md"
    target.parent.mkdir(parents=True)
    monkeypatch.setattr(pp_mod.PathPolicy, "extract_target_paths", classmethod(lambda _c, _t, _a: [str(target)]))
    monkeypatch.setenv("MONIKA_WRITE_SAFE_ROOT", str(tmp_path))
    monkeypatch.setattr(pp_mod, "assert_safe_write_path", lambda p: p)
    assert pp_mod.PathPolicy.is_scoped_deliverable_write_allowed("write_file", {}, {}) is False


@pytest.mark.asyncio
async def test_mission_service_recover_invalid_timestamp_and_naive_dt() -> None:
    # Covers mission_service.py: 249->264 (naive/unparseable timestamp), 253 (naive ISO normalized to UTC)
    m_naive = SimpleNamespace(
        mission_id="m_naive",
        updated_at="2099-01-01T00:00:00",
        created_at=None,
        budget=SimpleNamespace(max_wall_clock_hours=24),
    )
    m_bad = SimpleNamespace(
        mission_id="m_bad",
        updated_at="not-a-timestamp",
        created_at=None,
        budget=SimpleNamespace(max_wall_clock_hours=24),
    )
    store = SimpleNamespace(
        list_recoverable_missions=AsyncMock(return_value=[m_naive, m_bad]),
        update_mission_state=AsyncMock(),
    )
    svc = ms_mod.AutonomousMissionService.__new__(ms_mod.AutonomousMissionService)
    svc._store = store
    svc._running_tasks = {}
    svc._max_concurrent_missions = 5
    res = await svc.recover_interrupted_missions(auto_launch=False)
    assert len(res) == 2


def test_startup_checks_unparseable_source_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers startup_checks.py: 143-145 (SyntaxError caught and logged during role parity scan)
    from monika.core import paths as paths_mod

    src_dir = tmp_path / "src" / "monika"
    src_dir.mkdir(parents=True)
    bad_file = src_dir / "broken_role.py"
    bad_file.write_text("def broken(:\n  get_client_for_task('chat')\n", encoding="utf-8")
    monkeypatch.setattr(paths_mod, "get_repo_root", lambda: tmp_path)
    monkeypatch.setattr(paths_mod, "is_packaged_runtime", lambda: False)
    checker = sc_mod.StartupChecker.__new__(sc_mod.StartupChecker)
    checker.settings = {"llm": {"task_roles": {"chat": "m1"}}}
    out = checker._check_task_roles()
    assert isinstance(out, tuple)


def test_evt_tail_calculator_lazy_scipy_import(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers evt_tail_calculator.py: 42-44 (_get_scipy_stats lazy import when module global stats is None)
    from monika.core.native import rust_bridge

    monkeypatch.setattr(rust_bridge, "gpd_fit_mle_f64", lambda *_a, **_k: None)
    monkeypatch.setattr(evt_mod, "stats", None)
    rng = np.random.default_rng(7)
    sample = rng.standard_t(df=4, size=600) * 0.01
    prof = evt_mod.fit_gpd_tail(sample)
    assert prof.n_exceedances >= 8
