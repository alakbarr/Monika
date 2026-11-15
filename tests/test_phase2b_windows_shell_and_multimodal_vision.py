"""Phase 2B tests: Windows shell builtin execution and un-truncated multimodal vision routing."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.agent.turn_tool_round import ToolCallSpec, TurnToolRoundCoordinator
from monika.infrastructure.sandboxes.local_backend import LocalTerminalBackend


class _VisionLoopClient:
    def __init__(self) -> None:
        self.captured_messages: List[List[Dict[str, Any]]] = []
        self._turn = 0

    async def generate_with_tools(
        self,
        *,
        messages: List[Dict[str, Any]],
        system_prompt: Any = None,
        tools: Any = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        self.captured_messages.append(list(messages))
        self._turn += 1
        if self._turn == 1:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_vis_1",
                        "type": "function",
                        "function": {
                            "name": "chart_vision_analyze",
                            "arguments": {"image_path_or_base64": "chart.png", "symbol": "EURUSD"},
                        },
                    }
                ],
            }
        return {"content": "Observed H4 bullish displacement clearly in chart.", "tool_calls": []}


def test_local_backend_executes_windows_shell_builtins(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows builtin resolution test runs on win32")
    backend = LocalTerminalBackend(default_cwd=str(tmp_path))
    stdout_echo, stderr_echo, rc_echo = backend.execute("echo phase2b_builtin_ok", cwd=str(tmp_path))
    assert rc_echo == 0, stderr_echo
    assert "phase2b_builtin_ok" in stdout_echo

    _stdout_dir, stderr_dir, rc_dir = backend.execute("dir", cwd=str(tmp_path))
    assert rc_dir == 0, stderr_dir


@pytest.mark.asyncio
async def test_unified_agent_loop_preserves_untruncated_image_blocks_from_tool_results() -> None:
    from monika.application.agent.harness.tool_scheduler import extract_media_blocks_from_tool_result

    raw_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x01\x02\x03\x04" * 4000)
    b64_payload = base64.b64encode(raw_bytes).decode("ascii")
    assert len(b64_payload) > 16000

    payload = {
        "success": True,
        "symbol": "EURUSD",
        "timeframe": "H4",
        "image_data_uri": f"data:image/png;base64,{b64_payload}",
        "content_blocks": [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": b64_payload},
            },
            {"type": "text", "text": "Chart image ready for visual inference."},
        ],
        "status": "ready_for_multimodal_llm",
    }

    cleaned, media_blocks = extract_media_blocks_from_tool_result(payload, tool_name="chart_vision_analyze")
    assert len(media_blocks) == 1
    assert media_blocks[0]["type"] == "image"
    assert media_blocks[0]["source"]["data"] == b64_payload
    assert b64_payload[:64] not in json.dumps(cleaned)

    class _Exec:
        def get_tool_schema(self, name: str) -> Dict[str, Any]:
            return {
                "type": "function",
                "function": {
                    "name": name,
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "image_path_or_base64": {"type": "string"},
                            "symbol": {"type": "string"},
                        },
                    },
                },
            }

        async def execute(self, name: str, arguments: Dict[str, Any], session: Any = None) -> Dict[str, Any]:
            return dict(payload)

    client = _VisionLoopClient()
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=_Exec(),
        domain_profile="trading",
        task_role="technical_analyst",
        max_tool_turns=4,
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="System",
        messages=[{"role": "user", "content": "Inspect the EURUSD chart image."}],
        tools=[],
        stage_name="general",
    )
    assert res.success is True
    assert len(client.captured_messages) >= 2

    turn2_msgs = client.captured_messages[1]
    tool_msgs = [m for m in turn2_msgs if m.get("role") == "tool"]
    assert tool_msgs
    assert b64_payload[:64] not in str(tool_msgs[-1]["content"])

    vision_user_msgs = [
        m
        for m in turn2_msgs
        if m.get("role") == "user"
        and isinstance(m.get("content"), list)
        and any(isinstance(b, dict) and b.get("type") == "image" for b in m["content"])
    ]
    assert vision_user_msgs, "Expected native multimodal user message with attached image blocks"
    img_blocks = [b for b in vision_user_msgs[-1]["content"] if isinstance(b, dict) and b.get("type") == "image"]
    assert img_blocks[0]["source"]["data"] == b64_payload


@pytest.mark.asyncio
async def test_turn_tool_round_preserves_media_blocks_for_screenshot_file(tmp_path: Path) -> None:
    png_file = tmp_path / "screen.png"
    png_bytes = b"\x89PNG\r\n\x1a\n" + (b"\xaa\xbb" * 100)
    png_file.write_bytes(png_bytes)

    async def _exec(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": "success", "file_path": str(png_file), "message": "Screenshot captured"}

    coord = TurnToolRoundCoordinator()
    verdict = await coord.execute_tool_round(
        raw_tool_calls=[ToolCallSpec(id="tc_1", name="capture_terminal_screenshot", arguments={})],
        tool_executor_fn=_exec,
    )
    assert len(verdict.tool_results) == 1
    tr = verdict.tool_results[0]
    assert tr["media_blocks"][0]["type"] == "image"
    assert tr["media_blocks"][0]["source"]["data"] == base64.b64encode(png_bytes).decode("ascii")
