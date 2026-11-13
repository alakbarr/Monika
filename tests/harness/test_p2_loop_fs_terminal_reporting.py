"""Phase P2 verification tests: Unified Loop cutover, KV-cache invariants, FS/Terminal/Reporting."""

from __future__ import annotations

import builtins
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as AgentHarness
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prompt.prompt_assembler import build_stage2_agentic_prompt
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.analysis.tools.file_patch_engine import (
    FilePatchEngine,
    check_file_observation,
    record_file_observation,
)
from monika.core.telemetry.reporting import MissingDependencyError
from monika.core.telemetry.reporting.docx_report_generator import DocxReportGenerator
from monika.core.telemetry.reporting.pdf_report_generator import PDFReportGenerator
from monika.core.telemetry.reporting.pptx_deck_generator import PptxDeckGenerator
from monika.infrastructure.sandboxes.pty_query_responder import PtyQueryResponder


def test_session_surface_prefix_hash_and_deepcopy() -> None:
    surface = SessionSurface()
    surface.append_event("system/message", {"role": "system", "content": "CONSTITUTION"})
    surface.append_event("user/message", {"role": "user", "content": "Hello"})

    h1 = surface.prefix_hash
    h2 = surface.prefix_hash
    assert h1 == h2 and len(h1) == 64

    derived = surface.derive_messages(include_system=True)
    derived[1]["content"] = "MUTATED_BY_CALLER"
    assert surface.derive_messages(include_system=True)[1]["content"] == "Hello"

    surface.append_event("assistant/message", {"role": "assistant", "content": "Hi"})
    assert surface.prefix_hash != h1


def test_stage2_prompt_kv_cache_invariant_across_symbols() -> None:
    sys_eur, usr_eur = build_stage2_agentic_prompt(symbol="EURUSD", cot_code="099741", effective_threshold=7)
    sys_gbp, usr_gbp = build_stage2_agentic_prompt(symbol="GBPUSD", cot_code="096742", effective_threshold=8)
    assert sys_eur == sys_gbp
    assert "EURUSD" in usr_eur and "GBPUSD" in usr_gbp


@pytest.mark.asyncio
async def test_unified_loop_anti_slop_retry_and_harness_cutover() -> None:
    class _FakeResponse:
        def __init__(self, text: str) -> None:
            self.content = text
            self.tool_calls = []
            self.stop_reason = "end_turn"
            self.usage = {"input_tokens": 100, "output_tokens": 50}

    class _FakeLLM:
        model_name = "gemini-2.5-flash"

        def __init__(self) -> None:
            self.calls = 0

        async def run_tool_agent(self, messages, tools, system_prompt):
            self.calls += 1
            if self.calls == 1:
                return _FakeResponse("As an AI language model, it is important to note that I cannot TODO")
            return _FakeResponse("EURUSD H4 ATR=0.0085, Close=1.0850, SL=1.0765, R:R=1.80.")

    llm = _FakeLLM()
    loop = UnifiedAgentLoop(llm_client=llm, domain_profile="trading")
    res = await loop.run_loop(
        session=None,
        system_prompt="SYS",
        messages=[{"role": "user", "content": "Analyze EURUSD"}],
        tools=[],
        max_turns=3,
        stage_name="per_asset_EURUSD",
    )
    assert res.success is True
    assert llm.calls == 2
    assert "1.0850" in res.final_text

    # AgentHarness cutover behind harness.unified_loop_enabled
    llm2 = _FakeLLM()
    llm2.calls = 1
    harness = AgentHarness(llm_client=llm2, settings={"harness": {"unified_loop_enabled": True}})
    out = await harness.run_agent_from_messages(
        session=None,
        system_prompt="SYS",
        messages=[{"role": "user", "content": "Analyze EURUSD"}],
        tools=[],
        stage_name="per_asset_EURUSD",
    )
    assert "1.0850" in out["final_text"]
    assert "turns" in out


def test_file_patch_observed_state_truncated_crlf_and_rollback(tmp_path: Path) -> None:
    target = tmp_path / "crlf_sample.py"
    target.write_bytes(b"def foo():\r\n    return 1\r\n")

    record_file_observation(str(target), truncated=True)
    ok_trunc, reason = check_file_observation(str(target), require_prior_read=True)
    assert ok_trunc is False
    assert "partially/truncatedly" in (reason or "")

    engine = FilePatchEngine()
    engine.guard.record_read(str(target))
    patch_text = (
        f"*** Update File: {target} ***\n"
        "<<<<<<< SEARCH\n"
        "def foo():\n"
        "    return 1\n"
        "=======\n"
        "def foo():\n"
        "    return 42\n"
        ">>>>>>> REPLACE\n"
    )
    ok, msg, _ = engine.apply_multi_patch(patch_text)
    assert ok is True, msg
    raw_after = target.read_bytes()
    assert b"\r\n" in raw_after
    assert b"return 42\r\n" in raw_after

    # Verify rollback on Phase 2 failure
    second = tmp_path / "second.py"
    second.write_bytes(b"x = 1\n")
    engine.guard.record_read(str(second))
    patch_rollback = (
        f"*** Update File: {target} ***\n"
        "<<<<<<< SEARCH\n"
        "return 42\n"
        "=======\n"
        "return 99\n"
        ">>>>>>> REPLACE\n"
        f"*** Update File: {second} ***\n"
        "<<<<<<< SEARCH\n"
        "x = 1\n"
        "=======\n"
        "x = 2\n"
        ">>>>>>> REPLACE\n"
    )
    real_replace = os.replace
    call_count = {"n": 0}

    def failing_replace(src: str, dst: str) -> None:
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise OSError("Simulated disk failure on second file")
        real_replace(src, dst)

    with patch("os.replace", side_effect=failing_replace):
        ok_rb, msg_rb, _ = engine.apply_multi_patch(patch_rollback)
    assert ok_rb is False
    assert "rolled back" in msg_rb
    assert target.read_bytes() == raw_after
    assert second.read_bytes() == b"x = 1\n"


def test_reporting_generators_raise_missing_dependency_error(tmp_path: Path) -> None:
    real_import = builtins.__import__

    def _block_docx_pptx(name, *args, **kwargs):
        if name.startswith("docx") or name.startswith("pptx"):
            raise ImportError(f"blocked {name}")
        return real_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=_block_docx_pptx):
        with pytest.raises(MissingDependencyError):
            DocxReportGenerator(output_dir=str(tmp_path)).generate_report(metrics={})
        with pytest.raises(MissingDependencyError):
            PptxDeckGenerator(output_dir=str(tmp_path)).generate_pitch_deck(metrics={})

    with patch("monika.core.telemetry.reporting.pdf_report_generator.HAS_REPORTLAB", False):
        with pytest.raises(MissingDependencyError):
            PDFReportGenerator(output_dir=str(tmp_path)).generate_performance_pdf(metrics={})


def test_pty_query_responder_and_no_silent_executor_aliases() -> None:
    assert PtyQueryResponder.scan_and_reply("\x1b[6n") == "\x1b[1;1R"
    assert "delegate_task" not in ToolExecutor.TOOL_ALIASES
    assert "execute_code" not in ToolExecutor.TOOL_ALIASES
