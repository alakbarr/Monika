"""Wave 3C-2a Group 4 tests: 100% statement + branch coverage for context, budgets, repair, and compaction."""

from __future__ import annotations

import asyncio
from collections import deque
import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from monika.application.agent.harness import (
    context_budget_manager,
    context_compressor,
    dynamic_tool_loader,
    general_tool_pruner,
    message_budgeter,
    message_repair,
    response_normalizer,
    summary_compactor,
)


# ---------------------------------------------------------------------------
# general_tool_pruner.py
# ---------------------------------------------------------------------------


def test_general_tool_pruner_all_branches() -> None:
    GTP = general_tool_pruner.GeneralToolPruner
    assert GTP.safe_unicode_slice("") == ""
    assert GTP.prune_text("short", max_chars=50) == "short"
    assert "omitted by GeneralToolPruner" in GTP.prune_text("line1\n" * 40, max_chars=80, tool_name="bash")

    # prune_json: short, list (indent, compact, ultra_compact, fallback), dict (indent, compact, ultra_compact, fallback), invalid json
    assert GTP.prune_json({"a": 1}, max_chars=100) == '{"a": 1}'
    big_list = [{"idx": i, "val": "x" * 70} for i in range(20)]
    preview_payload = {
        "_pruned_status": "truncated_list",
        "tool_name": "",
        "total_items": 20,
        "head_items": big_list[:4],
        "tail_items": big_list[-3:],
        "notice": "List truncated by GeneralToolPruner: showing first 4 and last 3 of 20 items.",
    }
    preview_list_compact = json.dumps(preview_payload, default=str)
    preview_list_indent = json.dumps(preview_payload, indent=2, default=str)
    assert "_pruned_status" in GTP.prune_json(big_list, max_chars=len(preview_list_indent) + 20)
    assert "_pruned_status" in GTP.prune_json(big_list, max_chars=len(preview_list_compact) + 4)
    assert "_pruned_status" in GTP.prune_json(big_list, max_chars=len(preview_list_compact))
    assert "_pruned_status" in GTP.prune_json(big_list, max_chars=len(preview_list_compact) - 10)
    assert "truncated_json" in GTP.prune_json(["x" * 80 for _ in range(4)], max_chars=120)
    assert "truncated_json" in GTP.prune_json(1234567890, max_chars=5)
    assert "truncated_json" in GTP.prune_json(big_list, max_chars=200)

    big_dict = {
        f"k{i}": (
            [1, 2, 3, 4] if i == 0 else {"a": 1, "b": 2, "c": 3, "d": 4} if i == 1 else ("value_" + "x" * 100 + str(i))
        )
        for i in range(12)
    }
    subset_dict_compact = json.dumps(
        {
            "k0": [1, 2, 3],
            "k1": {"a": 1, "b": 2, "c": 3},
            **{f"k{i}": big_dict[f"k{i}"] for i in range(2, 6)},
            **{f"k{i}": big_dict[f"k{i}"] for i in range(9, 12)},
            "_pruned_notice": "Dictionary truncated: showing key subset of 12 total keys.",
        }
    )
    assert "_pruned_notice" in GTP.prune_json(big_dict, max_chars=len(subset_dict_compact) + 150)
    assert "_pruned_notice" in GTP.prune_json(big_dict, max_chars=len(subset_dict_compact))
    assert "truncated to 2" in GTP.prune_json(big_dict, max_chars=300)
    assert "truncated_json" in GTP.prune_json({"a": "x" * 80, "b": "y" * 80}, max_chars=90)
    assert "truncated_json" in GTP.prune_json(big_dict, max_chars=80)
    assert "truncated_json" in GTP.prune_json("{not valid json" * 20, max_chars=100)

    # truncate_line, truncate_head, truncate_tail
    assert GTP.truncate_line("x" * 600, max_chars=100).count("...[line truncated]...") == 1
    assert GTP.truncate_head("") == ""
    assert GTP.truncate_head("a\nb", max_chars=100) == "a\nb"
    assert "remaining lines" in GTP.truncate_head("\n".join(f"line_{i}" for i in range(20)), max_chars=40, max_lines=10)
    assert "remaining lines" in GTP.truncate_head("\n".join(f"l{i}" for i in range(20)), max_chars=10000, max_lines=5)
    assert GTP.truncate_tail("") == ""
    assert GTP.truncate_tail("a\nb", max_chars=100) == "a\nb"
    assert "earlier lines" in GTP.truncate_tail("\n".join(f"line_{i}" for i in range(20)), max_chars=40, max_lines=10)
    assert "earlier lines" in GTP.truncate_tail("\n".join(f"l{i}" for i in range(20)), max_chars=10000, max_lines=5)

    # prune_by_tool_type
    assert "a" in GTP.prune_by_tool_type("t", {"a": 1}, max_chars=100)
    assert "truncated" in GTP.prune_by_tool_type("t", '{"a": "' + "x" * 200 + '"}', max_chars=80)
    assert "remaining" in GTP.prune_by_tool_type("read_file", "{badjson" + "\nline" * 30, max_chars=50)
    assert "earlier" in GTP.prune_by_tool_type("terminal", "log\n" * 30, max_chars=50)
    assert "omitted" in GTP.prune_by_tool_type("grep_search", "hit\n" * 30, max_chars=50)
    assert "omitted" in GTP.prune_by_tool_type("other_tool", "txt\n" * 30, max_chars=50)


# ---------------------------------------------------------------------------
# dynamic_tool_loader.py
# ---------------------------------------------------------------------------


