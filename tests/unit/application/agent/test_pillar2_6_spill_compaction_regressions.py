"""Regression tests for Pillars 2 and 6: lossless spill-first pruning, proactive compaction, and SessionSurface sync."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat.history import HistoryComponent
from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
from monika.application.agent.harness.context_compressor import ContextCompressor
from monika.application.agent.harness.general_tool_pruner import GeneralToolPruner
from collections import deque

from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.harness.tool_scheduler import ToolCallOutcome
from monika.application.analysis.tools.tool_result_storage import ToolResultStorage
from monika.infrastructure.llm.compaction.pruning import micro_prune_output
from monika.infrastructure.llm.compaction.spill import spill_tool_output
from monika.infrastructure.llm.compaction.summary import run_emergency_compact
from monika.application.agent.chat.tiers import TIER_LITE_TOOL_NAMES, TIER_MEDIUM_TOOL_NAMES
from monika.infrastructure.llm.tool_condenser import ToolObservationCondenser


def test_tool_result_storage_and_spill_tool_output_canonical_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ToolResultStorage and spill_tool_output emit consistent retrieval metadata and preserve 100% payload."""
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr("monika.infrastructure.llm.compaction.spill.get_data_dir", lambda: tmp_path)

    storage = ToolResultStorage(storage_dir=tmp_path / "tool_results", threshold_bytes=200)
    trades = [{"ticket": 1000 + i, "symbol": "JP225", "pnl": float(i - 5)} for i in range(40)]
    raw_dict = {"status": "success", "total_count": 40, "trades": trades}

    summary_payload, did_spill = storage.maybe_persist("get_trade_history", {"limit": 50}, raw_dict)
    assert did_spill is True
    assert summary_payload["status"] == "spilled_to_disk"
    assert summary_payload["_spill_status"] == "truncated"
    assert summary_payload["total_items"] == 40
    assert summary_payload["omitted_items"] == 37
    assert "retrieve_spilled_context" in summary_payload["notice"]
    assert Path(summary_payload["file_path"]).exists()
    persisted = json.loads(Path(summary_payload["file_path"]).read_text(encoding="utf-8"))
    assert len(persisted["trades"]) == 40

    # Re-entering already-spilled receipt is idempotent
    same_payload, did_respy = storage.maybe_persist("get_trade_history", {}, summary_payload)
    assert did_respy is False
    assert same_payload is summary_payload

    # Direct spill_tool_output parity check
    raw_str = json.dumps(raw_dict)
    spilled_str = spill_tool_output(
        raw_str, tool_name="get_trade_history", threshold_chars=200, spill_dir=str(tmp_path / "tool_spill")
    )
    spilled_obj = json.loads(spilled_str)
    assert spilled_obj["status"] == "spilled_to_disk"
    assert spilled_obj["_spill_status"] == "truncated"
    assert spilled_obj["blob_id"]
    assert Path(spilled_obj["blob_id"]).exists()
    disk_data = json.loads(Path(spilled_obj["blob_id"]).read_text(encoding="utf-8"))
    assert len(disk_data["trades"]) == 40


