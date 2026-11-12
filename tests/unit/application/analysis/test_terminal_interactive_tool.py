# ==============================================================================
# File: tests/unit/application/analysis/test_terminal_interactive_tool.py
# ==============================================================================

import json
import pytest

from monika.application.analysis.tools.domain.terminal_interactive_tool import (
    TerminalInteractiveCloseInput,
    TerminalInteractiveOpenInput,
    TerminalInteractiveReadInput,
    TerminalInteractiveSendInput,
    TerminalInteractiveSignalInput,
    handle_terminal_interactive_close,
    handle_terminal_interactive_open,
    handle_terminal_interactive_read,
    handle_terminal_interactive_send,
    handle_terminal_interactive_signal,
    strip_ansi,
)
from monika.application.analysis.tools.unified_registry import unified_tool_registry


def test_strip_ansi_utility():
    colored = "\x1b[31;1mERROR:\x1b[0m File not found\r\n"
    clean = strip_ansi(colored)
    assert clean == "ERROR: File not found\r\n"
    assert "\x1b" not in clean


@pytest.mark.asyncio
async def test_terminal_interactive_tools_registered():
    expected_tools = [
        "terminal_interactive_open",
        "terminal_interactive_send",
        "terminal_interactive_read",
        "terminal_interactive_signal",
        "terminal_interactive_close",
    ]
    for t_name in expected_tools:
        tool = unified_tool_registry.get_tool(t_name)
        assert tool is not None, f"Tool '{t_name}' not registered in unified_tool_registry"


@pytest.mark.asyncio
async def test_terminal_interactive_lifecycle():
    # 1. Open session
    open_res_raw = await handle_terminal_interactive_open(
        TerminalInteractiveOpenInput(session_id="test-pty-unit-01", cols=80, rows=24)
    )
    open_data = json.loads(open_res_raw)
    assert open_data["status"] == "ok"
    assert open_data["session_id"] == "test-pty-unit-01"

    # 2. Send input
    send_res_raw = await handle_terminal_interactive_send(
        TerminalInteractiveSendInput(
            session_id="test-pty-unit-01",
            input_text="echo 'MONIKA_PTY_READY'",
            submit=True,
        )
    )
    send_data = json.loads(send_res_raw)
    assert send_data["status"] == "ok"
    assert send_data["bytes_sent"] > 0

    # 3. Read output
    read_res_raw = await handle_terminal_interactive_read(
        TerminalInteractiveReadInput(
            session_id="test-pty-unit-01",
            drain=False,
            max_lines=50,
            strip_ansi_codes=True,
        )
    )
    read_data = json.loads(read_res_raw)
    assert read_data["status"] == "ok"
    assert isinstance(read_data["output"], str)

    # 4. Signal test (SIGINT)
    sig_res_raw = await handle_terminal_interactive_signal(
        TerminalInteractiveSignalInput(
            session_id="test-pty-unit-01",
            signal="SIGINT",
        )
    )
    sig_data = json.loads(sig_res_raw)
    assert sig_data["status"] == "ok"
    assert sig_data["signal"] == "SIGINT"

    # 5. Close session
    close_res_raw = await handle_terminal_interactive_close(
        TerminalInteractiveCloseInput(session_id="test-pty-unit-01")
    )
    close_data = json.loads(close_res_raw)
    assert close_data["status"] == "ok"
    assert close_data["closed"] is True

    # 6. Verify subsequent operations on closed session fail gracefully
    read_after_close = await handle_terminal_interactive_read(
        TerminalInteractiveReadInput(session_id="test-pty-unit-01")
    )
    assert json.loads(read_after_close)["status"] == "error"