def test_dynamic_tool_loader_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    DTL = dynamic_tool_loader.DynamicToolLoader
    assert DTL.schema_tool_name("bad") == ""
    assert DTL.schema_tool_name({"function": {"name": "fn_a"}}) == "fn_a"
    assert DTL.is_protected_from_dynamic_eviction("") is True
    assert DTL.is_protected_from_dynamic_eviction("submit_asset_analysis") is True
    assert DTL.is_protected_from_dynamic_eviction("get_custom") is False

    assert DTL.resolve_registered_tool_category("  ") is None
    assert DTL.resolve_registered_tool_category("search_tools") == "CORE"
    assert DTL.resolve_registered_tool_category("read_file") is not None
    assert DTL.resolve_registered_tool_category("unregistered_xyz_999") is None

    # Force unified_tool_registry exception -> fallback to ProgressiveToolRegistry.CATEGORY_MAP -> exception -> None
    monkeypatch.setattr(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry._ensure_builtins_loaded",
        lambda: (_ for _ in ()).throw(RuntimeError("reg err")),
    )
    assert DTL.resolve_registered_tool_category("get_price_history") is not None
    assert DTL.resolve_registered_tool_category("unregistered_xyz_999") is None
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_registry.ProgressiveToolRegistry.CATEGORY_MAP",
        123,
    )
    assert DTL.resolve_registered_tool_category("unknown_xyz") is None

    # filter_loaded_tools_for_role
    schemas = [{"name": "read_file"}, {"name": "place_order"}]
    assert DTL.filter_loaded_tools_for_role(None, "GENERAL", schemas) == schemas

    from monika.core.config import role_profiles

    monkeypatch.setattr(
        role_profiles,
        "ROLE_CAPABILITY_PROFILES",
        {
            **role_profiles.ROLE_CAPABILITY_PROFILES,
            "restricted_role": SimpleNamespace(allowed_tool_categories=frozenset({"CORE", "SYSTEM", "GENERAL"})),
        },
    )
    monkeypatch.setattr(role_profiles, "resolve_canonical_task_role", lambda r, warn=False: r)
    assert DTL.filter_loaded_tools_for_role("unknown_profile_x", "CORE", schemas) == schemas
    assert DTL.filter_loaded_tools_for_role("restricted_role", "TRADING", schemas) == []

    monkeypatch.setattr(
        DTL, "resolve_registered_tool_category", staticmethod(lambda n: "TRADING" if n == "place_order" else "CORE")
    )
    filtered = DTL.filter_loaded_tools_for_role("restricted_role", "CORE", schemas)
    assert [s["name"] for s in filtered] == ["read_file"]
    assert [s["name"] for s in DTL.filter_loaded_tools_for_role("restricted_role", "", schemas)] == ["read_file"]

    monkeypatch.setattr(
        role_profiles, "resolve_canonical_task_role", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("err"))
    )
    assert DTL.filter_loaded_tools_for_role("restricted_role", "DYNAMIC", schemas) == schemas

    # cap_dynamic_tools_for_capacity & resolve_compact_tool_cap
    assert DTL.cap_dynamic_tools_for_capacity(None, None, [], current_active_count=0) == []
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(resolve_compact_tool_budget_if_needed=lambda **_kw: None),
    )
    assert len(DTL.cap_dynamic_tools_for_capacity(None, {}, [{"name": "a"}], current_active_count=0)) == 1
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(resolve_compact_tool_budget_if_needed=lambda **_kw: 3),
    )
    assert (
        len(
            DTL.cap_dynamic_tools_for_capacity(
                None, {"max_compact_tools": 3}, [{"name": "a"}, {"name": "b"}], current_active_count=2
            )
        )
        == 1
    )
    monkeypatch.setattr(
        DTL, "resolve_compact_tool_cap", staticmethod(lambda *_a: (_ for _ in ()).throw(RuntimeError("cap err")))
    )
    assert len(DTL.cap_dynamic_tools_for_capacity(None, None, [{"name": "a"}], current_active_count=0)) == 1

    # promote_dynamic_tools_with_lru
    assert DTL.promote_dynamic_tools_with_lru(None, None, [], set(), [], deque()) == []
    assert DTL.promote_dynamic_tools_with_lru(None, None, [], {"dup"}, [{"name": "dup"}], deque()) == []

    # max_cap=None path (both new and already-in-LRU) + exception fallback
    monkeypatch.setattr(DTL, "resolve_compact_tool_cap", staticmethod(lambda *_a: None))
    active: List[Dict[str, Any]] = []
    active_names: set[str] = set()
    lru: deque[str] = deque(["t_new"])
    DTL.promote_dynamic_tools_with_lru(None, None, active, active_names, [{"name": "t_new"}, {"name": "t_new2"}], lru)
    assert "t_new" in active_names and "t_new2" in active_names

    monkeypatch.setattr(
        DTL, "resolve_compact_tool_cap", staticmethod(lambda *_a: (_ for _ in ()).throw(RuntimeError("lru err")))
    )
    assert DTL.promote_dynamic_tools_with_lru(None, None, active, active_names, [{"name": "t_err"}], deque())

    # max_cap reached vs under max_cap with existing lru entry
    monkeypatch.setattr(DTL, "resolve_compact_tool_cap", staticmethod(lambda *_a: 5))
    lru_pre = deque(["t_cap"])
    DTL.promote_dynamic_tools_with_lru(None, None, [{"name": "a"}], {"a"}, [{"name": "t_cap"}], lru_pre)

    monkeypatch.setattr(DTL, "resolve_compact_tool_cap", staticmethod(lambda *_a: 2))
    active2 = [{"name": "read_file"}, {"name": "evict_me"}]
    names2 = {"read_file", "evict_me"}
    lru2: deque[str] = deque(["read_file", "ghost", "evict_me"])
    promoted = DTL.promote_dynamic_tools_with_lru(None, None, active2, names2, [{"name": "fresh_tool"}], lru2)
    assert [p["name"] for p in promoted] == ["fresh_tool"] and "evict_me" not in names2

    # Fallback scan eviction (LRU empty) + un-evictable break
    active3 = [{"name": "read_file"}, {"name": "untracked_evict"}]
    names3 = {"read_file", "untracked_evict"}
    promoted3 = DTL.promote_dynamic_tools_with_lru(
        None, None, active3, names3, [{"name": "t_x"}, {"name": "t_y"}], deque()
    )
    assert len(promoted3) == 1

    active4 = [{"name": "read_file"}, {"name": "search_tools"}]
    assert (
        DTL.promote_dynamic_tools_with_lru(None, None, active4, {"read_file", "search_tools"}, [{"name": "z"}], deque())
        == []
    )


# ---------------------------------------------------------------------------
# response_normalizer.py
# ---------------------------------------------------------------------------