def test_micro_prune_output_persists_lossless_raw_before_condensing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify large trade histories spill raw 100% un-pruned JSON before structural pruning."""
    monkeypatch.setattr("monika.infrastructure.llm.compaction.spill.get_data_dir", lambda: tmp_path)

    raw_history = {
        "status": "success",
        "total_count": 19,
        "trades": [
            {
                "ticket": 5030300 + i,
                "symbol": "JP225" if i % 2 == 0 else "US500",
                "entry_price": 61123.0 + i,
                "exit_price": 61554.35 + i,
                "pnl": 420.5 + i,
                "rationale": "Detailed institutional macro & quant commentary " * 12,
            }
            for i in range(19)
        ],
    }
    raw_text = json.dumps(raw_history)
    assert len(raw_text) > 5000

    pruned = micro_prune_output(raw_text, tool_name="get_trade_history")
    parsed = json.loads(pruned)

    # Full 19 trades must NOT be dropped silently without disk spill recovery pointer
    spill_files = list((tmp_path / "tool_spill").glob("get_trade_history_*.json"))
    assert len(spill_files) == 1
    disk_raw = json.loads(spill_files[0].read_text(encoding="utf-8"))
    assert len(disk_raw["trades"]) == 19

    # Multi-record get_open_positions envelope keeps all envelope keys (not stripped like single order receipt)
    envelope = json.dumps(
        {"status": "success", "count": 1, "positions": [{"ticket": 123, "symbol": "JP225", "profit": 0.0}]}
    )
    assert json.loads(micro_prune_output(envelope, tool_name="get_open_positions"))["count"] == 1
    assert "positions" in json.loads(micro_prune_output(envelope, tool_name="get_open_positions"))


def test_general_tool_pruner_discloses_omitted_dict_arrays_and_limits() -> None:
    """Verify GeneralToolPruner never drops nested list elements without explicit omission notices."""
    payload = {
        "status": "success",
        "rows": [{"idx": i, "note": "x" * 90} for i in range(30)],
        "extra": "y" * 500,
    }
    pruned_str = GeneralToolPruner.prune_json(payload, max_chars=1800, tool_name="get_trade_history")
    parsed = json.loads(pruned_str)
    assert "_pruned_notice" in parsed
    assert "30" in parsed["_pruned_notice"]


def test_tool_outcome_processor_preserves_spill_receipt_intact(tmp_path: Path) -> None:
    """Verify ToolOutcomeProcessor.process_and_append_tool_outcomes does not mid-slice JSON spill receipts."""
    spill_receipt = {
        "status": "spilled_to_disk",
        "_spill_status": "truncated",
        "tool_name": "get_trade_history",
        "blob_id": str(tmp_path / "spill.json"),
        "preview": "x" * 1200,
        "notice": "Call retrieve_spilled_context",
    }
    harness = SimpleNamespace(
        stall_guard=SimpleNamespace(record_call=lambda *a, **kw: None),
        general_tool_pruner=GeneralToolPruner(),
        settings={"structured_tool_max_chars": 24000, "general_tool_max_chars": 500},
    )
    surface = SessionSurface()
    outcome = ToolCallOutcome(
        call_id="call_1",
        name="get_trade_history",
        content=json.dumps(spill_receipt),
        is_error=False,
    )
    ToolOutcomeProcessor.process_and_append_tool_outcomes(
        harness,
        outcomes=[outcome],
        active_surface=surface,
        active_tools=[{"name": "get_trade_history"}, {"name": "retrieve_spilled_context"}],
        active_tool_name_set={"get_trade_history", "retrieve_spilled_context"},
        dynamic_tool_schemas={},
        dynamic_promoted_lru=deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={},
        max_tool_result_chars=500,
        tool_calls_made=0,
        escalation_steps=0,
    )
    tool_events = [m["content"] for m in surface.derive_messages() if m.get("role") == "tool"]
    assert len(tool_events) == 1
    parsed = json.loads(tool_events[0])
    assert parsed["status"] == "spilled_to_disk"
    assert parsed["blob_id"] == spill_receipt["blob_id"]


@pytest.mark.asyncio
async def test_tool_observation_condenser_spills_to_disk_when_session_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ToolObservationCondenser creates disk spill pointer when session=None."""
    monkeypatch.setattr("monika.infrastructure.llm.compaction.spill.get_data_dir", lambda: tmp_path)
    condenser = ToolObservationCondenser(settings={"context_compaction": {"tool_condense_threshold_tokens": 500}})
    large_prose = "Institutional analysis line with detailed price breakdown. " * 600
    condensed = await condenser.condense_observation(
        tool_name="analyze_report",
        tool_output=large_prose,
        session=None,
    )
    assert "Full raw output preserved at" in condensed or len(condensed) < len(large_prose)
    spill_files = list((tmp_path / "tool_spill").glob("analyze_report_*.json"))
    assert len(spill_files) == 1
    assert spill_files[0].read_text(encoding="utf-8") == large_prose


def test_retrieve_spilled_context_present_in_tier_lite_and_medium_tools() -> None:
    """Verify retrieve_spilled_context is always available in TIER_LITE_TOOL_NAMES and TIER_MEDIUM_TOOL_NAMES."""
    assert "retrieve_spilled_context" in TIER_LITE_TOOL_NAMES
    assert "retrieve_spilled_context" in TIER_MEDIUM_TOOL_NAMES


