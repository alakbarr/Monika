"""Full statement and branch coverage tests for agent_loop, turn_lease_manager, compressor, and task_registry."""

from __future__ import annotations

import asyncio
import functools
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent import (
    agent_loop,
    task_registry,
    three_part_context_compressor,
    turn_lease_manager,
)


# ---------------------------------------------------------------------------
# agent_loop.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_loop_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = agent_loop.SystemAgentLoop(settings={"paper_trading": {"enabled": True}})

    # ESTOP active blocks execution
    monkeypatch.setattr("monika.application.agent.estop.is_estop_active", lambda: True)
    with pytest.raises(RuntimeError, match="ESTOP"):
        await loop.execute_ad_hoc_analysis("XAUUSD")
    monkeypatch.setattr("monika.application.agent.estop.is_estop_active", lambda: False)

    # Empty / invalid symbols + non-str/non-iterable symbol
    res_empty = await loop.execute_ad_hoc_analysis(["", "   "])
    assert res_empty["success"] is False
    res_int = await loop.execute_ad_hoc_analysis(123)
    assert res_int["success"] is False

    # Multi-symbol with duplicate + failing progress_callback + dict bull/bear + zero risk_dist
    async def bad_cb(_msg: str) -> None:
        raise RuntimeError("cb fail")

    graph_state_idx = {"n": 0}

    class _FakeGraph:
        async def ainvoke(self, state, config=None):
            graph_state_idx["n"] += 1
            sym = state["symbols"][0]
            if graph_state_idx["n"] == 1:
                return {
                    "asset_analyses": {
                        sym: {
                            "decision": "SKIP",
                            "confidence": 0.5,
                            "entry_price": 100.0,
                            "stop_loss": 100.0,
                            "take_profit": 105.0,
                            "confluence_score": None,
                        }
                    },
                    "debate_states": {
                        sym: {
                            "verified_bull_claim": {"thesis": "bull dict"},
                            "bear_dissent": {"dissent": "bear dict"},
                            "divergence_score": 0.2,
                        }
                    },
                    "investment_verdicts": {},
                }
            if graph_state_idx["n"] == 2:
                return {
                    "asset_analyses": {
                        sym: {
                            "decision": "BUY",
                            "confidence": 0.6,
                            "entry_price": 100.0,
                            "stop_loss": None,
                            "take_profit": 105.0,
                        }
                    },
                    "debate_states": {sym: {}},
                    "investment_verdicts": {},
                }
            return {
                "asset_analyses": {
                    sym: {
                        "decision": "WAIT",
                        "confidence": 0.0,
                        "entry_price": 100.0,
                        "stop_loss": "bad",
                        "take_profit": 2.0,
                    }
                },
                "debate_states": {sym: {}},
                "investment_verdicts": {},
            }

    monkeypatch.setattr(agent_loop, "build_trading_graph", lambda db_url=None: _FakeGraph())
    res_multi = await loop.execute_ad_hoc_analysis(["EUR/USD", "EURUSD", "XAUUSD", "GBPUSD"], progress_callback=bad_cb)
    assert res_multi["is_multi_symbol"] is True
    assert res_multi["success"] is True

    # Multi-symbol without progress_callback & empty formatted_summary
    class _EmptySummaryLoop(agent_loop.SystemAgentLoop):
        async def _execute_single_ad_hoc_analysis(self, **_kw):
            return {"success": False}

    es_loop = _EmptySummaryLoop(settings={"paper_trading": {"enabled": True}})
    assert (await es_loop.execute_ad_hoc_analysis(["EURUSD", "XAUUSD"], progress_callback=None))[
        "formatted_summary"
    ] == ""

    # Summary with WAIT / non-empty bull / empty theses
    summary = loop._build_executive_summary(
        symbol="GBPUSD",
        decision="WAIT",
        confidence=0.8,
        confluence=None,
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        rr_ratio=None,
        rationale="notes",
        bull_thesis="",
        bear_thesis="",
        divergence=0.1,
    )
    assert "Stand Aside" in summary
    summary_b = loop._build_executive_summary(
        symbol="USDJPY",
        decision="SELL",
        confidence=0.8,
        confluence=5,
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        rr_ratio=None,
        rationale="notes",
        bull_thesis="bull only",
        bear_thesis="",
        divergence=0.1,
    )
    assert "*Bull*" in summary_b

    summary2 = loop._build_executive_summary(
        symbol="USDJPY",
        decision="SELL",
        confidence=0.8,
        confluence=5,
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        rr_ratio=None,
        rationale="notes",
        bull_thesis="",
        bear_thesis="bear only",
        divergence=0.1,
    )
    assert "*Bear*" in summary2


