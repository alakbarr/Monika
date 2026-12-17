"""Phase 2C verification tests: Playwright ARIA refs & ACP cancel propagation."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.infrastructure.browser.playwright_controller import (
    PlaywrightBrowserController,
    PlaywrightUnavailableError,
)
from monika.application.services.acp_service import AcpServer


class _FakePlaywrightPage:
    def __init__(self, url: str = "https://example.com/login") -> None:
        self.url = url
        self.clicked_selectors: List[str] = []
        self.filled_calls: List[tuple[str, str]] = []
        self.evaluate_calls = 0

    async def goto(self, url: str, **_kwargs: Any) -> None:
        self.url = url

    async def title(self) -> str:
        return "Sign In"

    async def inner_text(self, selector: str) -> str:
        assert selector == "body"
        return "Welcome\nSign in\nUsername"

    async def evaluate(self, _script: str, *_args: Any) -> List[Dict[str, Any]]:
        self.evaluate_calls += 1
        return [
            {"tag": "button", "role": "button", "label": "Submit Order", "selector": "#submit-btn"},
            {"tag": "input", "role": "textbox", "label": "Username", "selector": "input[name='user']"},
        ]

    async def click(self, selector: str, **_kwargs: Any) -> None:
        self.clicked_selectors.append(selector)

    async def fill(self, selector: str, text: str, **_kwargs: Any) -> None:
        self.filled_calls.append((selector, text))


@pytest.mark.asyncio
async def test_playwright_navigate_and_snapshot_populate_and_resolve_aria_refs() -> None:
    controller = PlaywrightBrowserController()
    fake_page = _FakePlaywrightPage()
    controller._pages["sess-1"] = fake_page

    snap = await controller.navigate("sess-1", "https://example.com/login")
    assert snap.interactive_elements_count == 2
    assert len(snap.aria_refs) == 2
    assert snap.aria_refs[0]["ref"] == "e1"
    assert snap.aria_refs[1]["ref"] == "e2"

    snap2 = await controller.get_snapshot("sess-1")
    assert snap2 is not None
    assert snap2.interactive_elements_count == 2
    assert snap2.aria_refs[0]["ref"] == "e1"

    assert await controller.click("sess-1", "e1") is True
    assert await controller.click("sess-1", "@e1") is True
    assert await controller.type_text("sess-1", "e2", "alice") is True
    assert await controller.click("sess-1", "#direct-css") is True

    assert fake_page.clicked_selectors == ["#submit-btn", "#submit-btn", "#direct-css"]
    assert fake_page.filled_calls == [("input[name='user']", "alice")]

    await controller.close_session("sess-1")
    with pytest.raises(PlaywrightUnavailableError):
        await controller.click("sess-1", "e1")


@pytest.mark.asyncio
async def test_unified_agent_loop_aborts_cleanly_on_cancel_event() -> None:
    cancel_ev = threading.Event()
    llm_calls = 0
    executed_tools: List[str] = []

    class _LoopClient:
        model_name = "claude-sonnet-4-5"
        provider_name = "anthropic"

        async def generate_with_tools(self, **_kwargs: Any) -> Dict[str, Any]:
            nonlocal llm_calls
            llm_calls += 1
            return {
                "content": [
                    {
                        "type": "tool_use",
                        "id": f"call_{llm_calls}",
                        "name": "read_file",
                        "input": {"path": "README.md"},
                    }
                ],
                "stop_reason": "tool_calls",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }

    class _CancelTriggerExecutor:
        async def execute(self, tool_name: str, _args: Dict[str, Any], session: Any = None) -> str:
            executed_tools.append(tool_name)
            cancel_ev.set()
            return json.dumps({"ok": True})

    loop = UnifiedAgentLoop(
        llm_client=_LoopClient(),
        tool_executor=_CancelTriggerExecutor(),
        domain_profile="coding",
        task_role="coding_agent",
        max_tool_turns=5,
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="You are a coding assistant.",
        messages=[{"role": "user", "content": "Inspect README.md"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                },
            }
        ],
        stage_name="coding",
        cancel_event=cancel_ev,
    )

    assert llm_calls == 1
    assert executed_tools == ["read_file"]
    assert res.success is False
    assert res.termination_reason == "cancelled"
    assert "cancel" in (res.error or "").lower()


def test_acp_server_forwards_cancel_event_to_unified_loop_and_marks_cancelled() -> None:
    captured_kwargs: Dict[str, Any] = {}
    notifications: List[tuple[str, Dict[str, Any]]] = []

    class _FakeUnifiedLoop:
        llm_client = SimpleNamespace(model_name="claude-sonnet-4-5", provider_name="anthropic")
        tool_executor = MagicMock()
        settings: Dict[str, Any] = {}

        async def run_loop(self, **kwargs: Any) -> Any:
            captured_kwargs.update(kwargs)
            ev = kwargs.get("cancel_event")
            if ev is not None:
                ev.set()
            return SimpleNamespace(final_text="partial output", termination_reason="cancelled", success=False)

    server = AcpServer(unified_loop=_FakeUnifiedLoop(), settings={})
    setattr(server, "send_notification", lambda method, params: notifications.append((method, params)))

    cancel_ev = threading.Event()
    server._active_turn_locks["sess-acp-1"] = cancel_ev

    mock_compiled = SimpleNamespace(
        system_prompt="ACP prompt",
        apply_to_messages=lambda history, task_text: [{"role": "user", "content": task_text}],
    )
    with patch(
        "monika.application.analysis.prompt.prompt_compiler.compile_four_block_prompt", return_value=mock_compiled
    ):
        server._run_prompt_worker("sess-acp-1", "refactor module", cancel_ev)

    assert captured_kwargs.get("cancel_event") is cancel_ev
    assert ("turn_complete", {"session_id": "sess-acp-1", "status": "cancelled"}) in notifications
