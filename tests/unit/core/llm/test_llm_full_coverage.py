"""Comprehensive branch-level coverage tests for monika.core.llm."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

import monika.core.llm.prompt_disciplines as prompt_disciplines_mod
from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.core.llm.caveman_compressor import compress_tool_payload
from monika.core.llm.data_dedup import DataFetchDeduplicator
from monika.core.llm.json_parsing import _repair_containers, extract_and_parse_json
from monika.core.llm.prompt_disciplines import (
    CODING_EXECUTION_DISCIPLINE,
    CODING_VERIFICATION_GUIDANCE,
    CUA_EXECUTION_DISCIPLINE,
    GENERAL_EXECUTION_DISCIPLINE,
    RESEARCH_EXECUTION_DISCIPLINE,
    RESEARCH_VERIFICATION_GUIDANCE,
    TOOL_USE_ENFORCEMENT_GUIDANCE,
    TRADING_VERIFICATION_GUIDANCE,
    UNIVERSAL_ANTI_SLOP_AND_EFFORT_RUBRIC,
    UNIVERSAL_EXECUTION_DISCIPLINE,
    get_model_discipline,
    get_universal_anti_slop_and_effort_rubric,
    get_universal_execution_discipline,
)


class TestCacheBreakpointManager:
    def test_get_canonical_debate_system_prompt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(CacheBreakpointManager, "CANONICAL_INSTITUTIONAL_ANCHOR", None)
        first = CacheBreakpointManager.get_canonical_debate_system_prompt(include_discipline=True)
        second = CacheBreakpointManager.get_canonical_debate_system_prompt(include_discipline=True)
        no_disc = CacheBreakpointManager.get_canonical_debate_system_prompt(include_discipline=False)

        assert first == second
        assert "<execution_discipline>" in first
        assert "<execution_discipline>" not in no_disc
        assert "UNIVERSAL ADVERSARIAL MULTI-AGENT DEBATE" in no_disc

    def test_build_shared_debate_user_message(self) -> None:
        minimal = CacheBreakpointManager.build_shared_debate_user_message(
            fact_sheet={"price": 1.1},
            original_context="ctx",
        )
        assert "=== TIER 2 CYCLE CACHE BREAKPOINT ===" in minimal
        assert "[DEBATE_LEDGER]:" not in minimal
        assert "<task_directive>" not in minimal

        full = CacheBreakpointManager.build_shared_debate_user_message(
            fact_sheet={"price": 1.1},
            original_context="ctx",
            append_ledger={"custom_note": "alpha", "bull_claim": "long"},
            task_directive="  Evaluate risk.  ",
        )
        assert "[DEBATE_LEDGER]:" in full
        assert "<task_directive>\nEvaluate risk.\n</task_directive>" in full
        assert full.index('"bull_claim"') < full.index('"custom_note"')

    def test_compute_disjoint_cache_metrics(self) -> None:
        zero_metrics = CacheBreakpointManager.compute_disjoint_cache_metrics(0, 0)
        assert zero_metrics["total_input_tokens"] == 0
        assert zero_metrics["kv_cache_hit_rate"] == 0.0

        nonzero = CacheBreakpointManager.compute_disjoint_cache_metrics(
            100, 300, cache_write_tokens=100, output_tokens=50
        )
        assert nonzero["total_input_tokens"] == 500
        assert nonzero["total_tokens"] == 550
        assert nonzero["kv_cache_hit_rate"] == pytest.approx(0.6)

    def test_get_min_cacheable_chars(self) -> None:
        assert CacheBreakpointManager.get_min_cacheable_chars("gemini-3-flash") == (
            CacheBreakpointManager.GEMINI_3_MIN_CACHEABLE_CHARS
        )
        assert CacheBreakpointManager.get_min_cacheable_chars("claude-opus-4.5") == (
            CacheBreakpointManager.GEMINI_3_MIN_CACHEABLE_CHARS
        )
        assert CacheBreakpointManager.get_min_cacheable_chars("gemini-2.5-pro") == (
            CacheBreakpointManager.GEMINI_25_MIN_CACHEABLE_CHARS
        )
        assert CacheBreakpointManager.get_min_cacheable_chars("claude-sonnet-4-6") == (
            CacheBreakpointManager.GEMINI_25_MIN_CACHEABLE_CHARS
        )
        assert CacheBreakpointManager.get_min_cacheable_chars("gpt-4o") == CacheBreakpointManager.MIN_CACHEABLE_CHARS
        assert CacheBreakpointManager.get_min_cacheable_chars(None) == CacheBreakpointManager.MIN_CACHEABLE_CHARS

    def test_is_small_roles_anchor_enabled(self) -> None:
        assert CacheBreakpointManager.is_small_roles_anchor_enabled() is True
        assert CacheBreakpointManager.is_small_roles_anchor_enabled(settings={"llm": None}) is True
        assert (
            CacheBreakpointManager.is_small_roles_anchor_enabled(settings={"llm": {"small_roles_anchor": None}}) is True
        )
        assert (
            CacheBreakpointManager.is_small_roles_anchor_enabled(settings={"llm": {"small_roles_anchor": False}})
            is False
        )
        assert (
            CacheBreakpointManager.is_small_roles_anchor_enabled(settings={"llm": {"small_roles_anchor": True}}) is True
        )

        dict_cfg = {"llm": {"small_roles_anchor": {"enabled": True, "opt_out_roles": ["classifier"]}}}
        assert CacheBreakpointManager.is_small_roles_anchor_enabled(settings=dict_cfg, task_role="classifier") is False
        assert CacheBreakpointManager.is_small_roles_anchor_enabled(settings=dict_cfg, task_role="analyst") is True
        assert CacheBreakpointManager.is_small_roles_anchor_enabled(settings=dict_cfg, task_role=None) is True

        obj_disabled = SimpleNamespace(llm=SimpleNamespace(small_roles_anchor=SimpleNamespace(enabled=False)))
        assert CacheBreakpointManager.is_small_roles_anchor_enabled(settings=obj_disabled) is False

        obj_opt_out = SimpleNamespace(
            llm=SimpleNamespace(small_roles_anchor=SimpleNamespace(enabled=True, opt_out_roles=["router"]))
        )
        assert CacheBreakpointManager.is_small_roles_anchor_enabled(settings=obj_opt_out, task_role="router") is False
        assert CacheBreakpointManager.is_small_roles_anchor_enabled(settings=SimpleNamespace(llm=None)) is True

    def test_should_inject_anchor(self) -> None:
        assert CacheBreakpointManager.should_inject_anchor(provider_name="ollama") is False
        assert CacheBreakpointManager.should_inject_anchor(model_name="openrouter/free") is False
        assert CacheBreakpointManager.should_inject_anchor(model_name="qwen:free") is False
        assert (
            CacheBreakpointManager.should_inject_anchor(
                settings={"llm": {"small_roles_anchor": False}},
            )
            is False
        )
        assert (
            CacheBreakpointManager.should_inject_anchor(
                model_name="gpt-4o",
                provider_name="openai",
                current_prompt_chars=5000,
                force=True,
            )
            is True
        )
        assert (
            CacheBreakpointManager.should_inject_anchor(
                model_name="gpt-4o",
                provider_name="openai",
                current_prompt_chars=5000,
                force=False,
            )
            is False
        )
        assert (
            CacheBreakpointManager.should_inject_anchor(
                model_name="gpt-4o",
                provider_name="openai",
                current_prompt_chars=100,
            )
            is True
        )

    def test_pad_system_prompt_to_threshold(self) -> None:
        assert CacheBreakpointManager.pad_system_prompt_to_threshold(" hi ", provider_name="groq") == "hi"
        assert CacheBreakpointManager.pad_system_prompt_to_threshold("hi", model_name="llama:free") == "hi"
        assert CacheBreakpointManager.pad_system_prompt_to_threshold("hi", provider_name="deepseek") == "hi"
        assert CacheBreakpointManager.pad_system_prompt_to_threshold("hi", model_name="deepseek-chat") == "hi"

        anchored = CacheBreakpointManager.CANONICAL_TIER0_ANCHOR.strip() + "\nExtra"
        assert CacheBreakpointManager.pad_system_prompt_to_threshold(anchored) == anchored
        assert (
            CacheBreakpointManager.pad_system_prompt_to_threshold("[GOVERNANCE_ANCHOR]: x") == "[GOVERNANCE_ANCHOR]: x"
        )

        assert (
            CacheBreakpointManager.pad_system_prompt_to_threshold(
                "hi",
                settings={"llm": {"small_roles_anchor": False}},
            )
            == "hi"
        )

        role_padded = CacheBreakpointManager.pad_system_prompt_to_threshold("Analyze", task_role="analyst")
        assert "=== ROLE DIRECTIVE ===\n\nAnalyze" in role_padded

        forced = CacheBreakpointManager.pad_system_prompt_to_threshold("Analyze", force=True)
        assert "=== ROLE DIRECTIVE ===\n\nAnalyze" in forced

        large_prompt = "x" * 5000
        assert (
            CacheBreakpointManager.pad_system_prompt_to_threshold(
                large_prompt,
                model_name="gpt-4o",
                task_role="analyst",
            )
            == large_prompt
        )

        too_short = "x" * 100
        assert CacheBreakpointManager.pad_system_prompt_to_threshold(too_short, model_name="gpt-4o") == too_short

        striking_distance = "x" * 3500
        padded = CacheBreakpointManager.pad_system_prompt_to_threshold(striking_distance, model_name="gpt-4o")
        assert len(padded) >= CacheBreakpointManager.MIN_CACHEABLE_CHARS
        assert CacheBreakpointManager.CANONICAL_INVARIANT_RULES.strip() in padded

        class ShortRulesMgr(CacheBreakpointManager):
            CANONICAL_INVARIANT_RULES = "short rule"

        short_padded = ShortRulesMgr.pad_system_prompt_to_threshold("x" * 3000, model_name="gpt-4o")
        assert "[CACHE_ANCHOR_RULES]:" in short_padded
        assert len(short_padded) >= CacheBreakpointManager.MIN_CACHEABLE_CHARS

    def test_wrap_system_tiers(self) -> None:
        mgr = CacheBreakpointManager()

        only_t3 = mgr.wrap_system_tiers("", "", "cycle data", ttl="1h")
        assert len(only_t3) == 1
        assert only_t3[0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}

        padded_both = mgr.wrap_system_tiers(
            "t1",
            "t2",
            "t3",
            pad_to_cache_threshold=True,
            single_system_breakpoint=True,
        )
        assert len(padded_both) == 2
        assert "cache_control" not in padded_both[0]
        assert padded_both[1]["cache_control"] == {"type": "ephemeral"}
        assert CacheBreakpointManager.CANONICAL_INVARIANT_RULES.strip() in padded_both[0]["text"]

        long_t1 = "a" * (CacheBreakpointManager.MIN_CACHEABLE_CHARS + 10)
        unpadded_t1_only = mgr.wrap_system_tiers(
            long_t1,
            "",
            "",
            pad_to_cache_threshold=True,
            single_system_breakpoint=True,
        )
        assert len(unpadded_t1_only) == 1
        assert unpadded_t1_only[0]["cache_control"] == {"type": "ephemeral"}

    def test_find_completed_transaction_endpoints_and_apply_to_messages(self) -> None:
        mgr = CacheBreakpointManager()
        assert mgr.apply_to_messages([]) == []

        msgs = [
            {"role": "user", "content": "plain"},
            {
                "role": "user",
                "content": ["raw_item", {"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}],
            },
            {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]},
            {"role": "tool", "content": "tool out"},
            {"role": "assistant", "content": "done"},
        ]
        endpoints = mgr.find_completed_transaction_endpoints(msgs)
        assert endpoints == [2, 3]

        applied = mgr.apply_to_messages(msgs, max_message_breakpoints=2, ttl="5m")
        assert "cache_control" not in applied[1]["content"][1]
        assert applied[2]["content"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "5m"}
        assert applied[3]["content"][0]["cache_control"] == {"type": "ephemeral", "ttl": "5m"}

        non_tool_two = [{"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"}]
        applied_two = mgr.apply_to_messages(non_tool_two)
        assert applied_two[0]["content"][0]["cache_control"] == {"type": "ephemeral"}

        single_empty_list = [{"role": "user", "content": []}]
        applied_single = mgr.apply_to_messages(single_empty_list)
        assert applied_single[0]["content"] == []

        explicit_idx = mgr.apply_to_messages([{"role": "user", "content": "hi"}], checkpoint_turn_index=-1)
        assert explicit_idx[0]["content"][0]["cache_control"] == {"type": "ephemeral"}

        out_of_range = mgr.apply_to_messages([{"role": "user", "content": "hi"}], checkpoint_turn_index=99)
        assert out_of_range[0]["content"] == "hi"

    def test_wrap_classify_json(self) -> None:
        mgr = CacheBreakpointManager()

        s_empty_pad, t_empty = mgr.wrap_classify_json(None, pad_to_cache_threshold=True)
        assert len(s_empty_pad) == 1
        assert s_empty_pad[0]["text"] == mgr.CANONICAL_INVARIANT_RULES.strip()
        assert t_empty == []

        s_short_pad, t_schema = mgr.wrap_classify_json(
            "classify",
            tool_schema={"name": "emit"},
            pad_to_cache_threshold=True,
        )
        assert s_short_pad[0]["text"].endswith("classify")
        assert t_schema[0]["cache_control"] == {"type": "ephemeral"}

        long_sys = "z" * (mgr.MIN_CACHEABLE_CHARS + 5)
        s_long_pad, _ = mgr.wrap_classify_json(long_sys, pad_to_cache_threshold=True)
        assert s_long_pad[0]["text"] == long_sys

        s_nopad_empty, _ = mgr.wrap_classify_json("", pad_to_cache_threshold=False)
        assert s_nopad_empty == []

        s_nopad_text, _ = mgr.wrap_classify_json("hello", pad_to_cache_threshold=False)
        assert s_nopad_text[0]["text"] == "hello"


class TestCavemanCompressor:
    def test_compress_tool_payload_all_branches(self) -> None:
        assert compress_tool_payload({"a": 1}, depth=31, max_depth=30) == {"a": 1}

        circ_dict: dict[str, object] = {"k": "v"}
        circ_dict["self"] = circ_dict
        circ_list: list[object] = [1]
        circ_list.append(circ_list)

        payload = {
            "drop_none": None,
            "drop_empty_str": "",
            "drop_empty_list": [],
            "drop_nested_empty": {"inner": None},
            "events": None,
            "news": [],
            "dxy": {"inner": None},
            "circ": circ_dict,
            "list_val": [None, "", {}, [None], "keep", circ_list],
            "zero": 1e-12,
            "tiny": 0.00012345678,
            "normal": 1.2345678,
            "whole_float": 5.000001,
            "int_val": 42,
        }
        res = compress_tool_payload(payload, strip_empty_collections=True)
        assert "drop_none" not in res
        assert "drop_empty_str" not in res
        assert "drop_empty_list" not in res
        assert "drop_nested_empty" not in res
        assert res["events"] is None
        assert res["news"] == []
        assert res["dxy"] == {}
        assert res["circ"] == {"k": "v"}
        assert res["list_val"] == ["keep", [1]]
        assert res["zero"] == 0.0
        assert res["tiny"] == 0.000123457
        assert res["normal"] == 1.23457
        assert res["whole_float"] == 5
        assert type(res["whole_float"]) is int
        assert res["int_val"] == 42

        kept = compress_tool_payload({"a": [], "b": [{}]}, strip_empty_collections=False)
        assert kept == {"a": [], "b": [{}]}


class TestDataDedup:
    def test_data_fetch_deduplicator(self) -> None:
        dedup = DataFetchDeduplicator(maxsize=2)
        long_a = "A" * 60
        long_b = "B" * 60
        long_c = "C" * 60

        assert dedup.check_and_record("unknown_tool", {"x": 1}, long_a) is None
        assert dedup.check_and_record("get_atr", {"x": 1}, "short") is None
        assert dedup.check_and_record("get_atr", {"x": 1}, "") is None

        assert dedup.check_and_record("get_atr", {"x": 1}, long_a) is None
        notice = dedup.check_and_record("get_atr", {"x": 1}, long_a)
        assert notice is not None and "gen 1" in notice

        assert dedup.check_and_record("get_atr", {"x": 1}, long_b) is None
        assert dedup.check_and_record("get_dxy", {1: "a", "b": 2}, long_a) is None
        assert dedup.check_and_record("get_vix", {"x": 3}, long_c) is None
        assert len(dedup._cache) == 2

        dedup.invalidate_on_compaction()
        assert dedup._generation == 2
        assert dedup.check_and_record("get_vix", {"x": 3}, long_c) is None


class TestJsonParsing:
    def test_extract_and_parse_json_edge_cases(self) -> None:
        assert extract_and_parse_json("") is None
        bad_text: Any = 123
        assert extract_and_parse_json(bad_text) is None

        assert extract_and_parse_json("123") is None
        assert extract_and_parse_json("<think>ignore me</think>\n[1, 2]") == {"items": [1, 2]}
        assert extract_and_parse_json('{"ok": true}') == {"ok": True}

        assert extract_and_parse_json('```json\n{"f": 1}\n```') == {"f": 1}
        fence_list = "```json\n[10, 20]\n```"
        assert extract_and_parse_json(fence_list) == {"items": [10, 20]}

        fence_raw = '```json\n123\n```\n```\nheader {"k": 1} tail\n```'
        assert extract_and_parse_json(fence_raw) == {"k": 1}

        fence_bad = "```\n{bad}\n```\n```\nno braces\n```"
        assert extract_and_parse_json(fence_bad) is None

        assert extract_and_parse_json('prefix {"a": 1} suffix') == {"a": 1}
        assert extract_and_parse_json("prefix [3, 4] suffix") == {"items": [3, 4]}

        assert extract_and_parse_json('{"a": True,}') == {"a": True}
        assert extract_and_parse_json("True") is None
        assert extract_and_parse_json("{TrueKey: TrueValue}") is None

        py_lit = 'prefix {"flag": True, "off": False, "nil": None, "s": "True \\"False\\"\\\\", "TrueKey": 1,}'
        assert extract_and_parse_json(py_lit) == {
            "flag": True,
            "off": False,
            "nil": None,
            "s": 'True "False"\\',
            "TrueKey": 1,
        }

        py_list = '["a", True, None,]'
        assert extract_and_parse_json(py_list) == {"items": ["a", True, None]}

        py_list_prefixed = 'items: ["a", False,]'
        assert extract_and_parse_json(py_list_prefixed) == {"items": ["a", False]}

        assert extract_and_parse_json('{"k": ""val""}') == {"k": "val"}
        assert extract_and_parse_json('prefix {"k": ""val""}') == {"k": "val"}
        assert extract_and_parse_json('[{"k": ""val""}]') == {"items": [{"k": "val"}]}
        assert extract_and_parse_json('prefix [""bad""]') is None
        assert extract_and_parse_json('"just a string') is None

        assert extract_and_parse_json('{"a": "line\\n\\\\", "b": "unclosed') == {
            "a": "line\n\\",
            "b": "unclosed",
        }
        assert extract_and_parse_json('{"a": 1, "b":') == {"a": 1, "b": None}
        assert extract_and_parse_json('{"a": [1, 2}') is None
        assert extract_and_parse_json('{"a": [1, 2') == {"a": [1, 2]}
        assert extract_and_parse_json('{"a": 1}}') == {"a": 1}
        assert extract_and_parse_json("[1, 2") == {"items": [1, 2]}
        assert extract_and_parse_json("{" + " " * 105 + ",") is None
        assert extract_and_parse_json('{"a": } } "b": "unclosed') is None
        assert extract_and_parse_json('{"a": 1,\n"b": "ok",\ngarbage_tail') == {"a": 1, "b": "ok"}
        assert extract_and_parse_json("{unfixable_key: [") is None
        assert extract_and_parse_json("just plain prose without json") is None
        assert _repair_containers("123") is None


class TestPromptDisciplines:
    def test_universal_and_model_disciplines(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert get_universal_execution_discipline("trading") == UNIVERSAL_EXECUTION_DISCIPLINE
        assert get_universal_execution_discipline("coding") == CODING_EXECUTION_DISCIPLINE
        assert get_universal_execution_discipline("research") == RESEARCH_EXECUTION_DISCIPLINE
        assert get_universal_execution_discipline("cua") == CUA_EXECUTION_DISCIPLINE
        assert get_universal_execution_discipline("general") == GENERAL_EXECUTION_DISCIPLINE
        assert get_universal_execution_discipline("unknown_profile") == GENERAL_EXECUTION_DISCIPLINE
        assert get_universal_anti_slop_and_effort_rubric() == UNIVERSAL_ANTI_SLOP_AND_EFFORT_RUBRIC

        assert get_model_discipline(None) == ""
        assert get_model_discipline("unknown-model-xyz") == ""
        trading_disc = get_model_discipline("gpt-4o", "trading")
        assert TOOL_USE_ENFORCEMENT_GUIDANCE in trading_disc
        assert TRADING_VERIFICATION_GUIDANCE in trading_disc

        monkeypatch.setattr(prompt_disciplines_mod, "TRADING_VERIFICATION_MODELS", ("claude",))
        no_verif = get_model_discipline("gpt-4o", "trading")
        assert TOOL_USE_ENFORCEMENT_GUIDANCE in no_verif
        assert TRADING_VERIFICATION_GUIDANCE not in no_verif
        monkeypatch.undo()

        assert get_model_discipline("claude-3-5-sonnet", "coding") == CODING_VERIFICATION_GUIDANCE
        assert get_model_discipline("gemini-2.5-pro", "research") == RESEARCH_VERIFICATION_GUIDANCE
