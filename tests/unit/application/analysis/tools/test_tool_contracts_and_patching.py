"""Unit tests for Phase 2.1: ToolOutcome, ObservedStateGate, CRLF patching, get_data_dir, SpillStore, and CodeSearch."""

from __future__ import annotations

from pathlib import Path
import pytest

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.fs_observation_policy import ObservedStateGate
from monika.application.agent.harness.spill_store import SpillPolicy, SpillStore
from monika.application.agent.harness.tool_scheduler import ToolOutcome, normalize_tool_outcome
from monika.application.analysis.tools.domain.code_search_tool import CodeSearchInput, handle_search_files
from monika.application.analysis.tools.file_patch_engine import FilePatchEngine, FuzzyMatcher
from monika.application.analysis.tools.unified_registry import DEVELOPER_TOOLSET, unified_tool_registry
from monika.core.paths import get_data_dir


def test_tool_outcome_normalization() -> None:
    o1 = normalize_tool_outcome("ok")
    assert o1 == ToolOutcome(output="ok", is_error=False)

    o2 = normalize_tool_outcome("[ERROR] failed")
    assert o2.is_error is True

    o3 = normalize_tool_outcome({"status": "error", "error": "boom", "truncated": True})
    assert o3.is_error is True
    assert o3.truncated is True


def test_observed_state_gate_bounded_lru_and_truncated_blocks(tmp_path: Path) -> None:
    gate = ObservedStateGate(max_sessions=2)
    f = tmp_path / "sample.py"
    f.write_text("x = 1\n", encoding="utf-8")

    # Truncated read does not unlock edits
    assert gate.record_read(f, truncated=True, session_id="s1") is None
    allowed, code, _ = gate.check_write_allowed(f, session_id="s1")
    assert allowed is False and code == "FS_UNREAD"

    # Full read unlocks s1
    assert gate.record_read(f, truncated=False, session_id="s1") is not None
    assert gate.check_write_allowed(f, session_id="s1")[0] is True

    # External edit invalidates s1 with FS_STALE
    f.write_text("x = 2\n", encoding="utf-8")
    allowed2, code2, _ = gate.check_write_allowed(f, session_id="s1")
    assert allowed2 is False and code2 == "FS_STALE"

    # LRU eviction at max_sessions=2
    assert gate.record_read(f, truncated=False, session_id="s2") is not None
    assert gate.record_read(f, truncated=False, session_id="s3") is not None
    # s1 was evicted when s3 entered
    assert gate.check_write_allowed(f, session_id="s1")[1] == "FS_UNREAD"
    gate.close_session("s2")
    assert gate.check_write_allowed(f, session_id="s2")[1] == "FS_UNREAD"


def test_crlf_safe_fuzzy_patch_and_registry_sync(tmp_path: Path) -> None:
    target = tmp_path / "crlf_mod.py"
    crlf_src = "def alpha():\r\n    return 1\r\n\r\ndef beta():\r\n    return 2\r\n"
    target.write_bytes(crlf_src.encode("utf-8"))

    span, stage = FuzzyMatcher.find_match(crlf_src, "def beta():\n    return 2")
    assert span is not None
    assert crlf_src[span[0] : span[1]] == "def beta():\r\n    return 2"

    engine = FilePatchEngine()
    ok, _ = engine.read_file(str(target))
    assert ok is True

    patch_text = (
        f"*** Update File: {target} ***\n"
        "<<<<<<< SEARCH\n"
        "def beta():\n"
        "    return 2\n"
        "=======\n"
        "def beta():\n"
        "    return 42\n"
        ">>>>>>> REPLACE\n"
    )
    ok_p, msg, _ = engine.apply_multi_patch(patch_text)
    assert ok_p is True, msg
    raw_after = target.read_bytes()
    assert b"\r\n" in raw_after
    assert b"return 42\r\n" in raw_after
    assert b"def alpha():\r\n    return 1\r\n" in raw_after

    assert unified_tool_registry.get_tool("apply_file_patch") is not None
    for tool_name in ("search_files", "lsp_query", "apply_file_patch", "present_deliverables"):
        assert tool_name in DEVELOPER_TOOLSET
        assert tool_name in ChatToolRouter.CODING_TOOL_NAMES


def test_get_data_dir_and_spill_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = tmp_path / "hermetic_data"
    monkeypatch.setenv("MONIKA_DATA_DIR", str(custom))
    assert get_data_dir() == custom.resolve()

    store = SpillStore(root_dir=custom / "spill")
    policy = SpillPolicy(store=store, max_inline_tokens=50)
    secret_payload = ("api_key=sk-secret1234567890abcdef " * 40).strip()
    inline_text, ref = policy.apply("sess-spill", "terminal", secret_payload)
    assert ref is not None
    assert "sk-secret1234567890abcdef" not in inline_text
    assert "sk-secret1234567890abcdef" not in Path(ref.locator).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_code_search_python_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "demo.py"
    f.write_text("def unique_phase2_needle():\n    return 7\n", encoding="utf-8")

    import shutil

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    out = await handle_search_files(CodeSearchInput(pattern="unique_phase2_needle", path=str(tmp_path)))
    assert "unique_phase2_needle" in out
    assert "demo.py:1" in out