def test_session_surface_replace_non_system_messages_and_proactive_compaction() -> None:
    """Verify SessionSurface syncs compacted non-system history cleanly while preserving system node 0."""
    surface = SessionSurface()
    surface.append_event("system/message", {"role": "system", "content": "SYS"})
    for idx in range(6):
        surface.append_event("user/message", {"role": "user", "content": f"Question {idx}: " + ("a" * 300)})
        surface.append_event("assistant/message", {"role": "assistant", "content": f"Answer {idx}: " + ("b" * 300)})

    surface.replace_non_system_messages(
        [
            {"role": "system", "content": "SHOULD BE FILTERED"},
            {"role": "user", "content": "<compacted-summary>summary</compacted-summary>"},
            {"role": "user", "content": "Latest user request"},
        ]
    )
    derived = surface.derive_messages(include_system=True)
    assert derived[0] == {"role": "system", "content": "SYS"}
    assert [m["content"] for m in derived[1:]] == [
        "<compacted-summary>summary</compacted-summary>",
        "Latest user request",
    ]


@pytest.mark.asyncio
async def test_context_budget_manager_maybe_proactively_compact_surface() -> None:
    """Verify ContextBudgetManager triggers proactive compaction and updates SessionSurface."""
    surface = SessionSurface()
    surface.append_event("system/message", {"role": "system", "content": "SYS"})
    for idx in range(4):
        surface.append_event("user/message", {"role": "user", "content": f"Turn {idx} " + ("X" * 200)})
        surface.append_event("assistant/message", {"role": "assistant", "content": f"Reply {idx} " + ("Y" * 200)})

    async def _fake_compact(msgs, **kwargs):
        return [
            {"role": "user", "content": "<compacted-summary>early turns compacted</compacted-summary>"},
            msgs[-1],
        ]

    compactor = SimpleNamespace(check_and_compact_async=_fake_compact)
    harness = SimpleNamespace(compactor=compactor, context_window=200, settings={}, domain_profile="trading")
    ctx = SimpleNamespace(active_surface=surface, active_tools=[])

    updated = await ContextBudgetManager.maybe_proactively_compact_surface(harness, ctx, system_prompt="SYS")
    assert len(updated) == 2
    assert "early turns compacted" in updated[0]["content"]
    assert surface.derive_messages(include_system=False) == updated


@pytest.mark.asyncio
async def test_emergency_compact_and_overflow_recovery_preserve_latest_user_query() -> None:
    """Verify run_emergency_compact and 4-stage overflow recovery keep the latest user query intact."""
    messages = [
        {"role": "system", "content": "System prompt"},
        {"role": "user", "content": "Apakah ada posisi aktif saat ini?"},
        {"role": "assistant", "content": "Tidak ada posisi aktif."},
        {"role": "user", "content": "Maksudku sajikan lengkap seluruh hasil riwayat perdagangan"},
        {"role": "assistant", "content": "Calling get_trade_history " + ("z" * 4000)},
        {"role": "tool", "content": "big tool blob " * 500},
        {"role": "assistant", "content": "working... " + ("w" * 4000)},
    ]

    compacted = run_emergency_compact(
        messages,
        target_reduction=0.65,
        resolved_profile="trading",
        snap_boundary_fn=lambda msgs, idx, lo, hi: max(lo, min(idx, hi)),
        extract_anchors_fn=lambda msgs, profile: [],
    )
    assert any(
        "Maksudku sajikan lengkap seluruh hasil riwayat perdagangan" in str(m.get("content", ""))
        for m in compacted
        if m.get("role") == "user"
    )

    compressor = ContextCompressor()
    recovered, stage = await compressor.recover_from_overflow_4stage(
        messages,
        max_context_chars=2500,
    )
    assert stage >= 1
    assert any(
        "Maksudku sajikan lengkap seluruh hasil riwayat perdagangan" in str(m.get("content", ""))
        for m in recovered
        if m.get("role") == "user"
    )