def test_response_normalizer_all_branches() -> None:
    RN = response_normalizer.ResponseNormalizer
    assert RN.safe_int(True) == 0
    assert RN.safe_int(7.9) == 7

    assert RN.parse_raw_arguments(None) == {}
    assert RN.parse_raw_arguments({"a": 1}) == {"a": 1}
    assert RN.parse_raw_arguments("  ") == {}
    assert RN.parse_raw_arguments('{"a": 1}') == {"a": 1}
    assert "__parse_error__" in RN.parse_raw_arguments("[1, 2]")
    assert RN.parse_raw_arguments("{'a': 1,}") == {"a": 1}
    assert "__parse_error__" in RN.parse_raw_arguments("{totally bad")
    assert RN.parse_raw_arguments([("k", "v")]) == {"k": "v"}
    assert "__parse_error__" in RN.parse_raw_arguments(123)

    # 1. Dict response
    tcs, txt, sr, it, ot, tt, ct = RN.normalize_llm_response(
        {
            "content": [
                {"type": "text", "text": "Hi "},
                {"type": "tool_use", "id": "c1", "name": "ping", "input": {"x": 1}, "thoughtSignature": "ts1"},
            ],
            "tool_calls": [{"id": "c2", "function": {"name": "read_file", "arguments": '{"path": "a.py"}'}}],
            "usage": {"input_tokens": 10, "output_tokens": 5, "thinking_tokens": 2, "cached_tokens": 1},
            "stop_reason": "tool_use",
        }
    )
    assert len(tcs) == 2 and tcs[0]["thoughtSignature"] == "ts1" and txt == "Hi " and ct == 1
    assert RN.normalize_llm_response({"content": "plain"})[1] == "plain"

    # 2. OpenAI ChatCompletion
    with pytest.raises(ValueError, match="empty or None"):
        RN.normalize_llm_response(SimpleNamespace(choices=[]))
    with pytest.raises(ValueError, match="missing message"):
        RN.normalize_llm_response(SimpleNamespace(choices=[SimpleNamespace(message=None)]))

    oai_resp = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="done",
                    tool_calls=[SimpleNamespace(id="o1", name="ping", arguments='{"a": 1}', thought_signature="sig_o")],
                    reasoning_content="thought",
                    thought_signature="ts_msg",
                    reasoning_details=[{"step": 1}],
                    model_extra={"extra_content": {"k": 1}},
                ),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=20,
            completion_tokens=10,
            thinking_tokens=0,
            completion_tokens_details=SimpleNamespace(reasoning_tokens=3),
            cache_read_input_tokens=0,
            cached_tokens=0,
            prompt_tokens_details=SimpleNamespace(cached_tokens=4),
        ),
    )
    tcs_o, txt_o, sr_o, it_o, ot_o, tt_o, ct_o = RN.normalize_llm_response(oai_resp)
    assert len(tcs_o) == 1 and sr_o == "stop" and tt_o == 3 and ct_o == 4

    # 3. Anthropic / MockResponse (list of objects/dicts, str, dict usage)
    anth_resp = SimpleNamespace(
        content=[
            SimpleNamespace(type="text", text="Hello"),
            SimpleNamespace(type="tool_use", id="a1", name="ping", input={"q": 1}),
            {"type": "text", "text": " World"},
            {"type": "tool_call", "id": "a2", "name": "ping", "arguments": {"q": 2}},
            {"type": "thinking", "thinking": "deep", "signature": "sig"},
            {"type": "redacted_thinking", "data": "enc"},
        ],
        tool_calls=[{"id": "a3", "name": "ping", "input": {}}],
        usage={
            "prompt_token_count": 5,
            "candidates_token_count": 6,
            "thoughts_token_count": 7,
            "cached_content_token_count": 8,
        },
        stop_reason="end_turn",
    )
    tcs_a, txt_a, sr_a, it_a, ot_a, tt_a, ct_a = RN.normalize_llm_response(anth_resp)
    assert len(tcs_a) == 3 and txt_a == "Hello World" and ct_a == 8

    str_mock = SimpleNamespace(
        content="<think>internal</think>final",
        usage=SimpleNamespace(input_tokens=1, output_tokens=2, thinking_tokens=0, cache_read_input_tokens=3),
    )
    assert RN.normalize_llm_response(str_mock)[1] == "<think>internal</think>final"

    # normalize_response_content
    recorded_empty: list[tuple[str, str, str]] = []
    fake_harness = SimpleNamespace(
        llm_client=SimpleNamespace(provider_name="openai", model="gpt-4o"),
        empty_response_guard=SimpleNamespace(record_empty_response=lambda p, m, r: recorded_empty.append((p, m, r))),
        _normalize_llm_response=RN.normalize_llm_response,
    )
    with pytest.raises(ValueError):
        RN.normalize_response_content(fake_harness, SimpleNamespace(choices=[]))
    assert recorded_empty == [("openai", "gpt-4o", "empty_choices")]

    blocks1, sr1, rsn1, *_ = RN.normalize_response_content(fake_harness, anth_resp, str_attr_fn=lambda *_a, **_kw: "x")
    assert any(b["type"] == "thinking" for b in blocks1) and any(b["type"] == "redacted_thinking" for b in blocks1)

    blocks2, sr2, rsn2, *_ = RN.normalize_response_content(fake_harness, str_mock)
    assert rsn2 == "internal" and blocks2[0]["type"] == "text"

    blocks3, _, rsn3, *_ = RN.normalize_response_content(fake_harness, oai_resp)
    assert rsn3 == "thought" and fake_harness._last_normalized_extra["thought_signature"] == "ts_msg"

    fake_harness_none = SimpleNamespace(
        llm_client=None,
        empty_response_guard=fake_harness.empty_response_guard,
        _normalize_llm_response=RN.normalize_llm_response,
    )
    with pytest.raises(ValueError):
        RN.normalize_response_content(fake_harness_none, SimpleNamespace(choices=[]))
    assert (
        RN.normalize_response_content(
            SimpleNamespace(
                llm_client=SimpleNamespace(),
                empty_response_guard=fake_harness.empty_response_guard,
                _normalize_llm_response=RN.normalize_llm_response,
            ),
            {"content": "ok"},
        )[0][0]["text"]
        == "ok"
    )

    # Extra ResponseNormalizer branches: dict non-dict/unknown/int content, OpenAI None attrs, non-dict anth blocks, non-choices ValueError, empty message, mismatched </think><think>
    assert RN.normalize_llm_response({"content": ["str_b", {"type": "other"}]})[1] == ""
    assert RN.normalize_llm_response({"content": 123})[1] == ""
    oai_none = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=None), finish_reason=None)],
        usage=None,
    )
    assert RN.normalize_llm_response(oai_none)[2] is None
    assert (
        RN.normalize_llm_response(SimpleNamespace(tool_calls=[{"id": "tc1", "name": "ping", "arguments": {}}]))[0][0][
            "id"
        ]
        == "tc1"
    )
    anth_extra = SimpleNamespace(
        content=[SimpleNamespace(type="other"), "raw_str", {"type": "text", "text": ""}],
    )
    assert RN.normalize_llm_response(anth_extra)[1] == ""
    assert RN.normalize_llm_response(SimpleNamespace(content=123))[1] == ""

    with pytest.raises(ValueError):
        RN.normalize_response_content(
            SimpleNamespace(
                llm_client=SimpleNamespace(provider_name="   ", model=123),
                empty_response_guard=fake_harness.empty_response_guard,
                _normalize_llm_response=RN.normalize_llm_response,
            ),
            SimpleNamespace(choices=[]),
        )
    with pytest.raises(ValueError):
        RN.normalize_response_content(
            fake_harness,
            SimpleNamespace(choices=[]),
            str_attr_fn=lambda *_a, **_kw: "custom",
        )
    assert RN.normalize_response_content(fake_harness, SimpleNamespace())[0] == []
    with pytest.raises(ValueError, match="bad payload"):
        RN.normalize_response_content(
            SimpleNamespace(
                llm_client=None,
                empty_response_guard=fake_harness.empty_response_guard,
                _normalize_llm_response=lambda _r: (_ for _ in ()).throw(ValueError("bad payload")),
            ),
            SimpleNamespace(),
        )
    # _normalize_llm_response mocked to succeed even when choices[0].message is None / missing extras / non-matching </think><think>
    h_empty_msg = SimpleNamespace(
        llm_client=None,
        empty_response_guard=fake_harness.empty_response_guard,
        _normalize_llm_response=lambda _r: ([], "</think> <think>", "stop", 0, 0, 0, 0),
    )
    b_unclosed = RN.normalize_response_content(
        h_empty_msg,
        SimpleNamespace(
            choices=[SimpleNamespace(message=None)], content=[{"type": "text", "text": ""}, {"type": "other"}]
        ),
    )
    assert b_unclosed[2] is None
    h_ws_rc = SimpleNamespace(
        llm_client=None,
        empty_response_guard=fake_harness.empty_response_guard,
        _normalize_llm_response=lambda _r: ([], "", "stop", 0, 0, 0, 0),
    )
    b_ws = RN.normalize_response_content(
        h_ws_rc,
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(reasoning_content="   ", model_extra={}))]),
    )
    assert b_ws[0] == [] and b_ws[2] is None


# ---------------------------------------------------------------------------
# message_repair.py
# ---------------------------------------------------------------------------


