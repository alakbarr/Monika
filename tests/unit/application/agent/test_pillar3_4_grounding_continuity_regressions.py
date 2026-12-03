"""Regression tests for Pillars 3 and 4: grounding provenance, multi-turn continuity, memory invalidation, and dynamic loader escape."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.chat_intent_fusion import extract_interleaved_entity_anchors
from monika.application.agent.chat_tool_policy import ChatToolPolicy
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness._grounding_provenance import (
    audit_grounding_and_coverage,
    extract_claimed_prices,
    extract_tool_evidence,
)
from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
from monika.application.agent.harness.physical_deliverable_gate import PhysicalDeliverableGate
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.turn_response_guards import TurnResponseGuards


def test_grounding_audit_accepts_full_19_trade_history_and_rejects_fabricated_spot() -> None:
    """Reproduce Akbar Turn 5: 19 trade rows + Mock Ticket #5030319 must pass without false unavailability refusal."""
    trades = []
    for idx in range(19):
        sym = "JP225" if idx == 0 else ("US500" if idx % 2 else "XTIUSD")
        entry = 61123.0 if sym == "JP225" else (5988.25 if sym == "US500" else 70.10)
        exit_px = 61554.3541 if sym == "JP225" else (6010.50 if sym == "US500" else 71.40)
        trades.append(
            {
                "ticket": 5030301 + idx,
                "symbol": sym,
                "side": "BUY",
                "entry_price": entry,
                "exit_price": exit_px,
                "sl": 59151.09552 if sym == "JP225" else 5900.0,
                "tp": 61554.3541 if sym == "JP225" else 6050.0,
                "pnl_usd": 120.0 + idx,
                "status": "CLOSED",
            }
        )

    history_payload = json.dumps({"status": "success", "total_count": 19, "trades": trades})
    prior_msgs = [
        {"role": "user", "content": "Sudah ada berapa riwayat perdagangan?"},
        {
            "role": "assistant",
            "tool_calls": [{"id": "tc_hist", "function": {"name": "get_trade_history", "arguments": '{"limit": 50}'}}],
        },
        {"role": "tool", "tool_call_id": "tc_hist", "content": history_payload},
        {"role": "user", "content": "Maksudku sajikan lengkap seluruh hasil riwayat perdagangan"},
    ]

    evidence = extract_tool_evidence(prior_msgs)
    assert evidence
    all_prices = {p for item in evidence for p in item["prices"]}
    assert 61554.3541 in all_prices
    assert 5988.25 in all_prices
    assert 71.4 in all_prices

    # Mock Ticket / Account Login IDs must NOT trigger claimed price hallucinations
    claims = extract_claimed_prices("Ticket: 5030319 | Login: 105799582 | Entry JP225 61123.0 | US500 exit 6010.50")
    claimed_vals = {round(val, 2) for val, _ in claims}
    assert 5030319.0 not in claimed_vals
    assert 105799582.0 not in claimed_vals
    assert 61123.0 in claimed_vals

    rich_reply = (
        "Berikut lengkap 19 riwayat perdagangan terverifikasi: "
        "1) JP225 Ticket: 5030319 Entry 61123.0 Exit 61554.35 SL 59151.10 TP 61554.35 Profit $120.00. "
        "2) US500 Entry 5988.25 Exit 6010.50. "
        "3) XTIUSD Entry 70.10 Exit 71.40."
    )
    verdict = audit_grounding_and_coverage(
        user_query="Maksudku sajikan lengkap seluruh hasil riwayat perdagangan",
        reply_text=rich_reply,
        tool_calls_made=1,
        tool_evidence=evidence,
        prior_messages=prior_msgs,
    )
    assert verdict.passed is True

    # Fail-closed guard must STILL catch a genuinely fabricated spot price
    fake_reply = "Harga JP225 live sekarang berada di 99888.00 berdasarkan sistem."
    bad_verdict = audit_grounding_and_coverage(
        user_query="Berapa harga JP225?",
        reply_text=fake_reply,
        tool_calls_made=1,
        tool_evidence=evidence,
        prior_messages=prior_msgs,
    )
    assert bad_verdict.passed is False
    assert "numeric_provenance_mismatch" in str(bad_verdict.reason)