@pytest.mark.asyncio
async def test_history_component_widened_tool_digests_and_omission_disclosure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify HistoryComponent widens tool digest window (16 items / 1600 chars) and discloses omitted turns."""
    from datetime import datetime, timezone

    from monika.application.agent.chat.coordinator import ChatAgent

    recorded_digests: list[dict[str, object]] = []

    class _TxCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_a):
            return False

    fake_rows = [
        SimpleNamespace(role="user", message="Maksudku tampilkan semuanya", timestamp=datetime.now(timezone.utc)),
        SimpleNamespace(
            role="assistant", message="Turn terbaru " + ("R" * 18000), timestamp=datetime.now(timezone.utc)
        ),
        SimpleNamespace(role="user", message="Turn lama " + ("Q" * 20000), timestamp=datetime.now(timezone.utc)),
    ]

    async def _record_digest(**kwargs):
        recorded_digests.append(kwargs)

    fake_store = SimpleNamespace(
        open_tx=lambda: _TxCtx(),
        list_session_messages=AsyncMock(return_value=[]),
        list_recent_conversation_messages=AsyncMock(return_value=fake_rows),
        record_session_tool_digest=AsyncMock(side_effect=_record_digest),
    )
    fake_client = SimpleNamespace(model_name="fake-model", provider_name="fake", generate=AsyncMock(return_value="ok"))
    fake_runtime = SimpleNamespace(
        get_client_for_task=lambda *_a, **_kw: fake_client, initialize_mcp_servers=AsyncMock()
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: fake_store if name == "agent_chat_store" else fake_runtime,
    )

    agent = ChatAgent(settings={"paper_trading": {"enabled": True}}, user_id=777)
    msgs = await agent._load_history(object(), session_id="777")
    assert any("HISTORY TRUNCATED" in m["content"] for m in msgs)

    evidence = [{"tool": f"get_trade_history_{i}", "content": "X" * 2000} for i in range(18)]
    await agent._save_tool_digests("777", evidence)
    assert len(recorded_digests) == 16
    assert len(str(recorded_digests[0]["output_text"])) == 1600


@pytest.mark.asyncio
async def test_spill_and_compaction_additional_branch_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover list/unmatched dict spill storage, sync Proactive Compaction, ToolOutcomeProcessor promotion, and emergency latest-user preservation."""
    from collections import deque

    from monika.application.agent.harness.general_tool_pruner import GeneralToolPruner
    from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor

    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr("monika.infrastructure.llm.compaction.spill.get_data_dir", lambda: tmp_path)

    storage = ToolResultStorage(storage_dir=tmp_path / "tool_results2", threshold_bytes=120)
    # 1. Raw list spillover
    list_res, did_list = storage.maybe_persist("get_logs", {}, [{"idx": i, "txt": "z" * 40} for i in range(10)])
    assert did_list is True and list_res["total_items"] == 10
    # 2. Dict with non-matching key name
    dict_res, did_dict = storage.maybe_persist("get_custom", {}, {"alpha": "k" * 300, "beta": [1, 2]})
    assert did_dict is True and dict_res["total_items"] is None

    # 3. GeneralToolPruner tiny max_chars triggering ultra-compact list truncation
    tiny_list_pruned = GeneralToolPruner.prune_json(
        [{"i": i, "s": "x" * 100} for i in range(25)], max_chars=220, tool_name="t"
    )
    assert "truncated_list" in tiny_list_pruned or "truncated_json" in tiny_list_pruned

    # 4. Sync check_and_compact and exception guard in ContextBudgetManager.maybe_proactively_compact_surface
    surf = SessionSurface()
    surf.append_event("system/message", {"role": "system", "content": "S"})
    surf.append_event("user/message", {"role": "user", "content": "Q " + ("a" * 600)})
    surf.append_event("assistant/message", {"role": "assistant", "content": "A " + ("b" * 600)})
    sync_compactor = SimpleNamespace(check_and_compact=lambda msgs, **kw: [msgs[-1]])
    h_sync = SimpleNamespace(compactor=sync_compactor, context_window=200, settings={}, domain_profile="trading")
    res_sync = await ContextBudgetManager.maybe_proactively_compact_surface(
        h_sync, SimpleNamespace(active_surface=surf, active_tools=[])
    )
    assert len(res_sync) == 1

    # Compactor without check_and_compact methods returns unchanged
    h_noop = SimpleNamespace(compactor=SimpleNamespace(), context_window=200, settings={})
    assert (
        len(
            await ContextBudgetManager.maybe_proactively_compact_surface(
                h_noop, SimpleNamespace(active_surface=surf, active_tools=[])
            )
        )
        == 1
    )

    # Compactor raising error logs and returns current messages cleanly
    def _boom(*_a, **_kw):
        raise RuntimeError("compact error")

    h_err = SimpleNamespace(compactor=SimpleNamespace(check_and_compact=_boom), context_window=200, settings={})
    assert (
        len(
            await ContextBudgetManager.maybe_proactively_compact_surface(
                h_err, SimpleNamespace(active_surface=surf, active_tools=[])
            )
        )
        == 1
    )

    # 5. SessionSurface.replace_non_system_messages on empty surface
    empty_surf = SessionSurface()
    empty_surf.replace_non_system_messages([{"role": "user", "content": "Recovered sole turn"}])
    assert [m["content"] for m in empty_surf.derive_messages(include_system=False)] == ["Recovered sole turn"]

    # 6. run_emergency_compact when latest user query sits inside trimmed_msgs (tail has only assistant/tool)
    long_msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "Awal"},
        {"role": "assistant", "content": "R1"},
        {"role": "user", "content": "Permintaan terbaru user sebelum tail panjang"},
        {"role": "assistant", "content": "step1"},
        {"role": "tool", "content": "t1"},
        {"role": "assistant", "content": "step2"},
        {"role": "tool", "content": "t2"},
        {"role": "assistant", "content": "step3"},
        {"role": "tool", "content": "t3"},
        {"role": "assistant", "content": "step4"},
    ]
    em = run_emergency_compact(
        long_msgs,
        target_reduction=0.6,
        resolved_profile="trading",
        snap_boundary_fn=lambda msgs, idx, lo, hi: max(lo, min(idx, hi)),
        extract_anchors_fn=lambda _m, _p: [],
    )
    assert any("Permintaan terbaru user sebelum tail panjang" in str(m.get("content", "")) for m in em)

    # 7. ToolOutcomeProcessor._auto_promote_spilled_reader triggered via db://spill/ or spilled_to_disk receipt
    active_tools: list[dict] = []
    active_set: set[str] = set()
    dyn_schemas: dict = {}
    lru: deque[str] = deque()
    h_proc = SimpleNamespace(
        stall_guard=SimpleNamespace(record_call=lambda *a, **kw: None),
        general_tool_pruner=GeneralToolPruner(),
        _promote_dynamic_tools_with_lru=lambda at, aset, cands, lru_q: [],
        tool_executor=SimpleNamespace(),
    )
    outcome = SimpleNamespace(
        call_id="c1",
        name="get_trade_history",
        content=json.dumps({"status": "spilled_to_disk", "_spill_status": "truncated", "blob_id": "x"}),
        is_error=False,
        media_blocks=None,
    )
    proc_surf = SessionSurface()
    ToolOutcomeProcessor.process_and_append_tool_outcomes(
        h_proc,
        outcomes=[outcome],
        active_surface=proc_surf,
        active_tools=active_tools,
        active_tool_name_set=active_set,
        dynamic_tool_schemas=dyn_schemas,
        dynamic_promoted_lru=lru,
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={},
        max_tool_result_chars=24000,
        tool_calls_made=0,
        escalation_steps=0,
    )
    assert "retrieve_spilled_context" in active_set

    # 8. Pruning re-entry (JSON spill receipt) + large non-reducible prose + spill_tool_output idempotency
    big_prose = "X" * 6000
    spilled_once = spill_tool_output(
        big_prose, tool_name="raw_tool", threshold_chars=5000, spill_dir=str(tmp_path / "sp")
    )
    assert (
        spill_tool_output(spilled_once, tool_name="raw_tool", threshold_chars=5000, spill_dir=str(tmp_path / "sp"))
        == spilled_once
    )
    assert "retrieve_spilled_context" in micro_prune_output(big_prose, tool_name="raw_tool")
    spilled_json = spill_tool_output(
        json.dumps({"rows": ["X" * 200] * 30}),
        tool_name="raw_tool",
        threshold_chars=5000,
        spill_dir=str(tmp_path / "sp"),
    )
    assert json.loads(micro_prune_output(spilled_json, tool_name="raw_tool"))["status"] == "spilled_to_disk"
    huge_order = json.dumps({"ticket": 99, "symbol": "JP225", "comment": "C" * 5200})
    assert "spilled_to_disk" in micro_prune_output(huge_order, tool_name="place_order") or "99" in micro_prune_output(
        huge_order, tool_name="place_order"
    )
