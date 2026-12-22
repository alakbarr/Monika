"""Wave 18B tests closing exact tot=1 gaps in macro_council_schemas, clarify_tool, llm_wave_executor, decision_tool_router, and library."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.missions import llm_wave_executor as lwe_mod
from monika.application.agent.routing import decision_tool_router as dtr_mod
from monika.application.analysis.prompt import macro_council_schemas as mcs_mod
from monika.application.analysis.recursive_harness import library as lib_mod
from monika.application.analysis.tools.domain import clarify_tool as ct_mod
from monika.application.analysis.tools.handlers import interactive_question as iq_mod
from monika.domain.ports import runtime_ports as rp_mod


def test_macro_council_schemas_skip_symbol_fields() -> None:
    # Covers macro_council_schemas.py: 244->252 (check_symbol_fields=False)
    ok, _h, _d, reason = mcs_mod.validate_zero_hallucination_payload(
        {"allowed_tw_tags": [], "allowed_rk_tags": [], "macro_tailwind_score": 0, "macro_risk_score": 0},
        {"cited_tw_tags": [], "cited_rk_tags": [], "macro_tailwind_score": 0, "macro_risk_score": 0},
        check_symbol_fields=False,
    )
    assert ok is True and reason == "ok"


@pytest.mark.asyncio
async def test_clarify_tool_options_already_recommended(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers clarify_tool.py: 63->66 (options already contain '(recommended)')
    monkeypatch.setattr(iq_mod, "handle_ask_question", AsyncMock(return_value="ok"))
    params = SimpleNamespace(default_choice=None, options=["A", "(Recommended) B"], question="Pick?", urgency="normal")
    res = await ct_mod.handle_clarify_with_user(params, {})
    assert isinstance(res, str)


@pytest.mark.asyncio
async def test_llm_wave_executor_valid_verdict_low_probs(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers llm_wave_executor.py: 312->314 (verdict already valid with low p_halt/p_stall)
    from monika.domain.ports.mission_store_port import MissionArchetype

    arch = next(iter(MissionArchetype))
    halt_key, stall_key = lwe_mod._MISSION_WAVE_QUESTION_KEYS.get(arch, lwe_mod._DEFAULT_MISSION_WAVE_KEYS)
    fake_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {halt_key: 0.1, stall_key: 0.1},
                "wave_verdict": "continue_promising",
            }
        ),
    )
    monkeypatch.setattr(lwe_mod, "resolve_native_decision_client", lambda **_k: fake_cli)
    mission = SimpleNamespace(
        mission_id="m1",
        archetype=arch,
        current_wave=1,
        best_score=0.5,
        goal="test",
        goal_contract="",
        criteria=SimpleNamespace(requirements=[]),
        budget=SimpleNamespace(max_waves=5),
    )
    outcome = SimpleNamespace(
        transient_rate_limited=False,
        failed=False,
        best_score=0.6,
        trials_added=1,
        completed=False,
        summary="Progressing cleanly",
        error="",
        elapsed_seconds=1.0,
        tools_used=[],
        evidence=[],
    )
    out = await lwe_mod.audit_mission_wave_with_decision_model(mission, outcome, client=fake_cli)
    assert out is not None and out["wave_verdict"] == "continue_promising"


@pytest.mark.asyncio
async def test_decision_tool_router_propagates_cancelled_error() -> None:
    # Covers decision_tool_router.py: 339 (except asyncio.CancelledError: raise)
    fake_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(side_effect=asyncio.CancelledError()),
    )
    with pytest.raises(asyncio.CancelledError):
        await dtr_mod.invoke_stage2_rerank(
            "check eur",
            [
                {"name": "get_price", "description": "price"},
                {"name": "get_news", "description": "news"},
            ],
            decision_clients=[fake_cli],
            target_cap=1,
        )


@pytest.mark.asyncio
async def test_recursive_harness_library_uses_default_session_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers library.py: 127 (get_read_session_scope fallback when _session_factory is None)
    @asynccontextmanager
    async def _fake_scope():
        yield "fake_sess"

    monkeypatch.setattr(rp_mod, "get_read_session_scope", _fake_scope)
    lib = lib_mod.DomainExperienceLibrary.__new__(lib_mod.DomainExperienceLibrary)
    lib._session_factory = None
    async with lib._db_session(write=False) as s:
        assert s == "fake_sess"