# ---------------------------------------------------------------------------
# turn_lease_manager.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_lease_manager_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    turn_lease_manager.SymbolTurnLeaseManager.reset()

    # Weakref TypeError fallback (int has no weakref) & active_harness setter
    lease = turn_lease_manager.SymbolLease("EUR/USD", "h1", ttl_seconds=60.0, active_harness=42)
    assert lease.active_harness == 42
    lease.active_harness = None
    assert lease.active_harness is None

    mgr = turn_lease_manager.get_symbol_lease_manager()
    # _get_lock outside running loop branch
    orig_get_running = asyncio.get_running_loop
    try:
        turn_lease_manager.asyncio.get_running_loop = lambda: (_ for _ in ()).throw(RuntimeError("no loop"))
        mgr._lock = None
        assert mgr._get_lock() is not None
    finally:
        turn_lease_manager.asyncio.get_running_loop = orig_get_running

    # Empty symbol rejected
    assert await mgr.acquire_lease("", "h1") is False

    # hold_lease acquired=True & acquired=False
    async with mgr.hold_lease("XAUUSD", "h1", ttl_seconds=60.0) as got:
        assert got is True
        async with mgr.hold_lease("XAUUSD", "h2", ttl_seconds=60.0) as got2:
            assert got2 is False
        assert await mgr.attach_harness_for_symbol("XAUUSD", object()) is True
        assert await mgr.attach_harness("XAUUSD", "h1", object()) is True
        assert await mgr.attach_harness("XAUUSD", "other", object()) is False
        assert await mgr.coalesce_event("XAUUSD", "ev") is False  # no enqueue_steering

    assert await mgr.attach_harness_for_symbol("UNKNOWN", object()) is False
    assert await mgr.release_lease("UNKNOWN", "h1") is False

    # Expired lease in coalesce_event
    mgr._leases["GBPUSD"] = turn_lease_manager.SymbolLease("GBPUSD", "h1", ttl_seconds=-1.0)
    assert await mgr.coalesce_event("GBPUSD", "ev") is False

    turn_lease_manager.SymbolTurnLeaseManager.reset()


# ---------------------------------------------------------------------------
# three_part_context_compressor.py
# ---------------------------------------------------------------------------


