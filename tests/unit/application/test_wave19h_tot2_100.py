"""Wave 19H tests closing clean tot=2 gaps across prompt_builder, mission_evaluator, specialist_synthesis, adapters, twitter_watch, failover, routes, telegram, repo, and hooks."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.chat import prompt_builder as pb_mod
from monika.application.agent.missions import mission_evaluator as me_mod
from monika.application.analysis.stages.per_asset import specialist_synthesis as ss_mod
from monika.application.plugins.engine import hooks as hooks_mod
from monika.infrastructure.adapters import tool_market_runtime_adapter as tmra_mod
from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch as tw_mod
from monika.infrastructure.database.repositories import agent_chat_repository as acr_mod
from monika.infrastructure.providers.capability_resolution import context_limits as cl_mod
from monika.infrastructure.providers.failover import slot_runner as sr_mod
from monika.infrastructure.providers.failover import slot_selector as sl_mod


@pytest.mark.asyncio
async def test_prompt_builder_decision_intent_error_falls_back() -> None:
    # Covers prompt_builder.py: 465-466
    comp = pb_mod.PromptBuilderComponent.__new__(pb_mod.PromptBuilderComponent)
    comp._invoke_decision_intent_classifier = AsyncMock(side_effect=RuntimeError("dm down"))
    comp._resolve_symbols_for_query = lambda _m: []
    comp._extract_symbols = lambda _m: []
    comp.settings = {}
    out = await comp._classify_query_complexity("cek saldo sekarang")
    assert out in ("simple", "medium", "complex")


@pytest.mark.asyncio
async def test_mission_evaluator_pregate_empty_mapping_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers mission_evaluator.py: 359
    ev = me_mod.MissionEvaluator()
    fake_cli = SimpleNamespace(model_name="fake-dec", classify_json=AsyncMock(return_value={}))
    monkeypatch.setattr(me_mod, "resolve_native_decision_client", lambda **_k: fake_cli)
    res = await ev._run_decision_pregate(
        mission=SimpleNamespace(
            mission_id="m1",
            goal="g",
            archetype=SimpleNamespace(value="code"),
            objective="obj",
            criteria=SimpleNamespace(contract_items=[{"id": "c1", "description": "d"}]),
        ),
        generator_summary="done",
        diff_summary="diff",
        recent_waves=[],
        deterministic_passed=True,
        settings={"harness": {"mission_evaluator_pregate_enabled": True}},
    )
    assert res is None


@pytest.mark.asyncio
async def test_specialist_synthesis_non_finite_timesfm_skew() -> None:
    # Covers specialist_synthesis.py: 223
    seen: list[object] = []

    class _FakeST:
        def __init__(self, _s) -> None:
            pass

        def create_deterministic_tree(self, **kwargs):
            seen.append(kwargs.get("timesfm_skew"))
            return {"nodes": []}

        def format_for_prompt(self, _t) -> str:
            return ""

    from monika.application.analysis import scenario_tree as st_mod

    orig_st = st_mod.ScenarioTreeEngine
    st_mod.ScenarioTreeEngine = _FakeST
    try:
        pipe = SimpleNamespace(
            settings={"scenario_tree": {"enabled": True}},
            _get_specialist_reliability_cached=AsyncMock(return_value={}),
        )
        await ss_mod.synthesize_specialist_reports(
            pipe,
            session=SimpleNamespace(),
            symbol="EURUSD",
            raw_bundle_data={
                "get_technical_indicators_H4": {"indicators": {"close": 1.1}},
                "atr": 0.01,
                "timesfm_forecast": {"is_fallback": False, "quantile_skew": 0.5},
            },
            tech_res={},
            sent_res={},
            macro_res={},
            specialist_biases={},
            specialist_trust={},
            consensus_summary={"formatted_summary": "ok"},
            extra_context_str="",
        )
    finally:
        st_mod.ScenarioTreeEngine = orig_st
    assert seen == [0.5]


@pytest.mark.asyncio
async def test_tool_market_runtime_adapter_twitter_news_no_tx(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers tool_market_runtime_adapter.py: 218-219
    from monika.infrastructure.database import db as db_mod

    class _FakeRes:
        def scalars(self):
            return SimpleNamespace(all=lambda: [])

    @asynccontextmanager
    async def _fake_get_session(*, read_only: bool = False):
        yield SimpleNamespace(execute=AsyncMock(return_value=_FakeRes()))

    monkeypatch.setattr(db_mod, "get_session", _fake_get_session)
    adp = tmra_mod.InfrastructureToolMarketRuntimeAdapter()
    rows = await adp.list_recent_twitter_news(query="btc", hours_back=6, tx=None)
    assert rows == []


def test_twitter_watch_snowflake_overflow() -> None:
    # Covers twitter_watch.py: 94-95
    assert tw_mod._snowflake_to_utc(10**30) is None


def test_context_limits_missing_providers_and_effort_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers context_limits.py: 57->67, 189->192
    assert (
        cl_mod.resolve_effective_context_window(
            "unknown-xyz-model",
            provider_name="unknownp",
            settings={"llm": {"models": {"other": {}}, "providers": "not-dict"}},
        )
        > 0
    )
    monkeypatch.setattr(
        cl_mod,
        "resolve_reasoning_config",
        lambda *_a, **_k: SimpleNamespace(supported=True, supported_efforts=("low",)),
    )
    assert cl_mod.map_effort_for_model("xhigh", model_name="custom-m", provider_name="openai") == "low"


@pytest.mark.asyncio
async def test_slot_selector_async_set_thinking_budget() -> None:
    # Covers slot_selector.py: 341
    seen: list[int] = []

    async def _set_tb(val: int) -> None:
        seen.append(val)

    fake_cli = SimpleNamespace(thinking_level="high", set_thinking_budget=_set_tb)
    wrapper = SimpleNamespace(
        factory=SimpleNamespace(_create_client_instance=lambda *_a, **_k: fake_cli),
        _slot_clients={},
        role_config={},
        task_role="trading_deep",
        thinking_level="high",
        _dynamic_thinking_budget=2048,
    )
    cli, _role, is_none = await sl_mod.create_and_configure_slot_client(wrapper, "primary", "gemini-4-helium")
    assert cli is fake_cli and is_none is False and seen == [2048]


@pytest.mark.asyncio
async def test_slot_runner_event_bus_emit_error_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers slot_runner.py: 649-650
    from monika.core.primitives import event_bus as eb_mod

    monkeypatch.setattr(sr_mod, "sync_runtime_hot_models", lambda _w: None)
    monkeypatch.setattr(sr_mod, "resolve_candidate_models", lambda _w: [])
    monkeypatch.setattr(sr_mod, "compute_per_model_timeout", lambda *_a, **_k: 5.0)
    monkeypatch.setattr(
        eb_mod,
        "get_event_bus",
        lambda: (_ for _ in ()).throw(RuntimeError("bus err")),
    )
    wrapper = SimpleNamespace(
        task_role="chat_medium",
        role_config={},
        _budget_bucket="trading",
        _maybe_restore_primary=lambda: False,
        _is_budget_paused_now=lambda *_a, **_k: False,
        _slot_cooldowns={},
        _primary_cooldown_until=0.0,
        _slot_cooldown_reasons={},
        primary="m1",
    )
    res = await sr_mod.execute_with_fallback(wrapper, "generate", "hi")
    assert res is None


@pytest.mark.asyncio
async def test_agent_chat_repository_append_message_rollback_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers agent_chat_repository.py: 599->603, 601->603
    from monika.infrastructure.database.repositories import _agent_chat_session_repo as sr_repo

    monkeypatch.setattr(
        sr_repo,
        "append_session_message_row",
        AsyncMock(side_effect=RuntimeError("db fail")),
    )
    repo = acr_mod.SqlAlchemyAgentChatRepository()
    with pytest.raises(RuntimeError, match="db fail"):
        await repo.append_session_message(
            tx=SimpleNamespace(), session_id="s1", user_id="u1", role="user", content="hi"
        )
    rolled: list[bool] = []
    with pytest.raises(RuntimeError, match="db fail"):
        await repo.append_session_message(
            tx=SimpleNamespace(rollback=lambda: rolled.append(True)),
            session_id="s1",
            user_id="u1",
            role="user",
            content="hi",
        )
    assert rolled == [True]


@pytest.mark.asyncio
async def test_hooks_execute_tool_async_registry_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers hooks.py: 344
    def _sync_handler(**kw):
        return {"ok": kw.get("v")}

    fake_reg = SimpleNamespace(
        _tools={"my_sync_tool": SimpleNamespace(handler=_sync_handler)},
        get=lambda _n: None,
    )
    monkeypatch.setattr(
        hooks_mod,
        "invoke_runtime_hook",
        lambda _name: (None, None, SimpleNamespace(get_instance=lambda: fake_reg)),
    )
    disp = hooks_mod.HookDispatcher()
    out = await disp.execute_tool("my_sync_tool", v=7)
    assert out == {"ok": 7}


@pytest.mark.asyncio
async def test_telegram_chat_agent_badrequest_reraises(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers telegram/chat_agent.py: 180
    from telegram.error import BadRequest

    from monika.core.streaming import omnichannel_streamer as os_mod
    from monika.interfaces.telegram import chat_agent as tg_ca_mod

    class _FakeStreamer:
        def __init__(self, **_k) -> None:
            self._cb = _k["send_message_fn"]

        async def feed_token(self, txt: str):
            return await self._cb(txt)

        async def finish(self):
            return ""

    async def _gen():
        yield "hello world"

    monkeypatch.setattr(os_mod, "OmnichannelStreamer", _FakeStreamer)
    msg = SimpleNamespace(reply_text=AsyncMock(side_effect=[SimpleNamespace(), BadRequest("Forbidden: bot blocked")]))
    update = SimpleNamespace(message=msg)
    handler = tg_ca_mod.TelegramChatAgent.__new__(tg_ca_mod.TelegramChatAgent)
    with pytest.raises(BadRequest, match="Forbidden: bot blocked"):
        await handler._stream_response(update, SimpleNamespace(), _gen())
