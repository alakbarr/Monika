"""Wave 3B-2b Batch 3B: 100% statement + branch coverage for executor, patch engine, and terminal engine."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.tools import (
    _executor_dispatch,
    _file_patch_applier,
    executor as executor_mod,
    file_patch_engine,
    terminal_process_engine,
)
from monika.core.security.terminal_guard import CommandSecurityViolationError


# ---------------------------------------------------------------------------
# executor.py & _executor_dispatch.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_executor_and_dispatch_full(tmp_path, monkeypatch):
    # ToolExecutor init fallback branches (DataFetchDeduplicator fail, settings=None -> load_settings fail, session=None)
    with (
        patch("monika.core.llm.data_dedup.DataFetchDeduplicator", side_effect=RuntimeError("no dedup")),
        patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("no settings")),
    ):
        ex_bare = executor_mod.ToolExecutor(session=None, settings=None, symbol="EUR/USD")
    assert ex_bare.deduplicator is None
    assert ex_bare.symbol == "EURUSD"
    assert executor_mod.get_default_registry() is not None

    # _resolve_symbol: non-dict, alias lookup, resolve_instrument_identity fail, None
    bad_inp: object = "bad"
    assert ex_bare._resolve_symbol(bad_inp) == "EURUSD"
    inp_alias = {"pair": "gbp/usd"}
    with patch(
        "monika.domain.market.instrument_identity.resolve_instrument_identity", side_effect=RuntimeError("id err")
    ):
        assert ex_bare._resolve_symbol(inp_alias) == "GBPUSD"
    ex_nosym = executor_mod.ToolExecutor(session=SimpleNamespace(), settings={})
    assert ex_nosym._resolve_symbol({}) is None

    # add_pending_file & pop_pending_files (bytes, BytesIO, file on disk, read error, missing file)
    good_f = tmp_path / "rep.txt"
    good_f.write_bytes(b"hello")
    ex_bare.add_pending_file(str(tmp_path / "b.bin"), b"rawbytes")
    ex_bare.add_pending_file(str(tmp_path / "bio.bin"), io.BytesIO(b"biobytes"))
    ex_bare.add_pending_file(str(good_f))
    ex_bare.add_pending_file(str(tmp_path / "missing.txt"))
    popped = ex_bare.pop_pending_files()
    assert len(popped) == 3

    ex_bare.add_pending_file(str(good_f))
    with patch("builtins.open", side_effect=OSError("read err")):
        assert ex_bare.pop_pending_files() == []

    # _get_effective_factor_point_map (success with overrides + exception)
    first_factor = next(iter(executor_mod.FACTOR_POINT_MAP))
    fake_store = SimpleNamespace(
        get_system_config_value=AsyncMock(return_value=json.dumps({"overrides": {first_factor: 1, "unknown_f": 5}})),
        upsert_system_config=AsyncMock(),
        cleanup_stale_tool_caches=AsyncMock(return_value=2),
    )
    with monkeypatch.context() as mp:
        mp.setattr(executor_mod, "_get_tool_submission_store", lambda: fake_store)
        fmap = await ex_bare._get_effective_factor_point_map()
        assert fmap[first_factor] == executor_mod.FACTOR_POINT_MAP[first_factor] + 1

    fake_store_err = SimpleNamespace(get_system_config_value=AsyncMock(side_effect=RuntimeError("db err")))
    with monkeypatch.context() as mp:
        mp.setattr(executor_mod, "_get_tool_submission_store", lambda: fake_store_err)
        fmap_err = await ex_bare._get_effective_factor_point_map()
        assert fmap_err == executor_mod.FACTOR_POINT_MAP

    # _get_cached_tool_result & _save_tool_cache & _cleanup_stale_caches & _is_similar
    ex_sess = executor_mod.ToolExecutor(session=SimpleNamespace(rollback=AsyncMock()), settings={})
    assert await ex_bare._get_cached_tool_result("get_vix", {}) is None
    await ex_bare._save_tool_cache("get_vix", {}, {"v": 1})

    fake_cache_store = SimpleNamespace(
        get_system_config_value=AsyncMock(
            return_value=json.dumps({"timestamp": "2026-11-24T12:00:00Z", "result": {"v": 2}})
        ),
        upsert_system_config=AsyncMock(side_effect=RuntimeError("save err")),
        cleanup_stale_tool_caches=AsyncMock(return_value=3),
    )
    with (
        monkeypatch.context() as mp,
        patch("monika.domain.market.feed_validators.is_intraday_cache_expired", return_value=False),
    ):
        mp.setattr(executor_mod, "_get_tool_submission_store", lambda: fake_cache_store)
        assert await ex_sess._get_cached_tool_result("get_vix", {}) == {"v": 2}
    with (
        monkeypatch.context() as mp,
        patch("monika.domain.market.feed_validators.is_intraday_cache_expired", side_effect=RuntimeError("bad ts")),
    ):
        mp.setattr(executor_mod, "_get_tool_submission_store", lambda: fake_cache_store)
        assert await ex_sess._get_cached_tool_result("get_vix", {}) is None
    with monkeypatch.context() as mp:
        mp.setattr(executor_mod, "_get_tool_submission_store", lambda: fake_store_err)
        assert await ex_sess._get_cached_tool_result("get_vix", {}) is None
    with monkeypatch.context() as mp:
        mp.setattr(executor_mod, "_get_tool_submission_store", lambda: fake_cache_store)
        await ex_sess._save_tool_cache("get_vix", {}, {"v": 1})
        await ex_sess._cleanup_stale_caches()

    assert ex_sess._is_similar("", [frozenset({"a"})]) is False
    assert ex_sess._is_similar("fed rate cut", [frozenset(), frozenset({"fed", "rate", "cut"})]) is True
    assert ex_sess._is_similar("gold rally", [frozenset({"oil", "drop"})]) is False

    # _normalize_tool_name & __getattr__
    assert ex_sess._normalize_tool_name("") == ""
    assert ex_sess._normalize_tool_name("tools.get_get_quote()") == "get_market_quote"
    assert ex_sess._normalize_tool_name("tool_get_quote") == "get_market_quote"
    with patch.object(ex_sess, "execute", AsyncMock(return_value={"ok": 1})):
        assert await ex_sess._tool_get_quote({"symbol": "EURUSD"}, extra=2) == {"ok": 1}
    with pytest.raises(AttributeError):
        _ = ex_sess.nonexistent_attr

    # resolve_executor_tool_schema: unified error, ALL_TOOLS hit, custom registry (to_anthropic_schema, parameters, exception), None
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(get_tool=MagicMock(side_effect=RuntimeError("u"))),
    ):
        assert ex_sess.get_tool_schema("get_market_quote")["name"] == "get_market_quote"

        cust_reg_1 = SimpleNamespace(
            resolve_name=lambda n: n, get=lambda n: SimpleNamespace(to_anthropic_schema=lambda: {"name": "c1"})
        )
        ex_sess.registry = cust_reg_1
        assert ex_sess.get_tool_schema("custom_c1")["name"] == "c1"

        cust_reg_2 = SimpleNamespace(
            resolve_name=lambda n: n,
            get=lambda n: SimpleNamespace(name="c2", description="d", parameters={"type": "object"}),
        )
        ex_sess.registry = cust_reg_2
        assert ex_sess.get_tool_schema("custom_c2")["name"] == "c2"

        cust_reg_err = SimpleNamespace(resolve_name=MagicMock(side_effect=RuntimeError("r")))
        ex_sess.registry = cust_reg_err
        assert ex_sess.get_tool_schema("missing_xyz") is None

    # execute_tool_dispatch special paths: execute_analysis_code, todo_write, describe_tool missing, prefetch dedup,
    # monotonic risk_denied, submit_asset_analysis ReadBeforeAct + MandatoryToolViolation
    with patch(
        "monika.application.analysis.tools.kernel.code_execution_rpc.PTCExecutor.execute",
        AsyncMock(return_value={"status": "success"}),
    ):
        assert (await ex_sess.execute("execute_analysis_code", {"code": "x=1"}))["status"] == "success"

    with monkeypatch.context() as mp:
        mp.setattr(ex_sess, "_tool_todo_write", AsyncMock(return_value={"todos": []}), raising=False)
        assert await ex_sess.execute("todo_write", {}) == {"todos": []}

    with patch("monika.application.analysis.tools.tool_registry.default_registry.describe_tool", return_value=None):
        assert (await ex_sess.execute("describe_tool", {"tool_name": "nope"}))["status"] == "error"

    ex_sess.prefetch_satisfied_tools.add("get_vix")
    assert "PREFETCH DEDUP" in (await ex_sess.execute("get_vix", {}))["message"]

    ex_sess.monotonic_restrictions.add("risk_denied")
    assert (await ex_sess.execute("modify_position", {}))["risk_denied"] is True

    ex_rba = executor_mod.ToolExecutor(session=None, settings={})
    assert (await ex_rba.execute("submit_asset_analysis", {"decision": "avoid"}))[
        "error_type"
    ] == "ReadBeforeActViolation"
    ex_rba.called_tools.add("get_price_history")
    assert (await ex_rba.execute("submit_asset_analysis", {"decision": "buy"}))[
        "error_type"
    ] == "MandatoryToolViolation"

    # Dispatch via composite, instance __dict__, unified_registry (JSON str & error), custom registry (execute, handler 1-arg/args-arg/kwargs sync & async, callable, str, error), unknown
    ex_d = executor_mod.ToolExecutor(
        session=SimpleNamespace(rollback=AsyncMock()), settings={"trading": {"caveman_mode": True}}
    )
    ex_d._tool_custom_inst = AsyncMock(return_value={"risk_denied": True})
    with (
        patch.object(
            executor_mod._get_tool_submission_runtime(),
            "condense_tool_observation",
            AsyncMock(return_value='{"risk_denied": true}'),
        ),
        patch("monika.core.llm.caveman_compressor.compress_tool_payload", side_effect=lambda x: x),
    ):
        r_inst = await ex_d.execute("custom_inst", {})
        assert "risk_denied" in ex_d.monotonic_restrictions

    # Unified fallback JSON parse + exception
    fake_u_entry = SimpleNamespace(name="uni_t")
    with (
        patch(
            "monika.application.analysis.tools.unified_registry.unified_tool_registry",
            new=SimpleNamespace(
                get_tool=lambda n: fake_u_entry if n == "uni_t" else None,
                execute_tool=AsyncMock(return_value='{"u": 1}'),
            ),
        ),
        patch.object(
            executor_mod._get_tool_submission_runtime(),
            "condense_tool_observation",
            AsyncMock(return_value="plain text"),
        ),
    ):
        assert await ex_d.execute("uni_t", {}) == "plain text"

    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(get_tool=MagicMock(side_effect=RuntimeError("u fail"))),
    ):
        # Custom registry variations
        async def _h_exec(inp, sess, executor=None):
            return '{"ok": "exec"}'

        def _h_one(p):
            return "not_json"

        async def _h_one_async(p):
            return {"a": 1}

        def _h_args(args, session=None, executor=None):
            return {"args": args}

        async def _h_args_async(args, session=None, executor=None):
            return {"args_a": args}

        def _h_kw(k=1):
            return {"k": k}

        async def _h_kw_async(k=1):
            return {"ka": k}

        reg_map = {
            "r_exec": SimpleNamespace(execute=_h_exec),
            "r_one": SimpleNamespace(handler=_h_one),
            "r_one_a": SimpleNamespace(handler=_h_one_async),
            "r_args": SimpleNamespace(handler=_h_args),
            "r_args_a": SimpleNamespace(handler=_h_args_async),
            "r_kw": SimpleNamespace(handler=_h_kw),
            "r_kw_a": SimpleNamespace(handler=_h_kw_async),
            "r_call": lambda d: {"called": d},
            "r_obj": 42,
        }
        ex_d.registry = SimpleNamespace(get=lambda n, settings=None: reg_map.get(n))
        with patch.object(
            executor_mod._get_tool_submission_runtime(),
            "condense_tool_observation",
            AsyncMock(side_effect=RuntimeError("cond fail")),
        ):
            for rn in reg_map:
                await ex_d.execute(rn, {"k": 2})

        ex_d.registry = SimpleNamespace(get=MagicMock(side_effect=RuntimeError("reg err")))
        unk = await ex_d.execute("unknown_x", {})
        assert unk["error_type"] == "UnknownToolError"

    # String currencies/symbols splitting + cache hit + re-entrant session_lock + contention retry + rollback errors + CancelledError + post_execution_positions + dedup
    ex_c = executor_mod.ToolExecutor(
        session=SimpleNamespace(rollback=AsyncMock(side_effect=RuntimeError("rb err"))), settings={}
    )
    ex_c._tool_get_macro_rates = AsyncMock(return_value={"rates": 1})
    assert await ex_c.execute("get_macro_rates", {"currencies": "USD, EUR"}) == {"rates": 1}

    with monkeypatch.context() as mp:
        mp.setattr(ex_c, "_get_cached_tool_result", AsyncMock(return_value={"cached": True}))
        assert await ex_c.execute("get_treasury_yields", {}) == {"cached": True}

    # Re-entrant session lock + contention retry + non-concurrency error
    ex_c.session._session_lock = None
    attempts = {"n": 0}

    async def _flaky(inp):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("database is locked")
        return {"status": "executed"}

    ex_c._tool_close_position = _flaky
    ex_c._tool_get_open_positions = AsyncMock(side_effect=RuntimeError("readback fail"))
    with monkeypatch.context() as mp, patch.object(ex_c.deduplicator, "check_and_record", return_value="DUP_NOTICE"):
        mp.setattr(ex_c, "_save_tool_cache", AsyncMock())
        res_flaky = await ex_c.execute("close_position", {})
        assert res_flaky["message"] == "DUP_NOTICE"

    # CancelledError rollback
    ex_c._tool_cancel_t = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await ex_c.execute("cancel_t", {})

    # Terminal failure rollback + post-processing outer exception
    ex_c._tool_fail_t = AsyncMock(side_effect=ValueError("fatal"))
    assert (await ex_c.execute("fail_t", {}))["error_type"] == "ValueError"

    ex_c._tool_post_err = AsyncMock(return_value={"ok": 1})
    with patch.object(ex_c.deduplicator, "check_and_record", side_effect=RuntimeError("d err")):
        assert await ex_c.execute("post_err", {}) == {"ok": 1}
    with (
        patch("monika.application.analysis.tools.registry.ToolRegistry.is_tool_concurrency_safe", return_value=True),
        patch("json.dumps", side_effect=RuntimeError("outer post err")),
    ):
        ex_c._tool_read_file = AsyncMock(return_value={"x": 1})
        assert await ex_c.execute("read_file", {}) == {"x": 1}


# ---------------------------------------------------------------------------
# file_patch_engine.py & _file_patch_applier.py
# ---------------------------------------------------------------------------


def test_file_patch_engine_and_applier_full(tmp_path, monkeypatch):
    # record_file_observation & check_file_observation edge cases
    missing = tmp_path / "nope.py"
    file_patch_engine.record_file_observation(str(missing))
    assert file_patch_engine.check_file_observation(str(missing)) == (True, None)

    target = tmp_path / "mod.py"
    target.write_text("x = 1\n", encoding="utf-8")
    with patch("os.stat", side_effect=OSError("stat err")):
        file_patch_engine.record_file_observation(str(target))

    assert file_patch_engine.check_file_observation(str(target), require_prior_read=False) == (True, None)
    assert file_patch_engine.check_file_observation(str(target), require_prior_read=True)[0] is False

    file_patch_engine.record_file_observation(str(target), truncated=True)
    assert "partially/truncatedly" in file_patch_engine.check_file_observation(str(target))[1]

    file_patch_engine.record_file_observation(str(target), truncated=False)
    with patch("os.path.exists", return_value=True), patch("os.stat", side_effect=OSError("stat err 2")):
        assert "stating file" in file_patch_engine.check_file_observation(str(target))[1]

    target.write_text("x = 2222\n", encoding="utf-8")
    assert "modified externally" in file_patch_engine.check_file_observation(str(target))[1]

    # _fuzzy_find_block & apply_search_replace (empty, CRLF, normalized_fuzzy, no_match)
    assert file_patch_engine._fuzzy_find_block("abc", "") == (None, "empty_search")
    assert file_patch_engine.apply_search_replace("abc", "", "x")["stage"] == "empty"
    crlf_res = file_patch_engine.apply_search_replace("a = 1\r\nb = 2\r\n", "a = 1", "a = 9", file_path="m.py")
    assert crlf_res["success"] is True and "\r\n" in crlf_res["patched_text"]

    # Force normalized_fuzzy path by patching FuzzyMatcher.find_match to return (None, "no_match")
    with patch.object(file_patch_engine.FuzzyMatcher, "find_match", return_value=(None, "no_match")):
        nf = file_patch_engine.apply_search_replace("say \u201chi\u201d\nline2\n", 'say "hi"', 'say "bye"')
        assert nf["success"] is True and nf["stage"] == "normalized_fuzzy"
        assert file_patch_engine.apply_search_replace("abc", "not_found", "x")["stage"] == "no_match"

    # StaleOverwriteGuard: security error, read error, verify_can_modify hash check
    guard = file_patch_engine.StaleOverwriteGuard()
    with patch("monika.core.security.terminal_guard.assert_safe_write_path", side_effect=ValueError("bad path")):
        assert guard.verify_can_modify(".env")[0] is False

    # record_read open failure -> hash=""
    with patch("builtins.open", side_effect=OSError("unreadable")):
        guard.record_read(str(target))
    assert guard.verify_can_modify(str(target))[0] is True

    # verify_can_modify when observed in file_patch_engine but missing from guard._read_records
    guard2 = file_patch_engine.StaleOverwriteGuard()
    file_patch_engine.record_file_observation(str(target))
    assert "not been read in this session" in guard2.verify_can_modify(str(target))[1]

    # verify_can_modify when mtime increased + content changed vs hash check error
    guard.record_read(str(target))
    rec = guard._read_records[os.path.normcase(os.path.abspath(str(target)))]
    with patch("os.path.getmtime", return_value=rec.mtime + 5.0), patch("builtins.open", side_effect=OSError("io err")):
        assert "error checking file" in guard.verify_can_modify(str(target))[1]

    target.write_text("x = 333333\n", encoding="utf-8")
    file_patch_engine.record_file_observation(str(target))
    with patch("os.path.getmtime", return_value=rec.mtime + 5.0):
        assert "modified externally" in guard.verify_can_modify(str(target))[1]

    # _replace_with_win32_backoff
    perm_non_win = PermissionError("perm")
    perm_non_win.winerror = 5  # retryable
    os_err_non_win = OSError("fatal")
    os_err_non_win.winerror = 99
    with patch("os.replace", side_effect=[perm_non_win, None]), patch("time.sleep"):
        file_patch_engine._replace_with_win32_backoff("a", "b")

    with patch("os.replace", side_effect=os_err_non_win):
        with pytest.raises(OSError):
            file_patch_engine._replace_with_win32_backoff("a", "b")

    os_retry = OSError("busy")
    os_retry.winerror = 32
    with patch("os.replace", side_effect=[os_retry, None]), patch("time.sleep"):
        file_patch_engine._replace_with_win32_backoff("a", "b")

    perm_final = PermissionError("denied")
    perm_final.winerror = 99
    with patch("os.replace", side_effect=[perm_final] * 5), patch("time.sleep"):
        with pytest.raises(PermissionError):
            file_patch_engine._replace_with_win32_backoff("a", "b")

    # Exhaust all retries -> final os.replace outside loop
    with patch("os.replace", side_effect=[perm_non_win] * 5 + [None]), patch("time.sleep"):
        file_patch_engine._replace_with_win32_backoff("a", "b")

    # FuzzyMatcher all stages + helpers in _file_patch_applier
    assert file_patch_engine.FuzzyMatcher.find_match("a\r\nb", "a\nb")[1] == "exact_lf"
    assert file_patch_engine.FuzzyMatcher.find_match("a = 1   \nb = 2\n", "a = 1\nb = 2\n")[1] == "line_trimmed"
    assert file_patch_engine.FuzzyMatcher.find_match("def   foo(x):\n", "def foo(x):")[1] == "whitespace_normalized"
    assert (
        file_patch_engine.FuzzyMatcher.find_match("    x = 1\n    y = 2\n", "x = 1\ny = 2\n")[1]
        == "indentation_flexible"
    )
    assert (
        file_patch_engine.FuzzyMatcher.find_match('print("hi\nthere")', 'print(\\"hi\\nthere\\")')[1]
        == "escape_normalized"
    )
    assert file_patch_engine.FuzzyMatcher.find_match("hello world", "  hello world  ")[1] == "trimmed_boundary"
    assert file_patch_engine.FuzzyMatcher.find_match("caf\u00e9", "cafe\u0301")[1] == "unicode_normalized"
    assert (
        file_patch_engine.FuzzyMatcher.find_match(
            "def a():\n    mid = 99\n    return 1\n", "def a():\n    other = 1\n    return 1\n"
        )[1]
        == "block_anchor"
    )
    assert (
        file_patch_engine.FuzzyMatcher.find_match("value_alpha_beta_gamma_1", "value_alpha_beta_gamma_2")[1]
        == "context_aware"
    )
    assert file_patch_engine.FuzzyMatcher.find_match("abc", "   ")[1] == "no_match"
    assert _file_patch_applier.match_block_anchor(["a"], ["x", "y"]) is None
    assert _file_patch_applier.match_context_aware(["a"], []) is None

    # SyntaxLinter (py ok/err, json ok/err, yaml ok/err)
    assert _file_patch_applier.SyntaxLinter.lint_content("a.py", "def f(:") is not None
    assert _file_patch_applier.SyntaxLinter.lint_content("a.json", "{bad") is not None
    assert _file_patch_applier.SyntaxLinter.lint_content("a.yaml", ":\n  - : [") is not None
    assert _file_patch_applier.SyntaxLinter.lint_content("a.yaml", "k: 1") is None

    # FilePatchEngine read/write/patch/apply_multi_patch
    eng = file_patch_engine.FilePatchEngine()
    assert eng.read_file(str(tmp_path / "no.py"))[0] is False
    with patch("monika.core.security.terminal_guard.assert_safe_read_path", side_effect=ValueError("sec")):
        assert eng.read_file(".env")[0] is False
    with patch("builtins.open", side_effect=OSError("rd")):
        assert eng.read_file(str(target))[0] is False

    assert eng.write_file(str(tmp_path / "e.py"), "   ")[0] is False
    big_f = tmp_path / "big.py"
    big_f.write_text("\n".join(["x = 1"] * 105), encoding="utf-8")
    assert eng.read_file(str(big_f))[0] is True
    assert eng.write_file(str(big_f), "x = 2\n", allow_overwrite=False)[0] is False
    with patch("builtins.open", side_effect=[open(big_f, "r"), OSError("wr fail")]):
        pass  # write error tested cleanly below
    with patch.object(eng.guard, "verify_can_modify", return_value=(False, "denied")):
        assert eng.write_file(str(big_f), "x = 2\n")[0] is False
        assert eng.patch_file(str(big_f), "x", "y")[0] is False

    assert eng.patch_file(str(tmp_path / "missing_p.py"), "a", "b")[0] is False
    assert eng.patch_file(str(big_f), "not_present", "y")[0] is False
    assert eng.patch_file(str(big_f), "x = 1", "def broken(:", replace_all=True)[0] is False

    # resolve_op_path
    assert eng._resolve_op_path("", None) == ""
    assert eng._resolve_op_path("   ", None) == ""
    assert eng._resolve_op_path("sub/a.py", str(tmp_path)) == os.path.normpath(
        os.path.abspath(os.path.join(str(tmp_path), "sub/a.py"))
    )

    # apply_multi_patch: empty, missing paths, update/add/delete/move error + commit + rollback
    assert eng.apply_multi_patch("")[0] is False
    assert eng.apply_multi_patch("<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE")[0] is False
    assert (
        eng.apply_multi_patch(
            "*** Update File: nope.py ***\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE", workspace_root=str(tmp_path)
        )[0]
        is False
    )

    p_good = tmp_path / "p_good.py"
    p_good.write_text("x = 1\r\ny = 2\r\n", encoding="utf-8")
    eng.read_file(str(p_good))
    assert (
        eng.apply_multi_patch(
            f"*** Update File: p_good.py ***\n<<<<<<< SEARCH\nmissing\n=======\nz = 3\n>>>>>>> REPLACE",
            workspace_root=str(tmp_path),
        )[0]
        is False
    )
    assert (
        eng.apply_multi_patch(f"*** Update File: p_good.py ***\ndef broken(:", workspace_root=str(tmp_path))[0] is False
    )

    # ADD syntax error & valid ADD + UPDATE twice + MOVE + DELETE in one multi-patch
    assert eng.apply_multi_patch("*** Add File: bad.py ***\ndef broken(:", workspace_root=str(tmp_path))[0] is False
    assert eng.apply_multi_patch("*** Delete File: nope_del.py ***", workspace_root=str(tmp_path))[0] is False
    assert eng.apply_multi_patch("*** Move File: a.py ***", workspace_root=str(tmp_path))[0] is False
    with patch.object(
        file_patch_engine.V4APatchParser,
        "parse",
        return_value=[file_patch_engine.PatchOperation(action="MOVE", path="a.py", new_path=None)],
    ):
        assert eng.apply_multi_patch("dummy", workspace_root=str(tmp_path))[0] is False

    p_del = tmp_path / "p_del.py"
    p_del.write_text("d = 1\n", encoding="utf-8")
    p_mv = tmp_path / "p_mv.py"
    p_mv.write_text("m = 1\n", encoding="utf-8")
    eng.read_file(str(p_del))
    eng.read_file(str(p_mv))

    multi_ok = (
        "*** Update File: p_good.py ***\n"
        "<<<<<<< SEARCH\nx = 1\n=======\nx = 10\n>>>>>>> REPLACE\n"
        "<<<<<<< SEARCH\ny = 2\n=======\ny = 20\n>>>>>>> REPLACE\n"
        "*** Add File: p_new.py ***\n"
        "<<<<<<< CONTENT\nz = 30\n>>>>>>> CONTENT\n"
        "*** Move File: p_mv.py -> p_moved.py ***\n"
        "*** Delete File: p_del.py ***\n"
    )
    ok_m, _, summaries = eng.apply_multi_patch(multi_ok, workspace_root=str(tmp_path))
    assert ok_m is True and len(summaries) == 5
    assert (tmp_path / "p_moved.py").exists() and not p_del.exists()

    # Rollback on Phase 2 failure (chmod failure ignored, replace failure triggers rollback)
    eng.read_file(str(p_good))
    with monkeypatch.context() as mp:
        mp.setattr(file_patch_engine, "_replace_with_win32_backoff", MagicMock(side_effect=OSError("replace boom")))
        ok_rb, msg_rb, _ = eng.apply_multi_patch(
            "*** Update File: p_good.py ***\n<<<<<<< SEARCH\nx = 10\n=======\nx = 99\n>>>>>>> REPLACE\n"
            "*** Add File: p_rb_new.py ***\na = 1\n",
            workspace_root=str(tmp_path),
        )
    assert not ok_rb and "rolled back" in msg_rb


# ---------------------------------------------------------------------------
# terminal_process_engine.py
# ---------------------------------------------------------------------------


def test_terminal_process_engine_full(tmp_path, monkeypatch):
    # rewrite_sudo_command win32 & POSIX root & exception
    monkeypatch.setattr(sys, "platform", "win32")
    assert terminal_process_engine.rewrite_sudo_command("") == ""
    assert terminal_process_engine.rewrite_sudo_command("sudo -n ls") == "ls"

    monkeypatch.setattr(sys, "platform", "linux")
    with patch("os.geteuid", return_value=0, create=True):
        assert terminal_process_engine.rewrite_sudo_command("sudo apt update") == "apt update"
    with patch("os.geteuid", side_effect=OSError("no euid"), create=True):
        assert terminal_process_engine.rewrite_sudo_command("sudo ls") == "sudo ls"
    monkeypatch.undo()

    cp_path = str(tmp_path / "checkpoints.json")
    Path(cp_path).write_text("{bad json", encoding="utf-8")
    tpe = terminal_process_engine.TerminalProcessEngine(checkpoint_path=cp_path)
    tpe.register_notification_callback(lambda sid, msg: None)

    # Load valid checkpoint on init (alive PID retained; dead stale PID reaped & pruned)
    import os
    import time

    tpe._processes["old"] = terminal_process_engine.ProcessEntry("old", os.getpid(), "echo", str(tmp_path), time.time())
    tpe._save_checkpoints()
    tpe2 = terminal_process_engine.TerminalProcessEngine(checkpoint_path=cp_path)
    assert "old" in tpe2._processes

    # execute: disallowed workdir, security violation, Popen error
    with patch("monika.core.security.terminal_guard.assert_safe_read_path", side_effect=ValueError("bad cwd")):
        assert tpe.execute("echo hi")["exit_code"] == 126

    with (
        patch("monika.core.security.terminal_guard.assert_safe_read_path", return_value=str(tmp_path)),
        patch(
            "monika.core.security.terminal_guard.validate_command", side_effect=CommandSecurityViolationError("blocked")
        ),
    ):
        assert tpe.execute("rm -rf /", notify=True)["success"] is False

    with (
        patch("monika.core.security.terminal_guard.assert_safe_read_path", return_value=str(tmp_path)),
        patch("monika.core.security.terminal_guard.validate_command"),
        patch("subprocess.Popen", side_effect=OSError("spawn err")),
    ):
        assert tpe.execute("echo hi", notify="DONE")["success"] is False

    # Timeout promotion to background vs hard kill
    fake_proc_bg = MagicMock(pid=5001, stdin=MagicMock(), stdout=MagicMock(), stderr=None)
    fake_proc_bg.stdout.readline.return_value = ""
    fake_proc_bg.poll.return_value = None
    fake_proc_bg.wait = lambda timeout=None: (
        (_ for _ in ()).throw(subprocess.TimeoutExpired("cmd", 1)) if timeout is not None else 0
    )
    with (
        patch("monika.core.security.terminal_guard.assert_safe_read_path", return_value=str(tmp_path)),
        patch("monika.core.security.terminal_guard.validate_command"),
        patch("subprocess.Popen", return_value=fake_proc_bg),
        patch("threading.Thread.join"),
    ):
        res_bg = tpe.execute("sleep 10", timeout=1, workdir=str(tmp_path), notify=["pat"], promote_on_timeout=True)
    assert res_bg["status"] == "promoted_to_background"

    fake_proc_kill = MagicMock(pid=5002, stdin=MagicMock(), stdout=MagicMock(), stderr=None)
    fake_proc_kill.stdout.readline.return_value = ""
    fake_proc_kill.poll.return_value = None
    kill_wait_calls = {"n": 0}

    def _kill_wait(timeout=None):
        if timeout is not None and kill_wait_calls["n"] == 0:
            kill_wait_calls["n"] += 1
            raise subprocess.TimeoutExpired("cmd", 1)
        return 0

    fake_proc_kill.wait = _kill_wait
    with (
        patch("monika.core.security.terminal_guard.assert_safe_read_path", return_value=str(tmp_path)),
        patch("monika.core.security.terminal_guard.validate_command"),
        patch("subprocess.Popen", return_value=fake_proc_kill),
        patch("threading.Thread.join"),
        patch("os.getpgid", return_value=99999, create=True),
        patch("os.killpg", create=True),
    ):
        res_to = tpe.execute("sleep 10", timeout=1, workdir=str(tmp_path), promote_on_timeout=False)
    assert res_to["status"] == "timed_out"

    # _reader_worker: stdout None, pattern match, PTY query reply, ring buffer cap, callback exception
    tpe._reader_worker("none", SimpleNamespace(stdout=None))
    sid_rw = "rw_1"
    tpe._processes[sid_rw] = terminal_process_engine.ProcessEntry(
        sid_rw, os.getpid(), "cmd", str(tmp_path), time.time(), notify_patterns=["MATCH", "[invalid_regex"]
    )
    tpe.register_notification_callback(lambda s, m: (_ for _ in ()).throw(RuntimeError("cb err")))
    fake_stdin = MagicMock(closed=False)
    fake_stdout = MagicMock(closed=False)
    fake_stdout.readline.side_effect = ["\x1b[6n\n", "MATCH " + ("A" * 50000) + "\n", ""]
    rw_proc = SimpleNamespace(stdin=fake_stdin, stdout=fake_stdout, stderr=None, wait=MagicMock(), returncode=0)
    tpe._reader_worker(sid_rw, rw_proc)
    assert len(tpe._processes[sid_rw].output_buffer) <= terminal_process_engine.MAX_OUTPUT_CHARS

    # poll_process, read_log, handoff_process, kill_process (win32 & non-win32 & missing & exception)
    assert tpe.poll_process("missing")["success"] is False
    assert tpe.poll_process(sid_rw)["success"] is True
    assert tpe.read_log("missing")["success"] is False
    assert tpe.read_log(sid_rw)["success"] is True
    assert tpe.handoff_process("missing", "a2")["success"] is False
    assert tpe.handoff_process(sid_rw, "a2")["success"] is True
    assert tpe.kill_process("missing")["success"] is False

    tpe._processes["k_win"] = terminal_process_engine.ProcessEntry("k_win", 777, "cmd", str(tmp_path), 1.0)
    tpe._subprocesses["k_win"] = MagicMock(pid=777, stdin=MagicMock(closed=False), stdout=None, stderr=None)
    with patch("subprocess.run"), patch("os.getpgid", return_value=99999, create=True), patch("os.killpg", create=True):
        assert tpe.kill_process("k_win")["success"] is True

    monkeypatch.setattr(sys, "platform", "linux")
    tpe._processes["k_lin"] = terminal_process_engine.ProcessEntry("k_lin", 888, "cmd", str(tmp_path), 1.0)
    lin_proc = MagicMock(pid=888, stdin=None, stdout=None, stderr=None)
    lin_proc.wait.side_effect = [subprocess.TimeoutExpired("c", 3), None]
    tpe._subprocesses["k_lin"] = lin_proc
    with patch("os.getpgid", return_value=99999, create=True), patch("os.killpg", create=True):
        assert tpe.kill_process("k_lin")["success"] is True
    monkeypatch.undo()

    # Module-level singleton & wrapper
    with monkeypatch.context() as mp, patch.object(tpe, "execute", return_value={"ok": 1}):
        mp.setattr(terminal_process_engine, "_DEFAULT_ENGINE", tpe)
        assert terminal_process_engine.run_terminal_command("echo hi") == {"ok": 1}


@pytest.mark.asyncio
async def test_batch3b_remaining_branches(tmp_path, monkeypatch):
    # executor.py remaining branches
    with patch.dict(sys.modules, {"monika.application.analysis.tools.handlers": None}):
        ex_no_h = executor_mod.ToolExecutor(session=None, settings={})
    ex_no_h._tool_tool_direct_only = lambda a: a
    assert ex_no_h._normalize_tool_name("tool_direct_only") == "tool_direct_only"
    assert ex_no_h._normalize_tool_name("tool_totally_unknown_x") == "tool_totally_unknown_x"
    with patch.object(ex_no_h, "execute", AsyncMock(return_value="dyn_ok")):
        assert await ex_no_h._tool_dyn_fn(a=1) == "dyn_ok"

    ex_s = executor_mod.ToolExecutor(session=SimpleNamespace(rollback=AsyncMock()), settings={})
    fake_store_empty = SimpleNamespace(
        get_system_config_value=AsyncMock(
            side_effect=[None, json.dumps({"timestamp": "2020-01-01T00:00:00Z", "result": {"v": 1}})]
        ),
        cleanup_stale_tool_caches=AsyncMock(return_value=0),
    )
    with (
        monkeypatch.context() as mp,
        patch("monika.domain.market.feed_validators.is_intraday_cache_expired", return_value=True),
    ):
        mp.setattr(executor_mod, "_get_tool_submission_store", lambda: fake_store_empty)
        assert await ex_s._get_cached_tool_result("get_vix", {}) is None
        assert await ex_s._get_cached_tool_result("get_vix", {}) is None
        await ex_s._cleanup_stale_caches()

    # _executor_dispatch.py remaining branches
    ex_d = executor_mod.ToolExecutor(session=None, settings={}, registry=None)
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry.get_tool",
        return_value=SimpleNamespace(get_anthropic_schema=lambda: {"name": "uni_t"}),
    ):
        assert _executor_dispatch.resolve_executor_tool_schema(ex_d, "uni_t")["name"] == "uni_t"
    with patch("monika.application.analysis.tools.unified_registry.unified_tool_registry.get_tool", return_value=None):
        assert _executor_dispatch.resolve_executor_tool_schema(ex_d, "completely_missing_xyz") is None

    fake_reg = MagicMock()
    fake_reg.resolve_name.return_value = "x"
    fake_reg.get.return_value = None
    ex_d.registry = fake_reg
    assert _executor_dispatch.resolve_executor_tool_schema(ex_d, "completely_missing_xyz") is None
    fake_reg.get.return_value = SimpleNamespace(to_anthropic_schema=lambda: "not_dict", parameters="not_dict")
    assert _executor_dispatch.resolve_executor_tool_schema(ex_d, "completely_missing_xyz") is None

    # submit_asset_analysis entry_condition non-dict & adopted_bracket; handler session passed in dict; unified plain text; reg=None unknown tool
    res_ec = await _executor_dispatch.execute_tool_dispatch(
        ex_d, "submit_asset_analysis", {"decision": "buy", "entry_condition": "not_dict"}
    )
    assert res_ec["status"] == "blocked"

    with patch.object(ex_d.position_handlers, "get_open_positions", AsyncMock(return_value=[])):
        await _executor_dispatch.execute_tool_dispatch(ex_d, "get_open_positions", {"session": None})

    fake_u_entry = SimpleNamespace(name="plain_u")
    with (
        patch(
            "monika.application.analysis.tools.unified_registry.unified_tool_registry.get_tool",
            return_value=fake_u_entry,
        ),
        patch(
            "monika.application.analysis.tools.unified_registry.unified_tool_registry.execute_tool",
            AsyncMock(return_value="not json"),
        ),
    ):
        assert await _executor_dispatch.execute_tool_dispatch(ex_d, "plain_u", {}) == "not json"

    ex_d.registry = None
    assert (await _executor_dispatch.execute_tool_dispatch(ex_d, "unknown_no_reg", {}))[
        "error_type"
    ] == "UnknownToolError"

    # reg_handler with 2-arg sync & async .handler, non-dict tool_input, cache lookup None & error, deleted _session_lock, reentrant _owner_task
    def _kw_sync(a=1, b=2):
        return {"a": a, "b": b}

    async def _kw_async(a=1, b=2):
        return {"a": a, "b": b}

    reg2 = MagicMock()
    reg2.get.side_effect = [None, SimpleNamespace(handler=_kw_sync), SimpleNamespace(handler=_kw_async)]
    ex_d.registry = reg2
    with patch("monika.application.analysis.tools.unified_registry.unified_tool_registry.get_tool", return_value=None):
        assert (await _executor_dispatch.execute_tool_dispatch(ex_d, "missing_with_reg", {}))[
            "error_type"
        ] == "UnknownToolError"
        assert await _executor_dispatch.execute_tool_dispatch(ex_d, "kw_s", {"a": 3}) == {"a": 3, "b": 2}
        assert await _executor_dispatch.execute_tool_dispatch(ex_d, "kw_a", {"a": 4}) == {"a": 4, "b": 2}

    # non-dict tool_input + session_lock deleted when session is None
    ex_nondict = executor_mod.ToolExecutor(session=None, settings={})
    delattr(ex_nondict, "_session_lock")
    ex_nondict._tool_nd_t = AsyncMock(return_value="nd_ok")
    assert await _executor_dispatch.execute_tool_dispatch(ex_nondict, "nd_t", "raw_non_dict") == "nd_ok"

    del ex_d._session_lock
    sess_nolock = SimpleNamespace(rollback=AsyncMock())
    ex_lock = executor_mod.ToolExecutor(session=sess_nolock, settings={})
    delattr(ex_lock, "_session_lock")
    delattr(sess_nolock, "_session_lock")

    with (
        monkeypatch.context() as mp,
        patch.object(
            ex_lock.macro_handlers,
            "get_treasury_yields",
            AsyncMock(return_value={"yields_by_tenor": {"10Y": []}}),
        ),
    ):
        mp.setattr(ex_lock, "_get_cached_tool_result", AsyncMock(side_effect=[None, RuntimeError("cache fail")]))
        mp.setattr(ex_lock, "_save_tool_cache", AsyncMock(side_effect=RuntimeError("save fail")))
        mp.setattr(
            executor_mod,
            "_get_tool_submission_runtime",
            lambda: SimpleNamespace(condense_tool_observation=AsyncMock(return_value="{bad_json")),
        )
        ex_lock.deduplicator = None
        res_c1 = await _executor_dispatch.execute_tool_dispatch(ex_lock, "get_treasury_yields", {"x": 1})
        assert res_c1 == "{bad_json"
        res_c2 = await _executor_dispatch.execute_tool_dispatch(ex_lock, "get_treasury_yields", {"x": 2})
        assert res_c2 == "{bad_json"

    # Reentrant lock (_owner_task == current_task), CancelledError/concurrency/fail with session=None, write-then-readback, post-process exception
    ex_re = executor_mod.ToolExecutor(session=SimpleNamespace(rollback=AsyncMock()), settings={})
    ex_re._session_lock._owner_task = asyncio.current_task()
    with patch.object(ex_re.position_handlers, "get_open_positions", AsyncMock(return_value=[])):
        await _executor_dispatch.execute_tool_dispatch(ex_re, "get_open_positions", {})
    ex_re._session_lock._owner_task = None

    ex_nos = executor_mod.ToolExecutor(session=None, settings={})
    ex_nos._tool_cancel_t = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await _executor_dispatch.execute_tool_dispatch(ex_nos, "cancel_t", {})

    ex_nos._tool_conc_t = AsyncMock(side_effect=RuntimeError("database is locked"))
    with patch("asyncio.sleep", AsyncMock()):
        err_conc = await _executor_dispatch.execute_tool_dispatch(ex_nos, "conc_t", {})
        assert "database is locked" in err_conc["error"]

    ex_nos._tool_modify_position = AsyncMock(side_effect=[{"status": "executed"}, {"status": "ignored"}])
    with monkeypatch.context() as mp:
        mp.setattr(ex_nos, "_tool_get_open_positions", AsyncMock(return_value=[{"id": 1}]))
        rb_res = await _executor_dispatch.execute_tool_dispatch(ex_nos, "modify_position", {})
        assert rb_res["_readback_verified"] is True
        rb_ign = await _executor_dispatch.execute_tool_dispatch(ex_nos, "modify_position", {})
        assert "_readback_verified" not in rb_ign

    ex_nos.deduplicator = None
    ex_nos.settings = None  # triggers AttributeError at settings.get(...) -> post_err block
    ex_nos._tool_post_err_t = AsyncMock(return_value={"ok": 1})
    assert await _executor_dispatch.execute_tool_dispatch(ex_nos, "post_err_t", {}) == {"ok": 1}

    # file_patch_engine.py & _file_patch_applier.py remaining branches
    assert file_patch_engine._fuzzy_find_block("hello\nworld", "hello")[0] == (0, 5)
    assert file_patch_engine.FuzzyMatcher.find_match("abc", "")[1] == "empty_target"
    assert _file_patch_applier.match_block_anchor(["w", "a", "b", "c"], ["a", "x", "z"]) is None
    assert _file_patch_applier.match_context_aware(["abxyz", "abcde"], ["abzzz"], threshold=0.99) is None
    assert _file_patch_applier.SyntaxLinter.lint_content("plain.txt", "hello") is None

    eng = file_patch_engine.FilePatchEngine()
    eng.guard.record_read(str(tmp_path / "no_such_file.py"))
    small_p = tmp_path / "small.py"
    small_p.write_text("x=1\n", encoding="utf-8")
    with patch.object(file_patch_engine, "check_file_observation", return_value=(False, "not observed")):
        assert eng.guard.verify_can_modify(str(small_p))[0] is False

    eng.guard.record_read(str(small_p))
    eng.guard._read_records[os.path.normcase(os.path.abspath(str(small_p)))].mtime -= 10.0
    assert eng.guard.verify_can_modify(str(small_p)) == (True, None)

    assert eng.write_file(str(small_p), "x=2", allow_overwrite=False)[0] is True
    with patch("builtins.open", side_effect=OSError("cant count")):
        assert eng.write_file(str(small_p), "x=3", allow_overwrite=False)[0] is False
    assert eng.write_file(str(small_p), "def broken(:\n", allow_overwrite=True)[0] is False
    with patch("builtins.open", side_effect=[open(small_p, "r", encoding="utf-8"), OSError("wr fail")]):
        assert eng.write_file(str(small_p), "x=4\n", allow_overwrite=False)[0] is False

    eng.read_file(str(small_p))
    with patch("builtins.open", side_effect=[open(small_p, "r", encoding="utf-8"), OSError("patch wr fail")]):
        assert eng.patch_file(str(small_p), "x=2", "x=9")[0] is False

    # apply_multi_patch: verify_can_modify False for UPDATE/ADD/DELETE/MOVE src & dst, open read error, nonexistent MOVE src, duplicate touched path, chmod OSError, tmp removed rollback, missing del_path, rollback write OSError
    unread_p = tmp_path / "unread.py"
    unread_p.write_text("x=1\n", encoding="utf-8")
    assert eng.apply_multi_patch(f"*** Update File: {unread_p} ***\nx=2", workspace_root=str(tmp_path))[0] is False
    assert eng.apply_multi_patch(f"*** Add File: {unread_p} ***\nx=2", workspace_root=str(tmp_path))[0] is False
    assert eng.apply_multi_patch(f"*** Delete File: {unread_p} ***", workspace_root=str(tmp_path))[0] is False
    assert eng.apply_multi_patch(f"*** Move File: {unread_p} -> dst.py ***", workspace_root=str(tmp_path))[0] is False

    eng.read_file(str(small_p))
    assert (
        eng.apply_multi_patch(f"*** Move File: {small_p} -> {unread_p} ***", workspace_root=str(tmp_path))[0] is False
    )
    with patch.object(eng.guard, "verify_can_modify", return_value=(True, None)):
        assert (
            eng.apply_multi_patch(
                f"*** Move File: {tmp_path / 'ghost.py'} -> dst.py ***", workspace_root=str(tmp_path)
            )[0]
            is False
        )
        with patch("builtins.open", side_effect=OSError("rd fail")):
            assert (
                eng.apply_multi_patch(f"*** Update File: {small_p} ***\nx=2", workspace_root=str(tmp_path))[0] is False
            )

    # ADD missing path & unknown op action in apply_multi_patch
    with patch.object(
        file_patch_engine.V4APatchParser,
        "parse",
        return_value=[_file_patch_applier.PatchOperation(action="ADD", path="")],
    ):
        assert eng.apply_multi_patch("ignored", workspace_root=str(tmp_path))[0] is False
    with patch.object(
        file_patch_engine.V4APatchParser,
        "parse",
        return_value=[_file_patch_applier.PatchOperation(action="NOOP", path="x")],
    ):
        assert eng.apply_multi_patch("ignored", dry_run=True, workspace_root=str(tmp_path))[0] is True

    # Duplicate touched path (UPDATE + MOVE same src) + missing del_path at phase 2 + chmod error
    p_dup = tmp_path / "dup.py"
    p_dup.write_text("a=1\n", encoding="utf-8")
    p_dst = tmp_path / "dup_moved.py"
    p_del = tmp_path / "del_race.py"
    p_del.write_text("d=1\n", encoding="utf-8")
    eng.read_file(str(p_dup))
    eng.read_file(str(p_del))
    with patch.object(os, "chmod", side_effect=OSError("no chmod")):
        patch_dup = (
            f"*** Update File: {p_dup} ***\na=2\n*** Move File: {p_dup} -> {p_dst} ***\n*** Delete File: {p_del} ***"
        )
        real_replace = os.replace

        def _replace_unlink_del(src, dst):
            real_replace(src, dst)
            if (
                os.path.normcase(os.path.abspath(str(src))) == os.path.normcase(os.path.abspath(str(p_dup)))
                and p_del.exists()
            ):
                p_del.unlink()

        with patch("os.replace", side_effect=_replace_unlink_del):
            assert eng.apply_multi_patch(patch_dup, workspace_root=str(tmp_path))[0] is True

    # Rollback: (1) tmp_name missing (434->436) + rollback write OSError (463-464), (2) ADD file created before failure so orig_data is None (458)
    p_new = tmp_path / "new_rb.py"
    p_new.write_text("y=1\n", encoding="utf-8")
    eng.read_file(str(p_new))
    real_open = open
    real_exists2 = os.path.exists

    def _exists_no_tmp(p):
        if ".patch_" in str(p):
            return False
        return real_exists2(p)

    def _open_rb_fail(p, mode="r", *args, **kwargs):
        if mode == "wb":
            raise OSError("rb wr err")
        return real_open(p, mode, *args, **kwargs)

    with (
        patch("os.fsync", side_effect=RuntimeError("fsync fail")),
        patch("os.path.exists", side_effect=_exists_no_tmp),
        patch("builtins.open", side_effect=_open_rb_fail),
    ):
        assert eng.apply_multi_patch(f"*** Update File: {p_new} ***\ny=2", workspace_root=str(tmp_path))[0] is False

    added_rb = tmp_path / "added_rb.py"
    real_backoff = file_patch_engine._replace_with_win32_backoff
    backoff_calls = {"n": 0}

    def _backoff_once(src, dst):
        backoff_calls["n"] += 1
        if backoff_calls["n"] == 1:
            return real_backoff(src, dst)
        raise RuntimeError("rep2 fail")

    with monkeypatch.context() as mp:
        mp.setattr(file_patch_engine, "_replace_with_win32_backoff", _backoff_once)
        assert (
            eng.apply_multi_patch(
                f"*** Add File: {added_rb} ***\nz=1\n*** Update File: {p_new} ***\ny=2",
                workspace_root=str(tmp_path),
            )[0]
            is False
        )

    # terminal_process_engine.py remaining branches
    tpe2 = terminal_process_engine.TerminalProcessEngine(checkpoint_path=str(tmp_path / "tpe2.json"))
    with patch.object(sys, "platform", "linux"), patch.object(os, "geteuid", lambda: 1000, create=True):
        assert terminal_process_engine.rewrite_sudo_command("sudo ls") == "sudo ls"

    # timeout > FOREGROUND_MAX_TIMEOUT auto-demotion (with & without notify patterns)
    bg_proc = MagicMock(pid=555, stdin=None, stdout=None, stderr=None)
    with (
        patch("monika.core.security.terminal_guard.assert_safe_read_path", return_value=str(tmp_path)),
        patch("monika.core.security.terminal_guard.validate_command"),
        patch("subprocess.Popen", return_value=bg_proc),
    ):
        dem = tpe2.execute("sleep 10", background=False, timeout=900, workdir=str(tmp_path))
        assert dem["auto_demoted"] is True
        dem2 = tpe2.execute("sleep 10", background=False, timeout=900, workdir=str(tmp_path), notify=["DONE"])
        assert dem2["auto_demoted"] is True

    # promote_on_timeout=True when entry removed and proc.poll() != None; promote_on_timeout=False when entry removed and kill fails
    to_proc = MagicMock(pid=556, stdin=None, stdout=None, stderr=None, returncode=1)
    to_proc.wait.side_effect = subprocess.TimeoutExpired("cmd", 1)
    to_proc.poll.return_value = 0
    to_proc.kill.side_effect = OSError("kill fail")
    empty_procs = MagicMock()
    empty_procs.get.return_value = None
    with (
        patch("monika.core.security.terminal_guard.assert_safe_read_path", return_value=str(tmp_path)),
        patch("monika.core.security.terminal_guard.validate_command"),
        patch("subprocess.Popen", return_value=to_proc),
        patch("os.getpgid", return_value=99999, create=True),
        patch("os.killpg", create=True),
        monkeypatch.context() as mp,
    ):
        mp.setattr(tpe2, "_processes", empty_procs)
        assert tpe2.execute("x", timeout=1, workdir=str(tmp_path), promote_on_timeout=True)["output_tail"] == ""
        assert tpe2.execute("x", timeout=1, workdir=str(tmp_path), promote_on_timeout=False)["output"] == ""

    # _reader_worker: entry=None, __FINISHED__ pattern, stdin.write error, stream.close error, huge buffer cap, entry deleted mid-loop
    bad_stream = MagicMock(closed=False)
    bad_stream.close.side_effect = OSError("close err")
    bad_stdout = MagicMock(closed=False)
    bad_stdout.close.side_effect = OSError("close err")
    bad_stdout.readline.side_effect = ["\x1b[6n\n", "A" * 200000 + "\n", ""]
    rw_p2 = SimpleNamespace(stdin=bad_stream, stdout=bad_stdout, stderr=None, wait=MagicMock(), returncode=0)
    rw_p2.stdin.write.side_effect = OSError("stdin err")
    tpe2._processes["rw_none"] = terminal_process_engine.ProcessEntry(
        "rw_none", 1, "c", str(tmp_path), 1.0, notify_patterns=[r"__FINISHED__"]
    )
    tpe2._reader_worker("missing_rw", rw_p2)
    tpe2._reader_worker("rw_none", rw_p2)
    # Delete entry right inside readline so `if not entry: break` hits at line 380
    bad_stdout2 = MagicMock(closed=False)

    def _rl():
        tpe2._processes.pop("rw_none", None)
        return "line\n"

    bad_stdout2.readline.side_effect = _rl
    tpe2._processes["rw_none"] = terminal_process_engine.ProcessEntry("rw_none", 1, "c", str(tmp_path), 1.0)
    tpe2._reader_worker(
        "rw_none", SimpleNamespace(stdin=None, stdout=bad_stdout2, stderr=None, wait=MagicMock(), returncode=0)
    )

    # _trigger_notification cap >= 3
    tpe2._processes["n_cap"] = terminal_process_engine.ProcessEntry(
        "n_cap", 1, "c", str(tmp_path), 1.0, notifications_fired=3
    )
    tpe2._trigger_notification("n_cap", "ignored")

    # kill_process: stream.close error, proc.wait(timeout=1) error, outer exception, and get_terminal_engine singleton init
    tpe2._processes["k_err"] = terminal_process_engine.ProcessEntry("k_err", 999, "c", str(tmp_path), 1.0)
    k_proc = MagicMock(pid=999, stdin=bad_stream, stdout=None, stderr=None)
    k_proc.wait.side_effect = OSError("wait err")
    tpe2._subprocesses["k_err"] = k_proc
    with (
        monkeypatch.context() as mp_win,
        patch("subprocess.run"),
        patch("os.getpgid", return_value=99999, create=True),
        patch("os.killpg", create=True),
    ):
        mp_win.setattr(sys, "platform", "win32")
        assert tpe2.kill_process("k_err")["success"] is True

    tpe2._processes["k_boom"] = terminal_process_engine.ProcessEntry("k_boom", 998, "c", str(tmp_path), 1.0)
    tpe2._subprocesses["k_boom"] = MagicMock(pid=998, stdin=None, stdout=None, stderr=None)
    with (
        monkeypatch.context() as mp_win,
        patch("subprocess.run", side_effect=RuntimeError("tk fail")),
        patch("os.getpgid", return_value=99999, create=True),
        patch("os.killpg", create=True),
    ):
        mp_win.setattr(sys, "platform", "win32")
        assert tpe2.kill_process("k_boom")["success"] is False

    with monkeypatch.context() as mp, patch.object(terminal_process_engine, "TerminalProcessEngine", return_value=tpe2):
        mp.setattr(terminal_process_engine, "_DEFAULT_ENGINE", None)
        assert terminal_process_engine.get_terminal_engine() is tpe2
