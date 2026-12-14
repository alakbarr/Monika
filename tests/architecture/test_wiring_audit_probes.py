"""Wave 5 tests: non-stub WIRING_CHECKS audit probes and CLI --include-wiring gate."""

from __future__ import annotations

import json

import pytest

from monika.application.evals.harness_audit import (
    CHECKS,
    WIRING_CHECKS,
    run_full_harness_audit,
    run_wiring_audit,
)
from monika.interfaces.cli.harness_audit import main as cli_main


@pytest.mark.asyncio
async def test_wiring_audit_probes_all_pass_deterministically() -> None:
    """All extended non-stub Wave 1-5 & Phase 5 wiring probes execute and pass cleanly."""
    assert len(CHECKS) == 18
    assert len(WIRING_CHECKS) == 18

    report = await run_wiring_audit()
    assert len(report.checks) == 18
    assert report.failed == 0, [c.detail for c in report.checks if not c.passed]
    assert report.all_passed is True

    full_report = await run_full_harness_audit()
    assert len(full_report.checks) == 36
    assert full_report.failed == 0
    assert full_report.passed == 36


def test_harness_audit_cli_include_wiring_strict(capsys: pytest.CaptureFixture[str]) -> None:
    """CLI --strict --include-wiring executes all 36 checks and exits 0."""
    exit_code = cli_main(["--json", "--strict", "--include-wiring"])
    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["summary"]["total"] == 36
    assert payload["summary"]["passed"] == 36
    assert payload["summary"]["failed"] == 0


@pytest.mark.asyncio
async def test_native_stream_precedence_and_history_preservation() -> None:
    """Clients with both run_tool_agent and generate_content_stream prefer native streaming and keep history."""
    from typing import Any, AsyncGenerator
    from unittest.mock import AsyncMock

    from monika.application.agent.chat.coordinator import ChatAgent

    class _DualMethodClient:
        model = "dual-stream-model"
        provider = "gemini"

        def __init__(self) -> None:
            self.captured_history: list[dict[str, Any]] | None = None
            self.run_tool_calls = 0

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            self.run_tool_calls += 1
            return {"content": "wrong-non-stream", "tool_calls": []}

        async def generate_content_stream(
            self,
            *,
            system_prompt: str = "",
            user_message: str = "",
            conversation_history: list[dict[str, Any]] | None = None,
            **kwargs: Any,
        ) -> AsyncGenerator[str, None]:
            self.captured_history = conversation_history
            for part in ("Stream ", "OK"):
                yield part

    agent = ChatAgent(settings={}, user_id="stream_reg_user", is_admin=True, interface="cli")
    dual = _DualMethodClient()
    agent._client_lite = dual
    prior = [{"role": "user", "content": "Prior question"}]

    out_chunks: list[str] = []
    async for ch in agent._run_tier_lite_stream("System", prior, "Follow-up"):
        out_chunks.append(ch)

    assert "".join(out_chunks) == "Stream OK"
    assert dual.run_tool_calls == 0
    assert dual.captured_history == prior

    setattr(dual, "generate_content_stream", None)
    agent._run_tier_lite = AsyncMock(return_value={"reply": "Fallback OK"})
    fb_chunks: list[str] = []
    async for ch in agent._run_tier_lite_stream("System", [], "Follow-up"):
        fb_chunks.append(ch)
    assert "".join(fb_chunks) == "Fallback OK"