def test_three_part_compressor_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    comp = three_part_context_compressor.ThreePartContextCompressor(
        protect_first_n=1,
        protect_last_n=1,
        max_tool_output_chars=20,
        compression_threshold_tokens=5,
        domain_profile="coding",
    )

    # estimate_tokens with list content
    toks = comp.estimate_tokens(
        [{"role": "user", "content": [{"text": "abcd1234"}, {"other": 1}]}, {"role": "user", "content": 123}]
    )
    assert toks == 2

    # prune_tool_results_determinist with short / non-str content
    pruned, saved = comp.prune_tool_results_determinist(
        [
            {"role": "tool", "content": "short"},
            {"role": "tool", "content": 42},
            {"role": "tool", "content": "x" * 100},
        ]
    )
    assert saved > 0 and len(pruned) == 3

    # micro_compact_exchange: short list
    short_msgs = [{"role": "user", "content": "hi"}]
    assert comp.micro_compact_exchange(short_msgs) is short_msgs

    # micro_compact_exchange: consecutive roles merge + tool_calls + summarizer ok + summarizer error
    msgs_micro = [
        {"role": "user", "content": "head"},
        {"role": "assistant", "content": "call1", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": "res1"},
        {"role": "user", "content": "sep"},
        {"role": "assistant", "content": "call2", "tool_calls": [{"id": "2"}]},
        {"role": "tool", "tool_call_id": "2", "content": "res2"},
        {"role": "assistant", "content": "tail1", "tool_calls": [{"id": "3"}]},
        {"role": "assistant", "content": "tail2"},
        {"role": "assistant", "content": "tail3", "tool_calls": [{"id": "4"}]},
    ]
    calls = {"n": 0}

    def micro_sum(txt: str) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            return "summary1"
        raise RuntimeError("sum fail")

    comp_micro = three_part_context_compressor.ThreePartContextCompressor(protect_first_n=1, protect_last_n=3)
    out_micro = comp_micro.micro_compact_exchange(msgs_micro, exchange_summarizer=micro_sum)
    assert any("summary1" in str(m.get("content", "")) for m in out_micro)
    # Without summarizer
    out_micro_none = comp_micro.micro_compact_exchange(msgs_micro, exchange_summarizer=None)
    assert len(out_micro_none) >= 2

    # compact: too few messages & below threshold
    assert comp.compact([{"role": "user", "content": "a"}]) == [{"role": "user", "content": "a"}]
    high_thresh = three_part_context_compressor.ThreePartContextCompressor(
        protect_first_n=1, protect_last_n=1, compression_threshold_tokens=999999
    )
    four_msgs = [{"role": "user", "content": "a"}] * 4
    assert high_thresh.compact(four_msgs, force=False) is four_msgs

    # compact: general_coding_research with domain_facts + summarizer_fn + tool_calls + orphaned/missing tool pairs
    middle_with_nondict = [
        {"role": "system", "content": "head"},
        {"role": "assistant", "content": "", "tool_calls": ["non_dict_tc"]},
        {"role": "assistant", "content": None, "tool_calls": ["only_non_dict"]},
        {"role": "user", "content": "tail"},
    ]
    assert len(comp.compact(middle_with_nondict, summarizer_fn=lambda _t: "ok", force=True)) > 0

    middle_rich = [
        {"role": "system", "content": "head system"},
        {"role": "user", "content": "inspect src/monika/application/agent/agent_loop.py"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "tc1", "function": {"name": "read_file", "arguments": "{}"}},
                {"name": "plain_tool", "input": "{}"},
                {},
            ],
        },
        {"role": "tool", "tool_call_id": "tc1", "content": "file content " + ("y" * 50)},
        {"role": "tool", "tool_call_id": "orphan_tc", "content": "orphan"},
        {"role": "tool", "tool_call_id": "", "content": "no_id"},
        {
            "role": "assistant",
            "content": "need missing tool",
            "tool_calls": [{"id": "missing_tc", "function": {"name": "read_file"}}],
        },
    ]
    monkeypatch.setattr(
        comp._canonical_compressor,
        "_extract_deterministic_facts",
        lambda *_a, **_kw: ["Modified: src/foo.py"],
    )
    out_sum = comp.compact(middle_rich, summarizer_fn=lambda _t: "compact summary", force=True)
    assert any("[Preserved Coding/Research Anchors]" in str(m.get("content", "")) for m in out_sum)

    # compact: summarizer_fn raises -> falls back to pruned_middle + _fix_tool_pairs drops orphan & adds stub
    out_err = comp.compact(
        middle_rich, summarizer_fn=lambda _t: (_ for _ in ()).throw(RuntimeError("llm down")), force=True
    )
    assert any("[Result pruned during context compaction]" in str(m.get("content", "")) for m in out_err)
    assert not any(m.get("tool_call_id") == "orphan_tc" for m in out_err)

    # compact: summarizer_fn=None with domain_facts, then without domain_facts
    out_facts = comp.compact(middle_rich, summarizer_fn=None, force=True)
    assert any("[Preserved Coding/Research Anchors]" in str(m.get("content", "")) for m in out_facts)
    monkeypatch.setattr(comp._canonical_compressor, "_extract_deterministic_facts", lambda *_a, **_kw: [])
    assert len(comp.compact(middle_rich, summarizer_fn=None, force=True)) > 0

    # compact: ImportError on moa_alternation
    saved_alt = sys.modules.get("monika.application.agent.moa_alternation")
    monkeypatch.setitem(sys.modules, "monika.application.agent.moa_alternation", None)
    out_no_alt = comp.compact(middle_rich, summarizer_fn=None, force=True)
    assert len(out_no_alt) > 0
    if saved_alt is not None:
        monkeypatch.setitem(sys.modules, "monika.application.agent.moa_alternation", saved_alt)