def test_turn_response_guards_concatenates_max_tokens_continuation() -> None:
    """Verify length/max_tokens continuation concatenates partial chunks instead of overwriting prior part."""
    surface = SessionSurface()
    surface.append_event("system/message", {"role": "system", "content": "SYS"})
    surface.append_event("user/message", {"role": "user", "content": "Tampilkan 19 trades"})
    ctx = SimpleNamespace(
        turns=1,
        effective_max_turns=6,
        total_steps=1,
        active_surface=surface,
        final_text="",
        escalation_steps=0,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        stage_name="chat",
    )
    harness = SimpleNamespace(
        llm_client=SimpleNamespace(model_name="gemini-flash", provider_name="gemini"),
        get_mandatory_tool_for_stage=lambda _s: None,
        empty_response_guard=SimpleNamespace(
            is_empty_response=lambda txt, _tok: not bool((txt or "").strip()),
            evaluate_retry_eligibility=lambda **kw: (True, "ok"),
            get_recovery_ladder_action=lambda **kw: SimpleNamespace(
                step=1, action_type="retry", temperature_override=None, prune_tools=False, instruction=""
            ),
            record_successful_response=lambda *a: None,
        ),
        task_role="chat",
        _active_temperature=0.2,
    )

    v1 = TurnResponseGuards.handle_post_response_guards(
        harness=harness,
        ctx=ctx,
        extracted_text="Bagian 1 dari tabel trade history",
        tool_calls=[],
        stop_reason="max_tokens",
        out_tok=120,
        model_id="gemini-flash",
        step_cost_dec=0.0,
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert v1.action == "continue"
    assert v1.length_truncated is True
    assert "Bagian 1" in ctx.final_text

    v2 = TurnResponseGuards.handle_post_response_guards(
        harness=harness,
        ctx=ctx,
        extracted_text="Bagian 2 lanjutan akhir.",
        tool_calls=[],
        stop_reason="stop",
        out_tok=80,
        model_id="gemini-flash",
        step_cost_dec=0.0,
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=True,
    )
    assert v2.action == "next"
    assert "Bagian 1" in ctx.final_text
    assert "Bagian 2 lanjutan akhir." in ctx.final_text


def test_physical_deliverable_gate_ignores_spill_artifacts_and_catches_missing_files(tmp_path: Path) -> None:
    """Verify spill paths do not cause false rejection while missing workspace files fail closed."""
    gate = PhysicalDeliverableGate(workspace_root=str(tmp_path))
    spill_msg = (
        "Data lengkap tersedia di file `data/tool_spill/get_trade_history_abc123.json` "
        "dan file `data/tool_results/report_def456.json`."
    )
    ok_verdict = gate.audit_claimed_completion(spill_msg)
    assert ok_verdict.is_valid is True

    fake_msg = "Saya telah created file `docs/laporan_palsu_99999.md` dengan hasil analisis."
    bad_verdict = gate.audit_claimed_completion(fake_msg)
    assert bad_verdict.is_valid is False
    assert "missing or empty on disk" in bad_verdict.message


def test_dynamic_tool_loader_breaks_cap_deadlock_for_retrieve_spilled_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify retrieve_spilled_context can still be promoted when active tools reach cap with protected entries."""
    fake_ops = SimpleNamespace(
        resolve_compact_tool_budget_if_needed=lambda **kw: int(kw.get("explicit_cap") or 5),
    )
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda *_a, **_kw: fake_ops)

    active_tools = [
        {"name": "get_account_info"},
        {"name": "get_open_positions"},
        {"name": "get_market_quote"},
        {"name": "submit_asset_analysis"},
        {"name": "get_portfolio_state"},
    ]
    active_set = {t["name"] for t in active_tools}
    lru: deque[str] = deque(["get_account_info", "get_open_positions", "get_market_quote", "get_portfolio_state"])
    spill_schema = {"name": "retrieve_spilled_context", "description": "Read spilled output."}
    llm_client = SimpleNamespace(model="gemini-lite", provider="google")

    promoted = DynamicToolLoader.promote_dynamic_tools_with_lru(
        llm_client=llm_client,
        settings={"max_compact_tools": 5},
        active_tools=active_tools,
        active_tool_name_set=active_set,
        candidates=[spill_schema],
        dynamic_promoted_lru=lru,
    )
    assert any(t.get("name") == "retrieve_spilled_context" for t in promoted)
    assert "retrieve_spilled_context" in active_set
    assert len(active_tools) <= 5


def test_chat_tool_router_carries_prior_tools_and_keeps_readonly_file_tools_for_non_admin() -> None:
    """Verify Akbar Turn 3->4->5 follow-up retains get_trade_history and non-admin retains read_file/search_files."""
    tool_names = [
        "get_trade_history",
        "get_open_positions",
        "get_portfolio_state",
        "get_account_info",
        "get_market_quote",
        "get_paper_trading_performance",
        "read_file",
        "search_files",
        "write_file",
        "terminal",
        "retrieve_spilled_context",
    ]
    all_tools = [{"name": n, "description": f"Tool {n} for trading history and workspace files."} for n in tool_names]
    router = ChatToolRouter(all_tools)

    # Explicit 'riwayat perdagangan' anchor routes directly to get_trade_history
    anchors = extract_interleaved_entity_anchors("Sudah ada berapa riwayat perdagangan?")
    assert "get_trade_history" in anchors

    # Ambiguous Turn 4 follow-up preserves prior turn's get_trade_history even under small tool cap
    routed = router.route_tools_for_query(
        "Sajikan lengkap beserta hasilnya",
        domain="trading",
        prior_tools=["get_trade_history"],
        max_tools=6,
    )
    routed_names = [t["name"] for t in routed]
    assert "get_trade_history" in routed_names

    # Non-admin downgraded from coding keeps read_file / search_files for docs queries without dangerous dev tools
    ro_routed = router.route_tools_for_query(
        "tolong baca PRD.md menggunakan read_file",
        domain="coding",
        is_admin=False,
    )
    ro_names = [t["name"] for t in ro_routed]
    assert "read_file" in ro_names or "search_files" in ro_names
    assert not any(n in ChatToolPolicy.DANGEROUS_DEV_TOOLS for n in ro_names)


@pytest.mark.asyncio
async def test_streaming_memory_mutation_invalidates_frozen_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify non-list memory mutations clear _frozen_memory_snapshots immediately for same-session continuity."""
    fake_store = SimpleNamespace(open_tx=lambda: AsyncMock())
    fake_runtime = SimpleNamespace(
        get_client_for_task=lambda *_a, **_kw: SimpleNamespace(model_name="fake", provider_name="fake"),
        initialize_mcp_servers=AsyncMock(),
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: fake_store if name == "agent_chat_store" else fake_runtime,
    )

    agent = ChatAgent(settings={"paper_trading": {"enabled": True}}, user_id=555)
    agent._frozen_memory_snapshots = {"sess:555": "stale memory snapshot"}

    exec_obj = SimpleNamespace(execute=AsyncMock(return_value={"status": "success", "saved": True}))
    agent._instrument_executor(exec_obj)
    res = await exec_obj.execute("memory", {"action": "append", "content": "User prefers complete tables"})
    assert res["status"] == "success"
    assert agent._frozen_memory_snapshots == {}


def test_pillar3_4_additional_grounding_loader_and_router_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover DynamicToolLoader protected-eviction deadlock break, TurnStopAuditor retry tolerance, text evidence, and router edge paths."""
    from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor

    fake_ops = SimpleNamespace(
        resolve_compact_tool_budget_if_needed=lambda **kw: int(kw.get("explicit_cap") or 4),
    )
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda *_a, **_kw: fake_ops)

    # All 4 slots occupied by _PRIORITY_PROTECTED_ORDER[:4] so normal eviction fails -> hits lines 233-245
    active_tools = [
        {"name": "get_account_info"},
        {"name": "get_open_positions"},
        {"name": "get_portfolio_state"},
        {"name": "get_market_quote"},
    ]
    active_set = {t["name"] for t in active_tools}
    lru: deque[str] = deque(["get_account_info", "get_open_positions", "get_portfolio_state", "get_market_quote"])
    promoted = DynamicToolLoader.promote_dynamic_tools_with_lru(
        llm_client=SimpleNamespace(model="gemini-lite", provider="google"),
        settings={"max_compact_tools": 4},
        active_tools=active_tools,
        active_tool_name_set=active_set,
        candidates=[{"name": "retrieve_spilled_context", "description": "Read spilled output."}],
        dynamic_promoted_lru=lru,
    )
    assert any(t.get("name") == "retrieve_spilled_context" for t in promoted)
    assert "retrieve_spilled_context" in active_set

    # Plain-text tool evidence from read_file + JSON preview field extraction
    msgs = [
        {
            "role": "assistant",
            "tool_calls": [{"id": "t1", "function": {"name": "read_file", "arguments": '{"symbol":"JP225"}'}}],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "JP225 bar close 61123.0"},
        {
            "role": "assistant",
            "tool_calls": [{"id": "t2", "function": {"name": "get_trade_history", "arguments": "{}"}}],
        },
        {
            "role": "tool",
            "tool_call_id": "t2",
            "content": json.dumps({"status": "spilled_to_disk", "preview": "US500 close 5988.25"}),
        },
        {
            "role": "assistant",
            "tool_calls": [{"id": "t3", "function": {"name": "get_market_quote", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t3", "content": json.dumps({"status": "error", "error": "timeout"})},
    ]
    ev = extract_tool_evidence(msgs)
    assert any(item["tool"] == "read_file" and "JP225" in item["symbols"] for item in ev)
    assert any(61123.0 in item["scalars"] for item in ev)

    # TurnStopAuditor allows numeric_provenance_mismatch after retry when tool_calls_made > 0 and tool_evidence present
    harness = SimpleNamespace(
        guard_context={"interactive_chat": True, "domain_profile": "trading"},
        settings={},
        _active_tools_ref=[{"name": "get_market_quote"}],
        _grounding_verify_retried=True,
    )
    aud_msgs = [
        {"role": "user", "content": "Cek JP225"},
        {
            "role": "assistant",
            "tool_calls": [{"id": "q1", "function": {"name": "get_market_quote", "arguments": '{"symbol":"JP225"}'}}],
        },
        {
            "role": "tool",
            "tool_call_id": "q1",
            "content": json.dumps({"status": "success", "symbol": "JP225", "price": 61123.0}),
        },
    ]
    directive, fail_rep = TurnStopAuditor._evaluate_interactive_grounding_guard(
        harness,
        "JP225 sekarang diperdagangkan pada 88888.00.",
        aud_msgs,
        tool_calls_made=1,
    )
    assert directive is None and fail_rep is None

    # Router adaptive compact budget branch + restricted domain without file keywords
    router = ChatToolRouter(
        [{"name": "get_account_info", "description": "acct"}, {"name": "terminal", "description": "sh"}]
    )
    empty_safe = router.route_tools_for_query("halo", domain="coding", is_admin=False)
    assert isinstance(empty_safe, list)
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda *_a, **_kw: SimpleNamespace(resolve_compact_tool_budget_if_needed=lambda **_kw: 6),
    )
    capped = router.route_tools_for_query(
        "cek saldo", domain="trading", model_name="gemini-flash", provider_name="google"
    )
    assert len(capped) <= 6