def test_message_repair_all_branches() -> None:
    assert message_repair.repair_message_history([]) == []

    # Merge consecutive assistant (all content & reasoning combinations) + orphaned tool + close_unanswered=False
    msgs: List[Dict[str, Any]] = [
        {
            "role": "assistant",
            "content": "part1",
            "reasoning_content": "rc1",
            "reasoning_details": [{"a": 1}],
            "_source_provider": "anthropic",
            "_source_model": "claude",
        },
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "part2"}],
            "tool_calls": [{"id": "c1", "name": "t"}],
            "reasoning_content": ["rc2"],
            "thinking_signature": "ts1",
            "thought_signature": "th1",
            "reasoning_details": [{"b": 2}],
        },
        {"role": "assistant", "content": "part3", "reasoning_content": "rc3"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "c_unanswered", "name": "t2"}],
            "reasoning_content": ["rc4"],
        },
        {"role": "assistant", "content": None, "tool_calls": ["non_dict_tc"]},
        {"role": "tool", "tool_call_id": "orphan_id", "content": "drop me"},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "orphan_id", "content": "drop"}]},
        {"role": "user", "content": "u1"},
        {"role": "user", "content": [{"type": "text", "text": "u2"}]},
        {"role": "user", "content": "u3"},
    ]
    repaired_prune = message_repair.repair_message_history(msgs, close_unanswered=False)
    assert repaired_prune[0]["role"] == "assistant" and "tool_calls" not in repaired_prune[0]

    # Extra merge + _drop_orphaned_tool_results + _prune_unanswered_tool_calls branches
    msgs_rc_mix: List[Dict[str, Any]] = [
        {"role": "assistant", "content": "x1", "reasoning_content": "str_rc", "reasoning_details": [{"a": 1}]},
        {
            "role": "assistant",
            "content": "x2",
            "reasoning_content": "str_rc2",
            "reasoning_details": {"d": 1},
            "_source_provider": "p1",
            "_source_model": "m1",
        },
        {"role": "assistant", "content": None, "reasoning_content": 999},
        {"role": "user", "content": "done_u"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "ok1", "name": "t"}],
            "tool_calls": [{"id": "ok1", "name": "t"}],
        },
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "keep"},
                {"type": "tool_result", "tool_use_id": "ok1", "content": "r"},
            ],
        },
        {"role": "assistant", "content": "plain_no_tc"},
    ]
    assert len(message_repair._merge_consecutive_roles(msgs_rc_mix, "assistant")) >= 3
    assert len(message_repair._drop_orphaned_tool_results(msgs_rc_mix)) == len(msgs_rc_mix)
    assert (
        len(
            message_repair._prune_unanswered_tool_calls(
                msgs_rc_mix + [{"role": "tool", "tool_call_id": "ok1", "content": "r2"}]
            )
        )
        == 7
    )
    assert (
        len(
            message_repair._close_unanswered_tool_calls(
                [
                    {"role": "assistant", "content": "plain"},
                    {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": "ok_a"}],
                        "tool_calls": [{"id": "ok_o"}],
                    },
                    {"role": "tool", "tool_call_id": "ok_o", "content": "ok"},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "ok_a", "content": "ok"}]},
                ]
            )
        )
        == 4
    )

    # Dict reasoning_details merge + curr_rc/curr_rd when prev absent
    msgs2: List[Dict[str, Any]] = [
        {"role": "assistant", "content": [{"type": "text", "text": "a1"}]},
        {"role": "assistant", "content": "a2", "reasoning_content": "rc_new", "reasoning_details": {"k1": 1}},
        {"role": "assistant", "content": "a3", "reasoning_details": {"k2": 2}},
    ]
    merged2 = message_repair._merge_consecutive_roles(msgs2, "assistant")
    assert merged2[0]["reasoning_details"] == {"k1": 1, "k2": 2}

    # Drop empty assistant after pruning unanswered tool_calls
    empty_ast = [{"role": "assistant", "content": "", "tool_calls": [{"id": "u1", "name": "x"}]}]
    assert message_repair._prune_unanswered_tool_calls(empty_ast) == []

    # close_unanswered=True (OpenAI + trailing tool msg + Anthropic followed by user list & non-list)
    msgs_close: List[Dict[str, Any]] = [
        {"role": "user", "content": [{"type": "text", "text": "u0"}]},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "a_un", "name": "t"},
                {"type": "tool_use", "id": "a_done", "name": "t"},
                {"type": "text", "text": "keep"},
                "raw",
            ],
            "tool_calls": [{"id": "o_ok", "name": "t"}, {"id": "o_un", "name": "t"}, "non_dict"],
        },
        {"role": "tool", "tool_call_id": "o_ok", "content": "ok"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "keep_user_list"},
                {"type": "tool_result", "tool_use_id": "a_done", "content": "ok"},
            ],
        },
        {"role": "assistant", "content": "str_with_tc", "tool_calls": [{"id": "o_un2", "name": "t"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "a_un2", "name": "t"}]},
    ]
    closed = message_repair.repair_message_history(msgs_close, close_unanswered=True, executed_call_ids={"o_un"})
    assert any(
        m.get("tool_call_id") == "o_un" and message_repair.TOOL_OUTCOME_UNKNOWN_MSG in m["content"] for m in closed
    )

    # transform_messages_for_target_model
    assert message_repair.transform_messages_for_target_model([]) == []
    raw_any: Any = [
        "non-dict",
        {"role": "user", "content": "hi"},
        {"role": "assistant", "_source_provider": "openai", "_source_model": "gpt-4o", "content": "same"},
        {
            "role": "assistant",
            "_source_provider": "openai",
            "_source_model": "gpt-3.5",
            "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "old"}],
        },
        {"role": "assistant", "content": "plain_str"},
        {"role": "assistant", "content": ["raw", {"type": "text", "text": "clean"}]},
        {
            "role": "assistant",
            "_source_provider": "anthropic",
            "_source_model": "claude",
            "content": [
                {"type": "redacted_thinking", "data": "x"},
                {"type": "thinking", "thinking": "why"},
                {"type": "text", "text": "ans", "thoughtSignature": "ts"},
                {"type": "tool_use", "id": "1"},
                "raw",
            ],
        },
        {"role": "assistant", "content": [{"type": "redacted_thinking", "data": "x"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "g", "thoughtSignature": "ts"}]},
    ]
    tr = message_repair.transform_messages_for_target_model(raw_any, target_provider="openai", target_model="gpt-4o")
    assert tr[2]["content"] == "same"
    assert tr[6]["content"][0]["type"] == "text" and "[Prior reasoning]" in tr[6]["content"][0]["text"]

    assert message_repair.destination_key({"base_url": "https://x.com/", "model": "m"}) == ("https://x.com", "m")
    assert message_repair.is_role_alternation_rejection(RuntimeError("Roles must alternate")) is True
    assert (
        message_repair.merge_same_role_messages([{"role": "user", "content": "a"}, {"role": "user", "content": "b"}])[
            0
        ]["content"]
        == "a\n\nb"
    )
    assert message_repair.repair_alternating_messages([]) == []


# ---------------------------------------------------------------------------
# context_budget_manager.py
# ---------------------------------------------------------------------------


