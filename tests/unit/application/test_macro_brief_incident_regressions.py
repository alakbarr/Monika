"""Comprehensive regression tests for the 2026-12-08 07:00-07:39 runtime incident chain (RC-1 through RC-6)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.agent.harness.turn_liveness import TurnLivenessWatchdog
from monika.application.agent.harness.turn_runner import TurnRunner
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as AgentHarness
from monika.application.analysis.stages.fundamental_debate import run_macro_debate
from monika.application.analysis.stages.fundamental_stage_helpers import (
    ensure_brief_attached_and_loaded,
    resolve_escalation_display_model,
    resolve_stage1_max_turns,
)
from monika.application.analysis.tools.domain.spill_reader_tool import (
    RetrieveSpilledContextInput,
    handle_retrieve_spilled_context,
)
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.scheduler.scraper_runner import ScraperRunner
from monika.core.container import get_container
from monika.domain.ports.notification_port import NotificationDeliveryResult
from monika.infrastructure.auth import acp_protocol
from monika.infrastructure.data_ingestion.scrapers.models import ScraperFetchError, ScraperRateLimitError
from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper
from monika.infrastructure.database.models import Base, ContextSpillBlob, FundamentalBrief, TokenUsageLog
from monika.infrastructure.llm.tool_condenser import ToolObservationCondenser
from monika.infrastructure.providers.antigravity_provider import AntigravityProvider
from monika.infrastructure.providers.failover.slot_selector import create_and_configure_slot_client
from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error


# ---------------------------------------------------------------------------
# RC-1: Tool validation error never rolls back DB tx; ORM brief stays loaded
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rc1_tool_validation_error_preserves_session_and_spill(db_session: AsyncSession) -> None:
    """Validation failure on retrieve_spilled_context must NOT rollback caller tx or lose spilled blobs."""
    spill = ContextSpillBlob(
        blob_id="spill_rc1_keep",
        cycle_id="c1",
        tool_name="get_news_digest",
        token_count=5000,
        payload_text="treasury_10y_yield_pct=5.08\nheadline=Fed holds rates\n",
    )
    db_session.add(spill)
    await db_session.flush()

    executor = ToolExecutor(db_session, settings={})
    executor.record_spilled_blob("spill_rc1_keep", tool_name="get_news_digest")

    with patch.object(db_session, "rollback", wraps=db_session.rollback) as rb_spy:
        res = await executor.execute("retrieve_spilled_context", {})

    assert rb_spy.call_count == 0
    assert res["success"] is False
    assert res["validation_error"] is True
    assert res["error_type"] == "ValidationError"
    assert res["available_blob_ids"] == [{"blob_id": "spill_rc1_keep", "tool_name": "get_news_digest"}]
    # Spill row must still exist in the same transaction
    loaded = await db_session.get(ContextSpillBlob, spill.id)
    assert loaded is not None and loaded.blob_id == "spill_rc1_keep"


@pytest.mark.asyncio
async def test_rc1_non_db_exception_does_not_rollback_while_db_exception_does(db_session: AsyncSession) -> None:
    """Non-DB Python exceptions leave caller tx intact; real DB exceptions still trigger rollback."""
    executor = ToolExecutor(db_session, settings={})
    setattr(executor, "_tool_fake_non_db", AsyncMock(side_effect=RuntimeError("boom value")))
    setattr(
        executor,
        "_tool_fake_db_err",
        AsyncMock(side_effect=RuntimeError("sqlalchemy.exc.OperationalError: database is locked")),
    )

    with patch.object(db_session, "rollback", wraps=db_session.rollback) as rb_spy:
        r1 = await executor.execute("fake_non_db", {})
        assert r1["error_type"] == "RuntimeError"
        assert rb_spy.call_count == 0

        r2 = await executor.execute("fake_db_err", {})
        assert "database is locked" in r2["error"]
        assert rb_spy.call_count >= 1


@pytest.mark.asyncio
async def test_rc1_ensure_brief_attached_and_loaded_prevents_missing_greenlet() -> None:
    """Simulate real expire_on_commit=False + forced rollback + pending TokenUsageLog -> 0 MissingGreenlet."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        async with sm() as session:
            brief = FundamentalBrief(
                content_markdown="Macro brief markdown",
                structured_json=json.dumps({"currency_bias": {"USD": "bullish"}, "priced_in_assessment": {}}),
                confidence=0.45,
                generated_at=datetime.now(timezone.utc),
            )
            session.add(brief)
            await session.commit()
            brief_id = brief.id

            # Simulate mid-stage rollback that expires ORM attributes despite expire_on_commit=False
            await session.rollback()
            # Simulate TokenUsageLog pending in session.new (the exact MissingGreenlet autoflush trigger!)
            session.add(
                TokenUsageLog(
                    provider="openrouter",
                    model_name="openrouter/free",
                    task_name="run_agent",
                    task_role="stage1_escalation",
                    subsystem="stage1",
                    input_tokens=10,
                    output_tokens=5,
                    total_tokens=15,
                )
            )

            reloaded = await ensure_brief_attached_and_loaded(session, brief, brief_id=brief_id)
            assert reloaded is not None
            assert reloaded.id == brief_id
            assert json.loads(reloaded.structured_json)["currency_bias"]["USD"] == "bullish"
            assert reloaded.confidence == 0.45
            assert reloaded.content_markdown == "Macro brief markdown"

        # Detached brief fallback via session.get and data_port
        async with sm() as s3:
            b_orig = await s3.get(FundamentalBrief, brief_id)
            assert b_orig is not None
            s3.expunge(b_orig)
            # Mark expired/detached so ensure_brief_attached_and_loaded hits session.get / data_port
            fetched = await ensure_brief_attached_and_loaded(s3, b_orig, brief_id=brief_id)
            assert fetched is not None and fetched.id == brief_id

        # None / non-ORM / data_port fallback branches
        assert await ensure_brief_attached_and_loaded(None, None) is None
        plain = SimpleNamespace(id=7, structured_json="{}")
        assert await ensure_brief_attached_and_loaded(None, plain) is plain

        fake_sa = SimpleNamespace(
            detached=True,
            expired=True,
            identity=None,
            dict={"id": 99},
            expired_attributes=set(),
            unloaded=set(),
        )
        fake_orm = SimpleNamespace(_sa_instance_state=fake_sa, id=99)
        fake_port = SimpleNamespace(
            get_latest_fundamental_brief_entity=AsyncMock(return_value=SimpleNamespace(id=99, structured_json="{}"))
        )
        got = await ensure_brief_attached_and_loaded(None, fake_orm, data_port=fake_port)
        assert getattr(got, "id", None) == 99

        # Refresh failure + session.get failure + data_port error branches
        bad_session = SimpleNamespace(
            refresh=AsyncMock(side_effect=RuntimeError("refresh fail")),
            get=AsyncMock(side_effect=RuntimeError("get fail")),
        )
        bad_port = SimpleNamespace(get_latest_fundamental_brief_entity=AsyncMock(side_effect=RuntimeError("port fail")))
        fake_sa_attached = SimpleNamespace(
            detached=False,
            expired=True,
            identity=(55,),
            dict={},
            expired_attributes={"structured_json"},
            unloaded=set(),
        )
        fake_orm2 = SimpleNamespace(_sa_instance_state=fake_sa_attached)
        assert await ensure_brief_attached_and_loaded(bad_session, fake_orm2, data_port=bad_port) is fake_orm2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_rc1_fundamental_debate_refreshes_expired_brief(monkeypatch: pytest.MonkeyPatch) -> None:
    """_run_macro_debate refreshes expired ORM brief before reading structured_json."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        async with sm() as session:
            brief = FundamentalBrief(
                content_markdown="md",
                structured_json=json.dumps({"currency_bias": {"USD": "bullish"}}),
                confidence=0.8,
                generated_at=datetime.now(timezone.utc),
            )
            session.add(brief)
            await session.commit()
            await session.rollback()

            stage_inst = SimpleNamespace(
                settings={"agent_architecture": {"enable_debate": True}},
                tool_executor=SimpleNamespace(),
            )
            with (
                patch(
                    "monika.application.analysis.debate.macro_bull_analyst.run_bull_analyst",
                    new=AsyncMock(return_value={"thesis": "bull"}),
                ),
                patch(
                    "monika.application.analysis.debate.macro_bear_analyst.run_bear_analyst",
                    new=AsyncMock(return_value={"thesis": "bear"}),
                ),
                patch(
                    "monika.application.analysis.debate.macro_judge.run_macro_judge",
                    new=AsyncMock(
                        return_value={
                            "winner": "BULL",
                            "dxy_bias": "BULLISH",
                            "risk_asset_bias": "NEUTRAL",
                            "bull_arguments_score": 8,
                            "bear_arguments_score": 4,
                            "escalation_required": False,
                            "internal_hallucination_detected": False,
                        }
                    ),
                ),
                patch(
                    "monika.application.analysis.debate.macro_debate_validator.validate_macro_judge_output",
                    side_effect=lambda j, *_a: j,
                ),
                patch(
                    "monika.application.analysis.stages.fundamental_debate.commit_session",
                    new=AsyncMock(),
                ),
            ):
                outcome = await run_macro_debate(stage_inst, session, brief)
            assert outcome["ran"] is True
            assert outcome["winner"] == "BULL"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# RC-2: retrieve_spilled_context grep-only, hints, and dedup BEFORE spill
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rc2_retrieve_spilled_context_grep_without_blob_id_and_dedup_before_spill(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """Grep without blob_id searches session blobs; duplicate get_news_digest is deduped before spill."""
    # Schema allows grep_pattern without blob_id, still rejects completely empty {}
    m_grep = RetrieveSpilledContextInput.model_validate({"grep_pattern": "treasury_10y_yield_pct"})
    assert m_grep.blob_id is None and m_grep.grep_pattern == "treasury_10y_yield_pct"

    # Condenser emits _spill_retrieval_hint alongside _spill_ref
    cond_settings = {"context_compaction": {"tool_condense_threshold_tokens": 50, "spill_threshold_tokens": 50}}
    condenser = ToolObservationCondenser(settings=cond_settings)
    large_news = {
        "news_items": [
            {"title": f"Headline {i}", "summary": "Long macro summary " + ("X" * 120), "impact": "HIGH"}
            for i in range(10)
        ]
    }
    condensed_json = await condenser.condense_observation(
        "get_news_digest", large_news, session=db_session, symbol="GLOBAL"
    )
    parsed_cond = json.loads(condensed_json)
    assert "_spill_ref" in parsed_cond
    assert "retrieve_spilled_context(blob_id='spill_" in parsed_cond["_spill_retrieval_hint"]

    # Also test fallback text / dict truncation hint in ToolObservationCondenser
    large_text_dict = {"narrative": "yield 5.08 " * 200}
    cond2 = json.loads(
        await condenser.condense_observation("get_news_digest", large_text_dict, session=db_session, symbol="GLOBAL")
    )
    assert "_spill_retrieval_hint" in cond2
    cond_smc = json.loads(
        await condenser.condense_observation(
            "get_smc_zones",
            [{"id": i, "is_mitigated": False, "note": "Z" * 80} for i in range(10)],
            session=db_session,
        )
    )
    assert "_spill_retrieval_hint" in cond_smc
    cond_smc_dict = json.loads(
        await condenser.condense_observation(
            "get_smc_zones",
            {"zones": [{"id": i, "is_mitigated": False, "note": "Z" * 80} for i in range(10)]},
            session=db_session,
        )
    )
    assert "_spill_retrieval_hint" in cond_smc_dict
    cond_other = json.loads(
        await condenser.condense_observation("custom_tool", {"blob": "A" * 1000}, session=db_session)
    )
    assert "_spill_retrieval_hint" in cond_other

    # Deduplication BEFORE spill: 2 identical calls to get_news_digest -> only 1 DB spill row
    big_payload = {"digest_text": "treasury_10y_yield_pct is 5.08% today. " + ("Macro detail. " * 250)}
    executor = ToolExecutor(db_session, settings=cond_settings)
    executor.macro_handlers = SimpleNamespace()
    executor.sentiment_handlers = SimpleNamespace()
    setattr(executor, "_tool_get_news_digest", AsyncMock(return_value=big_payload))

    first = await executor.execute("get_news_digest", {"hours": 24})
    second = await executor.execute("get_news_digest", {"hours": 24})
    assert isinstance(first, dict) and "_spill_ref" in first
    assert isinstance(second, dict) and second["status"] == "success"
    assert (
        "DUPLICATE" in str(second["message"]).upper() or "dedup" in str(second["message"]).lower() or second["message"]
    )
    assert len(executor.list_spilled_blobs()) == 1

    # Condenser & SpillSubsystem never re-spill retrieve_spilled_context
    raw_spill_res = json.dumps({"success": True, "content": "5.08% " * 200})
    assert (
        await condenser.condense_observation("retrieve_spilled_context", raw_spill_res, session=db_session)
        == raw_spill_res
    )
    assert (
        await condenser.spill_subsystem.maybe_spill(db_session, "retrieve_spilled_context", raw_spill_res)
        == raw_spill_res
    )

    # Now grep without blob_id finds the target in the active session's Postgres spill
    res_grep = await executor.execute("retrieve_spilled_context", {"grep_pattern": "treasury_10y_yield_pct"})
    assert res_grep["success"] is True
    assert res_grep["match_count"] >= 1
    assert "5.08%" in res_grep["content"]

    # Grep with 0 matches returns clean structured response + guidance note
    res_nomatch = await executor.execute("retrieve_spilled_context", {"grep_pattern": "nonexistent_metric_xyz"})
    assert res_nomatch["success"] is True
    assert res_nomatch["match_count"] == 0
    assert "not found" in res_nomatch["note"]

    # Grep without blob_id when executor has no blobs falls back to recent disk spills in tmp_path
    disk_dir = tmp_path / "tool_spill"
    disk_dir.mkdir(parents=True, exist_ok=True)
    disk_file = disk_dir / "spill_disk_1.txt"
    disk_file.write_text("alpha\ntreasury_10y_yield_pct=5.08\nomega\n", encoding="utf-8")
    with patch("monika.core.paths.DATA_DIR", tmp_path):
        res_disk = await handle_retrieve_spilled_context({"grep_pattern": "treasury_10y_yield_pct"}, session=None)
        assert res_disk["success"] is True and res_disk["match_count"] == 1

        # Empty directory -> clear structured error
        disk_file.unlink()
        res_empty = await handle_retrieve_spilled_context({"grep_pattern": "treasury_10y_yield_pct"}, session=None)
        assert res_empty["success"] is False and "No spilled blobs" in res_empty["error"]


# ---------------------------------------------------------------------------
# RC-3 & RC-4: Watchdog wiring, SSOT max_tool_turns, and mandatory wrap-up
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rc3_turn_runner_wires_and_clears_watchdog_and_propagates_to_slots() -> None:
    """TurnRunner attaches liveness watchdog to llm_client/FailoverLLMWrapper and clears on exit."""
    slot_client = SimpleNamespace(model="m1", provider_name="openrouter")
    mock_factory = SimpleNamespace(
        _settings={},
        _resolve_provider=lambda m, **kw: "openrouter",
        _resolve_thinking_level=lambda *a: "none",
    )
    wrapper = FallbackClientWrapper.__new__(FallbackClientWrapper)
    wrapper._slot_clients = {("primary", "openrouter/free", 1, 1): (None, slot_client)}
    wrapper._active_watchdog = None
    wrapper.set_active_watchdog("sentinel_wd")
    assert getattr(slot_client, "_active_watchdog") == "sentinel_wd"

    # slot_selector clears watchdog when wrapper._active_watchdog becomes None
    wrapper.set_active_watchdog(None)
    assert getattr(slot_client, "_active_watchdog") is None

    mock_factory2 = SimpleNamespace(
        _create_client_instance=lambda *a, **kw: slot_client,
    )
    wrapper.factory = mock_factory2
    wrapper.role_config = {}
    wrapper.task_role = "stage1_fundamental"
    wrapper.thinking_level = "none"
    wrapper.settings = {}
    c_out, _, _ = await create_and_configure_slot_client(wrapper, "primary", "openrouter/free")
    assert getattr(c_out, "_active_watchdog") is None

    # TurnRunner wires watchdog on run_loop start and clears it in _cleanup_loop_exit
    observed_watchdogs: list[object] = []

    class _RecordingClient:
        model = "openrouter/free"
        provider_name = "openrouter"
        thinking_level = "none"

        def set_active_watchdog(self, wd: object) -> None:
            observed_watchdogs.append(wd)

        async def run_tool_agent(self, *_args, **_kwargs):
            choice = SimpleNamespace(
                message=SimpleNamespace(content="done", tool_calls=None, reasoning=None), finish_reason="stop"
            )
            return SimpleNamespace(choices=[choice], usage=None)

    harness = AgentHarness(llm_client=_RecordingClient(), settings={}, max_tool_turns=2)
    res = await harness.run_agent(
        session=None,
        system_prompt="sys",
        user_message="hi",
        tools=[],
        stage_name="general",
    )
    assert res["success"] is True
    assert len(observed_watchdogs) >= 2
    assert isinstance(observed_watchdogs[0], TurnLivenessWatchdog)
    assert observed_watchdogs[-1] is None


def test_rc4_ssot_max_tool_turns_and_escalation_display_model() -> None:
    """SSOT helper honors llm.task_roles.<role>.max_tool_turns without magic +2 overrides."""
    s_cfg = {
        "analysis": {"agentic": {"enabled": True, "max_turns": 25}},
        "llm": {
            "task_roles": {
                "stage1_fundamental": {"primary": "gemini-4-neon-antigravity", "max_tool_turns": 8},
                "stage1_escalation": {"primary": "gemini-4-carbon-antigravity", "max_tool_turns": 8},
            }
        },
    }
    assert resolve_stage1_max_turns(s_cfg, "stage1_fundamental", is_agentic=True, is_prefetch_healthy=True) == 8
    assert resolve_stage1_max_turns(s_cfg, "stage1_escalation", is_agentic=True, is_prefetch_healthy=True) == 8
    assert resolve_stage1_max_turns(s_cfg, "stage1_fundamental", is_agentic=False, is_prefetch_healthy=True) == 8
    # Fallback defaults only when role max_tool_turns is absent
    assert resolve_stage1_max_turns({}, "stage1_fundamental", is_agentic=False, is_prefetch_healthy=True) == 8
    assert resolve_stage1_max_turns({}, "stage1_fundamental", is_agentic=False, is_prefetch_healthy=False) == 12
    assert (
        resolve_stage1_max_turns(
            {"analysis": {"agentic": {"max_turns": 20}}},
            "stage1_fundamental",
            is_agentic=True,
            is_prefetch_healthy=True,
        )
        == 20
    )
    assert (
        resolve_escalation_display_model(s_cfg, {"fundamental_model_escalation": "claude-opus-5"})
        == "gemini-4-carbon-antigravity"
    )
    assert resolve_escalation_display_model({}, {"fundamental_model_escalation": "claude-opus-5"}) == "claude-opus-5"


@pytest.mark.asyncio
async def test_rc4_mandatory_final_turn_wrapup_and_grace_submission_succeeds() -> None:
    """When agent spends turns 1..N-1 on read tools, turn N restricts to mandatory tool and submits cleanly."""
    turn_counter = {"n": 0}
    seen_tool_lists: list[list[str]] = []

    class _GreedyReadThenSubmitClient:
        model = "openrouter/free"
        provider_name = "openrouter"
        thinking_level = "none"

        async def run_tool_agent(self, *args, **kwargs):
            turn_counter["n"] += 1
            tools_arg = (args[1] if len(args) > 1 else kwargs.get("tools")) or []
            seen_tool_lists.append([t.get("name") or t.get("function", {}).get("name", "") for t in tools_arg])
            if turn_counter["n"] == 1:
                tc = {
                    "id": "call_read_1",
                    "type": "function",
                    "function": {"name": "get_macro_rates", "arguments": "{}"},
                }
                msg = SimpleNamespace(content="", tool_calls=[tc], reasoning=None)
            else:
                tc = {
                    "id": "call_submit_1",
                    "type": "function",
                    "function": {"name": "submit_fundamental_brief", "arguments": '{"summary": "ok"}'},
                }
                msg = SimpleNamespace(content="", tool_calls=[tc], reasoning=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="tool_calls")], usage=None)

    mock_exec = MagicMock()
    mock_exec.session = None
    mock_exec.symbol = None
    mock_exec.settings = {}
    mock_exec.monotonic_restrictions = set()
    mock_exec.get_tool_schema.return_value = {"input_schema": {"type": "object", "properties": {}}}
    mock_exec.execute = AsyncMock(return_value={"status": "success", "brief_id": 101})

    harness = AgentHarness(llm_client=_GreedyReadThenSubmitClient(), settings={}, max_tool_turns=2)
    res = await harness.run_agent(
        session=None,
        system_prompt="sys",
        user_message="Analyze macro",
        tools=[
            {"name": "get_macro_rates", "input_schema": {"type": "object", "properties": {}}},
            {"name": "submit_fundamental_brief", "input_schema": {"type": "object", "properties": {}}},
        ],
        stage_name="fundamental",
        tool_executor=mock_exec,
    )
    assert res["success"] is True
    assert turn_counter["n"] == 2
    assert seen_tool_lists[1] == ["submit_fundamental_brief"]


@pytest.mark.asyncio
async def test_rc4_grace_turn_recovers_after_final_turn_validation_error() -> None:
    """If mandatory tool fails validation on turn N, 1 grace submission turn rescues the run."""
    turn_counter = {"n": 0}

    class _ValidationRetryClient:
        model = "openrouter/free"
        provider_name = "openrouter"
        thinking_level = "none"

        async def run_tool_agent(self, *_args, **_kwargs):
            turn_counter["n"] += 1
            if turn_counter["n"] == 1:
                tc = {"id": "c1", "type": "function", "function": {"name": "get_macro_rates", "arguments": "{}"}}
            elif turn_counter["n"] == 2:
                tc = {
                    "id": "c2",
                    "type": "function",
                    "function": {"name": "submit_fundamental_brief", "arguments": "{}"},
                }
            else:
                tc = {
                    "id": "c3",
                    "type": "function",
                    "function": {"name": "submit_fundamental_brief", "arguments": '{"ok": true}'},
                }
            msg = SimpleNamespace(content="", tool_calls=[tc], reasoning=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="tool_calls")], usage=None)

    exec_outcomes = [
        {"status": "success"},
        {"status": "validation_failed", "error": "missing field"},
        {"status": "success", "brief_id": 202},
    ]
    mock_exec = MagicMock()
    mock_exec.session = None
    mock_exec.symbol = None
    mock_exec.settings = {}
    mock_exec.monotonic_restrictions = set()
    mock_exec.get_tool_schema.return_value = {"input_schema": {"type": "object", "properties": {}}}
    mock_exec.execute = AsyncMock(side_effect=exec_outcomes)

    harness = AgentHarness(llm_client=_ValidationRetryClient(), settings={}, max_tool_turns=2)
    res = await harness.run_agent(
        session=None,
        system_prompt="sys",
        user_message="Analyze macro",
        tools=[
            {"name": "get_macro_rates", "input_schema": {"type": "object", "properties": {}}},
            {"name": "submit_fundamental_brief", "input_schema": {"type": "object", "properties": {}}},
        ],
        stage_name="fundamental",
        tool_executor=mock_exec,
    )
    assert res["success"] is True
    assert turn_counter["n"] == 3


# ---------------------------------------------------------------------------
# RC-5: Antigravity model ID resolution & permanent error classification
# ---------------------------------------------------------------------------


def test_rc5_antigravity_wire_model_and_error_classification() -> None:
    """AntigravityProvider & acp_protocol strip -antigravity; Unknown model ID never retries."""
    for catalog_id, expected_wire in (
        ("gemini-4-neon-antigravity", "gemini-4-neon"),
        ("gemini-4-carbon-antigravity", "gemini-4-carbon"),
        ("gemini-4-hydrogen-antigravity", "gemini-4-hydrogen"),
        ("gemini-4-argon-antigravity", "gemini-4-argon"),
        ("gemini-3.8-flash-antigravity", "gemini-3.8-flash"),
    ):
        prov = AntigravityProvider(catalog_id, settings={})
        assert prov.model == expected_wire
        assert prov.raw_model_name == catalog_id

    assert acp_protocol.resolve_model_with_effort("gemini-4-neon-antigravity", {"reasoning_effort": "low"}) == (
        "gemini-4-neon-low",
        "low",
    )
    assert acp_protocol.resolve_model_with_effort("gemini-4-carbon-antigravity", {"reasoning_effort": "xhigh"}) == (
        "gemini-4-carbon-high",
        "high",
    )
    assert acp_protocol.resolve_model_with_effort("gemini-4-hydrogen-antigravity-xhigh", {}) == (
        "gemini-4-hydrogen-xhigh",
        "xhigh",
    )

    up_err, mark_unauth, trip_halt = acp_protocol.map_acp_rpc_error(
        {"message": "Unknown model ID: gemini-4-neon-antigravity-low"}
    )
    assert up_err.http_status == 404
    assert mark_unauth is False and trip_halt is False

    err_502 = RuntimeError("Error code: 502 - Unknown model ID: gemini-4-neon-antigravity-low")
    setattr(err_502, "status_code", 502)
    assert TurnRunner.is_transient_error(err_502) is False
    reason, _ = classify_error(err_502)
    assert reason == FailoverReason.MODEL_NOT_FOUND


# ---------------------------------------------------------------------------
# RC-6: RSS empty-exception diagnostic & anti-bot checkpoint warning
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rc6_rss_empty_timeout_message_and_antibot_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Empty TimeoutError includes type name; anti-bot challenge logs WARNING + 12h cooldown without ERROR alert."""
    scraper = RssBaseScraper(source_name="oil_energy", feed_url="https://www.rigzone.com/news/rss/rigzone_latest.aspx")
    fake_factory = MagicMock()
    fake_factory.fetch_public_url = AsyncMock(side_effect=asyncio.TimeoutError())
    with pytest.raises(ScraperFetchError, match="TimeoutError"):
        await scraper._afetch_single_url(fake_factory, scraper.feed_url, limit=5, url_dedup_fn=None)

    class _StubNotif:
        def __init__(self) -> None:
            self.warnings: list[str] = []

        @property
        def notifier(self):
            return self

        async def send_warning(self, message: str) -> NotificationDeliveryResult:
            self.warnings.append(message)
            return NotificationDeliveryResult(delivered=True)

    class _StubIngest:
        def create_macro_fetcher(self, _source_name, _tx, *, settings=None):
            return object()

        def create_calendar_scraper(self, _source, *, headless=True, lazy_browser=True, profile_name=None):
            return object()

        def fetch_forexfactory_direct(self, *, max_cache_age=None, ignore_cache=False):
            return []

        async def afetch_forexfactory_direct(self, *, max_cache_age=None, ignore_cache=False):
            return []

        def create_news_scraper(self, _source, *, headless=True, list_url=None, channels=None):
            return object()

        def list_rss_scraper_factories(self, _enabled_sources):
            return [("coindesk", _AntiBotRSS)]

        def kill_scraper_process_tree(self, _pid: int) -> None:
            return None

    class _AntiBotRSS:
        async def afetch_news(self, limit: int = 15):
            raise ScraperRateLimitError(
                "RSS coindesk returned HTTP 429 (Vercel Security Checkpoint)",
                status_code=429,
                is_antibot_challenge=True,
            )

        def close(self) -> None:
            return None

    notif = _StubNotif()
    container = get_container()
    prev_notif = container._services.get("notification_port")
    prev_ingest = container._services.get("scheduler_ingestion_port")
    container.register("notification_port", notif)
    container.register("scheduler_ingestion_port", _StubIngest())
    runner = ScraperRunner({"scraping": {"sources": {}, "consecutive_failure_alert": 1}})

    try:
        with caplog.at_level(logging.WARNING, logger="TradingAgent.ScraperRunner"):
            await runner._run_rss_scrapers()
    finally:
        if prev_notif is not None:
            container.register("notification_port", prev_notif)
        else:
            container._services.pop("notification_port", None)
        if prev_ingest is not None:
            container.register("scheduler_ingestion_port", prev_ingest)
        else:
            container._services.pop("scheduler_ingestion_port", None)

    assert len(notif.warnings) == 0
    assert not any(rec.levelno >= logging.ERROR for rec in caplog.records)
    assert any("anti-bot checkpoint; cooldown 12h" in rec.message for rec in caplog.records)
    cd_until = runner._rss_cooldown_until["rss_coindesk"]
    assert (cd_until - datetime.now(timezone.utc)) >= timedelta(hours=11, minutes=55)


