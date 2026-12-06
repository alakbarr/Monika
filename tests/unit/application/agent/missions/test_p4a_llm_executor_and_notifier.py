"""Comprehensive unit & behavioral tests for P4-A: LlmMissionWaveExecutor, Omnichannel Notifier, and fail-closed MissionRunner."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.agent.harness.unified_agent_loop import AgentExecutionResult
from monika.application.agent.missions import (
    AutonomousMissionService,
    LlmMissionWaveExecutor,
    MissionCapabilityPack,
    MissionRunner,
    WaveExecutionOutcome,
    clear_autonomous_mission_service,
    dispatch_mission_notification,
    get_autonomous_mission_service,
)
from monika.application.agent.missions.llm_wave_executor import (
    _drain_steering,
    _extract_json_envelope,
    _is_rate_limit_error,
    _parse_approval_record,
    _safe_nonneg_float,
    _safe_nonneg_int,
    _select_tools_for_archetype,
)
from monika.core.container import get_container
from monika.core.security.estop import arm_estop, disarm_estop
from monika.domain.ports.mission_store_port import (
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
)
from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
from monika.domain.ports.notifier import register_notifier_factory
from monika.domain.ports.runtime_ports import resolve_task_client_or_fallback
from monika.infrastructure.providers.base_provider import BaseLLMClient, MockBlock, MockResponse
from tests.unit.application.agent.missions.test_autonomous_mission_engine import InMemoryMissionStore


class _FakeMissionLlmClient(BaseLLMClient):
    """Fake external LLM endpoint returning scripted MockResponse turns."""

    def __init__(self, responses: Sequence[object]) -> None:
        super().__init__(model="dummy-mission-model", max_tokens=4096)
        self.provider_name = "dummy"
        self._responses = list(responses)
        self.calls: list[dict[str, object]] = []

    async def generate(self, prompt: str, system: str = "", temperature=None, max_tokens=None) -> str:
        return "ok"

    async def classify_json(self, prompt: str, system_prompt=None, schema=None, temperature=None, max_tokens=None):
        return {}

    async def run_tool_agent(self, messages: list, tools: list, system_prompt=None) -> object:
        self.calls.append({"messages": messages, "tools": tools, "system_prompt": system_prompt})
        nxt = self._responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


def _sample_mission(
    *,
    mission_id: str = "msn_p4a",
    archetype: MissionArchetype = MissionArchetype.STRATEGY_DISCOVERY,
    wave: int = 0,
    best_score: float = 0.0,
) -> MissionRecord:
    return MissionRecord(
        mission_id=mission_id,
        goal="Discover validated EURUSD setup",
        goal_hash="hash_p4a",
        archetype=archetype,
        status=MissionStatus.RUNNING,
        origin_channel="telegram",
        origin_chat_id="998877",
        current_wave=wave,
        best_score=best_score,
        budget=MissionBudgetPolicy(max_waves=5, wave_timeout_seconds=30.0),
    )


def test_p4a_helper_functions_and_tool_selection() -> None:
    assert _is_rate_limit_error("HTTP 429 resource_exhausted") is True
    assert _is_rate_limit_error(RuntimeError("normal error")) is False

    assert _safe_nonneg_float(None, 1.5) == 1.5
    assert _safe_nonneg_float(True, 1.5) == 1.5
    assert _safe_nonneg_float("-3.0", 2.0) == 2.0
    assert _safe_nonneg_float(float("inf"), 2.0) == 2.0
    assert _safe_nonneg_float("bad", 2.0) == 2.0
    assert _safe_nonneg_float("4.25", 0.0) == 4.25

    assert _safe_nonneg_int(None, 3) == 3
    assert _safe_nonneg_int(False, 3) == 3
    assert _safe_nonneg_int("bad", 3) == 3
    assert _safe_nonneg_int(-5, 3) == 0
    assert _safe_nonneg_int("7", 0) == 7

    assert _extract_json_envelope("") is None
    assert _extract_json_envelope("plain text only") is None
    assert _extract_json_envelope("not valid {json}") is None
    assert _extract_json_envelope("```json\n[1, 2]\n```") is None
    assert _extract_json_envelope("[1, 2]") is None
    assert _extract_json_envelope("{bad} middle {broken") is None
    assert _extract_json_envelope('prefix {"summary": "raw"} broken {bad') == {"summary": "raw"}
    fenced = 'Done\n```json\n{"summary": "S", "best_score": 1.2, "completed": true}\n```'
    assert _extract_json_envelope(fenced) == {"summary": "S", "best_score": 1.2, "completed": True}
    inline = 'Prelude text {"summary": "I", "completed": false}'
    assert _extract_json_envelope(inline) == {"summary": "I", "completed": False}

    m = _sample_mission()
    assert _parse_approval_record("invalid", m, None) is None
    appr = _parse_approval_record({"target_mode": "INVALID", "profile_id": "prof_1"}, m, None)
    assert appr is not None and appr.target_mode == "PAPER" and appr.profile_id == "prof_1"
    appr_live = _parse_approval_record({"target_mode": "LIVE", "approval_id": "a_live"}, m, "p_fb")
    assert appr_live is not None and appr_live.target_mode == "LIVE" and appr_live.approval_id == "a_live"

    tools_sd = _select_tools_for_archetype(MissionArchetype.STRATEGY_DISCOVERY)
    names_sd = {t["name"] for t in tools_sd}
    assert "evaluate_custom_indicator" in names_sd
    assert "create_skill" not in names_sd and "propose_action" not in names_sd
    assert len(_select_tools_for_archetype(MissionArchetype.DEEP_RESEARCH_DELIVERABLE)) >= 1
    assert len(MissionCapabilityPack.tools_for(MissionArchetype.GENERAL_AUTONOMOUS)) >= 1

    q: asyncio.Queue[str] = asyncio.Queue()
    q.put_nowait("  Focus EURUSD  ")
    q.put_nowait("   ")
    assert _drain_steering(q) == ["Focus EURUSD"]


@pytest.mark.asyncio
async def test_llm_wave_executor_success_approval_and_fail_closed_paths() -> None:
    mission = _sample_mission()
    q: asyncio.Queue[str] = asyncio.Queue()
    q.put_nowait("Filter drawdown < 8%")

    # 1. Fail-closed when no LLM client is available
    no_llm_exec = LlmMissionWaveExecutor(settings={}, client_resolver=lambda _r, _s: None)
    fail_out = await no_llm_exec(mission, "prompt", q)
    assert fail_out.failed is True and fail_out.completed is False

    # 2. Resolver exception paths: 429 triggers transient_rate_limited; non-429 fails closed
    rl_exec = LlmMissionWaveExecutor(
        settings={},
        client_resolver=lambda _r, _s: (_ for _ in ()).throw(RuntimeError("HTTP 429 quota exceeded")),
    )
    assert (await rl_exec(mission, "prompt", asyncio.Queue())).transient_rate_limited is True

    bad_exec = LlmMissionWaveExecutor(
        settings={},
        client_resolver=lambda _r, _s: (_ for _ in ()).throw(RuntimeError("config corrupted")),
    )
    assert (await bad_exec(mission, "prompt", asyncio.Queue())).failed is True

    # 3. Real UnifiedAgentLoop execution returning structured JSON approval payload
    payload = {
        "summary": "Found EURUSD momentum candidate",
        "best_score": 2.45,
        "trials_added": 4,
        "completed": True,
        "winning_profile_id": "prof_eurusd_v1",
        "deliverable_paths": ["reports/eurusd.md"],
        "approval_record": {
            "approval_id": "apr_eur_1",
            "action_type": "activate_strategy_profile",
            "target_mode": "PAPER",
        },
    }
    llm = _FakeMissionLlmClient([MockResponse(content=[MockBlock("text", f"```json\n{json.dumps(payload)}\n```")])])
    ok_exec = LlmMissionWaveExecutor(settings={"paper_trading": {"enabled": True}}, client_resolver=lambda _r, _s: llm)
    ok_out = await ok_exec(mission, "Wave prompt ctx", q)
    assert ok_out.failed is False and ok_out.completed is True
    assert ok_out.best_score == pytest.approx(2.45)
    assert ok_out.trials_added == 4
    assert ok_out.winning_profile_id == "prof_eurusd_v1"
    assert ok_out.deliverable_paths == ["reports/eurusd.md"]
    assert ok_out.approval_record is not None and ok_out.approval_record.approval_id == "apr_eur_1"
    assert "Filter drawdown < 8%" in str(llm.calls[0]["messages"])

    # 4. Plain text response without JSON stays running (completed=False)
    llm_plain = _FakeMissionLlmClient([MockResponse(content=[MockBlock("text", "Sedang mengevaluasi gelombang 1")])])
    plain_exec = LlmMissionWaveExecutor(settings={}, client_resolver=lambda _r, _s: llm_plain)
    plain_out = await plain_exec(mission, "ctx", asyncio.Queue())
    assert plain_out.failed is False and plain_out.completed is False and "Sedang mengevaluasi" in plain_out.summary

    # 5. Dict result + non-success + rate-limit error mapping from UnifiedAgentLoop
    mock_loop_cls = SimpleNamespace(
        run_agent=AsyncMock(
            side_effect=[
                {
                    "success": False,
                    "error": "429 too many requests",
                    "is_paid": False,
                    "input_tokens": 10,
                    "output_tokens": 5,
                },
                {"success": False, "error": "hard tool error", "is_paid": True, "total_cost_usd": 0.12},
                RuntimeError("429 provider exhausted"),
                RuntimeError("boom"),
                asyncio.CancelledError(),
            ]
        )
    )
    with patch("monika.application.agent.missions.llm_wave_executor.UnifiedAgentLoop", return_value=mock_loop_cls):
        assert (await ok_exec(mission, "ctx", asyncio.Queue())).transient_rate_limited is True
        hard = await ok_exec(mission, "ctx", asyncio.Queue())
        assert hard.failed is True and hard.paid_cost_usd == pytest.approx(0.12)
        assert (await ok_exec(mission, "ctx", asyncio.Queue())).transient_rate_limited is True
        assert (await ok_exec(mission, "ctx", asyncio.Queue())).failed is True
        with pytest.raises(asyncio.CancelledError):
            await ok_exec(mission, "ctx", asyncio.Queue())

    # 6. Settings resolution (container dict vs load_all_config fallback & exception) + create_llm_client fallback + AgentExecutionResult fail
    container = get_container()
    container.clear()
    try:
        container.register("settings", {"paper_trading": {"enabled": True}})
        auto_exec = LlmMissionWaveExecutor()
        assert auto_exec._load_settings()["paper_trading"]["enabled"] is True

        container.clear()
        container.register("settings", "not-a-mapping")
        with patch("monika.application.agent.missions.llm_wave_executor.load_all_config", return_value={"disk": True}):
            assert auto_exec._load_settings() == {"disk": True}

        container.clear()
        with patch(
            "monika.application.agent.missions.llm_wave_executor.load_all_config", side_effect=OSError("no cfg")
        ):
            assert auto_exec._load_settings() == {}

        llm_ok = _FakeMissionLlmClient([])
        with patch(
            "monika.application.agent.missions.llm_wave_executor.resolve_task_client_or_fallback",
            side_effect=lambda role, **_kw: llm_ok if role == "deep_research_synthesizer" else None,
        ):
            assert auto_exec._resolve_client("strategy_discovery", {}) is llm_ok

        with (
            patch(
                "monika.application.agent.missions.llm_wave_executor.resolve_task_client_or_fallback", return_value=None
            ),
            patch("monika.application.agent.missions.llm_wave_executor.create_llm_client", return_value=llm_ok),
        ):
            assert auto_exec._resolve_client("deep_research_synthesizer", {}) is llm_ok

        with (
            patch(
                "monika.application.agent.missions.llm_wave_executor.resolve_task_client_or_fallback", return_value=None
            ),
            patch(
                "monika.application.agent.missions.llm_wave_executor.create_llm_client",
                side_effect=RuntimeError("no key"),
            ),
        ):
            assert auto_exec._resolve_client("chat_deep", {}) is None

        attr_fail = AgentExecutionResult(
            success=False,
            final_text="",
            tool_calls_made=0,
            turns=1,
            steps=1,
            input_tokens=15,
            output_tokens=5,
            thinking_tokens=0,
            cached_tokens=0,
            total_cost_usd=0.0,
            context_messages=[],
            error="model failure",
            is_paid=False,
        )
        attr_rl = AgentExecutionResult(
            success=False,
            final_text="",
            tool_calls_made=0,
            turns=1,
            steps=1,
            input_tokens=5,
            output_tokens=2,
            thinking_tokens=0,
            cached_tokens=0,
            total_cost_usd=0.0,
            context_messages=[],
            error="429 rate limit",
            is_paid=False,
        )
        attr_ns = SimpleNamespace(
            success=True,
            final_text='{"summary": "NS OK", "completed": true}',
            error=None,
            total_cost_usd=0.0,
            is_paid=False,
            input_tokens=4,
            output_tokens=3,
        )
        with patch(
            "monika.application.agent.missions.llm_wave_executor.UnifiedAgentLoop",
            return_value=SimpleNamespace(run_agent=AsyncMock(side_effect=[attr_fail, attr_rl, attr_ns])),
        ):
            r_fail = await ok_exec(mission, "ctx", asyncio.Queue())
            assert r_fail.failed is True and r_fail.free_tier_tokens == 20
            r_rl = await ok_exec(mission, "ctx", asyncio.Queue())
            assert r_rl.transient_rate_limited is True and r_rl.free_tier_tokens == 7
            r_ns = await ok_exec(mission, "ctx", asyncio.Queue())
            assert r_ns.completed is True and r_ns.free_tier_tokens == 7
    finally:
        container.clear()


@pytest.mark.asyncio
async def test_omnichannel_notifier_and_runtime_port_resolution() -> None:
    mission = _sample_mission(wave=2, best_score=1.85)
    sent: list[tuple[str, str]] = []

    class _FakeNotifier:
        async def send_message(self, message: str) -> None:
            sent.append(("msg", message))

        async def send_info(self, message: str) -> None:
            sent.append(("info", message))

        async def send_warning(self, message: str) -> None:
            sent.append(("warning", message))

        async def send_critical(self, message: str) -> None:
            sent.append(("critical", message))

    ws_events: list[tuple[str, dict[str, object]]] = []

    async def _fake_ws(event_type: str, payload: dict[str, object]) -> None:
        ws_events.append((event_type, payload))

    register_notifier_factory(lambda: _FakeNotifier())
    try:
        with patch("monika.application.agent.missions.omnichannel_notifier.broadcast_live_event", side_effect=_fake_ws):
            await dispatch_mission_notification(mission, "progress", "Gelombang 2 selesai", ["out.md"])
            await dispatch_mission_notification(mission, "approval", "Butuh persetujuan HITL")
            await dispatch_mission_notification(mission, "failed", "Gagal fail-closed")

        assert any(ev == "mission_progress" and p["mission_id"] == mission.mission_id for ev, p in ws_events)
        assert any(ev == "mission_updated" and p["best_score"] == 1.85 for ev, p in ws_events)
        assert [lvl for lvl, _ in sent] == ["info", "warning", "critical"]

        # Exception resilience on both WS & NotifierPort
        class _BrokenNotifier(_FakeNotifier):
            async def send_info(self, message: str) -> None:
                raise OSError("telegram unreachable")

        register_notifier_factory(lambda: _BrokenNotifier())
        with patch(
            "monika.application.agent.missions.omnichannel_notifier.broadcast_live_event",
            side_effect=RuntimeError("ws down"),
        ):
            await dispatch_mission_notification(mission, "completed", "done")
    finally:
        register_notifier_factory(None)

    # No notifier factory + broken ops port resolution -> early return without raising
    container = get_container()
    container.clear()
    with (
        patch("monika.application.agent.missions.omnichannel_notifier.broadcast_live_event", side_effect=_fake_ws),
        patch("monika.application.bootstrap.resolve_port", side_effect=RuntimeError("ops unavailable")),
    ):
        await dispatch_mission_notification(mission, "progress", "   ")

    # Fallback resolution via AgentRuntimeOpsPort when notifier factory is None (including empty message branch)
    ops_stub = SimpleNamespace(create_notifier=lambda: _FakeNotifier())

    class _DummyOpsPort:
        pass

    sent_before = len(sent)
    with (
        patch(
            "monika.application.agent.missions.omnichannel_notifier.broadcast_live_event",
            side_effect=_fake_ws,
        ),
        patch("monika.application.bootstrap.resolve_port", return_value=ops_stub),
    ):
        await dispatch_mission_notification(mission, "progress", "", ())
    assert len(sent) == sent_before + 1
    _ = (AgentRuntimeOpsPort, resolve_task_client_or_fallback, _DummyOpsPort)

    # Port resolution path via public resolve_task_client_or_fallback
    llm_stub = _FakeMissionLlmClient(
        [MockResponse(content=[MockBlock("text", '{"summary": "Done", "completed": true}')])]
    )
    with patch(
        "monika.application.agent.missions.llm_wave_executor.resolve_task_client_or_fallback",
        side_effect=lambda role, **_kw: llm_stub if role == "strategy_discovery" else None,
    ):
        default_exec = LlmMissionWaveExecutor(settings={})
        res = await default_exec(_sample_mission(), "ctx", asyncio.Queue())
    assert res.completed is True and res.failed is False


@pytest.mark.asyncio
async def test_mission_runner_failed_wave_and_default_service_wiring() -> None:
    store = InMemoryMissionStore()
    notified: list[str] = []

    async def notify(_m: MissionRecord, ev: str, _msg: str, _att: Sequence[str]) -> None:
        notified.append(ev)

    async def boom_exec(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        raise ValueError("unhandled executor boom")

    runner = MissionRunner(store=store, wave_executor=boom_exec, is_estop_fn=lambda: False, notify_fn=notify)
    m = await store.create_mission(
        MissionRecord(
            mission_id="m_fail",
            goal="Fail test",
            goal_hash="h_fail",
            archetype=MissionArchetype.GENERAL_AUTONOMOUS,
            status=MissionStatus.QUEUED,
            origin_channel="chat",
            origin_chat_id="c1",
        )
    )
    final = await runner.run_mission(m.mission_id)
    assert final.status == MissionStatus.FAILED
    assert notified == ["failed"]
    assert store.waves[m.mission_id][0].status == "FAILED"

    # CancelledError inside wave execution propagates cleanly without being swallowed
    async def cancel_exec(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        raise asyncio.CancelledError()

    m_cancel = await store.create_mission(
        MissionRecord(
            mission_id="m_cancel_prop",
            goal="Cancel prop test",
            goal_hash="h_cancel_prop",
            archetype=MissionArchetype.GENERAL_AUTONOMOUS,
            status=MissionStatus.QUEUED,
            origin_channel="chat",
            origin_chat_id="c1",
        )
    )
    cancel_runner = MissionRunner(store=store, wave_executor=cancel_exec, is_estop_fn=lambda: False)
    with pytest.raises(asyncio.CancelledError):
        await cancel_runner.run_mission(m_cancel.mission_id)

    # Unknown package attribute fails cleanly via lazy __getattr__
    import monika.application.agent.missions as missions_pkg

    with pytest.raises(AttributeError):
        getattr(missions_pkg, "does_not_exist_attr")

    # AutonomousMissionService defaults to real is_estop_active & LlmMissionWaveExecutor
    clear_autonomous_mission_service()
    container = get_container()
    container.register("mission_store_port", store)
    arm_estop("test p4a estop")
    try:
        svc = get_autonomous_mission_service()
        m_stop, created = await svc.start_mission("Blocked by E-Stop", auto_launch=True)
        assert created is True
        await asyncio.sleep(0.05)
        stopped = await svc.get_status(m_stop.mission_id)
        assert stopped is not None and stopped.status == MissionStatus.HALTED_BY_ESTOP
    finally:
        disarm_estop()
        clear_autonomous_mission_service()
        container.clear()