def test_context_budget_manager_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    CBM = context_budget_manager.ContextBudgetManager
    tools: List[Any] = [
        "non-dict",
        {"function": {"name": "explore_x", "description": "long"}},
        {"name": "explore_y", "description": "long"},
        {"name": "read_file", "description": "keep"},
    ]
    stubbed = CBM.stub_exploration_tools(tools, {"explore_x", "explore_y", "read_file"})
    assert "Previously executed" in stubbed[1]["function"]["description"]
    assert "Previously executed" in stubbed[2]["description"]
    assert stubbed[3]["description"] == "keep"

    assert CBM.apply_truncation_guardrail([]) == []
    trunc_msgs = [
        {"role": "user", "content": "start"},
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "content": json.dumps(
                        {
                            "atr_14": 1.2,
                            "latest": {"close": 1.08, "date": "2026-01-01"},
                            "trend_5d": "up",
                            "risk_sentiment": "risk-on",
                        }
                    ),
                },
                {"type": "tool_result", "content": "{bad"},
            ],
        },
        {"role": "assistant", "content": "tail"},
    ]
    guarded = CBM.apply_truncation_guardrail(trunc_msgs)
    assert "ATR_14=1.2" in guarded[1]["content"]

    assert CBM.schema_tool_name({"name": "a"}) == "a"
    assert CBM.is_protected_from_dynamic_eviction("read_file") is True
    assert CBM.resolve_registered_tool_category("search_tools") == "CORE"
    assert CBM.filter_loaded_tools_for_role(None, "GENERAL", []) == []
    assert CBM.cap_dynamic_tools_for_capacity(None, None, [], current_active_count=0) == []
    assert CBM.promote_dynamic_tools_with_lru(None, None, [], set(), [], deque()) == []

    assert CBM.prune_tools_for_recovery([{"name": "only"}], stage_name="s", mandatory_tool_fn=lambda _s: None) == [
        {"name": "only"}
    ]
    pruned_rec = CBM.prune_tools_for_recovery(
        [{"name": "submit_asset_analysis"}, {"name": "get_tick"}, {"name": "other"}],
        stage_name="s",
        mandatory_tool_fn=lambda _s: "submit_asset_analysis",
    )
    assert [p["name"] for p in pruned_rec] == ["submit_asset_analysis", "get_tick"]
    assert CBM.prune_tools_for_recovery(
        [{"name": "other1"}, {"name": "other2"}], stage_name="s", mandatory_tool_fn=lambda _s: None
    ) == [{"name": "other1"}]

    client_think = SimpleNamespace(
        thinking_budget=100,
        thinking_level="low",
        resolved_thinking_level="LOW",
        provider="anthropic",
        model="claude",
        max_tokens=8000,
    )
    snap = CBM.capture_client_thinking_state(client_think)
    CBM.restore_client_thinking_state(None, snap)
    CBM.restore_client_thinking_state(client_think, snap)

    # apply_turn_thinking_budget
    set_calls: list[int] = []
    client_think.set_thinking_budget = set_calls.append
    fake_h = SimpleNamespace(
        llm_client=client_think,
        domain_profile="coding",
        task_role=None,
        settings={},
        _surface_node_0="system prompt",
        _active_surface=SimpleNamespace(
            _event_by_seq={
                1: SimpleNamespace(event_type="system/message", message={"content": "sys"}),
                2: SimpleNamespace(
                    event_type="assistant/message",
                    message={"role": "assistant", "content": "hi", "_source_provider": "anthropic"},
                ),
            }
        ),
        _fallback_used=False,
        fallback_client=None,
        _get_real_client_method=lambda c, nm: getattr(c, nm, None),
        _adapt_surface_and_tools_for_client=lambda **kw: CBM.adapt_surface_and_tools_for_client(fake_h, **kw),
    )
    fake_ops = SimpleNamespace(
        resolve_turn_thinking_budget=lambda **_kw: 0,
        resolve_effective_max_tokens=lambda **_kw: 8000,
        clamp_thinking_budget_to_answer_room=lambda raw, mx, min_answer_tokens=0: min(raw, mx - min_answer_tokens),
        resolve_prompt_capacity_tier=lambda **_kw: "FULL",
        compile_system_prompt_for_capacity=lambda txt, **_kw: txt + " [compiled]",
        filter_tool_schemas_for_capacity=lambda ts, **_kw: ts[:1],
    )
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda _n, _c: fake_ops)

    # none + no escalation -> None
    assert (
        CBM.apply_turn_thinking_budget(
            fake_h, turns=1, called_tools=set(), base_thinking_level="none", escalation_steps=0, touched_snapshots={}
        )
        is None
    )
    # raw_budget <= 0 -> 0
    assert (
        CBM.apply_turn_thinking_budget(
            fake_h, turns=1, called_tools=set(), base_thinking_level="low", escalation_steps=0, touched_snapshots={}
        )
        == 0
    )
    # escalation > 0 + role min_answer_tokens
    fake_ops.resolve_turn_thinking_budget = lambda **_kw: 2048
    fake_h.task_role = "analyst"
    monkeypatch.setattr(
        "monika.core.config.role_profiles.get_role_capability_profile",
        lambda _r: SimpleNamespace(min_answer_tokens=512),
    )
    assert (
        CBM.apply_turn_thinking_budget(
            fake_h, turns=1, called_tools=set(), base_thinking_level="low", escalation_steps=1, touched_snapshots={}
        )
        == 7488
    )
    # clamped == 0 and lvl_clean == "none" -> None
    fake_ops.clamp_thinking_budget_to_answer_room = lambda *_a, **_kw: 0
    assert (
        CBM.apply_turn_thinking_budget(
            fake_h, turns=1, called_tools=set(), base_thinking_level="none", escalation_steps=1, touched_snapshots={}
        )
        is None
    )

    # adapt_surface_and_tools_for_client
    active_ts = [{"name": "a"}, {"name": "b"}]
    fake_h._surface_node_0 = None
    CBM.adapt_surface_and_tools_for_client(fake_h, stage_name="s", target_client=client_think, active_tools=active_ts)
    assert len(active_ts) == 1

    # try_fallback_swap: fallback_client, FallbackClientWrapper slots, _fallback_used=True
    fb_client = SimpleNamespace(provider="openai", model="gpt-4o")
    fake_h.fallback_client = fb_client
    assert CBM.try_fallback_swap(fake_h, "s", exc=RuntimeError("err"), active_tools=active_ts) is True
    assert CBM.try_fallback_swap(fake_h, "s") is False

    fake_h._fallback_used = False
    fake_h.fallback_client = None
    fb2 = SimpleNamespace(provider="openai", model="gpt-4o-mini")
    fake_h.llm_client = SimpleNamespace(
        fallbacks=[fb2], _active_slot="primary", _get_client=lambda slot: fb2 if slot == "fallback_1" else None
    )
    assert CBM.try_fallback_swap(fake_h, "s") is True

    fake_h._fallback_used = False
    fake_h.llm_client = SimpleNamespace(fallbacks=[fb2], _active_slot="fallback_bad", _get_client=lambda slot: None)
    assert CBM.try_fallback_swap(fake_h, "s") is False
    fake_h.llm_client = SimpleNamespace(fallbacks=[fb2], _active_slot="fallback_1", _get_client=lambda slot: None)
    assert CBM.try_fallback_swap(fake_h, "s") is False
    fake_h.llm_client = SimpleNamespace(fallbacks=[fb2], _active_slot="other", _get_client=lambda slot: None)
    assert CBM.try_fallback_swap(fake_h, "s") is False

    # resolve_is_free_tier & compute_step_cost_decimal & maybe_extend_elastic_turns & check_turn_budget_limits
    assert CBM.resolve_is_free_tier(SimpleNamespace()) is False
    assert (
        CBM.resolve_is_free_tier(SimpleNamespace(free_api_keys=["k"], model="gemini-2.5-flash", provider="gemini"))
        is True
    )
    assert CBM.compute_step_cost_decimal("unknown-model-xyz", 1000, 500, 0) > 0
    assert CBM.compute_step_cost_decimal("unknown-model-xyz", 0, 0, 0) == 0

    todo = SimpleNamespace(has_items=lambda: True, audit_completion=lambda: (False, "pending"))
    assert CBM.maybe_extend_elastic_turns(
        todo,
        is_stalled=True,
        base_max_turns=5,
        turns=4,
        effective_max_turns=5,
        elastic_max_turns_ceiling=8,
        max_total_steps=10,
        unpersisted_validation_failures=set(),
    ) == (5, 10)
    assert CBM.maybe_extend_elastic_turns(
        todo,
        is_stalled=False,
        base_max_turns=5,
        turns=4,
        effective_max_turns=5,
        elastic_max_turns_ceiling=8,
        max_total_steps=10,
        unpersisted_validation_failures=set(),
    ) == (7, 21)
    assert CBM.maybe_extend_elastic_turns(
        None,
        is_stalled=False,
        base_max_turns=5,
        turns=4,
        effective_max_turns=5,
        elastic_max_turns_ceiling=8,
        max_total_steps=10,
        unpersisted_validation_failures=set(),
    ) == (5, 10)

    assert (
        CBM.check_turn_budget_limits(
            now=10,
            start_time=0,
            deadline=5,
            effective_timeout=5,
            turns=1,
            effective_turn_cost_limit=None,
            is_currently_free_tier=False,
            turn_cost_usd=0,
            effective_wall_clock_limit=None,
            stage_name="t",
        )[0]
        == "timeout"
    )
    assert (
        CBM.check_turn_budget_limits(
            now=1,
            start_time=0,
            deadline=10,
            effective_timeout=10,
            turns=1,
            effective_turn_cost_limit=1.0,
            is_currently_free_tier=False,
            turn_cost_usd=2.0,
            effective_wall_clock_limit=None,
            stage_name="t",
        )[0]
        == "cost_governor"
    )
    assert (
        CBM.check_turn_budget_limits(
            now=10,
            start_time=0,
            deadline=20,
            effective_timeout=20,
            turns=1,
            effective_turn_cost_limit=None,
            is_currently_free_tier=False,
            turn_cost_usd=0,
            effective_wall_clock_limit=5.0,
            stage_name="trading",
        )[0]
        == "wall_clock_governor"
    )
    assert (
        CBM.check_turn_budget_limits(
            now=1,
            start_time=0,
            deadline=20,
            effective_timeout=20,
            turns=1,
            effective_turn_cost_limit=None,
            is_currently_free_tier=False,
            turn_cost_usd=0,
            effective_wall_clock_limit=5.0,
            stage_name="trading",
        )
        is None
    )

    # Extra ContextBudgetManager branches
    CBM.apply_truncation_guardrail(
        [
            {"role": "user", "content": "start"},
            {
                "role": "user",
                "content": [
                    "non_dict",
                    {"type": "text", "text": "x"},
                    {"type": "tool_result", "content": "[1, 2]"},
                    {"type": "tool_result", "content": "{}"},
                ],
            },
            {"role": "assistant", "content": "end"},
        ]
    )
    assert CBM.prune_tools_for_recovery(
        [{"name": "t1"}, {"name": "t2"}], stage_name="s", mandatory_tool_fn=lambda _s: "missing_mand"
    ) == [{"name": "t1"}]
    CBM.restore_client_thinking_state(
        SimpleNamespace(), {"has_budget": False, "has_level": False, "has_resolved": False}
    )

    reuse_snap = {id(client_think): (client_think, snap)}
    fake_h.llm_client = client_think
    fake_h.task_role = None
    fake_ops.clamp_thinking_budget_to_answer_room = lambda raw, mx, min_answer_tokens=0: min(
        raw, mx - min_answer_tokens
    )
    fake_ops.resolve_turn_thinking_budget = lambda **_kw: 1024
    assert (
        CBM.apply_turn_thinking_budget(
            fake_h,
            turns=1,
            called_tools=set(),
            base_thinking_level="low",
            escalation_steps=0,
            touched_snapshots=reuse_snap,
        )
        == 1024
    )
    fake_h.llm_client = None
    assert (
        CBM.apply_turn_thinking_budget(
            fake_h,
            turns=1,
            called_tools=set(),
            base_thinking_level="low",
            escalation_steps=0,
            touched_snapshots=reuse_snap,
        )
        is None
    )

    fake_h._active_surface = SimpleNamespace(
        _event_by_seq={1: SimpleNamespace(event_type="system/message", message={"content": "   "})}
    )
    CBM.adapt_surface_and_tools_for_client(fake_h, stage_name="s", target_client=client_think, active_tools=[])
    fake_h._active_surface = None
    CBM.adapt_surface_and_tools_for_client(fake_h, stage_name="s", target_client=client_think, active_tools=[])

    fake_h._fallback_used = False
    fake_h.fallback_client = None
    fake_h.llm_client = SimpleNamespace(fallbacks=None, _active_slot="primary", _get_client=lambda _s: None)
    assert CBM.try_fallback_swap(fake_h, "s") is False
    same_client = SimpleNamespace(fallbacks=[fb2], _active_slot="primary", _get_client=lambda _s: same_client)
    fake_h.llm_client = same_client
    assert CBM.try_fallback_swap(fake_h, "s") is False
    fake_h._active_surface = None
    fake_h.fallback_client = fb_client
    assert CBM.try_fallback_swap(fake_h, "s") is True


