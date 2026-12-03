"""Comprehensive unit tests for non-rate-limiting infrastructure.llm modules."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from monika.domain.ports.runtime_ports import PromptCapacityTier
import monika.infrastructure.llm.adaptive_thinking as adapt_mod
import monika.infrastructure.llm.cache_miss_detector as cmd_mod
import monika.infrastructure.llm.cache_warmer as cw_mod
import monika.infrastructure.llm.constrained_sampling as cs_mod
import monika.infrastructure.llm.context_tracker as ct_mod
import monika.infrastructure.llm.cycle_budget_guard as cbg_mod
import monika.infrastructure.llm.embedding as emb_mod
import monika.infrastructure.llm.instruction_budgeter as ib_mod
import monika.infrastructure.llm.llmlingua_compressor as lingua_mod
import monika.infrastructure.llm.prompt_compressor as pc_mod
import monika.infrastructure.llm.prompt_tiers as pt_mod
import monika.infrastructure.llm.spill_subsystem as spill_sub_mod
import monika.infrastructure.llm.tool_condenser as tc_mod


def test_adaptive_thinking_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    alloc = adapt_mod.PerSymbolAdaptiveThinkingAllocator

    # VIX 25..30, bad confluence string, TRANSITION regime, quantized=False
    b1 = alloc.compute_symbol_budget(
        "GBPUSD",
        context={"vix": 26.0, "confluence_score": "invalid", "regime": "TRANSITION"},
        base_budget=4000,
        quantized=False,
    )
    assert b1 > 4000

    # get_thinking_level across xhigh / high / low / minimal
    assert (
        alloc.get_thinking_level("BTCUSD", {"vix": 35.0, "confluence_score": 6.0, "regime": "STAGFLATION"}) == "xhigh"
    )
    assert alloc.get_thinking_level("XAUUSD", {"vix": 32.0, "regime": "CRISIS"}) == "high"
    assert alloc.get_thinking_level("GBPUSD", {"vix": 20.0}) == "low"
    assert alloc.get_thinking_level("EURUSD", {"vix": 12.0, "confluence_score": 2.0}) == "minimal"

    # get_thinking_budget_for_task branches
    assert alloc.get_thinking_budget_for_task("stage1_shadow_check") == 0
    assert alloc.get_thinking_budget_for_task("custom_prescreen_step") == 0
    assert alloc.get_thinking_budget_for_task("my_quick_filter") == 0
    assert alloc.get_thinking_budget_for_task("stage1_fundamental", base_budget=0) == 0
    assert alloc.get_thinking_budget_for_task("stage1_fundamental", symbol="") == 4096
    assert alloc.get_thinking_budget_for_task("stage1_fundamental", symbol="BTCUSD", context={"vix": 20.0}) >= 4096

    # clamp_thinking_budget_to_answer_room
    assert adapt_mod.clamp_thinking_budget_to_answer_room(0, 8192) == 0
    assert adapt_mod.clamp_thinking_budget_to_answer_room(4096, 1024, min_answer_tokens=1024) == 0
    assert (
        adapt_mod.clamp_thinking_budget_to_answer_room(8000, 10000, min_answer_tokens=1024, max_thinking_ratio=0.5)
        == 5000
    )
    assert (
        adapt_mod.clamp_thinking_budget_to_answer_room(2000, 10000, min_answer_tokens=1024, max_thinking_ratio=1.5)
        == 2000
    )

    # resolve_turn_thinking_budget branches
    assert adapt_mod.resolve_turn_thinking_budget(1, base_thinking=False) == 0
    assert adapt_mod.resolve_turn_thinking_budget(1, base_thinking=0) == 0
    assert adapt_mod.resolve_turn_thinking_budget(1, base_thinking="disabled") == 0
    assert (
        adapt_mod.resolve_turn_thinking_budget(1, base_thinking=True, is_agentic=False, task_role="stage1_fundamental")
        == 4096
    )
    assert (
        adapt_mod.resolve_turn_thinking_budget(1, base_thinking=None, is_agentic=False, task_role="stage1_fundamental")
        == 4096
    )
    assert adapt_mod.resolve_turn_thinking_budget(1, base_thinking=2048, is_agentic=False) == 2048
    assert adapt_mod.resolve_turn_thinking_budget(1, base_thinking="high", is_agentic=False) == 10000
    assert adapt_mod.resolve_turn_thinking_budget(1, base_thinking=None, is_agentic=False) == 4096

    # Agentic turns: phase 1 data gathering, explicit int budget, complexity_ceiling variants, role fallback, macro elevation, phase 2 cap
    assert adapt_mod.resolve_turn_thinking_budget(1, called_tools=[], domain_profile="trading") == 1024
    assert adapt_mod.resolve_turn_thinking_budget(2, called_tools=["a", "b"], base_thinking=6000) == 6000
    assert adapt_mod.resolve_turn_thinking_budget(2, called_tools=["a", "b"], complexity_ceiling="high") == 10000
    assert adapt_mod.resolve_turn_thinking_budget(2, called_tools=["a", "b"], complexity_ceiling="max") == 32000
    assert adapt_mod.resolve_turn_thinking_budget(2, called_tools=["a", "b"], complexity_ceiling="xhigh") == 16000
    assert adapt_mod.resolve_turn_thinking_budget(2, called_tools=["a", "b"], complexity_ceiling="low") == 1024
    assert (
        adapt_mod.resolve_turn_thinking_budget(
            2, called_tools=["a", "b"], base_thinking="unusual", task_role="deep_research"
        )
        == 10000
    )
    assert (
        adapt_mod.resolve_turn_thinking_budget(
            2, called_tools=["a", "b"], base_thinking="unusual", task_role="unknown_role"
        )
        == 4096
    )
    assert (
        adapt_mod.resolve_turn_thinking_budget(
            2, called_tools=["get_macro_rates", "get_vix"], complexity_ceiling="high"
        )
        == 10000
    )
    assert (
        adapt_mod.resolve_turn_thinking_budget(2, called_tools=[], complexity_ceiling="high", domain_profile="trading")
        == 4096
    )
    assert (
        adapt_mod.resolve_turn_thinking_budget(
            2, called_tools=["calculate_position_size"], complexity_ceiling="high", domain_profile="trading"
        )
        == 10000
    )


def test_cache_miss_detector_and_context_tracker_and_budget_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    # CacheMissReason equality & synonyms
    r1 = cmd_mod.CacheMissReason("prefix_mutated")
    assert (r1 == 123) is False
    assert (r1 == "PREFIX_CHANGED") is True
    assert (r1 == "TTL_EXPIRED") is False

    # CacheMissReport __post_init__ for all root causes
    for reason, expected in [
        ("model_x", "MODEL_OR_KEY_CHANGED"),
        ("ttl_x", "TTL_EXPIRED"),
        ("upstream_drop", "PROVIDER_EVICTED_OR_ROUTED"),
        ("prefix_x", "PREFIX_MUTATED"),
        ("first_x", "FIRST_CALL"),
        ("other", "NONE"),
    ]:
        rep = cmd_mod.CacheMissReport(True, reason, 0.0, 100, 0, 1.0)
        assert rep.root_cause == expected

    det = cmd_mod.CacheMissDetector(cache_ttl_ms=100.0)
    assert det._last_cached_tokens == 0 and det._last_model == "" and det._last_call_time == 0.0
    det.note_compaction("ctx1")
    det.check(1000, model="gpt-4o", context_key="ctx1", prefix_hash="h1")
    rep_cmp = det.check(0, model="gpt-4o", context_key="ctx1", prefix_hash="h2")
    assert rep_cmp.missed is True and rep_cmp.root_cause == "PREFIX_MUTATED"

    # Cost == 0 miss branch (low token count / unknown model)
    t = {"now": 1.0}
    monkeypatch.setattr(cmd_mod.time, "monotonic", lambda: t["now"])
    det2 = cmd_mod.CacheMissDetector(cache_ttl_ms=1000.0)
    det2.check(10, model="unknown-cheap-model", context_key="c0")
    t["now"] = 1.05
    rep_cheap = det2.check(0, model="unknown-cheap-model", context_key="c0")
    assert rep_cheap.missed is True

    # Eviction beyond MAX_CONTEXT_STATES
    det2.MAX_CONTEXT_STATES = 2
    det2.note_compaction("k1")
    det2.check(10, model="m", context_key="k1")
    det2.check(10, model="m", context_key="k2")
    det2.check(10, model="m", context_key="k3")
    assert "k1" not in det2._states
    assert det2.get_summary()["total_calls"] >= 3
    det2.reset()
    assert det2.get_summary()["total_calls"] == 0

    # ContextTracker fallback when load_settings fails, spans > 1000, max_context_window <= 0, reset(model=None)
    import monika.core.config.settings as settings_mod

    monkeypatch.setattr(settings_mod, "load_settings", lambda: (_ for _ in ()).throw(RuntimeError("cfg fail")))
    tracker = ct_mod.ContextTracker()
    assert tracker.default_model == "gpt-6.1-sol-medium"
    for idx in range(1002):
        tracker.record_usage(10, 5, cached_tokens=2, step=f"s{idx}")
    tracker.record_usage(10, 5, current_turn_tokens=250)
    assert len(tracker.spans) == 1000 and tracker.last_turn_context_tokens == 250
    monkeypatch.setattr(ct_mod, "get_capabilities", lambda _m: SimpleNamespace(context_window=0))
    assert tracker.get_utilization_ratio() == 0.0
    tracker.reset(cycle_id="c2")
    assert tracker.current_model == "gpt-6.1-sol-medium"

    # CycleBudgetGuard disabled & reset_instance
    cbg_mod.CycleBudgetGuard.reset_instance()
    guard_off = cbg_mod.CycleBudgetGuard(enabled=False)
    assert guard_off.check() == (True, "budget_guard_disabled")
    cbg_mod.CycleBudgetGuard.reset_instance()


@pytest.mark.asyncio
async def test_cache_warmer_and_constrained_sampling_and_llmlingua(monkeypatch: pytest.MonkeyPatch) -> None:
    # cache_warmer standalone helpers
    assert cw_mod.get_cache_warming_delay_ms(0) == 1.0
    assert cw_mod.is_replayable("", thinking_enabled=False) is False
    assert cw_mod.is_replayable("unknown-local-x", thinking_enabled=False) is False
    assert cw_mod.is_replayable("claude-4-sonnet", thinking_enabled=True, adaptive_thinking=False) is True
    assert cw_mod.is_replayable("gemini-3-flash", thinking_enabled=True, adaptive_thinking=False) is False
    assert cw_mod.evaluate_warming_decision(0, 0.01, 0.5)["should_warm"] is False

    # Settings extraction variants (mapping-like, attribute-like, invalid threshold)
    class _CfgObj:
        def __init__(self) -> None:
            self.llm = SimpleNamespace(cache_warming=SimpleNamespace(enabled=False, min_savings_threshold_usd="bad"))

    cw_obj = cw_mod.CacheWarmer(settings=_CfgObj())
    assert cw_obj.is_replayable("claude-4-sonnet", thinking_enabled=True) is True
    assert cw_obj.schedule_warm("s_disabled", 5000, 0.01, 0.5) is False

    class _GetCfg:
        def __init__(self, data: dict[str, Any]) -> None:
            self._d = data

        def get(self, k: str, default: Any = None) -> Any:
            return self._d.get(k, default)

    cw_get = cw_mod.CacheWarmer(
        settings=_GetCfg(
            {"llm": _GetCfg({"cache_warming": _GetCfg({"enabled": True, "min_savings_threshold_usd": 0.01})})}
        )
    )
    assert cw_get.evaluate_decision(5000, 0.01, 0.5)["should_warm"] is True
    assert cw_get.schedule_warm("s_low", 10, 1.0, 0.01) is False
    assert cw_get.schedule_warm("s_none", 5000, 0.01, 0.5, warm_coro_fn=None) is False

    # Sync call with no running loop is also tested via inner check using monkeypatched get_running_loop
    orig_get_loop = cw_mod.asyncio.get_running_loop
    monkeypatch.setattr(cw_mod.asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    assert cw_get.schedule_warm("s_noloop", 5000, 0.01, 0.5, warm_coro_fn=lambda: asyncio.sleep(0)) is False
    monkeypatch.setattr(cw_mod.asyncio, "get_running_loop", orig_get_loop)

    # Real task execution: success & failure + cancel_all
    monkeypatch.setattr(cw_mod, "get_cache_warming_delay_ms", lambda _ttl: 0.0)
    fired: list[str] = []

    async def _ok_warm() -> None:
        fired.append("ok")

    async def _fail_warm() -> None:
        raise RuntimeError("warm boom")

    try:
        assert cw_get.schedule_warm("s_ok", 5000, 0.01, 0.5, warm_coro_fn=_ok_warm) is True
        await asyncio.sleep(0.02)
        assert fired == ["ok"]

        assert cw_get.schedule_warm("s_sync", 5000, 0.01, 0.5, warm_coro_fn=lambda: fired.append("sync")) is True
        await asyncio.sleep(0.02)
        assert "sync" in fired

        assert cw_get.schedule_warm("s_fail", 5000, 0.01, 0.5, warm_coro_fn=_fail_warm) is True
        await asyncio.sleep(0.02)

        monkeypatch.setattr(cw_mod, "get_cache_warming_delay_ms", lambda _ttl: 5000.0)
        cw_long = cw_mod.CacheWarmer(settings={"llm": {"cache_warming": {"enabled": True}}})
        assert cw_long.schedule_warm("s_cancel", 5000, 0.01, 0.5, warm_coro_fn=_ok_warm) is True
        await asyncio.sleep(0)
        cw_long.cancel_all()
        await asyncio.sleep(0.02)
    finally:
        cw_get.cancel_all()

    # constrained_sampling
    assert cs_mod.can_use_strict_schema("not-a-dict") is True  # type: ignore[arg-type]
    assert cs_mod.can_use_strict_schema({"minLength": 1}) is False
    assert cs_mod.can_use_strict_schema({"type": "object", "properties": {"a": {"pattern": "^x"}}}) is False
    assert cs_mod.can_use_strict_schema({"type": "array", "items": {"maximum": 5}}) is False
    assert cs_mod.can_use_strict_schema({"type": "array", "items": {"type": "string"}}) is True
    assert cs_mod.can_use_strict_schema({"type": "array", "items": [{"type": "string"}, {"minimum": 1}]}) is False
    assert cs_mod.can_use_strict_schema({"anyOf": [{"exclusiveMinimum": 0}]}) is False
    assert cs_mod.can_use_strict_schema({"anyOf": ["raw_non_dict", {"type": "string"}]}) is True
    assert (
        cs_mod.can_use_strict_schema(
            {"type": "array", "items": [{"type": "string"}], "properties": {"a": {"type": "number"}}}
        )
        is True
    )

    assert cs_mod.make_strict_json_schema("raw") == "raw"  # type: ignore[arg-type]
    norm = cs_mod.make_strict_json_schema(
        {
            "type": "object",
            "required": ["req_str"],
            "properties": {
                "req_str": {"type": "string"},
                "opt_null": {"type": "null"},
                "opt_list_null": {"type": ["string", "null"]},
                "opt_any_null": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "opt_plain": {"type": "integer", "default": 5},
                "opt_raw": "not_dict",
            },
            "anyOf": [{"type": "object", "properties": {"x": {"type": "number"}}}],
        }
    )
    assert set(norm["required"]) == {"req_str", "opt_null", "opt_list_null", "opt_any_null", "opt_plain", "opt_raw"}
    arr_norm = cs_mod.make_strict_json_schema({"type": "array", "items": {"type": "string"}})
    assert arr_norm["items"]["type"] == "string"

    assert cs_mod.resolve_grammar_for_provider(cs_mod.ConstrainedSamplingConfig(), "openai") is None
    assert "format" in (
        cs_mod.resolve_grammar_for_provider(cs_mod.ConstrainedSamplingConfig(json_schema={"type": "object"}), "ollama")
        or {}
    )
    assert "responseSchema" in (
        cs_mod.resolve_grammar_for_provider(cs_mod.ConstrainedSamplingConfig(json_schema={"type": "object"}), "gemini")
        or {}
    )
    assert (
        cs_mod.resolve_grammar_for_provider(cs_mod.ConstrainedSamplingConfig(json_schema={"type": "object"}), "unknown")
        is None
    )

    # AdaptiveLLMLinguaCompressor
    lingua_mod.AdaptiveLLMLinguaCompressor.reset()
    monkeypatch.setattr(lingua_mod.AdaptiveLLMLinguaCompressor, "_device", None)
    import sys

    fake_torch_cuda = SimpleNamespace(
        cuda=SimpleNamespace(
            is_available=lambda: True,
            mem_get_info=lambda _idx: (2 * 1024**3, 4 * 1024**3),
            get_device_name=lambda _idx: "FakeGPU",
        )
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch_cuda)
    assert lingua_mod.AdaptiveLLMLinguaCompressor.detect_device() == "cuda"
    assert lingua_mod.AdaptiveLLMLinguaCompressor.detect_device() == "cuda"

    lingua_mod.AdaptiveLLMLinguaCompressor.reset()
    monkeypatch.setattr(lingua_mod.AdaptiveLLMLinguaCompressor, "_device", None)
    fake_torch_low = SimpleNamespace(
        cuda=SimpleNamespace(
            is_available=lambda: True,
            mem_get_info=lambda _idx: (int(0.5 * 1024**3), 4 * 1024**3),
            get_device_name=lambda _idx: "SmallGPU",
        )
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch_low)
    assert lingua_mod.AdaptiveLLMLinguaCompressor.detect_device() == "cpu"

    lingua_mod.AdaptiveLLMLinguaCompressor.reset()
    monkeypatch.setattr(lingua_mod.AdaptiveLLMLinguaCompressor, "_device", None)
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: (_ for _ in ()).throw(RuntimeError("no cuda")))),
    )
    assert lingua_mod.AdaptiveLLMLinguaCompressor.detect_device() == "cpu"

    comp = lingua_mod.AdaptiveLLMLinguaCompressor.get_instance()
    assert comp.compress_text("short") == "short"
    comp._ensure_initialized()
    long_text = "\n".join(
        [
            "Fed rate hike expected.",
            "Plain narrative line one without numbers.",
            "Plain narrative line two without numbers.",
            "Plain narrative line three without numbers.",
            "Plain narrative line four without numbers.",
            "CPI reached 3.4% in April.",
        ]
    )
    assert "Fed rate" in comp.compress_text(long_text, rate=0.5)
    comp._compressor = SimpleNamespace(compress_prompt=lambda *_a, **_kw: "non_dict")
    assert "Fed rate" in comp.compress_text(long_text, rate=0.5)
    comp._compressor = SimpleNamespace(
        compress_prompt=lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("neural err"))
    )
    heur = comp.compress_text(long_text, rate=0.5)
    assert "Fed rate" in heur and "CPI reached" in heur
    assert comp._heuristic_compress("Line A\nLine B") == "Line A\nLine B"
    lingua_mod.AdaptiveLLMLinguaCompressor.reset()


@pytest.mark.asyncio
async def test_embedding_instruction_budgeter_spill_and_condenser(monkeypatch: pytest.MonkeyPatch) -> None:
    # embedding.py
    assert await emb_mod.generate_gemini_embedding("   ") is None

    import monika.infrastructure.credentials.credential_pool as cp_mod

    monkeypatch.setattr(cp_mod, "get_credential_pool", lambda: (_ for _ in ()).throw(RuntimeError("no pool")))
    monkeypatch.delenv("GEMINI_PAID_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert await emb_mod.generate_gemini_embedding("hello world") is None

    monkeypatch.setattr(cp_mod, "get_credential_pool", lambda: SimpleNamespace(get_key=lambda _p: "ya29.oauth_tok"))
    captured: list[dict[str, Any]] = []

    async def _fake_fetch(**kw: Any) -> Any:
        captured.append(kw)
        if "err_resp" in kw["json"]["content"]["parts"][0]["text"]:
            return {"error": {"message": "bad"}}
        if "raise_resp" in kw["json"]["content"]["parts"][0]["text"]:
            raise RuntimeError("net fail")
        if "non_dict" in kw["json"]["content"]["parts"][0]["text"]:
            return "not-a-dict"
        return {"embedding": {"values": [0.1, 0.2]}}

    monkeypatch.setattr(emb_mod, "fetch_with_retry", _fake_fetch)
    res_emb = await emb_mod.generate_gemini_embedding(
        "macro",
        settings={"llm": {"embedding_model": "models/text-embedding-004"}, "embedding_dimensions": "bad-int"},
        output_dimensionality=None,
    )
    assert res_emb == [0.1, 0.2]
    assert captured[0]["headers"]["Authorization"] == "Bearer ya29.oauth_tok"
    assert await emb_mod.generate_gemini_embedding(
        "macro",
        settings={"llm": "not-dict", "embedding_model": "gemini-embedding-2", "embedding_dimensions": 256},
        output_dimensionality=None,
    ) == [0.1, 0.2]
    assert await emb_mod.generate_gemini_embedding(
        "macro",
        settings={"llm": {}, "embedding_model": "gemini-embedding-2", "embedding_dimensions": None},
        output_dimensionality=None,
    ) == [0.1, 0.2]

    async def _empty_dict_fetch(**_kw: Any) -> dict[str, Any]:
        return {"unrelated": 1}

    monkeypatch.setattr(emb_mod, "fetch_with_retry", _empty_dict_fetch)
    assert await emb_mod.generate_gemini_embedding("macro", api_key="plain_k") is None
    monkeypatch.setattr(emb_mod, "fetch_with_retry", _fake_fetch)

    assert await emb_mod.generate_gemini_embedding("err_resp") is None
    assert await emb_mod.generate_gemini_embedding("raise_resp") is None
    assert await emb_mod.generate_gemini_embedding("non_dict") is None

    # InstructionBudgeter
    assert ib_mod.InstructionBudgeter.truncate_to_byte_budget_utf8("", 100) == ("", False)
    assert ib_mod.InstructionBudgeter.truncate_to_byte_budget_utf8("abc", 0) == ("", True)
    assert ib_mod.InstructionBudgeter.truncate_to_byte_budget_utf8("abc", 100) == ("abc", False)
    tiny_short, trunc_short = ib_mod.InstructionBudgeter.truncate_to_byte_budget_utf8("x" * 200, 25)
    assert tiny_short == "[... omitted ...]" and trunc_short is True
    tiny_empty, _ = ib_mod.InstructionBudgeter.truncate_to_byte_budget_utf8("x" * 200, 5)
    assert tiny_empty == ""
    multiline = "\n".join([f"line_{i:02d}_payload" for i in range(18)])
    nl_trunc, _ = ib_mod.InstructionBudgeter.truncate_to_byte_budget_utf8(multiline, 180)
    assert "omitted" in nl_trunc

    assert ib_mod.InstructionBudgeter.budget_instruction_files([]) == []
    files = [
        {"path": "root.md", "content": "A" * 500},
        {"path": "mid.md", "content": "B" * 300},
        {"path": "leaf.md", "content": "C" * 50},
    ]
    rendered = ib_mod.InstructionBudgeter.render_budgeted_instructions(files, max_bytes=260)
    assert 'status="omitted_for_budget"' in rendered and 'status="truncated"' in rendered and "leaf.md" in rendered
    assert "leaf.md" in ib_mod.InstructionBudgeter.render_budgeted_instructions(
        [files[2], {"path": "empty.md", "content": ""}], max_bytes=1000
    )

    # PostgresSpillSubsystem
    assert spill_sub_mod._format_head_tail_preview("short", 50, 50) == "short"
    no_nl_text = "x" * 1500
    assert "Omitted" in spill_sub_mod._format_head_tail_preview(no_nl_text, 200, 200)
    nl_text = ("a" * 160 + "\n" + "b" * 100) + ("c" * 500) + ("\n" + "d" * 160)
    assert "Omitted" in spill_sub_mod._format_head_tail_preview(nl_text, 200, 200)

    sub = spill_sub_mod.PostgresSpillSubsystem({"context_compaction": {"spill_threshold_tokens": 5}})
    assert await sub.maybe_spill(None, "tool", "") == ""  # type: ignore[arg-type]
    assert await sub.maybe_spill(None, "tool", "tiny") == "tiny"  # type: ignore[arg-type]
    assert await sub.maybe_spill(None, "submit_asset_analysis", "x" * 200) == "x" * 200  # type: ignore[arg-type]

    added: list[Any] = []

    class _FakeDbSess:
        def __init__(self, payload: Any = "abcdef", fail_add: bool = False) -> None:
            self._payload = payload
            self._fail_add = fail_add

        def add(self, obj: Any) -> None:
            if self._fail_add:
                raise RuntimeError("db err")
            added.append(obj)

        async def flush(self) -> None:
            return None

        async def execute(self, _stmt: Any) -> Any:
            return SimpleNamespace(scalar_one_or_none=lambda: self._payload)

    receipt = await sub.maybe_spill(_FakeDbSess(), "get_price_history", "x" * 200, cycle_id="c1")  # type: ignore[arg-type]
    assert "db://spill/" in receipt
    assert await sub.maybe_spill(_FakeDbSess(fail_add=True), "t", "x" * 200) == "x" * 200  # type: ignore[arg-type]

    import monika.infrastructure.database.db as db_mod

    class _FakeCtx:
        def __init__(self, sess: Any) -> None:
            self._sess = sess

        async def __aenter__(self) -> Any:
            return self._sess

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(db_mod, "get_session", lambda: _FakeCtx(_FakeDbSess("0123456789")))
    assert await sub.retrieve_spill(None, "db://spill/blob1", offset=2, max_chars=4) == "2345"  # type: ignore[arg-type]
    monkeypatch.setattr(db_mod, "get_session", lambda: _FakeCtx(_FakeDbSess(None)))
    assert await sub.retrieve_spill(None, "blob1") is None  # type: ignore[arg-type]
    assert await sub.retrieve_spill(_FakeDbSess("hello"), "blob1", offset=0, max_chars=100) == "hello"  # type: ignore[arg-type]

    # ToolObservationCondenser
    cond = tc_mod.ToolObservationCondenser(settings={"context_compaction": {"tool_condense_threshold_tokens": 10}})
    assert await cond.condense_observation("t", None) == ""  # type: ignore[arg-type]
    assert json.loads(await cond.condense_observation("submit_asset_analysis", {"ok": True}))["ok"] is True

    # Spill pointer extraction + non-matching regex pointer + non-pointer + error inside condense_observation
    long_raw = "raw line " * 50
    monkeypatch.setattr(
        cond.spill_subsystem, "maybe_spill", lambda **_kw: asyncio.sleep(0, result="spilled db://spill/abc123")
    )
    assert "db://spill/abc123" in await cond.condense_observation("plain_tool", long_raw, session=_FakeDbSess())  # type: ignore[arg-type]
    monkeypatch.setattr(cond.spill_subsystem, "maybe_spill", lambda **_kw: asyncio.sleep(0, result="db://spill/"))
    assert len(await cond.condense_observation("plain_tool", long_raw, session=_FakeDbSess())) > 0  # type: ignore[arg-type]
    monkeypatch.setattr(cond.spill_subsystem, "maybe_spill", lambda **_kw: asyncio.sleep(0, result="no_pointer"))
    assert len(await cond.condense_observation("plain_tool", long_raw, session=_FakeDbSess())) > 0  # type: ignore[arg-type]

    async def _err_spill(**_kw: Any) -> str:
        raise RuntimeError("spill boom")

    monkeypatch.setattr(cond.spill_subsystem, "maybe_spill", _err_spill)
    assert len(await cond.condense_observation("plain_tool", long_raw, session=_FakeDbSess())) > 0  # type: ignore[arg-type]

    # _apply_lfsp variants with spill pointer
    assert "db://spill/p1" in cond._apply_lfsp("plain", "not json " * 40, spill_pointer="db://spill/p1")
    assert "db://spill/p1" in cond._apply_lfsp(
        "get_technical_indicators", json.dumps({"rsi": [1, 2, 3, 4, 5, 6]}), spill_pointer="db://spill/p1"
    )
    assert "db://spill/p1" in cond._apply_lfsp(
        "get_news_items", json.dumps([{"title": "t"}]), spill_pointer="db://spill/p1"
    )
    assert "bars" in cond._apply_lfsp(
        "get_price_history", json.dumps({"bars": [{"open": 1, "high": 2, "low": 0.5, "close": 1.5}]})
    )
    smc_list_res = json.loads(
        cond._condense_smc(
            [{"is_mitigated": True}, {"is_mitigated": False, "price": 1.1}, "raw"], spill_pointer="db://spill/p2"
        )
    )
    assert smc_list_res["mitigated_zones_count"] == 1 and smc_list_res["_spill_ref"] == "db://spill/p2"
    smc_no_sp = json.loads(cond._condense_smc([{"is_mitigated": True}], spill_pointer=""))
    assert "_spill_ref" not in smc_no_sp
    assert "db://spill/p4" in cond._apply_lfsp(
        "generic_json", json.dumps({"note": "z" * 400}), spill_pointer="db://spill/p4"
    )
    # Trigger generic JSON non-dict / non-json fallback inside _apply_lfsp
    assert "db://spill/p6" in cond._apply_lfsp(
        "generic_plain", json.dumps({"text": "db://spill/p6 " + "z" * 400}), spill_pointer="db://spill/p6"
    )
    orig_tb = tc_mod.truncate_to_budget
    monkeypatch.setattr(tc_mod, "truncate_to_budget", lambda *_a, **_kw: "non-json-fallback")
    assert "db://spill/p7" in cond._apply_lfsp("generic_json", json.dumps({"x": 1}), spill_pointer="db://spill/p7")
    monkeypatch.setattr(tc_mod, "truncate_to_budget", orig_tb)
    smc_dict_res = json.loads(
        cond._condense_smc({"smc_zones": [{"mitigated": True}, {"price": 1.2}]}, spill_pointer="db://spill/p3")
    )
    assert smc_dict_res["smc_zones_mitigated_count"] == 1 and smc_dict_res["_spill_ref"] == "db://spill/p3"
    assert cond._condense_smc(42) == "42"
    big_dict_str = json.dumps({"note": "z" * 400})
    assert "db://spill/p4" in cond._apply_lfsp("generic_json", big_dict_str, spill_pointer="db://spill/p4")
    big_list_str = json.dumps([1, 2, 3, 4, "x" * 300])
    assert "db://spill/p5" in cond._apply_lfsp("generic_list", big_list_str, spill_pointer="db://spill/p5")


def test_prompt_compressor_and_prompt_tiers_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # prompt_compressor.truncate_to_budget & PromptBundleCompressor
    assert pc_mod.truncate_to_budget("", 10) == ""
    assert pc_mod.truncate_to_budget("abc", 0) == ""

    # Nested dict & protected vs unprotected list pruning + empty list + non-dict list
    nested = {
        "empty": [],
        "extra_scalars": list(range(20)),
        "notes": {"deep": [{"extra": "a" * 300}, {"extra": "b" * 300}, {"extra": "c" * 300}]},
    }
    trunc_nested = json.loads(pc_mod.truncate_to_budget(json.dumps(nested), 80))
    assert isinstance(trunc_nested, dict)

    # Embedded JSON and plain text protected tail blocks (both fitting and tiny budget_for_body<=100)
    embedded = "Header:\n" + json.dumps({"a": "x" * 100, "list": list(range(30))}) + "\nTail"
    out_emb = pc_mod.truncate_to_budget(embedded, 75)
    assert "Header:" in out_emb
    bad_emb = "Header:\n{not valid json}\n" + ("sentence one. sentence two.\n" * 30)
    assert "[TRUNCATED" in pc_mod.truncate_to_budget(bad_emb, 40)

    text_blocks = ("line A.\n" * 60) + "\n[STRESS TEST: stress]\n[INVALIDATION: inval]\n[ACTIVE MACRO CHRONICLE: chron]"
    assert "[STRESS TEST:" in pc_mod.truncate_to_budget(text_blocks, 120)
    # Tight budget hitting <=100 body fallback (dot boundary and newline boundary)
    tight_dot = ("Alpha sentence. Beta sentence. " * 20) + "[STRESS TEST: long]"
    assert "[TRUNCATED" in pc_mod.truncate_to_budget(tight_dot, 30)
    tight_nl = ("Line1\nLine2\nLine3\n" * 20) + "[STRESS TEST: long]"
    assert "[TRUNCATED" in pc_mod.truncate_to_budget(tight_nl, 30)

    # OHLCV stride & tight candidate loop
    bars = [{"open": 1.0, "high": 1.2 + i * 0.01, "low": 0.9, "close": 1.1, "time": f"t{i}"} for i in range(40)]
    out_bars = json.loads(pc_mod.truncate_to_budget(json.dumps(bars), 250))
    assert len(out_bars) < 40
    # Calendar high/med impact prioritization
    cal = [{"event": f"e{i}", "impact": "HIGH" if i < 2 else "LOW", "pad": "z" * 80} for i in range(10)]
    out_cal = json.loads(pc_mod.truncate_to_budget(json.dumps(cal), 120))
    assert len(out_cal) >= 2

    comp = pc_mod.PromptBundleCompressor()
    # compress_narrative_text fallback when llmlingua raises
    monkeypatch.setattr(
        lingua_mod.AdaptiveLLMLinguaCompressor, "get_instance", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert comp.compress_narrative_text("txt") == "txt"

    assert comp.compress_ohlcv(bars[:3], max_bars=10) == bars[:3]
    assert len(comp.compress_ohlcv(bars, max_bars=12)) <= 12
    assert comp.compress_indicators({}) == {}
    inds = {
        "rsi_14": "bad",
        "rsi_2": 20,
        "rsi_mid": 50,
        "macd": 0.5,
        "bb_upper": 1.2,
        "ema_20": 1.1,
        "adx": 25,
        "stoch": 80,
        "stoch_mid": 50,
        "other": 1.0,
    }
    c_inds = comp.compress_indicators(inds)
    assert "rsi_2" in c_inds and "rsi_mid" not in c_inds and "stoch" in c_inds and "stoch_mid" not in c_inds

    # Stage 1 & Stage 2 compression
    assert comp.compress_stage1_bundle({}) == "{}"
    assert comp.compress_stage1_bundle("") == ""
    s1_big = {
        "economic_calendar": {
            "events": [{"impact": "low", "n": "x" * 100} for _ in range(20)]
            + [{"impact": "high", "n": "h"} for _ in range(25)]
        },
        "news_digest": {"items": [{"is_breaking": True, "txt": "y" * 100} for _ in range(15)]},
        "dxy": {"history": list(range(20)), "pad": "p" * 200},
        "vix": {"history": list(range(20)), "pad": "q" * 200},
        "treasury_yields": {"history": list(range(20))},
    }
    assert len(comp.compress_stage1_bundle(json.dumps(s1_big), max_tokens=20)) > 0
    assert comp.compress_stage1_bundle("{not json", max_tokens=500) == "{not json"
    assert len(comp.compress_stage1_bundle("plain " * 100, max_tokens=10)) > 0

    # _prune_text_bundle_safely blank collapse -> time,O,H,L,C -> news truncation -> mandatory tail
    txt_bundle = (
        "Intro\n\n\n"
        "time,O,H,L,C\n"
        + "\n".join(f"t{i},1,2,0,1" for i in range(20))
        + "\n── NEXT SECTION\n"
        + "• [NEWS] "
        + ("headline " * 30)
        + "\n── DAILY RANGE CONTEXT (ADR)\nADR=0.0120\n"
    )
    assert "ADR=0.0120" in comp._prune_text_bundle_safely(txt_bundle, max_tokens=150)
    # Without delimiter after price table, still flushes buffer at EOF
    eof_price = "time,O,H,L,C\n" + "\n".join(f"t{i},1,2,0,1" for i in range(18)) + ("\nline " * 30)
    assert len(comp._prune_text_bundle_safely(eof_price, max_tokens=60)) > 0
    # Over-budget clean lines & no mandatory markers
    no_marker = "\n".join(f"bullet {i} " + ("w" * 40) for i in range(30))
    assert "[TRUNCATED" in comp._prune_text_bundle_safely(no_marker, max_tokens=40)

    assert comp.compress_stage2_bundle({}) == ""
    assert comp.compress_stage2_dict({}) == "{}"
    s2 = {
        "eurusd_price_history": {"bars": [{"c": i} for i in range(20)]},
        "rsi_indicator": {"rsi": 80, "extra": "z" * 400},
    }
    assert len(comp.compress_stage2_bundle(json.dumps(s2), max_tokens=10)) > 0
    assert len(comp.compress_stage2_bundle("{bad_json\n" + "w " * 100, max_tokens=20)) > 0
    assert comp.compress_stage2_bundle(12345) == "12345"  # type: ignore[arg-type]

    # lfsp helpers None/empty edge cases
    assert pc_mod._safe_float(True) is None
    assert pc_mod._safe_float(float("nan")) is None
    assert pc_mod.lfsp_condense_ohlcv([]) is None
    assert pc_mod.lfsp_condense_ohlcv([{"open": 1}] * 15, min_bars=13, require_close_key=True) is None
    assert pc_mod.lfsp_condense_ohlcv([{"open": 1, "close": 2}] * 15, min_bars=13, require_close_key=False) is not None
    assert pc_mod.lfsp_condense_indicators("bad") is None
    assert pc_mod.lfsp_condense_news("bad") is None

    # Tiny / mixed edge cases for prompt_compressor
    assert "[TRUNCATED" in pc_mod.truncate_to_budget("{bad_json" + (" a" * 30) + "}", 5)
    assert pc_mod.truncate_to_budget(("Header " * 30) + json.dumps({"a": list(range(50))}) + "Tail", 40)
    assert len(pc_mod.truncate_to_budget("Header:\n" + json.dumps({"balance": "x" * 500}) + "\nTail", 100)) > 0
    assert pc_mod.truncate_to_budget("Header:\n" + json.dumps({"arr": list(range(100))}) + "\nTail", 90).startswith(
        "Header:"
    )
    assert len(pc_mod.truncate_to_budget(json.dumps(["x" * 200 for _ in range(8)]), 30)) > 0
    tiny_ohlcv = [{"open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "time": f"t{i}"} for i in range(8)]
    assert len(pc_mod.truncate_to_budget(json.dumps({"ohlcv": tiny_ohlcv}), 15)) > 0
    big_cal = [{"event": f"e{i}", "impact": "HIGH", "pad": "z" * 120} for i in range(6)]
    assert len(pc_mod.truncate_to_budget(json.dumps({"cal": big_cal}), 40)) > 0
    small_ohlcv_wrap = {
        "pad": "x" * 500,
        "bars": [{"open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "time": f"t{i}"} for i in range(3)],
    }
    assert isinstance(json.loads(pc_mod.truncate_to_budget(json.dumps(small_ohlcv_wrap), 120)), dict)
    assert len(comp.compress_ohlcv(bars, max_bars=1)) >= 0
    assert comp.compress_stage1_dict({}) == "{}"
    assert "events" in comp.compress_stage1_dict(
        {"economic_calendar": {"events": [{"impact": "high"}] * 5 + [{"impact": "low"}] * 15}}, max_tokens=5000
    )
    assert "events" in comp.compress_stage1_dict(
        {"economic_calendar": {"events": [{"impact": "high"}] * 16}}, max_tokens=5000
    )
    assert len(comp.compress_stage1_bundle(json.dumps([1, 2, 3]), max_tokens=100)) > 0
    assert comp._prune_text_bundle_safely("a" + ("\n" * 80) + "b", max_tokens=10) == "a\n\nb"
    assert len(comp._prune_text_bundle_safely("time,O,H,L,C\n── NEXT\n" + ("word " * 80), max_tokens=20)) > 0
    assert len(comp._prune_text_bundle_safely("• [NEWS] " + ("headline " * 40), max_tokens=45)) > 0
    txt_over = (
        ("word " * 700)
        + "\ntime,O,H,L,C\n"
        + "\n".join(f"t{i},1,2,0,1" for i in range(20))
        + "\n── NEXT SECTION\n"
        + "• [NEWS] "
        + ("headline " * 40)
        + "\n── RECENT ALPHA LESSONS\n"
        + ("lesson " * 10)
        + "\n── DAILY RANGE CONTEXT (ADR)\nADR=0.0120\n"
    )
    assert "DAILY RANGE" in comp._prune_text_bundle_safely(txt_over, max_tokens=550)
    assert "DAILY RANGE" in comp._prune_text_bundle_safely(
        ("x " * 300) + "\n── DAILY RANGE CONTEXT (ADR)\nADR=1\n── RECENT ALPHA LESSONS\n" + ("y " * 20), max_tokens=100
    )
    assert "RECENT ALPHA" in comp._prune_text_bundle_safely(
        ("word " * 150) + "\n── RECENT ALPHA LESSONS\n" + ("y " * 250), max_tokens=100
    )
    assert (
        len(
            comp.compress_stage2_bundle(
                {"eurusd_price_history": {"bars": [{"c": i} for i in range(5)]}}, max_tokens=5000
            )
        )
        > 0
    )
    assert comp.compress_stage2_bundle("{bad json}") == "{bad json}"
    assert pc_mod._safe_float("not_num") is None
    assert pc_mod.lfsp_condense_ohlcv(123) is None
    assert (
        pc_mod.lfsp_condense_ohlcv([{"open": 1, "high": 2, "low": 1, "close": 1.5}] * 14, spill_pointer="db://spill/o1")
        is not None
    )
    assert "sub" in (pc_mod.lfsp_condense_indicators({"sub": {"arr": list(range(10))}}) or {})
    assert (
        pc_mod.lfsp_condense_news([123, {"title": "ok"}], include_impact=False, spill_pointer="db://spill/n1")
        is not None
    )
    assert pc_mod.lfsp_condense_news([{"title": "ok"}], spill_pointer="") is not None

    # prompt_tiers.py: TieredSystemPrompt, TieredPrompt, strip_cache_anchor_padding, resolve_prompt_capacity_tier, compaction & tool filtering
    tsp_min = pt_mod.TieredSystemPrompt(tier1_stable="", tier2_context="", tier3_volatile="T3")
    assert len(tsp_min.assemble(provider="anthropic")) == 1
    assert tsp_min.get_ephemeral_overlay({}) == ""

    tsp = pt_mod.TieredSystemPrompt(tier1_stable="T1", tier2_context="T2", tier3_volatile="T3")
    anth = tsp.assemble(provider="anthropic", quarantine_volatile=False)
    assert isinstance(anth, list) and len(anth) == 3
    assert len(tsp.assemble(provider="anthropic", quarantine_volatile=True)) == 2
    assert tsp.compile_tuple() == ("T1\n\nT2", "T3")
    overlay = tsp.get_ephemeral_overlay({"budget_warning": "bw", "context_pressure": 85, "session_hint": "hint"})
    assert "bw" in overlay and "85%" in overlay and "hint" in overlay

    tp = pt_mod.TieredPrompt(tier1_identity=" ", tier2_domain="", tier3_runtime="")
    assert tp.get_cacheable_prefix() == ""

    assert pt_mod.strip_cache_anchor_padding("") == ""
    anchor_wrapped = (
        "Before\n=== CANONICAL SYSTEM GOVERNANCE: X ===\nnoise\n=== END UNIFIED CANONICAL TIER-0 SYSTEM ANCHOR ===\nAfter"
        "\n\n[CACHE_ANCHOR_RULES]:\nextra"
    )
    assert pt_mod.strip_cache_anchor_padding(anchor_wrapped) == "Before\n\nAfter"
    swapped_markers = (
        "=== END UNIFIED CANONICAL TIER-0 SYSTEM ANCHOR ===\n=== CANONICAL SYSTEM GOVERNANCE: X ===\nplain"
    )
    assert "CANONICAL" in pt_mod.strip_cache_anchor_padding(swapped_markers)
    orphan_bare = "=== CANONICAL SYSTEM GOVERNANCE: X ===\njust text"
    assert "just text" in pt_mod.strip_cache_anchor_padding(orphan_bare)
    orphan_gov = "=== CANONICAL SYSTEM GOVERNANCE: X ===\nnoise\n\n---\n\nCore rule"
    assert pt_mod.strip_cache_anchor_padding(orphan_gov) == "Core rule"
    orphan_role = "=== CANONICAL SYSTEM GOVERNANCE: X ===\nnoise\n=== ROLE DIRECTIVE ===\n\nKeep me"
    assert pt_mod.strip_cache_anchor_padding(orphan_role) == "Keep me"

    assert pt_mod.resolve_prompt_capacity_tier("", "", max_tokens=1024) == PromptCapacityTier.COMPACT
    assert pt_mod.resolve_prompt_capacity_tier("gpt-4o", settings={"llm": "not_dict"}) == PromptCapacityTier.FULL
    assert (
        pt_mod.resolve_prompt_capacity_tier(
            "gemini-3-flash", settings={"llm": {"models": {"gemini-3-flash": {"context_window": 0}}}}
        )
        == PromptCapacityTier.STANDARD
    )
    assert (
        pt_mod.resolve_prompt_capacity_tier(
            "gpt-4o", settings={"llm": {"models": {"gpt-4o": {"context_window": 16384}}}}
        )
        == PromptCapacityTier.COMPACT
    )
    assert pt_mod.resolve_prompt_capacity_tier("qwen3-8b", provider_name="ollama") == PromptCapacityTier.COMPACT
    assert (
        pt_mod.resolve_prompt_capacity_tier(
            "qwen-custom-big",
            provider_name="ollama",
            settings={"llm": {"models": {"qwen-custom-big": {"context_window": 65536}}}},
        )
        == PromptCapacityTier.COMPACT
    )
    assert (
        pt_mod.resolve_prompt_capacity_tier(
            "llama-70b", provider_name="ollama", settings={"llm": {"models": {"llama-70b": {"context_window": 65536}}}}
        )
        == PromptCapacityTier.STANDARD
    )
    assert pt_mod.resolve_prompt_capacity_tier("claude-4-sonnet", max_tokens=1024) == PromptCapacityTier.COMPACT

    # _split_semantic_prompt_sections, _compact_section_lines, _compact_prose_preserving_invariants
    long_sec = (
        "=== [MUST_KEEP] SECTION ===\n[MUST_KEEP]\nNever break invariant.\n[/MUST_KEEP]\n---\n\n### APPENDIX EXAMPLES\n"
        + ("P1\n\nP2\n\n" + "z " * 900)
    )
    secs = pt_mod._split_semantic_prompt_sections(long_sec)
    assert len(secs) >= 2
    assert pt_mod._classify_section_priority(1, 2, "### APPENDIX", "tail schema rule") == 0
    assert pt_mod._compact_section_lines("x", 10) == "x"
    assert pt_mod._compact_section_lines("   \n", 2) == ""
    assert pt_mod._compact_section_lines(
        "### H\n[MUST_KEEP]\n\n[/MUST_KEEP]\nfallback\n" + ("word " * 100), 60, include_fallback=True
    )
    assert "- keep_me" in pt_mod._compact_section_lines(
        "### H\n- keep_me\n" + ("word " * 80), 80, include_fallback=True
    )
    assert "short line" in pt_mod._compact_section_lines(
        "### H\nshort line\n" + ("word " * 80), 60, include_fallback=False
    )
    assert len(pt_mod._compact_section_lines("### " + ("H" * 100), 30)) <= 30
    assert pt_mod._compact_section_lines("### H\n" + ("word " * 80) + "\nmore", 60, include_fallback=False) == "### H"
    assert len(pt_mod._compact_section_lines("### H\n- " + ("x" * 700), 100)) <= 100

    # Compaction short-circuits & empty blocks
    assert (
        pt_mod._compact_prose_preserving_invariants("A" * 50 + "\n\n[CACHE_ANCHOR_RULES]:\n" + "P" * 500, 100)
        == "A" * 50
    )
    assert pt_mod._compact_prose_preserving_invariants("A\n\n\n\n\n\n\nB", 8) == "A\n\nB"
    assert pt_mod._compact_prose_preserving_invariants("---\n---", 3) == "---"
    assert len(pt_mod._compact_prose_preserving_invariants("Plain prose " * 50, 40)) <= 40

    # Force empty full_sec ([MUST_KEEP][/MUST_KEEP]) + Pass 1 fallback include_fallback=True + remaining_budget overflow
    empty_mk = (
        "---\n[MUST_KEEP]\n[/MUST_KEEP]\n---\n"
        + ("must " + ("w" * 450))
        + "\n---\n### WORKFLOW\nRule 1.\n"
        + ("z" * 100)
    )
    assert len(pt_mod._compact_prose_preserving_invariants(empty_mk, 220)) <= 220

    # Force Pass 1 overflow + Pass 2 + empty chosen fallback
    huge_prose = "### P1 SECTION\nRule must never fail.\n" + (
        "\n\n".join(f"### S{i}\nRule never drops item {i}." for i in range(15))
    )
    assert len(pt_mod._compact_prose_preserving_invariants(huge_prose, 350)) <= 350
    tiny_prose = "Plain prose " * 50
    assert len(pt_mod._compact_prose_preserving_invariants(tiny_prose, 40)) <= 40
    assert pt_mod.compile_system_prompt_for_capacity("", "gpt-4o") == ""
    assert (
        pt_mod.compile_system_prompt_for_capacity(
            "short", "gpt-4o", provider_name="groq", tier=PromptCapacityTier.STANDARD
        )
        == "short"
    )

    # resolve_adaptive_compact_tool_budget & filter_tool_schemas_for_capacity
    assert pt_mod.resolve_adaptive_compact_tool_budget("custom-m", settings={"llm": "not_dict"}) == 12
    assert (
        pt_mod.resolve_adaptive_compact_tool_budget(
            "custom-m", settings={"llm": {"models": {"custom-m": {"context_window": 0}}}}
        )
        == 12
    )
    assert (
        pt_mod.resolve_adaptive_compact_tool_budget(
            "custom-m", settings={"llm": {"models": {"custom-m": {"context_window": 8192}}}}
        )
        == 8
    )
    assert pt_mod.resolve_adaptive_compact_tool_budget("gemini-3-flash") == 14
    assert pt_mod.filter_tool_schemas_for_capacity([], "qwen3-8b") == []
    tools = [
        {"function": {"name": n}}
        for n in [
            "read_file",
            "write_file",
            "execute_command",
            "get_price_history",
            "extra_1",
            "extra_2",
            "extra_3",
            "extra_4",
            "extra_5",
        ]
    ]
    for dom in ["cua", "code", "research_web", "chat_assistant", "worker", None]:
        out_t = pt_mod.filter_tool_schemas_for_capacity(
            tools,
            "qwen3-8b",
            provider_name="ollama",
            domain_profile=dom,
            task_role="coding_agent" if dom is None else None,
            priority_names=["extra_5"],
            max_compact_tools=4,
        )
        assert len(out_t) == 4
    # Fallback when get_role_capability_profile raises
    import monika.core.config.role_profiles as rp_mod

    monkeypatch.setattr(
        rp_mod, "get_role_capability_profile", lambda _r: (_ for _ in ()).throw(RuntimeError("no role"))
    )
    out_t_fb = pt_mod.filter_tool_schemas_for_capacity(
        tools, "qwen3-8b", provider_name="ollama", task_role="missing", max_compact_tools=3
    )
    assert len(out_t_fb) == 3


@pytest.mark.asyncio
async def test_tool_condenser_news_dicts_and_digest_narratives(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Verify ToolObservationCondenser handles list/dict news_items, items, large digests, and generic dict fallbacks cleanly."""
    import json
    from monika.infrastructure.llm.tool_condenser import ToolObservationCondenser

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    condenser = ToolObservationCondenser(
        settings={"context_compaction": {"tool_condense_threshold_tokens": 300}},
    )

    # 1. List of news items -> wrap_envelope=True, plus None-return fallback for non-news primitives
    news_list = [
        {"title": f"Macro event {i}", "impact": "HIGH", "summary": "S" * 350, "source": "Reuters"} for i in range(12)
    ]
    out_list = condenser._condense_news(news_list, spill_pointer="blob://list1")
    assert len(out_list) < len(json.dumps(news_list))

    # Empty list or huge extra pad alongside tiny news_items falls back without bloating size
    monkeypatched_none = {"news_items": [], "pad": "macro inflation signal " * 300}
    out_empty_items = condenser._condense_news(monkeypatched_none, spill_pointer="blob://emp")
    assert len(out_empty_items) < len(json.dumps(monkeypatched_none))
    oversized_pad = {"news_items": [{"title": "x", "summary": "y"}], "pad": "macro inflation signal " * 300}
    out_oversized_pad = condenser._condense_news(oversized_pad, spill_pointer="blob://pad")
    assert len(out_oversized_pad) < len(json.dumps(oversized_pad))

    # 2. Dict with "news_items" + with and without spill_pointer
    news_dict = {
        "news_items": [
            {"title": f"Item {i}", "impact": "HIGH", "summary": "M" * 400, "source": "Bloomberg"} for i in range(12)
        ],
        "count": 12,
    }
    out_dict_spill = json.loads(condenser._condense_news(news_dict, spill_pointer="blob://d1"))
    assert out_dict_spill["total_items_reported"] == 12
    assert len(out_dict_spill["news_items"]) == 6
    assert out_dict_spill["_spill_ref"] == "blob://d1"
    out_dict_nospill = json.loads(condenser._condense_news({"items": news_dict["news_items"]}, spill_pointer=""))
    assert "_spill_ref" not in out_dict_nospill
    assert len(out_dict_nospill["items"]) == 6

    # 3. Dict with large "digest" narrative (like 10,966-token get_news_digest)
    big_digest = {"generated_at": "2026-12-03", "digest": "Inflation update. " * 400, "theme_count": 4}
    out_digest = json.loads(condenser._condense_news(big_digest, spill_pointer="blob://dig1"))
    assert len(out_digest["digest"]) < len(big_digest["digest"])
    assert out_digest["_spill_ref"] == "blob://dig1"
    out_digest_nospill = json.loads(condenser._condense_news(big_digest, spill_pointer=""))
    assert "_spill_ref" not in out_digest_nospill

    # 4. Generic large dict fallback + None return from lfsp_condense_news on list/dict
    generic_dict = {"meta": "sentiment", "buckets": [{"topic": f"t{i}", "detail": "X" * 300} for i in range(25)]}
    out_gen = condenser._condense_news(generic_dict, spill_pointer="blob://gen1")
    assert "[_spill_ref: blob://gen1]" in out_gen
    assert len(out_gen) < len(json.dumps(generic_dict))
    out_gen_nospill = condenser._condense_news({"small": "value"}, spill_pointer="")
    assert "_spill_ref" not in out_gen_nospill
    monkeypatch.setattr("monika.infrastructure.llm.tool_condenser.lfsp_condense_news", lambda *_a, **_kw: None)
    assert len(condenser._condense_news(news_list, spill_pointer="blob://none")) < len(json.dumps(news_list))
    assert len(condenser._condense_news(news_dict, spill_pointer="blob://none2")) < len(json.dumps(news_dict))
    assert "plain raw text" in condenser._condense_news("plain raw text " * 300, spill_pointer="blob://str")
    assert json.loads(condenser._condense_ohlcv([{"invalid": 1}])) == [{"invalid": 1}]
    assert condenser._condense_ohlcv([]) == "[]"
    assert "unmitigated_zones" in condenser._apply_lfsp("get_smc_zones", json.dumps([{"is_mitigated": False}]))
    huge_disk = await condenser.condense_observation(
        tool_name="web_search",
        tool_output={"items": [{"title": "T", "summary": "X" * 3000} for _ in range(10)]},
        session=None,
    )
    assert len(huge_disk) < 25000
    assert condenser._condense_ohlcv({"not_candles": 1}) == '{"not_candles": 1}'
    valid_ohlcv = [{"open": 100.0, "high": 105.0, "low": 95.0, "close": 101.0 + i, "volume": 500} for i in range(15)]
    ohlcv_condensed = json.loads(condenser._condense_ohlcv(valid_ohlcv, symbol="XAUUSD"))
    assert ohlcv_condensed["total_bars_span"] == 15
    mid_disk = await condenser.condense_observation(
        tool_name="web_search",
        tool_output={"items": [{"title": "T", "summary": "M" * 400} for _ in range(6)]},
        session=None,
    )
    assert len(mid_disk) > 0
    monkeypatch.setattr("monika.infrastructure.llm.tool_condenser.spill_tool_output", lambda *_a, **_kw: "[]")
    arr_spill = await condenser.condense_observation(
        tool_name="web_search",
        tool_output={"items": [{"title": "T", "summary": "A" * 400} for _ in range(6)]},
        session=None,
    )
    assert "items" in arr_spill
    monkeypatch.setattr(
        "monika.infrastructure.llm.tool_condenser.spill_tool_output",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")),
    )
    err_spill = await condenser.condense_observation(
        tool_name="web_search",
        tool_output={"items": [{"title": "T", "summary": "E" * 400} for _ in range(6)]},
        session=None,
    )
    assert "items" in err_spill
    smc_res = json.loads(condenser._condense_smc({"fvg_zones": [{"is_mitigated": True}] * 2}, spill_pointer=""))
    assert "_spill_ref" not in smc_res