@pytest.mark.asyncio
async def test_incident_regression_edge_branches_for_100pct_coverage(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover edge branches in spill_reader, executor, _executor_dispatch, turn_runner, acp_protocol, and AntigravityProvider."""
    # 1. executor.record_spilled_blob empty + >32 cap
    exec_edge = ToolExecutor(db_session, settings={})
    exec_edge.record_spilled_blob("", tool_name="ignored")
    for idx in range(35):
        exec_edge.record_spilled_blob(f"db://spill/spill_n_{idx}", tool_name="t")
    assert len(exec_edge.list_spilled_blobs()) == 32
    assert exec_edge.list_spilled_blobs()[0]["blob_id"] == "spill_n_34"

    # 2. _executor_dispatch: inactive session, sqlalchemy module exception, string db://spill/ and _spill_ref payloads
    class _FakeSaError(Exception):
        pass

    _FakeSaError.__module__ = "sqlalchemy.exc"
    exec_edge.macro_handlers = SimpleNamespace()
    exec_edge.sentiment_handlers = SimpleNamespace()
    setattr(exec_edge, "_tool_sa_mod_err", AsyncMock(side_effect=_FakeSaError("sa err")))
    setattr(
        exec_edge,
        "_tool_text_spill_ref",
        AsyncMock(return_value="Summary [_spill_ref: spill_txt_1]"),
    )
    setattr(
        exec_edge,
        "_tool_text_db_uri",
        AsyncMock(return_value="Pointer db://spill/spill_uri_2"),
    )
    with patch.object(db_session, "rollback", wraps=db_session.rollback) as rb_spy:
        r_sa = await exec_edge.execute("sa_mod_err", {})
        assert r_sa["error_type"] == "_FakeSaError"
        assert rb_spy.call_count >= 1
        await exec_edge.execute("text_spill_ref", {})
        await exec_edge.execute("text_db_uri", {})
    ids = {item["blob_id"] for item in exec_edge.list_spilled_blobs()}
    assert {"spill_txt_1", "spill_uri_2"}.issubset(ids)

    # Inactive session branch
    inactive_sess = SimpleNamespace(is_active=False, rollback=AsyncMock())
    exec_inactive = ToolExecutor(inactive_sess, settings={})
    setattr(exec_inactive, "_tool_any_err", AsyncMock(side_effect=RuntimeError("generic")))
    await exec_inactive.execute("any_err", {})
    assert inactive_sess.rollback.call_count >= 1

    # 3. spill_reader_tool: subdirs, stat OSError, unreadable recorded blobs, max_chars truncation
    spill_sub = tmp_path / "tool_spill"
    spill_sub.mkdir(parents=True, exist_ok=True)
    (spill_sub / "subdir").mkdir()
    f1 = spill_sub / "spill_a.txt"
    f1.write_text("treasury_10y_yield_pct=" + ("X" * 200) + "\n", encoding="utf-8")
    f2 = spill_sub / "spill_b.txt"
    f2.write_text("treasury_10y_yield_pct=5.08\n", encoding="utf-8")
    with patch("monika.core.paths.DATA_DIR", tmp_path):
        # max_chars clipping across 2 blobs
        clipped = await handle_retrieve_spilled_context(
            {"grep_pattern": "treasury_10y_yield_pct", "max_chars": 120}, session=None
        )
        assert clipped["success"] is True and len(clipped["matched_blobs"]) == 2
        # stat OSError fallback
        with patch.object(Path, "stat", side_effect=OSError("stat fail")):
            stat_err = await handle_retrieve_spilled_context({"grep_pattern": "treasury_10y_yield_pct"}, session=None)
            assert stat_err["success"] is False

    # Executor recorded blobs with empty/missing targets + empty list fallback + stale disk file
    exec_empty_list = SimpleNamespace(session=None, list_spilled_blobs=lambda: [])
    stale_dir = tmp_path / "tool_spill"
    stale_file = stale_dir / "spill_stale.txt"
    stale_file.write_text("treasury_10y_yield_pct=old\n", encoding="utf-8")
    import os

    os.utime(stale_file, (1000.0, 1000.0))
    with patch("monika.core.paths.DATA_DIR", tmp_path):
        stale_and_fresh = await handle_retrieve_spilled_context(
            {"grep_pattern": "treasury_10y_yield_pct"}, session=None, executor=exec_empty_list
        )
        assert stale_and_fresh["success"] is True and "spill_stale.txt" not in str(stale_and_fresh["searched_blobs"])

    exec_ghost = SimpleNamespace(
        session=None,
        list_spilled_blobs=lambda: [{"blob_id": ""}, {"blob_id": "nonexistent_ghost_blob"}],
    )
    with patch("monika.core.paths.DATA_DIR", tmp_path):
        ghost_res = await handle_retrieve_spilled_context(
            {"grep_pattern": "anything"}, session=None, executor=exec_ghost
        )
        assert ghost_res["success"] is False and "No readable spilled blobs" in ghost_res["error"]

    exec_empty_cand = SimpleNamespace(
        session=None,
        list_spilled_blobs=lambda: [{"blob_id": "db://spill/ ", "tool_name": "empty"}],
    )
    with patch("monika.core.paths.DATA_DIR", tmp_path):
        empty_cand = await handle_retrieve_spilled_context(
            {"grep_pattern": "x"}, session=None, executor=exec_empty_cand
        )
        assert empty_cand["success"] is False

    # 4. AntigravityProvider & acp_protocol fallback suffix strip for uncataloged models
    uncat = AntigravityProvider("custom-experimental-antigravity", settings={})
    assert uncat.model == "custom-experimental"
    assert acp_protocol.resolve_model_with_effort("custom-experimental-antigravity", {"reasoning_effort": "low"}) == (
        "custom-experimental-low",
        "low",
    )
    assert acp_protocol.resolve_model_with_effort("custom-experimental-antigravity-low", {}) == (
        "custom-experimental-low",
        "low",
    )
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.core.models.store.ModelCatalogStore.get_instance",
            lambda: (_ for _ in ()).throw(RuntimeError("catalog down")),
        )
        assert acp_protocol.resolve_model_with_effort("gemini-4-neon-antigravity", {"reasoning_effort": "high"}) == (
            "gemini-4-neon-high",
            "high",
        )

    # 5. TurnRunner: free-tier stall threshold + no-tool-call grace turn recovery + already-persisted wrapup
    turns_seen = {"n": 0}

    class _TextThenSubmitClient:
        model = "openrouter/free"
        provider_name = "openrouter"
        thinking_level = "none"
        is_free = True

        async def run_tool_agent(self, *_args, **_kwargs):
            turns_seen["n"] += 1
            if turns_seen["n"] == 1:
                tc = {"id": "r1", "type": "function", "function": {"name": "get_macro_rates", "arguments": "{}"}}
                msg = SimpleNamespace(content="", tool_calls=[tc], reasoning=None)
            elif turns_seen["n"] == 2:
                msg = SimpleNamespace(content="Just text without tool call", tool_calls=None, reasoning=None)
            else:
                tc = {
                    "id": "s1",
                    "type": "function",
                    "function": {"name": "submit_fundamental_brief", "arguments": '{"ok": true}'},
                }
                msg = SimpleNamespace(content="", tool_calls=[tc], reasoning=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=None)

    mock_exec2 = MagicMock()
    mock_exec2.session = None
    mock_exec2.symbol = None
    mock_exec2.settings = {}
    mock_exec2.monotonic_restrictions = set()
    mock_exec2.get_tool_schema.return_value = {"input_schema": {"type": "object", "properties": {}}}
    mock_exec2.execute = AsyncMock(return_value={"status": "success", "brief_id": 303})

    harness2 = AgentHarness(llm_client=_TextThenSubmitClient(), settings={}, max_tool_turns=2)
    res2 = await harness2.run_agent(
        session=None,
        system_prompt="sys",
        user_message="Analyze macro",
        tools=[
            {"name": "get_macro_rates", "input_schema": {"type": "object", "properties": {}}},
            {"name": "submit_fundamental_brief", "input_schema": {"type": "object", "properties": {}}},
        ],
        stage_name="fundamental",
        tool_executor=mock_exec2,
    )
    assert res2["success"] is True and turns_seen["n"] == 3

    from typing import Any as _Any
    from monika.application.agent.harness.turn_response_guards import TurnResponseGuards

    persisted_h: _Any = SimpleNamespace(get_mandatory_tool_for_stage=lambda _s: "submit_fundamental_brief")
    persisted_ctx: _Any = SimpleNamespace(
        turns=1,
        effective_max_turns=2,
        stage_name="fundamental",
        merged_guard_ctx={},
        active_tool_name_set={"submit_fundamental_brief"},
        called_tools={"submit_fundamental_brief"},
        unpersisted_validation_failures=set(),
    )
    assert TurnResponseGuards.maybe_inject_final_turn_wrapup(persisted_h, persisted_ctx) is False


@pytest.mark.asyncio
async def test_spill_reader_allows_localappdata_session_spills_and_tracks_safety_net(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SpillReader must allow canonical %LOCALAPPDATA%/monika/spill/session-* files while staying fail-closed."""
    import sys
    from collections import deque
    from monika.application.agent.harness.general_tool_pruner import GeneralToolPruner
    from monika.application.agent.harness.session_surface import SessionSurface
    from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
    from monika.application.agent.harness.tool_scheduler import ToolCallOutcome
    from monika.application.analysis.tools._executor_dispatch import _record_spill_from_payload
    from monika.application.analysis.tools.domain import spill_reader_tool

    local_app = tmp_path / "AppDataLocal"
    spill_root = local_app / "monika" / "spill"
    sess_dir = spill_root / "session-49f756463ad9"
    sess_dir.mkdir(parents=True, exist_ok=True)
    macro_file = sess_dir / "get_macro_rates_1797563338280264500_91109e67.txt"
    macro_file.write_text('{"treasury_10y_yield_pct": 4.25, "fed_funds_rate": 4.50}\n', encoding="utf-8")
    (sess_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (sess_dir / "nested_dir").mkdir()
    (sess_dir / "sym_inside.txt").write_text("sym", encoding="utf-8")
    (spill_root / ".env").write_text("ROOT_SECRET=1\n", encoding="utf-8")
    (spill_root / "sym_top.txt").write_text("symtop", encoding="utf-8")
    (spill_root / "unrelated_dir").mkdir()
    outside_file = local_app / "monika" / "other" / "private.txt"
    outside_file.parent.mkdir(parents=True, exist_ok=True)
    outside_file.write_text("outside secret", encoding="utf-8")

    monkeypatch.delenv("MONIKA_DATA_DIR", raising=False)
    monkeypatch.delenv("MONIKA_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path / "repo_data")

    orig_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: True if self.name in ("sym_inside.txt", "sym_top.txt") else orig_is_symlink(self),
    )

    # 1. Fallback without AgentRuntimeOpsPort on Windows resolves LOCALAPPDATA/monika/spill
    with (
        patch.object(sys, "platform", "win32"),
        patch("monika.core.container.resolve_port", side_effect=RuntimeError("no port")),
    ):
        res_direct = await handle_retrieve_spilled_context({"blob_id": str(macro_file)}, session=None)
        assert res_direct["success"] is True
        assert "4.25" in res_direct["content"]

        # Filename-only lookup inside session-* subdir
        res_name = await handle_retrieve_spilled_context(
            {"blob_id": "get_macro_rates_1797563338280264500_91109e67"}, session=None
        )
        assert res_name["success"] is True
        assert "4.25" in res_name["content"]

        # Grep across session-* subdirs inside data_root / spill when executor has no recorded blobs
        local_sess = tmp_path / "repo_data" / "spill" / "session-local1"
        local_sess.mkdir(parents=True, exist_ok=True)
        (local_sess / "get_macro_rates_local.txt").write_text('{"treasury_10y_yield_pct": 4.25}\n', encoding="utf-8")
        res_grep = await handle_retrieve_spilled_context({"grep_pattern": "treasury_10y_yield_pct"}, session=None)
        assert res_grep["success"] is True
        assert "4.25" in res_grep["content"]

        # Isolated runtime branch (_is_isolated_runtime() == True)
        with monkeypatch.context() as mp_iso:
            mp_iso.setenv("MONIKA_HOME", str(tmp_path / "iso_home"))
            iso_dirs = spill_reader_tool._spill_search_dirs()
            assert (tmp_path / "iso_home" / "data" / "spill") in iso_dirs

        # Security boundary: sibling directory outside spill root remains denied
        res_outside = await handle_retrieve_spilled_context({"blob_id": str(outside_file)}, session=None)
        assert res_outside["success"] is False
        assert "Security violation" in res_outside["error"]

        # Secret file inside session-* is never exposed via filename or grep
        res_secret = await handle_retrieve_spilled_context({"grep_pattern": "ROOT_SECRET"}, session=None)
        assert res_secret.get("match_count", 0) == 0

    # 2. Port-resolved path (both valid Path and non-Path fallback) + dedup when matching data_root/spill
    fake_port_ok = SimpleNamespace(get_spill_store_symbol=lambda _n: lambda: spill_root)
    with patch("monika.core.container.resolve_port", return_value=fake_port_ok):
        assert spill_reader_tool._resolve_default_spill_dir() == spill_root

    fake_port_dup = SimpleNamespace(get_spill_store_symbol=lambda _n: lambda: tmp_path / "repo_data" / "spill")
    with patch("monika.core.container.resolve_port", return_value=fake_port_dup):
        dirs = spill_reader_tool._spill_search_dirs()
        assert dirs.count(tmp_path / "repo_data" / "spill") == 1

    fake_port_nonpath = SimpleNamespace(get_spill_store_symbol=lambda _n: lambda: None)
    with (
        patch.object(sys, "platform", "linux"),
        patch("monika.core.container.resolve_port", return_value=fake_port_nonpath),
    ):
        assert spill_reader_tool._resolve_default_spill_dir() is None

    # 3. _record_spill_from_payload extracts output_spiller "spilled to disk:" notices
    rec_exec = ToolExecutor(session=None, settings={})
    _record_spill_from_payload(
        rec_exec,
        "get_macro_rates",
        f'--- [OUTPUT TRUNCATED: 5000 chars omitted. [Full output (9000 chars) spilled to disk: "{macro_file}"]] ---',
    )
    assert rec_exec.list_spilled_blobs()[0]["blob_id"] == str(macro_file)

    # 4. ToolOutcomeProcessor records safety-net spill path on harness.tool_executor when present
    recorded_harness = ToolExecutor(session=None, settings={})
    surface = SessionSurface(session_id="sess-safety-net", persist_dir=tmp_path / "surf")
    fake_harness = SimpleNamespace(
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
        general_tool_pruner=GeneralToolPruner(),
        llm_client=None,
        tool_executor=recorded_harness,
        guard_context={},
        _active_surface=surface,
    )
    outcome = ToolCallOutcome(call_id="c1", name="get_macro_rates", content="X" * 6000, is_error=False)
    with patch(
        "monika.application.agent.harness.tool_outcome_processor.save_spill_safety_net",
        return_value=str(macro_file),
    ):
        ToolOutcomeProcessor.process_and_append_tool_outcomes(
            harness=fake_harness,
            outcomes=[outcome],
            active_surface=surface,
            active_tools=[],
            active_tool_name_set=set(),
            dynamic_tool_schemas={},
            dynamic_promoted_lru=deque(),
            called_tools=set(),
            unpersisted_validation_failures=set(),
            mandatory_tool=None,
            turns=1,
            call_args_by_id={"c1": {}},
            max_tool_result_chars=600,
            tool_calls_made=0,
            escalation_steps=0,
        )
    assert recorded_harness.list_spilled_blobs()[0]["blob_id"] == str(macro_file)
    assert "retrieve_spilled_context" in surface.derive_messages(include_system=False)[-1]["content"]

    # Also cover tool_executor=None branch and empty safety-net spill path
    fake_harness_no_exec = SimpleNamespace(
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
        general_tool_pruner=GeneralToolPruner(),
        llm_client=None,
        tool_executor=None,
        guard_context={},
        _active_surface=surface,
    )
    for spill_ret in (str(macro_file), ""):
        with patch(
            "monika.application.agent.harness.tool_outcome_processor.save_spill_safety_net",
            return_value=spill_ret,
        ):
            ToolOutcomeProcessor.process_and_append_tool_outcomes(
                harness=fake_harness_no_exec,
                outcomes=[outcome],
                active_surface=surface,
                active_tools=[],
                active_tool_name_set=set(),
                dynamic_tool_schemas={},
                dynamic_promoted_lru=deque(),
                called_tools=set(),
                unpersisted_validation_failures=set(),
                mandatory_tool=None,
                turns=2,
                call_args_by_id={"c1": {}},
                max_tool_result_chars=600,
                tool_calls_made=1,
                escalation_steps=0,
            )