# ---------------------------------------------------------------------------
# message_budgeter.py & summary_compactor.py & context_compressor.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compaction_stack_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    MB = message_budgeter.MessageBudgeter
    assert message_budgeter.safe_unicode_slice("abc", 10) == "abc"
    assert len(message_budgeter.safe_unicode_slice("abcdef", 3)) == 3
    assert message_budgeter.safe_unicode_tail("abc", 10) == "abc"
    assert len(message_budgeter.safe_unicode_tail("abcdef", 3)) == 3
    assert message_budgeter.prune_tool_result_content("short", threshold_chars=10) == "short"
    assert message_budgeter.TOOL_PRUNE_MARKER in message_budgeter.prune_tool_result_content(
        "x" * 50, threshold_chars=10, head_chars=5, tail_chars=5
    )
    assert message_budgeter.prune_oversized_tool_results([]) == []

    big = "Z" * 100
    pruned_res = MB.prune_oversized_tool_results(
        [
            {
                "role": "user",
                "content": [{"type": "tool_result", "content": big}, {"type": "tool_result", "content": "ok"}],
            },
            {"role": "user", "content": [{"type": "text", "text": "keep"}]},
            {"role": "tool", "content": big},
            {"role": "user", "content": big},
            {"role": "assistant", "content": "hi"},
        ],
        threshold_chars=20,
        head_chars=5,
        tail_chars=5,
    )
    assert message_budgeter.TOOL_PRUNE_MARKER in pruned_res[0]["content"][0]["content"]
    assert message_budgeter.TOOL_PRUNE_MARKER in pruned_res[2]["content"]

    dup_text = "Duplicate observation text exceeding thirty characters."
    err_long = '"error": "fail", ' + "x" * 200
    unk_long = "Unknown tool: bogus " + "y" * 300
    det_msgs = [
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "1", "content": err_long},
                {"type": "tool_result", "tool_use_id": "2", "content": dup_text},
            ],
        },
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "3", "content": dup_text}]},
        {"role": "user", "content": unk_long},
        {"role": "tool", "content": dup_text},
        {"role": "tool", "content": dup_text},
    ]
    det = MB.prune_deterministic_tools(det_msgs)
    assert "superseded" in det[0]["content"][0]["content"]
    assert "Duplicate tool observation" in det[0]["content"][1]["content"]
    assert "retried" in det[2]["content"]

    # distill_initial_bundle_after_turn_1
    assert len(MB.distill_initial_bundle_after_turn_1([{"role": "user", "content": "x"}], preserve_kv_cache=True)) == 1
    assert len(MB.distill_initial_bundle_after_turn_1([{"role": "user", "content": "x"}])) == 1
    assert len(MB.distill_initial_bundle_after_turn_1([{"role": "assistant", "content": "x"}, {}, {}])) == 3
    assert len(MB.distill_initial_bundle_after_turn_1([{"role": "user", "content": []}, {}, {}])) == 3
    assert len(MB.distill_initial_bundle_after_turn_1([{"role": "user", "content": "no marker"}, {}, {}])) == 3

    bundle_lines = "\n".join(f"ATR line {i}" for i in range(35))
    distilled = MB.distill_initial_bundle_after_turn_1(
        [
            {"role": "user", "content": f"Intro[PRE-FETCHED DATA]{bundle_lines}"},
            {"role": "assistant", "content": "a"},
            {"role": "user", "content": "u"},
        ]
    )
    assert "[PRE-FETCHED DATA DISTILLED]" in distilled[0]["content"]

    # is_balanced_tool_boundary & snap_boundary & feasibility_skip & split_boundaries
    pair_msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": "r1"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "2"}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "2", "content": "r2"}]},
        {"role": "user", "content": "tool_result text"},
        {"role": "assistant", "content": "a2"},
        {"role": "assistant", "content": "a3"},
        {"role": "user", "content": "u2"},
    ]
    assert MB.is_balanced_tool_boundary(pair_msgs, 0) is True
    assert MB.is_balanced_tool_boundary(pair_msgs, 3) is False
    assert MB.is_balanced_tool_boundary(pair_msgs, 5) is False
    assert MB.is_balanced_tool_boundary(pair_msgs, 7) is True
    assert MB.snap_boundary(pair_msgs, 0) == 0
    assert MB.snap_boundary(pair_msgs, 3) == 2
    assert MB.snap_boundary(pair_msgs, 5) == 4
    assert MB.snap_boundary(pair_msgs, 6) <= 6
    assert MB.snap_boundary(pair_msgs, 7) == 7
    assert MB.feasibility_skip([{"content": "x"}], min_chars=100) is True

    h_empty, m_empty, t_empty = MB.split_boundaries([{"role": "assistant", "content": "a1"}], tail_turns=3)
    assert len(h_empty) == 1 and m_empty == []
    h_big, m_big, t_big = MB.split_boundaries(pair_msgs, tail_turns=2)
    assert len(h_big) == 2 and len(t_big) >= 1
    MB.split_boundaries([{"role": "user", "content": str(i)} for i in range(12)], tail_turns=2)

    # TrajectoryCompressor
    tc = message_budgeter.TrajectoryCompressor(
        max_tool_output_chars=20, preserve_recent_turns=1, summarize_intermediate_threshold=2
    )
    assert tc.compress_trajectory([{"role": "user", "content": "hi"}]) == [{"role": "user", "content": "hi"}]
    traj = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u0"},
        {"role": "assistant", "content": "a0", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": "<think>t</think>" + "x" * 50},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1", "tool_calls": [{"id": "2"}]},
        {"role": "tool", "tool_call_id": "2", "content": "res2"},
        {"role": "user", "content": "u2"},
    ]
    comp_traj = tc.compress_trajectory(traj)
    assert any("Context Compaction Notice" in str(m.get("content")) for m in comp_traj)
    tc.compress_trajectory([{"role": "assistant", "content": str(i)} for i in range(8)])

    # Extra MessageBudgeter & TrajectoryCompressor branches
    MB.prune_deterministic_tools(
        [
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "short"}]},
            {"role": "tool", "content": "short_tool"},
        ]
    )
    MB.distill_initial_bundle_after_turn_1(
        [
            {"role": "user", "content": "Intro[PRE-FETCHED DATA]plain line\nATR 1.0"},
            {"role": "assistant", "content": "a"},
            {"role": "user", "content": "u"},
        ]
    )
    assert (
        MB.is_balanced_tool_boundary(
            [{"role": "user", "content": "u"}, {"role": "tool", "tool_call_id": "1", "content": "r"}], 1
        )
        is False
    )
    assert (
        MB.is_balanced_tool_boundary(
            [
                {"role": "user", "content": "u"},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "r"}]},
            ],
            1,
        )
        is False
    )
    assert (
        MB.snap_boundary(
            [
                {"role": "system", "content": "s"},
                {"role": "system", "content": "s2"},
                {"role": "tool", "tool_call_id": "1", "content": "r"},
            ],
            2,
        )
        == 1
    )
    assert (
        MB.snap_boundary(
            [
                {"role": "user", "content": "u"},
                {"role": "tool", "tool_call_id": "0", "content": "r0"},
                {"role": "tool", "tool_call_id": "1", "content": "r1"},
            ],
            2,
        )
        == 1
    )
    assert (
        MB.snap_boundary(
            [
                {"role": "assistant", "content": [{"type": "tool_use", "id": "1"}]},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "2"}]},
                {"role": "user", "content": "plain"},
            ],
            2,
        )
        == 1
    )
    assert (
        MB.snap_boundary(
            [
                {"role": "user", "content": "u"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "1"}]},
                {"role": "user", "content": "plain"},
            ],
            2,
        )
        == 1
    )
    assert MB.split_boundaries([]) == ([], [], [])
    tc_snap = message_budgeter.TrajectoryCompressor(
        max_tool_output_chars=20, preserve_recent_turns=1, summarize_intermediate_threshold=1
    )
    assert (
        tc_snap._snap_tail_boundary(
            [
                {"role": "user", "content": "u0"},
                {"role": "assistant", "tool_calls": [{"id": "1"}]},
                {"role": "tool", "tool_call_id": "1", "content": "r"},
            ],
            2,
        )
        == 1
    )
    assert (
        tc_snap._snap_tail_boundary(
            [
                {"role": "user", "content": "u0"},
                {"role": "assistant", "tool_calls": [{"id": "1"}]},
                {"role": "user", "content": "after_tc"},
            ],
            2,
        )
        == 1
    )
    tc_snap.compress_trajectory(
        [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u0"},
            {"role": "assistant", "content": [{"type": "text", "text": "list_mid"}]},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
        ]
    )

    # SummaryCompactor & ContextCompressor & FinancialAnchorExtractor
    fae = context_compressor.FinancialAnchorExtractor()
    assert fae.extract_anchors("") == {}
    assert fae.render_anchor_block() == ""
    fae.extract_anchors("ticket #12345 SL: 1.0800 TP: 1.0950 0.25 lots 1.5% risk")
    fae.extract_anchors("ticket #12345 SL: 1.0800 Stop Loss 1.0800")
    assert "ACTIVE_TICKETS" in fae.render_anchor_block() and fae.get_anchors()["tickets"] == ["12345"]
    fae.clear()
    fae.extract_anchors("SL: 1.1000")
    assert "PRICE_CONSTRAINTS" in fae.render_anchor_block() and "ACTIVE_TICKETS" not in fae.render_anchor_block()
    fae.clear()

    SC = summary_compactor.SummaryCompactor
    ex_sum, clean_mid = SC.extract_existing_summary(
        [
            {"content": "<compacted-summary>S1</compacted-summary>"},
            {"content": "<compacted-summary>unclosed"},
            {"content": "[CONDENSED CONTEXT SUMMARY — x]\nS2\n[END SUMMARY]"},
            {"content": "[CONDENSED CONTEXT SUMMARY unclosed"},
            {"role": "user", "content": "real"},
        ]
    )
    assert ex_sum == "S2" and len(clean_mid) == 3

    assert SC.extract_message_text({"content": [{"text": "a"}, "b"]}) == "a b"
    assert SC.extract_message_text({"content": 123}) == "123"
    assert (
        len(
            SC.extract_tool_calls(
                {
                    "tool_calls": [{"function": {"name": "read_file", "arguments": "{bad"}}],
                    "content": [{"type": "tool_use", "name": "edit_file", "input": {"path": "x.py"}}],
                }
            )
        )
        == 2
    )

    coding_msgs = [
        {"role": "user", "content": "Objective fix https://example.com doi:10.1000/1 arXiv:2501.00001"},
        {
            "role": "assistant",
            "tool_calls": [{"function": {"name": "read_file", "arguments": '{"path": "a.py"}'}}],
            "content": "read b.py and edited c.py",
        },
        {"role": "assistant", "tool_calls": [{"function": {"name": "terminal", "arguments": '{"command": "pytest"}'}}]},
        {"role": "assistant", "tool_calls": [{"function": {"name": "todo_write", "arguments": '{"todos": "x"}'}}]},
        {
            "role": "tool",
            "content": "exit_code: 1\nFAILED tests/test_a.py::t1\nfinding: bug here\nnext step: fix it\n[in_progress] task1",
        },
    ]
    coding_sec = SC.extract_structured_coding_research_sections(coding_msgs, todo_state="T", plan_state="P")
    assert "a.py" in coding_sec["read_files"] and "c.py" in coding_sec["modified_files"]

    trading_msgs = [
        {"role": "user", "content": [{"content": "DXY: 104.2 ATR: 0.0065 Stop Loss: 1.0800 lot size: 0.1"}]},
        {"role": "assistant", "content": "EURUSD price: 1.0850 bias: bullish regime: RISK_ON"},
    ]
    comp = context_compressor.ContextCompressor(settings={"compaction_cooldown_seconds": 10.0})
    assert comp._resolve_profile("trading") == "trading"
    assert len(comp.prune_oversized_tool_results(trading_msgs)) == 2
    assert len(comp.prune_deterministic_tools(trading_msgs)) == 2
    assert len(comp.distill_initial_bundle_after_turn_1(trading_msgs)) == 2
    assert comp.is_balanced_tool_boundary(trading_msgs, 0) is True
    assert comp._snap_boundary(trading_msgs, 0) == 0
    assert comp._feasibility_skip(trading_msgs) is True
    assert comp._extract_existing_summary(trading_msgs)[0] is None
    assert comp._extract_structured_trading_sections(trading_msgs)["market_regime"]
    assert comp._extract_message_text({"content": "x"}) == "x"
    assert comp._extract_tool_calls({"content": "x"}) == []
    assert comp._extract_structured_coding_research_sections(coding_msgs)["read_files"]
    assert comp._extract_read_files(coding_msgs)
    assert comp._extract_modified_files(coding_msgs)
    assert "compactor" in comp._build_summarization_directive("trading")
    assert "<compacted-summary>" in comp._append_profile_meta_blocks(
        "plain", "general_coding_research", ["a.py"], ["b.py"], coding_sec
    )

    # summarize_middle: empty, aux_client success, port resolution fallback, rule extraction fallback
    assert await comp.summarize_middle([]) == "No intermediate turns to summarize."
    comp_aux = context_compressor.ContextCompressor(
        aux_client=SimpleNamespace(
            generate=lambda _p, max_tokens=450: asyncio.sleep(0, result="Detailed summary exceeding thirty characters.")
        )
    )
    sum_aux = await comp_aux.summarize_middle(trading_msgs, domain_profile="trading")
    assert "<compacted-summary>" in sum_aux

    comp_fail = context_compressor.ContextCompressor(
        aux_client=SimpleNamespace(generate=lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("llm down")))
    )
    sum_rule = await comp_fail.summarize_middle(
        coding_msgs + [{"content": "<compacted-summary>prev</compacted-summary>"}],
        domain_profile="general_coding_research",
    )
    assert "<read-files>" in sum_rule and "Prior Summary" in sum_rule

    # summarize_with_replay_prefix
    replay_cli = SimpleNamespace(
        generate_from_messages=lambda **_kw: asyncio.sleep(
            0, result=SimpleNamespace(content=[{"type": "text", "text": "Replay summary exceeding thirty characters."}])
        )
    )
    assert "<compacted-summary>" in await comp.summarize_with_replay_prefix(
        [], trading_msgs, client=replay_cli, domain_profile="trading"
    )
    replay_bad = SimpleNamespace(generate_from_messages=lambda **_kw: (_ for _ in ()).throw(RuntimeError("err")))
    assert await comp.summarize_with_replay_prefix([], trading_msgs, client=replay_bad)
    assert await comp.summarize_with_replay_prefix([], trading_msgs, client=SimpleNamespace())

    # compress + anti-thrashing + prune shrink branch + empty middle + stage 3 & stage 4 snapped>=len
    assert await comp.compress([{"role": "user", "content": "short"}], max_context_chars=1000) == [
        {"role": "user", "content": "short"}
    ]
    tool_shrink_msgs = [{"role": "user", "content": "hi"}, {"role": "tool", "content": "Z" * 10000}]
    assert len(await comp.compress(tool_shrink_msgs, max_context_chars=8000)) == 2
    assert (
        len(
            await comp.compress(
                [{"role": "user", "content": "X" * 300}, {"role": "assistant", "content": "Y" * 300}],
                max_context_chars=100,
                tail_turns=2,
            )
        )
        == 2
    )
    long_msgs = [{"role": "user", "content": "U" * 200}] + [
        {"role": "assistant", "content": "A" * 200} for _ in range(8)
    ]
    comp_cb = context_compressor.ContextCompressor(
        aux_client=SimpleNamespace(generate=lambda *_a, **_kw: asyncio.sleep(0, result="S" * 5000))
    )
    await comp_cb.compress(long_msgs, max_context_chars=50, tail_turns=2)
    await comp_cb.compress(long_msgs, max_context_chars=50, tail_turns=2)
    assert await comp_cb.compress(long_msgs, max_context_chars=50, tail_turns=2) == long_msgs

    # Stage 0..4 overflow recovery (including stage 3 fit and stage 4 snapped>=len)
    assert (await comp.recover_from_overflow_4stage([{"role": "user", "content": "hi"}], max_context_chars=500))[1] == 0
    img_msgs = [
        {"role": "user", "content": [{"type": "image", "source": {"data": "X" * 500}}]},
        {"role": "assistant", "content": "ok"},
    ]
    assert (await comp.recover_from_overflow_4stage(img_msgs, max_context_chars=250))[1] == 1
    big_tool_msgs = [
        {"role": "user", "content": "hi"},
        {"role": "tool", "content": "T" * 5000},
        {"role": "assistant", "content": "ok"},
    ]
    assert (await comp.recover_from_overflow_4stage(big_tool_msgs, max_context_chars=3000))[1] == 2
    comp_s3 = context_compressor.ContextCompressor(
        aux_client=SimpleNamespace(
            generate=lambda *_a, **_kw: asyncio.sleep(0, result="Short summary exceeding thirty chars.")
        )
    )
    s3_msgs = [{"role": "user", "content": f"U{i} " + ("M" * 150)} for i in range(10)]
    _, st3 = await comp_s3.recover_from_overflow_4stage(s3_msgs, max_context_chars=1200)
    assert st3 == 3
    snap_msgs = [
        {"role": "user", "content": "S" * 120},
        {"role": "assistant", "content": "a", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": "r" * 120},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "a2", "tool_calls": [{"id": "2"}]},
        {"role": "tool", "tool_call_id": "2", "content": "r2" * 120},
    ]
    await comp.recover_from_overflow_4stage(
        snap_msgs, max_context_chars=200, primary_client=replay_cli, domain_profile="trading"
    )
    huge_msgs = [{"role": "system", "content": "S"}] + [
        {"role": "user", "content": f"DXY: 104.2 msg {i} " + ("Q" * 100)} for i in range(10)
    ]
    rec4, stage4 = await comp.recover_from_overflow_4stage(
        huge_msgs, max_context_chars=300, primary_client=replay_cli, domain_profile="trading"
    )
    assert stage4 in (3, 4)

    # Singleton runtime & compress_context helper
    context_compressor.ContextCompressorRuntime.reset()
    c_rt = context_compressor.get_context_compressor(domain_profile="coding")
    assert context_compressor.get_context_compressor(domain_profile="trading") is c_rt
    assert await context_compressor.compress_context([{"role": "user", "content": "hi"}], max_context_chars=1000) == [
        {"role": "user", "content": "hi"}
    ]
    context_compressor.ContextCompressorRuntime.reset()

    # Extra FinancialAnchorExtractor + ContextCompressor + SummaryCompactor branches
    fae2 = context_compressor.FinancialAnchorExtractor()
    fae2.extract_anchors("ticket #99999")
    assert "ACTIVE_TICKETS" in fae2.render_anchor_block() and "PRICE_CONSTRAINTS" not in fae2.render_anchor_block()

    # ContextCompressor primary_client path + positive efficiency reset
    comp_primary = context_compressor.ContextCompressor(aux_client=None)
    comp_primary._ineffective_compression_count = 1
    big_p_msgs = [{"role": "user", "content": "U" * 100}] + [
        {"role": "assistant", "content": "M" * 400} for _ in range(8)
    ]
    comp_res_p = await comp_primary.compress(big_p_msgs, max_context_chars=100, tail_turns=2, primary_client=replay_cli)
    assert comp_primary._ineffective_compression_count == 0 and comp_res_p

    # SummaryCompactor extra branches
    assert (
        SC.extract_tool_calls(
            {
                "tool_calls": [
                    {"function": {"name": "t_dict", "arguments": {"a": 1}}},
                    {"function": {"name": "t_int", "arguments": 123}},
                    {"function": {"name": "t_list", "arguments": "[1, 2]"}},
                    {"function": {"name": "", "arguments": "{}"}},
                ]
            }
        )[0][0]
        == "t_dict"
    )
    assert SC.extract_read_files([{"tool_calls": [{"function": {"name": "read_file", "arguments": "{}"}}]}]) == []
    assert SC.extract_modified_files(
        [{"tool_calls": [{"function": {"name": "edit_file", "arguments": '{"path": "m.py"}'}}]}]
    ) == ["m.py"]
    assert (
        len(
            SC.extract_structured_trading_sections(
                [{"content": 123}, {"content": "EURUSD price: 1.0800 EURUSD price: 1.0800"}]
            )["established_levels"]
        )
        == 1
    )
    SC.extract_structured_coding_research_sections([{"content": "<plan-mode>\t    \n"}])

    many_files = [
        {
            "role": "assistant",
            "tool_calls": [{"function": {"name": "read_file", "arguments": json.dumps({"path": f"f{i}.py"})}}],
        }
        for i in range(32)
    ]
    sec_many = SC.extract_structured_coding_research_sections(
        many_files
        + [
            {
                "role": "assistant",
                "tool_calls": [
                    {"function": {"name": "terminal", "arguments": "{}"}},
                    {"function": {"name": "todo_write", "arguments": "{}"}},
                ],
            },
            {"role": "tool", "content": "exit code: 0\nstatus: failed\n<plan-mode> Do X\nfinding:   \n"},
        ]
    )
    assert len(sec_many["read_files"]) == 30 and "exit_code=0" in sec_many["commands_and_exit_codes"]
    assert len(SC().extract_deterministic_facts(many_files, domain_profile="general_coding_research")) == 25

    trading_25 = [{"content": 123}] + [
        {"content": "\n".join(f"EURUSD ATR: 0.0{i:03d} bias: bullish" for i in range(10, 40))}
    ]
    assert len(SC().extract_deterministic_facts(trading_25, domain_profile="trading")) == 25

    meta_existing = SC.append_profile_meta_blocks(
        "<compacted-summary>s</compacted-summary>", "general_coding_research", [], [], {}
    )
    assert meta_existing == "<compacted-summary>s</compacted-summary>"

    # SummaryCompactor summarize_middle resolve_port fallback chain (summarizer fails -> context_compaction succeeds -> port raises -> aux short)
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(
            resolve_client_for_role=lambda role, _s: (
                (_ for _ in ()).throw(RuntimeError("no summarizer"))
                if role == "summarizer"
                else SimpleNamespace(
                    generate=lambda *_a, **_kw: asyncio.sleep(0, result="Fallback summary exceeding thirty chars.")
                )
            )
        ),
    )
    big_mid = [{"role": "user", "content": "Q" * 4500}]
    assert "<compacted-summary>" in await SC(settings={}).summarize_middle(big_mid, domain_profile="trading")

    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: (_ for _ in ()).throw(RuntimeError("no port")),
    )
    assert "Key established facts" in await SC(settings={}).summarize_middle(big_mid, domain_profile="trading")

    short_aux = SC(aux_client=SimpleNamespace(generate=lambda *_a, **_kw: asyncio.sleep(0, result="too short")))
    assert "Key established facts" in await short_aux.summarize_middle(
        [{"role": "user", "content": "hi"}], domain_profile="trading"
    )
    assert "Key established facts" in await short_aux.summarize_with_replay_prefix(
        [], [{"role": "user", "content": "hi"}], client=None, domain_profile="trading"
    )
    short_replay = SimpleNamespace(
        generate_from_messages=lambda **_kw: asyncio.sleep(0, result=SimpleNamespace(content="too short"))
    )
    assert "Key established facts" in await short_aux.summarize_with_replay_prefix(
        [], [{"role": "user", "content": "hi"}], client=short_replay, domain_profile="trading"
    )
