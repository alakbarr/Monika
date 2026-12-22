"""Wave 14D tests closing exact residual gaps in agent_runtime_service."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat import _interactive_prompt_blocks as ipb_mod
from monika.application.agent.harness import dynamic_tool_loader as dtl_mod
from monika.application.agent.harness import unified_agent_loop as ual_mod
from monika.application.analysis.tools import tool_executor as te_mod
from monika.application.services import agent_runtime_service as ars_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace()

    async def __aexit__(self, *_a: object) -> None:
        return None


@pytest.mark.asyncio
async def test_agent_runtime_service_intent_error_sync_router_and_pending_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 256-257 (intent prefetch error), 278 (sync route_tools_for_query fallback),
    # 388-390 (dict pending action -> _create_pending_action), 393 (dedup pending_id),
    # 395 (seen_pending_ids.add), 398 (_pending_actions[pending_id] = item), 400 (mark_pending_presented)
    container = ServiceContainer.get_instance()
    had_o = container.has("execution_order_store")
    prev_o = container.get("execution_order_store") if had_o else None
    fake_store = MagicMock(spec=ExecutionOrderStorePort)
    fake_store.open_transaction = lambda: _DummyTx()
    container.register_instance("execution_order_store", fake_store)

    monkeypatch.setattr(
        ipb_mod,
        "invoke_and_cache_intent_signals",
        AsyncMock(side_effect=RuntimeError("intent fail")),
    )
    monkeypatch.setattr(
        ipb_mod,
        "resolve_matched_skill_hints_block",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        ars_mod,
        "compile_four_block_prompt",
        lambda **_k: SimpleNamespace(
            system_prompt="sys",
            apply_to_messages=lambda msgs, task_text="": [*msgs, {"role": "user", "content": task_text}],
        ),
    )
    monkeypatch.setattr(
        dtl_mod.DynamicToolLoader,
        "ensure_deferred_dispatch_tool_if_caching",
        staticmethod(lambda tools, *_a: tools),
    )
    monkeypatch.setattr(
        te_mod,
        "ToolExecutor",
        lambda *_a, **_k: SimpleNamespace(is_admin=False),
    )

    loop_result = {
        "final_text": "Done",
        "proposed_action": {"action": "buy", "symbol": "EURUSD"},
        "input_tokens": 10,
        "output_tokens": 5,
        "cached_tokens": 0,
    }

    class _FakeLoop:
        def __init__(self, **_k: object) -> None:
            pass

        async def run_loop(self, **_k: object) -> dict[str, object]:
            return loop_result

    monkeypatch.setattr(ual_mod, "UnifiedAgentLoop", _FakeLoop)

    marked: list[str] = []
    pending_map: dict[str, object] = {}

    class _SyncRouter:
        def route_tools_for_query(self, *_a: object, **_k: object) -> list[dict[str, object]]:
            return [{"name": "get_price"}]

    item_obj = SimpleNamespace(action_id="act-1", description="BUY EURUSD")

    async def _mark_pres(pid: str) -> None:
        marked.append(pid)

    agent = SimpleNamespace(
        settings={},
        is_admin=False,
        _client_intent=object(),
        _client_intent_fallbacks=[],
        _tool_router=_SyncRouter(),
        _pending_actions=pending_map,
        _resolve_domain_intent=lambda *_a, **_k: ("trading", "chat_fast"),
        get_domain_client=lambda *_a, **_k: SimpleNamespace(model="m", provider_name="p"),
        _create_pending_action=lambda _d: item_obj,
        consume_turn_pending_actions=lambda: [SimpleNamespace(action_id="act-1", description="DUP")],
        mark_pending_presented=_mark_pres,
    )

    try:
        reply, usage = await ars_mod.AgentRuntimeFacade.run_gateway_unified_turn(
            agent=agent,
            session_id="s-1",
            user_text="check EURUSD",
            metadata={},
        )
    finally:
        if had_o and prev_o is not None:
            container.register_instance("execution_order_store", prev_o)

    assert "[Action Proposed]: BUY EURUSD" in reply
    assert reply.count("[Action Proposed]") == 1
    assert pending_map["act-1"] is item_obj
    assert marked == ["act-1"]
    assert usage["prompt_tokens"] == 10
