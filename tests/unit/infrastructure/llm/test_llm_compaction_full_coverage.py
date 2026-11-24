"""Comprehensive unit tests for monika.infrastructure.llm.compaction package."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import monika.infrastructure.llm.compaction.engine as eng_mod
import monika.infrastructure.llm.compaction.pruning as prn_mod
import monika.infrastructure.llm.compaction.spill as spl_mod
import monika.infrastructure.llm.compaction.state_anchors as anc_mod
import monika.infrastructure.llm.compaction.summary as sum_mod


def test_compaction_pruning_and_spill_full_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # pruning.prune_order_response: list + unrelated dict + scalar + non-dict list item + invalid JSON
    order_list = [{"ticket": 1, "symbol": "EURUSD", "extra": "drop"}, "raw_str"]
    assert json.loads(prn_mod.prune_order_response(json.dumps(order_list))) == [{"ticket": 1, "symbol": "EURUSD"}]
    assert prn_mod.prune_order_response(json.dumps({"unrelated": 1})) == json.dumps({"unrelated": 1})
    assert prn_mod.prune_order_response("123") == "123"
    assert prn_mod.prune_order_response("{bad") == "{bad"

    # prune_ohlcv_output: success (list & dict), None return, exception
    bars = [{"open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "time": f"t{i}"} for i in range(20)]
    assert "recent_bars" in prn_mod.prune_ohlcv_output(json.dumps(bars))
    assert prn_mod.prune_ohlcv_output(json.dumps({"bars": []})) == json.dumps({"bars": []})
    assert prn_mod.prune_ohlcv_output("{bad") == "{bad"

    # prune_indicator_output: success, None return, exception
    ind_data = {"rsi": [1, 2, 3, 4, 5, 6, 7], "adx": 22}
    assert len(json.loads(prn_mod.prune_indicator_output(json.dumps(ind_data)))["rsi"]) == 5
    assert prn_mod.prune_indicator_output("[1, 2]") == "[1, 2]"
    assert prn_mod.prune_indicator_output("{bad") == "{bad"

    # prune_news_output: success, None return, exception
    news_data = [{"title": f"N{i}", "summary": "s" * 250} for i in range(10)]
    assert len(json.loads(prn_mod.prune_news_output(json.dumps(news_data)))) == 8
    assert prn_mod.prune_news_output('{"a": 1}') == '{"a": 1}'
    assert prn_mod.prune_news_output("{bad") == "{bad"

    # prune_traceback
    tb = "Traceback (most recent call last):\n  File x\n  line 2\n  line 3\nValueError: bad"
    assert "ValueError: bad" in prn_mod.prune_traceback(tb)

    # micro_prune_output across branches (empty, small generic, order, ohlcv, indicator, news, traceback, large list/dict/scalar/plain)
    assert prn_mod.micro_prune_output("") == ""
    monkeypatch.setattr(prn_mod, "spill_tool_output", lambda s, tool_name="tool": s)
    assert prn_mod.micro_prune_output("small ok", "generic_tool") == "small ok"
    assert "recent_bars" in prn_mod.micro_prune_output(json.dumps(bars), "get_price_history")
    assert len(json.loads(prn_mod.micro_prune_output(json.dumps(ind_data), "get_technical_indicators"))["rsi"]) == 5
    assert len(json.loads(prn_mod.micro_prune_output(json.dumps(news_data), "get_news_items"))) == 8
    assert "[Error Traceback Summary]" in prn_mod.micro_prune_output(tb, "unknown_tool")

    big_list_short = [{"txt": "z" * 3000} for _ in range(5)]
    assert len(prn_mod.micro_prune_output(json.dumps(big_list_short), "generic_tool")) > 0
    assert len(prn_mod.micro_prune_output(json.dumps("z" * 12000), "generic_tool")) < 12000

    big_list = [{"i": i, "txt": "z" * 400} for i in range(40)]
    res_big_list = json.loads(prn_mod.micro_prune_output(json.dumps(big_list), "generic_tool"))
    assert any("_omitted_items_count" in x for x in res_big_list if isinstance(x, dict))

    big_dict = {"items": [{"i": i, "txt": "z" * 400} for i in range(40)], "meta": "ok"}
    res_big_dict = json.loads(prn_mod.micro_prune_output(json.dumps(big_dict), "generic_tool"))
    assert res_big_dict["meta"] == "ok" and len(res_big_dict["items"]) < 40

    huge_plain = "word " * 3000
    assert len(prn_mod.micro_prune_output(huge_plain, "generic_tool")) < len(huge_plain)

    # spill.spill_tool_output: short, JSON dict/list/scalar, already-spilled hash, atomic replace error cleanup, plain text, outer exception
    assert spl_mod.spill_tool_output("short", threshold_chars=100) == "short"

    json_dict = json.dumps(
        {
            "arr": [1, 2, 3, 4],
            "sub": {"a": 1, "b": 2, "c": 3, "d": 4},
            "long_s": "x" * 300,
            "num": 5,
            "k5": 5,
            "k6": 6,
            "k7": 7,
        }
    )
    sp_dir = str(tmp_path / "spill")
    res_sp1 = json.loads(
        spl_mod.spill_tool_output(json_dict, tool_name="bad/name", threshold_chars=20, spill_dir=sp_dir)
    )
    assert res_sp1["_spill_status"] == "truncated" and Path(res_sp1["full_output_file"]).exists()
    # Re-calling same payload hits existing file branch
    res_sp2 = json.loads(
        spl_mod.spill_tool_output(json_dict, tool_name="bad/name", threshold_chars=20, spill_dir=sp_dir)
    )
    assert res_sp2["full_output_file"] == res_sp1["full_output_file"]

    assert (
        json.loads(spl_mod.spill_tool_output(json.dumps([1, 2, 3, 4, 5]), threshold_chars=3, spill_dir=sp_dir))[
            "_spill_status"
        ]
        == "truncated"
    )
    assert (
        json.loads(spl_mod.spill_tool_output(json.dumps("scalar_" * 5), threshold_chars=5, spill_dir=sp_dir))[
            "_spill_status"
        ]
        == "truncated"
    )
    assert "spilled to disk" in spl_mod.spill_tool_output("plain text " * 20, threshold_chars=20, spill_dir=sp_dir)

    # Atomic replace OSError: tmp missing vs tmp present & remove fails vs target filepath pre-created
    orig_replace = spl_mod.os.replace
    orig_remove = spl_mod.os.remove
    monkeypatch.setattr(spl_mod.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("replace err")))
    assert spl_mod.spill_tool_output("unwritten_" * 10, threshold_chars=10, spill_dir=sp_dir) == "unwritten_" * 10
    monkeypatch.setattr(spl_mod.os, "remove", lambda *_a: (_ for _ in ()).throw(OSError("rm err")))
    assert spl_mod.spill_tool_output("unwritten2_" * 10, threshold_chars=10, spill_dir=sp_dir) == "unwritten2_" * 10
    monkeypatch.setattr(spl_mod.os, "remove", orig_remove)
    # Force tmp_path missing on OSError
    orig_exists = spl_mod.os.path.exists
    monkeypatch.setattr(spl_mod.os.path, "exists", lambda p: False)
    assert spl_mod.spill_tool_output("no_tmp_" * 10, threshold_chars=10, spill_dir=sp_dir) == "no_tmp_" * 10
    monkeypatch.setattr(spl_mod.os.path, "exists", orig_exists)
    # Race: target filepath appears while os.replace raises OSError -> proceeds to return payload
    race_payload = "race_ok_" * 10

    def _race_replace(src: str, dst: str) -> None:
        orig_replace(src, dst)
        raise OSError("already moved")

    monkeypatch.setattr(spl_mod.os, "replace", _race_replace)
    assert "spilled to disk" in spl_mod.spill_tool_output(race_payload, threshold_chars=10, spill_dir=sp_dir)
    monkeypatch.setattr(spl_mod.os, "replace", orig_replace)

    # prune_tool_result_text, prune_session_tool_results, find_tool_pairing_balanced_cut, _estimate_image_block_tokens
    assert spl_mod.prune_tool_result_text("ok", threshold_chars=100) == ("ok", False)
    pruned_t, did = spl_mod.prune_tool_result_text("A" * 50 + "B" * 50, threshold_chars=20, head_chars=5, tail_chars=5)
    assert did is True and pruned_t.startswith("AAAAA") and pruned_t.endswith("BBBBB")

    assert spl_mod.prune_session_tool_results([]) == ([], 0)
    msgs_sess: list[Any] = [
        "non_dict_entry",
        {"role": "tool", "content": "Z" * 100},
        {"role": "tool", "content": "short"},
        {"role": "tool", "content": 456},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "content": "Y" * 100},
                {"type": "tool_result", "content": 123},
                {"type": "tool_result", "content": "short"},
                {"type": "text", "text": "keep"},
            ],
        },
        {"role": "user", "content": [{"type": "text", "text": "unchanged"}]},
        {"role": "assistant", "content": "plain"},
    ]
    new_msgs, pcount = spl_mod.prune_session_tool_results(msgs_sess, threshold_chars=20, head_chars=4, tail_chars=4)
    assert pcount == 2 and len(new_msgs) == 7

    assert spl_mod.find_tool_pairing_balanced_cut([], 2) == 0
    msgs_cut: list[Any] = [
        {"role": "user", "content": "start"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "u1"}], "tool_calls": [{"id": "u2"}]},
        {"role": "tool", "content": "r2"},
        {"role": "user", "content": [{"type": "tool_result", "content": "r1"}]},
        {"role": "assistant", "content": "ok"},
        "non_dict_msg",
        {"role": "user", "content": [{"type": "text", "text": "plain"}]},
        {"role": "tool", "content": "orphan_res"},
        {"role": "user", "content": [{"type": "tool_result", "content": "orphan_res2"}]},
    ]
    cut_idx = spl_mod.find_tool_pairing_balanced_cut(msgs_cut, target_keep_from_idx=2, min_first_idx=1)
    assert cut_idx == 1
    assert spl_mod.find_tool_pairing_balanced_cut(msgs_cut, target_keep_from_idx=8, min_first_idx=1) == 6
    assert (
        spl_mod.find_tool_pairing_balanced_cut(
            ["u0", "plain", {"role": "user", "content": "text"}], target_keep_from_idx=2, min_first_idx=1
        )
        == 2
    )
    assert (
        spl_mod.find_tool_pairing_balanced_cut(
            [{"role": "user", "content": "u0"}, {"role": "assistant", "content": "a1"}, "not_dict"],
            target_keep_from_idx=2,
            min_first_idx=1,
        )
        == 2
    )

    assert spl_mod._estimate_image_block_tokens({"width": 1000, "height": 1000}) >= 256
    assert spl_mod._estimate_image_block_tokens({"image_url": {"url": "data:image/png;base64," + "a" * 3000}}) >= 512
    assert spl_mod._estimate_image_block_tokens({"source": {"data": "b" * 3000}}) >= 512
    assert spl_mod._estimate_image_block_tokens({"source": {"data": ""}}) == 1024
    assert spl_mod._estimate_image_block_tokens({}) == 1024


def test_compaction_state_anchors_full_branches() -> None:
    # calculate_history_tokens branches: last_usage_tokens without trailing_delta, dict/object blocks, tool_calls, reasoning
    assert anc_mod.calculate_history_tokens([{"role": "user", "content": "hi"}], last_usage_tokens=500) == 500

    obj_block_text = SimpleNamespace(text="hello", content="hello", thinking=None, name=None, input=None)
    obj_block_full = SimpleNamespace(text=None, content={"k": 1}, thinking="thought", name="fn", input={"x": 2})
    obj_tc = SimpleNamespace(function=SimpleNamespace(name="tc_fn", arguments='{"a":1}'))
    msgs = [
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "t"},
                {"type": "tool_result", "content": None},
                {"type": "tool_result", "content": {"ok": 1}, "text": None},
                {"type": "tool_use", "name": "f", "input": {"a": 1}},
                {"type": "thinking", "thinking": "hmm"},
                {"type": "image_url", "image_url": {"url": "https://img"}},
                obj_block_text,
                obj_block_full,
            ],
            "tool_calls": [
                {"function": "not_dict"},
                {"function": {"name": "fn2", "arguments": "{}"}},
                obj_tc,
                "non_fn",
            ],
            "reasoning_content": "deep thought",
        }
    ]
    assert anc_mod.calculate_history_tokens(msgs) > 0

    # extract_decisive_state across all domain branches
    assert "adr=0.01" in anc_mod.extract_decisive_state("get_daily_range_context", {"adr": 0.01, "rr_ratio": 2.5})
    assert "ATR_14=0.005" in anc_mod.extract_decisive_state("get_atr", {"atr_14": 0.005})
    assert "rsi_14=70" in anc_mod.extract_decisive_state(
        "get_technical_indicators", {"indicators": {"rsi_14": {"value": 70}, "macd": {"histogram": 0.2}}}
    )
    smc_state = anc_mod.extract_decisive_state(
        "get_smc_zones",
        {
            "order_blocks": [{"price_low": 1.0, "price_high": 1.1}],
            "fvg_zones": [1],
            "liquidity_zones": [1],
            "sweep_detected": True,
            "direction": "bull",
            "price": 1.05,
        },
    )
    assert "unmitigated_OBs=1" in smc_state and "nearest_OB=[1.0-1.1]" in smc_state and "sweep=bull@1.05" in smc_state
    assert "last_break=BOS@1.1" in anc_mod.extract_decisive_state(
        "get_structure_breaks", {"breaks": [{"type": "BOS", "level": 1.1}]}
    )
    assert "fib_0.618=1.08" in anc_mod.extract_decisive_state("get_fibonacci_levels", {"0.618": 1.08})
    assert "cot_net=1200" in anc_mod.extract_decisive_state(
        "get_cot_report", {"net_position": 1200, "commercial_bias": "long", "long_pct": 65}
    )
    fund_state = anc_mod.extract_decisive_state(
        "get_fundamental_brief",
        {
            "currency_bias": {"EUR": {"bias": "bull", "confidence": 0.8}, "JPY": {"bias": "bear"}, "USD": "neutral"},
            "overall_risk_regime": "risk_on",
            "dxy_trend": "down",
            "confidence": 0.9,
            "age_hours": 1.5,
            "top_themes": ["ECB hold"],
        },
    )
    assert "currencies=[" in fund_state and "risk_regime=risk_on" in fund_state
    fund_state2 = anc_mod.extract_decisive_state(
        "get_fundamental_brief",
        {"currency_bias": {}, "risk_sentiment": "cautious", "dxy_bias": "flat"},
    )
    assert "risk_sentiment=cautious" in fund_state2
    assert "latest_close=104.2" in anc_mod.extract_decisive_state("get_dxy", {"close": 104.2, "events": [1, 2]})
    assert "latest=21.0" in anc_mod.extract_decisive_state("get_vix", {"latest": {"close": 21.0}})
    assert "last_close=1.09" in anc_mod.extract_decisive_state("get_price_history", {"recent_bars": [{"close": 1.09}]})
    assert "ticket=99" in anc_mod.extract_decisive_state("get_open_positions", {"ticket": 99, "price_open": 1.1})
    assert "array(2 items)" in anc_mod.extract_decisive_state("unknown", [1, 2])
    assert "data verified" in anc_mod.extract_decisive_state("unknown", "{bad json")

    # Empty / None branch coverage in extract_decisive_state
    assert "data verified" in anc_mod.extract_decisive_state("get_atr", {"atr_14": None})
    assert "data verified" in anc_mod.extract_decisive_state("get_technical_indicators", [])
    assert "data verified" in anc_mod.extract_decisive_state("get_technical_indicators", {"indicators": "not_dict"})
    assert "data verified" in anc_mod.extract_decisive_state("get_technical_indicators", {"indicators": {"macd": {}}})
    assert "data verified" in anc_mod.extract_decisive_state("get_smc_zones", {"order_blocks": []})
    assert "unmitigated_OBs=1" in anc_mod.extract_decisive_state(
        "get_smc_zones", {"order_blocks": [{"price_high": None}]}
    )
    assert "data verified" in anc_mod.extract_decisive_state("get_structure_breaks", {"breaks": []})
    assert "last_break=break" in anc_mod.extract_decisive_state("get_structure_breaks", {"breaks": [{}]})
    assert "data verified" in anc_mod.extract_decisive_state("get_cot_report", {})
    assert "data verified" in anc_mod.extract_decisive_state("get_fundamental_brief", {"currency_bias": "not_dict"})
    assert "data verified" in anc_mod.extract_decisive_state(
        "get_fundamental_brief", {"currency_bias": {"EUR": 123}, "overall_risk_regime": "", "dxy_trend": ""}
    )
    assert "data verified" in anc_mod.extract_decisive_state("get_dxy", {"latest": "bad"})
    assert "total_bars=1" in anc_mod.extract_decisive_state("get_price_history", {"recent_bars": [123]})
    assert "total_bars=0" in anc_mod.extract_decisive_state("get_price_history", {"recent_bars": []})
    assert "data verified" in anc_mod.extract_decisive_state("get_open_positions", {})
    assert "data verified" in anc_mod.extract_decisive_state("unknown_other", {"k": 1})

    # is_clean_boundary & snap_tool_boundary (both generic tool calls & unresolved IDs & backward fallback)
    orphan_msgs = [
        {"role": "assistant", "tool_calls": [SimpleNamespace(id=None)], "content": [{"type": "tool_use", "id": None}]},
        {"role": "tool", "tool_call_id": None, "content": "a"},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": None, "content": "b"}, {"type": "text", "text": "x"}],
        },
        {"role": "assistant", "content": [{"type": "tool_use", "id": "id1"}, {"type": "text", "text": "y"}]},
        {"role": "assistant", "content": "mid_unresolved"},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "id1", "content": "ok"}]},
        {"role": "assistant", "tool_calls": [{"id": "id2"}]},
        {"role": "tool", "tool_call_id": "id2", "content": "ok2"},
    ]
    assert anc_mod.is_clean_boundary(orphan_msgs, 0) is True
    assert anc_mod.is_clean_boundary(orphan_msgs, 1) is False
    assert anc_mod.is_clean_boundary(orphan_msgs, 2) is False
    assert anc_mod.is_clean_boundary(orphan_msgs, 3) is True
    assert anc_mod.is_clean_boundary(orphan_msgs, 4) is False
    assert anc_mod.is_clean_boundary(orphan_msgs, 6) is True
    assert anc_mod.is_clean_boundary(orphan_msgs, 7) is False
    assert (
        anc_mod.is_clean_boundary(
            [{"role": "assistant", "tool_calls": [{"id": "u"}]}, {"role": "user", "content": "next"}], 1
        )
        is False
    )
    assert (
        anc_mod.is_clean_boundary(
            [
                {"role": "assistant", "tool_calls": [{"id": "u"}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u"}]},
            ],
            1,
        )
        is False
    )
    # Backward walk when forward max_idx is still dirty
    dirty_end = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "tool_calls": [{"id": "d1"}]},
        {"role": "tool", "tool_call_id": "d1", "content": "ok"},
        {"role": "assistant", "tool_calls": [{"id": "d2"}]},
        {"role": "tool", "tool_call_id": "d2", "content": "ok2"},
    ]
    assert anc_mod.snap_tool_boundary(dirty_end, 4, 1, 4) == 3


@pytest.mark.asyncio
async def test_compaction_summary_and_engine_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # run_mask_aged_observations: short skip, tool_calls dict, user list non-tool_result, object blocks
    short_m = [{"role": "user", "content": "hi"}]
    assert sum_mod.run_mask_aged_observations(short_m, keep_recent_turns=2) == short_m

    aged_m = [
        {
            "role": "assistant",
            "tool_calls": [{"id": "tc1", "function": {"name": "get_atr"}}],
            "content": [
                SimpleNamespace(type="tool_use", id="tc2", name="get_vix"),
                SimpleNamespace(type="tool_use", id=None, name=None),
                {"type": "text", "text": "ok"},
            ],
        },
        {
            "role": "assistant",
            "tool_calls": [{"id": None, "function": {}}, {"id": "tc3", "function": {"name": "get_dxy"}}],
            "content": None,
        },
        {"role": "tool", "tool_call_id": "tc3", "content": "X" * 300},
        {"role": "tool", "name": "submit_asset_analysis", "content": "X" * 300},
        {"role": "user", "content": [{"type": "text", "text": "hello"}]},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "tc2", "content": "Y" * 300},
                {"type": "tool_result", "tool_use_id": "tc1", "content": "short"},
                {"type": "text", "text": "ok"},
            ],
        },
        {"role": "user", "content": "recent1"},
        {"role": "assistant", "content": "recent2"},
    ]
    masked = sum_mod.run_mask_aged_observations(aged_m, keep_recent_turns=1)
    assert "Observation" in masked[2]["content"]

    # run_emergency_guard & run_emergency_compact
    assert (
        sum_mod.run_emergency_guard(
            short_m,
            resolved_profile="trading",
            snap_boundary_fn=lambda _m, t, _lo, _hi: t,
            extract_anchors_fn=lambda _m, _p: [],
        )
        == short_m
    )
    sys_many = [
        {"role": "system", "content": "sys1"},
        {"role": "system", "content": "sys2"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    assert (
        sum_mod.run_emergency_guard(
            sys_many,
            resolved_profile="trading",
            snap_boundary_fn=lambda _m, t, _lo, _hi: t,
            extract_anchors_fn=lambda _m, _p: [],
        )
        == sys_many
    )
    long_msgs = [{"role": "system", "content": "sys"}] + [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"ATR_14: 1.{i} RSI_14: 55 take_profit: 1.5 stop_loss: 1.2 " + "z" * 20,
        }
        for i in range(8)
    ]
    guarded = sum_mod.run_emergency_guard(
        long_msgs,
        resolved_profile="general_coding_research",
        snap_boundary_fn=anc_mod.snap_tool_boundary,
        extract_anchors_fn=lambda _m, _p: ["keep.py:10"],
    )
    assert any("keep.py:10" in str(m.get("content")) for m in guarded)

    assert (
        sum_mod.run_emergency_compact(
            short_m,
            target_reduction=0.5,
            resolved_profile="trading",
            snap_boundary_fn=anc_mod.snap_tool_boundary,
            extract_anchors_fn=lambda _m, _p: [],
        )
        == short_m
    )
    assert (
        sum_mod.run_emergency_compact(
            long_msgs[:5],
            target_reduction=0.1,
            resolved_profile="trading",
            snap_boundary_fn=lambda _m, t, _lo, _hi: 1,
            extract_anchors_fn=lambda _m, _p: [],
        )
        == long_msgs[:5]
    )
    # Note trimmed empty case vs non-empty block + coding anchors
    mixed_long = [
        {"role": "user", "content": "q0"},
        {
            "role": "assistant",
            "content": [
                "bad_block",
                {"name": ""},
                {"name": "get_atr", "content": json.dumps({"atr_14": None})},
                {"name": "get_vix", "text": json.dumps({"latest": {"close": 22}})},
            ],
        },
        {"role": "user", "content": "ATR_14: 0.015 RSI_14: 62"},
        {"role": "user", "content": "ATR_14: 0.015 RSI_14: 62"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "u3"},
        {"role": "assistant", "content": "a3"},
        {"role": "user", "content": "u4"},
        {"role": "assistant", "content": "a4"},
    ]
    comp_res = sum_mod.run_emergency_compact(
        mixed_long,
        target_reduction=0.5,
        resolved_profile="general_coding_research",
        snap_boundary_fn=anc_mod.snap_tool_boundary,
        extract_anchors_fn=lambda _m, _p: ["anchor_a"],
    )
    assert any("anchor_a" in str(m.get("content")) for m in comp_res)
    comp_tr = sum_mod.run_emergency_compact(
        mixed_long,
        target_reduction=0.5,
        resolved_profile="trading",
        snap_boundary_fn=anc_mod.snap_tool_boundary,
        extract_anchors_fn=lambda _m, _p: [],
    )
    assert any("ATR_14" in str(m.get("content")) for m in comp_tr)

    # run_compact_with_summary_model branches: run_tool_agent choices/content list/str/error, generate_content dict/str/error, generate ok/err, outer error
    import monika.domain.ports.llm_hooks as hooks_mod
    import monika.infrastructure.providers.llm_factory as fac_mod

    monkeypatch.setattr(hooks_mod, "get_prompt_role_compiler", lambda: lambda base, **_kw: base + " compiled")

    class _ClientVariants:
        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def run_tool_agent(self, **_kw: Any) -> Any:
            if self._mode == "choices":
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="summary from choices text"))]
                )
            if self._mode == "clist":
                return SimpleNamespace(content=[{"text": "summary from list blocks"}])
            if self._mode == "cstr":
                return SimpleNamespace(content="summary from content string")
            if self._mode == "ta_err":
                raise RuntimeError("ta err")
            return None

        async def generate_content(self, **_kw: Any) -> Any:
            if self._mode == "gc_dict":
                return {"content": "<compacted-summary>gc dict ok</compacted-summary>"}
            if self._mode == "gc_str":
                return "summary from generate_content str"
            if self._mode == "gc_err":
                raise RuntimeError("gc err")
            return None

        async def generate(self, **_kw: Any) -> Any:
            if self._mode == "gen_err":
                raise RuntimeError("gen err")
            return "summary from generate method"

    big_hist = [{"role": "system", "content": "sys"}] + [{"role": "user", "content": f"turn {i}"} for i in range(8)]
    for mode in ("choices", "clist", "cstr", "gc_dict", "gc_str", "gen_ok"):
        out_sum = await sum_mod.run_compact_with_summary_model(
            big_hist,
            resolved_profile="trading",
            cfg={},
            system_prompt=None,
            tools=None,
            active_client=_ClientVariants(mode),
        )
        assert len(out_sum) == 6

    # Cascade when run_tool_agent fails -> generate_content fails -> generate fails
    class _CascadeFailClient:
        async def run_tool_agent(self, **_kw: Any) -> Any:
            raise RuntimeError("ta boom")

        async def generate_content(self, **_kw: Any) -> Any:
            raise RuntimeError("gc boom")

        async def generate(self, **_kw: Any) -> Any:
            raise RuntimeError("gen boom")

    assert (
        await sum_mod.run_compact_with_summary_model(
            big_hist,
            resolved_profile="general_coding_research",
            cfg={},
            system_prompt=None,
            tools=[],
            active_client=_CascadeFailClient(),
        )
        is big_hist
    )
    monkeypatch.setattr(hooks_mod, "get_prompt_role_compiler", lambda: None)
    monkeypatch.setattr(fac_mod, "get_client_for_task", lambda *_a: None)
    assert (
        await sum_mod.run_compact_with_summary_model(
            big_hist, resolved_profile="trading", cfg={}, system_prompt="sys", tools=[], active_client=None
        )
        is big_hist
    )
    sys_heavy = [{"role": "system", "content": "s"} for _ in range(4)] + [{"role": "user", "content": "u"}] * 3
    assert (
        await sum_mod.run_compact_with_summary_model(
            sys_heavy,
            resolved_profile="trading",
            cfg={},
            system_prompt="sys",
            tools=[],
            active_client=_ClientVariants("choices"),
        )
        is sys_heavy
    )
    assert (
        await sum_mod.run_compact_with_summary_model(
            big_hist, resolved_profile="trading", cfg={}, system_prompt=None, tools=[], active_client=SimpleNamespace()
        )
        is big_hist
    )
    # run_tool_agent returning object without choices or content -> falls through to generate_content
    assert (
        await sum_mod.run_compact_with_summary_model(
            big_hist,
            resolved_profile="trading",
            cfg={},
            system_prompt="sys",
            tools=[],
            active_client=_ClientVariants("gc_dict"),
        )
        is not big_hist
    )
    fallback_ta = SimpleNamespace(
        run_tool_agent=lambda **_kw: asyncio.sleep(0, result=SimpleNamespace(unknown=1)),
        generate_content=lambda **_kw: asyncio.sleep(0, result="from_gc_after_ta_other"),
    )
    assert (
        await sum_mod.run_compact_with_summary_model(
            big_hist, resolved_profile="trading", cfg={}, system_prompt="sys", tools=[], active_client=fallback_ta
        )
        is not big_hist
    )
    monkeypatch.setattr(fac_mod, "get_client_for_task", lambda *_a: (_ for _ in ()).throw(RuntimeError("factory err")))
    assert (
        await sum_mod.run_compact_with_summary_model(
            big_hist, resolved_profile="trading", cfg={}, system_prompt="sys", tools=[], active_client=None
        )
        is big_hist
    )

    # ContextCompactionEngine delegation methods + check_and_compact + check_and_compact_async
    eng = eng_mod.ContextCompactionEngine()
    assert eng.prune_tool_result_text("hi", 100) == ("hi", False)
    assert eng.prune_session_tool_results([]) == ([], 0)
    assert eng.find_tool_pairing_balanced_cut([], 1) == 0
    assert eng._prune_order_response("{}") == "{}"
    assert eng._prune_ohlcv_output("{}") == "{}"
    assert eng._prune_indicator_output("{}") == "{}"
    assert eng._prune_news_output("[]") == "[]"
    assert "x" in eng._prune_traceback("x")
    assert eng._is_clean_boundary([], 0) is True
    assert eng.check_and_compact([], context_window=1000) == []

    monkeypatch.setattr(hooks_mod, "get_context_fact_extractor", lambda: None)
    assert eng._extract_domain_anchors([], "general_coding_research") == []
    monkeypatch.setattr(hooks_mod, "get_context_fact_extractor", lambda: lambda _m, _p: ["fact1"])
    assert eng._extract_domain_anchors([], "general_coding_research") == ["fact1"]

    # check_and_compact triggers emergency_guard when >= EMERGENCY_THRESHOLD
    huge_hist = [{"role": "system", "content": "sys"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "w" * 200} for i in range(10)
    ]
    guarded_eng = eng.check_and_compact(huge_hist, context_window=500, reserved_output_tokens=10, headroom_tokens=10)
    assert len(guarded_eng) < len(huge_hist)

    # compact_with_summary_model low threshold pass-through & delegation + check_and_compact_async empty, low, & compacted return
    assert await eng.compact_with_summary_model(big_hist, context_window=1_000_000) is big_hist
    assert await eng.compact_with_summary_model(huge_hist, context_window=20) is huge_hist
    assert await eng.check_and_compact_async([], context_window=1000) == []
    assert await eng.check_and_compact_async([{"role": "user", "content": "hi"}], context_window=100_000) == [
        {"role": "user", "content": "hi"}
    ]
    monkeypatch.setattr(
        eng,
        "compact_with_summary_model",
        lambda *_a, **_kw: asyncio.sleep(0, result=[{"role": "user", "content": "done"}]),
    )
    assert await eng.check_and_compact_async(huge_hist, context_window=500) == [{"role": "user", "content": "done"}]
    monkeypatch.setattr(eng, "compact_with_summary_model", lambda *_a, **_kw: asyncio.sleep(0, result=huge_hist))
    assert len(
        await eng.check_and_compact_async(huge_hist, context_window=500, reserved_output_tokens=10, headroom_tokens=10)
    ) < len(huge_hist)