# ---------------------------------------------------------------------------
# task_registry.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_registry_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # EmergencyExitCoordinator with module whose setattr raises
    bad_mod = SimpleNamespace()

    class _ReadOnlyMod:
        def __setattr__(self, _k: str, _v: object) -> None:
            raise RuntimeError("ro")

    monkeypatch.setitem(sys.modules, "monika.application.orchestrator", _ReadOnlyMod())
    task_registry.set_emergency_exit_code(3)
    assert task_registry.get_emergency_exit_code() == 3
    task_registry.EmergencyExitCoordinator.reset()
    assert task_registry.get_emergency_exit_code() is None

    # mark_clean_shutdown error branch
    monkeypatch.setattr(task_registry, "CLEAN_SHUTDOWN_FLAG", str(tmp_path / "clean.flag"))
    monkeypatch.setattr(task_registry.os, "makedirs", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("ro")))
    task_registry.mark_clean_shutdown()

    # _safe_notify_warning & _safe_notify_critical success and failure
    notifier_ok = SimpleNamespace(send_warning=AsyncMock(), send_critical=AsyncMock())
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda *_a: SimpleNamespace(create_notifier=lambda: notifier_ok),
    )
    await task_registry._safe_notify_warning("w")
    await task_registry._safe_notify_critical("c")
    notifier_bad = SimpleNamespace(
        send_warning=AsyncMock(side_effect=RuntimeError("w")),
        send_critical=AsyncMock(side_effect=RuntimeError("c")),
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda *_a: SimpleNamespace(create_notifier=lambda: notifier_bad),
    )
    await task_registry._safe_notify_warning("w")
    await task_registry._safe_notify_critical("c")

    # _extract_task_owner variants
    assert task_registry._extract_task_owner(None) is None

    class _Owner:
        _running = False

        def m(self) -> None:
            pass

    owner = _Owner()
    p_fn = functools.partial(owner.m)
    assert task_registry._extract_task_owner(p_fn) is owner
    wrapped_fn = lambda: None
    setattr(wrapped_fn, "__wrapped__", owner.m)
    assert task_registry._extract_task_owner(wrapped_fn) is owner
    assert task_registry._extract_task_owner(functools.partial(lambda: None)) is None
    w_none = lambda: None
    setattr(w_none, "__wrapped__", lambda: None)
    assert task_registry._extract_task_owner(w_none) is None

    # Closure cell branch (and empty cell ValueError)
    def make_closure():
        closed_owner = _Owner()
        if False:
            _unused = 1

        def inner():
            return closed_owner

        return inner

    assert task_registry._extract_task_owner(make_closure()) is not None

    def make_unbound_closure():
        if False:
            late = 1

        def inner():
            return late

        return inner

    assert task_registry._extract_task_owner(make_unbound_closure()) is None

    # _run_with_restart: shutdown_event already set + finite, owner _running=False, owner status=STOPPED, owner is_running()=False
    async def plain_exit() -> None:
        return None

    ev_already = asyncio.Event()
    ev_already.set()
    await asyncio.wait_for(task_registry._run_with_restart("Aux0", plain_exit, ev_already), timeout=2.0)

    ev = asyncio.Event()
    await asyncio.wait_for(task_registry._run_with_restart("Aux1", plain_exit, ev, is_finite=True), timeout=2.0)

    o_run = SimpleNamespace(_running=False)

    async def fn_run() -> None:
        return None

    setattr(fn_run, "owner", o_run)
    await asyncio.wait_for(task_registry._run_with_restart("Aux2", fn_run, ev), timeout=2.0)

    o_stat = SimpleNamespace(status="STOPPED")

    async def fn_stat() -> None:
        return None

    setattr(fn_stat, "owner", o_stat)
    await asyncio.wait_for(task_registry._run_with_restart("Aux3", fn_stat, ev), timeout=2.0)

    o_is = SimpleNamespace(is_running=lambda: False)

    async def fn_is() -> None:
        return None

    setattr(fn_is, "owner", o_is)
    await asyncio.wait_for(task_registry._run_with_restart("Aux4", fn_is, ev), timeout=2.0)

    ev_run_true = asyncio.Event()
    o_is_true = SimpleNamespace(is_running=True)

    async def fn_is_true() -> None:
        ev_run_true.set()

    # Wait: test is_running=True once before setting shutdown_event
    ev_run_true2 = asyncio.Event()
    run_cnt = {"n": 0}

    async def fn_is_true2() -> None:
        run_cnt["n"] += 1
        if run_cnt["n"] >= 2:
            ev_run_true2.set()

    setattr(fn_is_true2, "owner", o_is_true)
    await asyncio.wait_for(
        task_registry._run_with_restart(
            "Aux4b", fn_is_true2, ev_run_true2, max_restarts=1, base_delay=0.001, max_delay=0.005
        ),
        timeout=2.0,
    )

    ev_other = asyncio.Event()
    other_cnt = {"n": 0}

    async def fn_other_owner() -> None:
        other_cnt["n"] += 1
        if other_cnt["n"] >= 2:
            ev_other.set()

    setattr(fn_other_owner, "owner", SimpleNamespace(other=1))
    await asyncio.wait_for(
        task_registry._run_with_restart(
            "Aux4c", fn_other_owner, ev_other, max_restarts=1, base_delay=0.001, max_delay=0.005
        ),
        timeout=2.0,
    )

    # _run_with_restart: clean exit unexpected -> healthy uptime reset + aux cooldown -> core max_restarts
    mono_vals = iter([0.0, 500.0, 500.0, 501.0, 502.0, 503.0])
    monkeypatch.setattr(task_registry, "_time", SimpleNamespace(monotonic=lambda: next(mono_vals, 503.0)))
    ev_core = asyncio.Event()
    await asyncio.wait_for(
        task_registry._run_with_restart(
            "MT5Client", plain_exit, ev_core, max_restarts=1, base_delay=0.001, max_delay=0.01
        ),
        timeout=2.0,
    )
    assert ev_core.is_set()

    ev_aux = asyncio.Event()
    aux_calls = {"n": 0}

    async def aux_clean_exit() -> None:
        aux_calls["n"] += 1
        if aux_calls["n"] >= 3:
            ev_aux.set()

    await asyncio.wait_for(
        task_registry._run_with_restart(
            "AuxLoop", aux_clean_exit, ev_aux, max_restarts=1, base_delay=0.001, max_delay=0.005
        ),
        timeout=2.0,
    )

    # _run_with_restart: CancelledError
    async def cancel_fn() -> None:
        raise asyncio.CancelledError()

    await asyncio.wait_for(task_registry._run_with_restart("AuxCancel", cancel_fn, asyncio.Event()), timeout=2.0)

    # _run_with_restart: permanent error CORE & AUX
    ev_perm_core = asyncio.Event()
    await asyncio.wait_for(
        task_registry._run_with_restart(
            "MT5Client", AsyncMock(side_effect=RuntimeError("AuthenticationError")), ev_perm_core
        ),
        timeout=2.0,
    )
    assert ev_perm_core.is_set()

    ev_perm_aux = asyncio.Event()
    perm_n = {"n": 0}

    async def perm_aux() -> None:
        perm_n["n"] += 1
        if perm_n["n"] >= 2:
            ev_perm_aux.set()
            return
        raise RuntimeError("invalid_api_key")

    await asyncio.wait_for(
        task_registry._run_with_restart("AuxPerm", perm_aux, ev_perm_aux, max_delay=0.005),
        timeout=2.0,
    )

    # _run_with_restart: transient error with LONG_RETRY_ERRORS, max_restarts CORE & AUX, and shutdown_event set during exc
    ev_trans_core = asyncio.Event()
    await asyncio.wait_for(
        task_registry._run_with_restart(
            "MT5Client",
            AsyncMock(side_effect=RuntimeError("503 overloaded")),
            ev_trans_core,
            max_restarts=0,
            base_delay=0.001,
        ),
        timeout=2.0,
    )
    assert ev_trans_core.is_set()

    ev_trans_aux = asyncio.Event()
    trans_n = {"n": 0}

    async def trans_aux() -> None:
        trans_n["n"] += 1
        if trans_n["n"] == 1:
            raise RuntimeError("rate_limit transient")
        if trans_n["n"] == 2:
            raise RuntimeError("generic err")
        ev_trans_aux.set()
        raise RuntimeError("after shutdown")

    real_wait_for = asyncio.wait_for

    async def fast_wait_for(coro, timeout=None):
        return await real_wait_for(coro, timeout=0.005)

    try:
        task_registry.asyncio.wait_for = fast_wait_for
        await real_wait_for(
            task_registry._run_with_restart(
                "AuxTrans", trans_aux, ev_trans_aux, max_restarts=1, base_delay=0.001, max_delay=0.005
            ),
            timeout=2.0,
        )
    finally:
        task_registry.asyncio.wait_for = real_wait_for

    # TaskRegistry methods
    task_registry.TaskRegistry.reset()
    reg = task_registry.TaskRegistry.get_instance(asyncio.Event())
    assert task_registry.TaskRegistry.get_global_instance() is reg
    assert "No active workers" in task_registry.TaskRegistry.get_formatted_status_table(
        task_registry.TaskRegistry(asyncio.Event())
    )

    # Register tasks in various states: REGISTERED, RUNNING, CANCELLED, COMPLETED, ERROR, owner.get_health()
    health_owner = SimpleNamespace(
        get_health=lambda: task_registry.TaskHealth(
            status=task_registry.TaskHealthStatus.DEGRADED,
            last_run=datetime.now(timezone.utc),
            next_run=datetime.now(timezone.utc) + timedelta(seconds=10),
            error_count=1,
            last_error="e",
            execution_count=2,
        )
    )

    async def ok_runner() -> str:
        return "ok"

    async def slow_runner() -> None:
        await asyncio.sleep(5.0)

    async def err_runner() -> None:
        raise RuntimeError("boom")

    setattr(err_runner, "owner", health_owner)
    d_reg = reg.register("RegOnly", ok_runner)
    d_ok = reg.register("MT5Client", ok_runner, is_finite=True)
    d_run = reg.register("SlowTask", slow_runner)
    d_can = reg.register("CancelTask", slow_runner)
    d_err = reg.register("ErrTask", err_runner)
    assert len(reg.get_all()) == 5
    assert len(reg.get_core_tasks()) == 1

    t_ok = reg.create_asyncio_task(d_ok)
    t_run = reg.create_asyncio_task(d_run)
    t_can = reg.create_asyncio_task(d_can)
    await asyncio.sleep(0.01)
    t_can.cancel()
    await asyncio.gather(t_ok, t_can, return_exceptions=True)

    # Fake failed & cancelled tasks for ERROR & CANCELLED status branches
    fake_err_task = SimpleNamespace(
        cancelled=lambda: False, done=lambda: True, exception=lambda: RuntimeError("task err")
    )
    reg._active_tasks[d_err.name] = fake_err_task
    t_real_can = asyncio.create_task(slow_runner())
    t_real_can.cancel()
    await asyncio.gather(t_real_can, return_exceptions=True)
    reg._active_tasks[d_can.name] = t_real_can

    # Exercise _monitored_runner error path (< 5 and >= 5 errors) directly via create_asyncio_task
    reg_err = task_registry.TaskRegistry(asyncio.Event())
    err_calls = {"n": 0}

    async def monitored_err() -> None:
        err_calls["n"] += 1
        if err_calls["n"] >= 5:
            reg_err.shutdown_event.set()
        raise RuntimeError("monitored boom")

    d_mon = reg_err.register("MonErr", monitored_err, max_restarts=10, base_delay=0.001, max_delay=0.002)
    real_wait_for2 = asyncio.wait_for
    try:
        task_registry.asyncio.wait_for = lambda coro, timeout=None: real_wait_for2(coro, timeout=0.002)
        t_mon = reg_err.create_asyncio_task(d_mon)
        await real_wait_for2(asyncio.gather(t_mon, return_exceptions=True), timeout=2.0)
    finally:
        task_registry.asyncio.wait_for = real_wait_for2
    assert err_calls["n"] == 5

    rows = reg.get_task_status_table()
    assert len(rows) == 5
    table_str = task_registry.TaskRegistry.get_formatted_status_table(reg)
    assert "CORE" in table_str and "MT5Client" in table_str

    t_run.cancel()
    await asyncio.gather(t_run, return_exceptions=True)
    task_registry.TaskRegistry.reset()
