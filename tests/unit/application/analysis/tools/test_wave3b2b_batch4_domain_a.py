"""Wave 3B-2b Batch 4A: 100% statement + branch coverage for domain web/browser/code/cua/cron/delegate tools."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.tools.domain import (
    browser_session_tools,
    browser_tool,
    clarify_tool,
    code_execution_tool,
    code_search_tool,
    computer_use_tool,
    cron_tool,
    delegate_tool,
    web_tools,
)
from monika.domain.risk.approval_hub import ApprovalStatus


# ---------------------------------------------------------------------------
# browser_session_tools.py & browser_tool.py & web_tools.py & clarify_tool.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_browser_session_web_and_clarify(tmp_path, monkeypatch):
    # browser_session_tools
    snap = SimpleNamespace(
        url="https://example.com",
        status_code=200,
        interactive_elements_count=3,
        to_dict=lambda: {"url": "https://example.com"},
    )
    ctrl = SimpleNamespace(
        navigate=AsyncMock(return_value=snap),
        click=AsyncMock(return_value=False),
        type_text=AsyncMock(return_value=True),
        get_snapshot=AsyncMock(side_effect=[None, snap]),
        close_session=AsyncMock(return_value=True),
    )
    port = SimpleNamespace(
        get_browser_controller=lambda: ctrl, is_browser_session_error=lambda e: isinstance(e, ValueError)
    )
    with patch.object(browser_session_tools, "resolve_port", return_value=port):
        r_nav = json.loads(
            await browser_session_tools.handle_browser_session_navigate(
                browser_session_tools.BrowserSessionNavigateInput(session_id="s1", url="https://example.com")
            )
        )
        assert r_nav["status"] == "ok"

        ctrl.navigate.side_effect = ValueError("blocked")
        r_blk = json.loads(
            await browser_session_tools.handle_browser_session_navigate(
                browser_session_tools.BrowserSessionNavigateInput(session_id="s1", url="http://127.0.0.1")
            )
        )
        assert r_blk["status"] == "blocked"

        ctrl.navigate.side_effect = RuntimeError("unexpected")
        with pytest.raises(RuntimeError):
            await browser_session_tools.handle_browser_session_navigate(
                browser_session_tools.BrowserSessionNavigateInput(session_id="s1", url="https://x.com")
            )

        assert (
            json.loads(
                await browser_session_tools.handle_browser_session_click(
                    browser_session_tools.BrowserSessionClickInput(session_id="s1", target="btn")
                )
            )["status"]
            == "failed"
        )
        assert (
            json.loads(
                await browser_session_tools.handle_browser_session_type(
                    browser_session_tools.BrowserSessionTypeInput(session_id="s1", target_name="in", text="hi")
                )
            )["status"]
            == "ok"
        )
        assert (
            json.loads(
                await browser_session_tools.handle_browser_session_snapshot(
                    browser_session_tools.BrowserSessionSnapshotInput(session_id="s1")
                )
            )["status"]
            == "error"
        )
        assert (
            json.loads(
                await browser_session_tools.handle_browser_session_snapshot(
                    browser_session_tools.BrowserSessionSnapshotInput(session_id="s1")
                )
            )["status"]
            == "ok"
        )
        assert (
            json.loads(
                await browser_session_tools.handle_browser_session_close(
                    browser_session_tools.BrowserSessionCloseInput(session_id="s1")
                )
            )["status"]
            == "ok"
        )

    # browser_tool: BrowserSessionManager + async handle_browser_tool
    fake_page = SimpleNamespace(
        url="https://example.com",
        title=lambda: "Title",
    )
    fake_async_title_page = SimpleNamespace(
        url="https://x.com",
        title=AsyncMock(return_value="Async Title"),
    )
    fake_controller = SimpleNamespace(
        get_or_open_page=AsyncMock(return_value=fake_page),
        extract=AsyncMock(side_effect=["elem text", "full text", ""]),
        click=AsyncMock(),
        type_text=AsyncMock(),
        screenshot=AsyncMock(side_effect=lambda sid, path: path),
        close_session=AsyncMock(),
    )
    fake_port_b = SimpleNamespace(get_browser_controller=MagicMock(return_value=fake_controller))
    with patch.object(browser_tool, "resolve_port", return_value=fake_port_b):
        assert browser_tool.BrowserSessionManager.get_controller() is fake_controller
        res_close = await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="close"))
        assert res_close["status"] == "success"
        fake_controller.close_session.assert_awaited_once_with(browser_tool.BrowserSessionManager.session_id)

        fake_controller.close_session.side_effect = OSError("close err")
        await browser_tool.BrowserSessionManager.aclose()
        fake_controller.close_session.side_effect = None

        # open missing url / ssrf / page=None / page without title / async title / sync title
        assert (await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="open")))[
            "status"
        ] == "error"
        with patch.object(browser_tool, "async_validate_request_url", new=AsyncMock(side_effect=ValueError("ssrf"))):
            assert (
                "SSRFProtectionViolation"
                in (
                    await browser_tool.handle_browser_tool(
                        browser_tool.BrowserActionInput(action="open", url="http://127.0.0.1")
                    )
                )["error"]
            )
        with patch.object(
            browser_tool, "async_validate_request_url", new=AsyncMock(return_value="https://example.com")
        ):
            fake_controller.get_or_open_page.return_value = None
            assert (
                await browser_tool.handle_browser_tool(
                    browser_tool.BrowserActionInput(action="open", url="https://example.com")
                )
            )["status"] == "error"

            fake_controller.get_or_open_page.return_value = SimpleNamespace(url="https://no-title.com")
            res_no_title = await browser_tool.handle_browser_tool(
                browser_tool.BrowserActionInput(action="open", url="https://no-title.com")
            )
            assert res_no_title["status"] == "success"
            assert res_no_title["title"] == ""

            fake_controller.get_or_open_page.return_value = fake_async_title_page
            res_async_t = await browser_tool.handle_browser_tool(
                browser_tool.BrowserActionInput(action="open", url="https://x.com")
            )
            assert res_async_t["title"] == "Async Title"

            fake_controller.get_or_open_page.return_value = fake_page
            res_sync_t = await browser_tool.handle_browser_tool(
                browser_tool.BrowserActionInput(action="open", url="https://example.com")
            )
            assert res_sync_t["title"] == "Title"

        # extract
        assert (
            await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="extract", selector="#id"))
        )["content"] == "elem text"
        assert (await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="extract")))[
            "content"
        ] == "full text"
        assert (await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="extract")))[
            "content"
        ] == ""

        # click & type validation + ok
        assert (await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="click")))[
            "status"
        ] == "error"
        assert (await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="click", selector="#b")))[
            "status"
        ] == "success"
        assert (await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="type")))[
            "status"
        ] == "error"
        assert (
            await browser_tool.handle_browser_tool(
                browser_tool.BrowserActionInput(action="type", selector="#in", text="hi")
            )
        )["status"] == "success"

        # screenshot -> use tmp_path via monkeypatch Path
        with patch.object(browser_tool, "Path", return_value=tmp_path):
            res_shot = await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="screenshot"))
            assert res_shot["status"] == "success"

        # bogus action
        assert (await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="bogus")))[
            "status"
        ] == "error"

        # exception path
        fake_controller.click.side_effect = RuntimeError("browser crash")
        assert (
            "browser crash"
            in (await browser_tool.handle_browser_tool(browser_tool.BrowserActionInput(action="click", selector="#x")))[
                "error"
            ]
        )

    # web_tools: proxies + success + failure branch
    fake_rt = SimpleNamespace(
        web_search=AsyncMock(return_value=[{"title": "t"}]),
        web_read_url=AsyncMock(
            side_effect=[
                {"success": False, "error": "404"},
                {"success": True, "title": "Page", "content": "Hello world"},
            ]
        ),
    )
    with patch.object(web_tools, "resolve_port", return_value=fake_rt):
        ws = await web_tools.handle_web_search(web_tools.WebSearchInput(query="gold"))
        assert "title" in ws
        wf = await web_tools.handle_web_fetch(web_tools.WebFetchInput(url="https://example.com"))
        assert "Failed to fetch" in wf
        wf_ok = await web_tools.handle_web_fetch(web_tools.WebFetchInput(url="https://example.com"))
        assert "Page" in wf_ok

    # clarify_tool: default_choice with & without (recommended)
    with patch(
        "monika.application.analysis.tools.handlers.interactive_question.handle_ask_question",
        AsyncMock(return_value={"answer": "Yes"}),
    ):
        out_c = json.loads(
            await clarify_tool.handle_clarify_with_user(
                clarify_tool.ClarifyInput(question="Proceed?", options=["(Recommended) Yes"], default_choice="Yes")
            )
        )
        assert out_c["status"] == "awaiting_user_response"
        out_c2 = json.loads(
            await clarify_tool.handle_clarify_with_user(
                clarify_tool.ClarifyInput(question="Proceed?", options=["Yes", "No"], default_choice="Yes")
            )
        )
        assert out_c2["status"] == "awaiting_user_response"


# ---------------------------------------------------------------------------
# code_execution_tool.py & code_search_tool.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_code_execution_and_search_tools(tmp_path, monkeypatch):
    # code_execution_tool: shutdown_all_kernels with exceptions, get_or_create_session_kernel, reset with empty code, save/list/run_saved_script
    bad_k = SimpleNamespace(terminate=MagicMock(side_effect=RuntimeError("k")))
    bad_r = SimpleNamespace(stop=MagicMock(side_effect=RuntimeError("r")))
    code_execution_tool._ACTIVE_KERNELS["s_err"] = bad_k
    code_execution_tool._ACTIVE_RPC_SERVERS["s_err"] = bad_r
    code_execution_tool.shutdown_all_kernels()

    fake_rpc = SimpleNamespace(start=MagicMock())
    fake_kern = SimpleNamespace(
        _is_alive=True,
        proc=SimpleNamespace(poll=lambda: None),
        reset=MagicMock(return_value=("[reset]", True)),
        execute=MagicMock(return_value=("ok", True)),
        terminate=MagicMock(),
    )
    with (
        patch.object(code_execution_tool, "CodeExecutionRpcServer", return_value=fake_rpc),
        patch.object(code_execution_tool, "PersistentSessionKernel", return_value=fake_kern),
    ):
        k1 = code_execution_tool.get_or_create_session_kernel("s_new")
        assert k1 is fake_kern
        k2 = code_execution_tool.get_or_create_session_kernel("s_new")
        assert k2 is fake_kern
        k1.proc = None
        k3 = code_execution_tool.get_or_create_session_kernel("s_new")
        assert k3 is fake_kern

    with patch.object(code_execution_tool, "get_or_create_session_kernel", return_value=fake_kern):
        assert (
            await code_execution_tool.handle_execute_code(code_execution_tool.ExecuteCodeInput(code="   ", reset=True))
            == "[reset]"
        )
        assert "[SUCCESS]" in await code_execution_tool.handle_execute_code(
            code_execution_tool.ExecuteCodeInput(code="x=1", reset=True)
        )
        assert "[SUCCESS]" in await code_execution_tool.handle_execute_code(
            code_execution_tool.ExecuteCodeInput(code="x=1", reset=False)
        )

    code_execution_tool.shutdown_all_kernels()

    # _resolve_safe_script_path traversal & save/list/run with tmp_path _SCRIPTS_DIR
    with monkeypatch.context() as mp:
        mp.setattr(code_execution_tool, "_SCRIPTS_DIR", tmp_path)
        assert code_execution_tool._resolve_safe_script_path("my script").name == "my_script.py"
        with pytest.raises(ValueError):
            code_execution_tool._resolve_safe_script_path("../escape.py")
        with pytest.raises(ValueError, match="flat filename"):
            code_execution_tool._resolve_safe_script_path("C:drive_rel.py")
        with patch.object(Path, "is_relative_to", return_value=False):
            with pytest.raises(ValueError, match="Path traversal"):
                code_execution_tool._resolve_safe_script_path("x.py")

        err_save = await code_execution_tool.handle_save_script({"name": "../bad.py", "code": "x=1"})
        assert err_save["status"] == "error"
        ok_save = await code_execution_tool.handle_save_script(
            code_execution_tool.SaveScriptInput(name="good.py", code="print(1)", description="d")
        )
        assert ok_save["status"] == "success"

        # list_saved_scripts with one readable and one unreadable file
        bad_f = tmp_path / "bad_read.py"
        bad_f.write_text("x=1", encoding="utf-8")
        with patch("asyncio.to_thread", side_effect=[OSError("rd"), "print(1)"]):
            listed = await code_execution_tool.handle_list_saved_scripts()
            assert listed["count"] == 1

        # run_saved_script: invalid path, missing file, valid file
        assert (await code_execution_tool.handle_run_saved_script({"name": "../bad.py"}))["status"] == "error"
        assert (
            await code_execution_tool.handle_run_saved_script(
                code_execution_tool.RunSavedScriptInput(name="missing.py")
            )
        )["status"] == "error"
        with patch.object(code_execution_tool, "handle_execute_code", AsyncMock(return_value="[SUCCESS]\n1")):
            ran = await code_execution_tool.handle_run_saved_script({"name": "good.py"})
            assert ran["status"] == "success"

    # code_search_tool
    assert code_search_tool.sample_across_top_level([{"file": "a/1.py"}], 5) == [{"file": "a/1.py"}]
    sampled = code_search_tool.sample_across_top_level(
        [{"file": "a/1.py"}, {"file": "b/1.py"}, {"file": "b/2.py"}, {"file": "b/3.py"}], 3
    )
    assert len(sampled) == 3

    bin_f = tmp_path / "img.png"
    bin_f.write_bytes(b"\x00\x01")
    assert code_search_tool.CodeSearchEngine.is_binary_file(bin_f) is True
    nul_txt = tmp_path / "nul.txt"
    nul_txt.write_bytes(b"abc\x00def")
    assert code_search_tool.CodeSearchEngine.is_binary_file(nul_txt) is True
    assert code_search_tool.CodeSearchEngine.is_binary_file(tmp_path / "no_such.txt") is True

    # Trigger is_binary_file True inside search() & open OSError inside search()
    (tmp_path / "unreadable.py").write_text("needle\n", encoding="utf-8")
    with patch("builtins.open", side_effect=[open(tmp_path / "unreadable.py", "rb"), OSError("rd err")]):
        assert code_search_tool.CodeSearchEngine.search("needle", str(tmp_path / "unreadable.py")) == []
    assert code_search_tool.CodeSearchEngine.search("abc", str(nul_txt)) == []

    assert code_search_tool.CodeSearchEngine.search("x", str(tmp_path / "missing")) == []
    with pytest.raises(ValueError, match="Invalid regular expression"):
        code_search_tool.CodeSearchEngine.search("[unclosed", str(tmp_path), is_regex=True)

    # Single file search + literal search + directory with ignored & binary files + max_results cap + sampling
    single_f = tmp_path / "one.py"
    single_f.write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")
    assert len(code_search_tool.CodeSearchEngine.search("alpha", str(single_f), is_regex=False)) == 1

    sub = tmp_path / "sub"
    sub.mkdir()
    for i in range(4):
        (sub / f"f{i}.py").write_text("needle\n" * 6, encoding="utf-8")
    (sub / "skip.pyc").write_bytes(b"needle")
    hits = code_search_tool.CodeSearchEngine.search("needle", str(tmp_path), file_pattern="*.py", max_results=1)
    assert len(hits) == 1
    hits_no_pat = code_search_tool.CodeSearchEngine.search("needle", str(tmp_path), file_pattern=None, max_results=1)
    assert len(hits_no_pat) == 1

    # _search_with_ripgrep: missing rg, timeout, bad returncode, json lines (blank, bad json, non-match, match + cap + sampling)
    with patch("shutil.which", return_value=None):
        assert await code_search_tool._search_with_ripgrep("x", ".", None, 5, 1, True) is None

    proc_to = SimpleNamespace(
        communicate=AsyncMock(side_effect=asyncio.TimeoutError()), kill=MagicMock(), wait=AsyncMock()
    )
    with (
        patch("shutil.which", return_value="rg"),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_to)),
    ):
        assert await code_search_tool._search_with_ripgrep("x", ".", "*.py", 5, 1, False) is None

    proc_err = SimpleNamespace(communicate=AsyncMock(return_value=(b"", b"err")), returncode=2)
    with (
        patch("shutil.which", return_value="rg"),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_err)),
    ):
        assert await code_search_tool._search_with_ripgrep("x", ".", None, 5, 1, True) is None

    rg_lines = [
        "",
        "{bad_json",
        json.dumps({"type": "begin"}),
        json.dumps(
            {"type": "match", "data": {"path": {"text": "a/f.py"}, "line_number": 1, "lines": {"text": "hit\n"}}}
        ),
        json.dumps(
            {"type": "match", "data": {"path": {"text": "b/f.py"}, "line_number": 2, "lines": {"text": "hit2\n"}}}
        ),
        json.dumps(
            {"type": "match", "data": {"path": {"text": "c/f.py"}, "line_number": 3, "lines": {"text": "hit3\n"}}}
        ),
    ]
    proc_ok = SimpleNamespace(
        communicate=AsyncMock(return_value=("\n".join(rg_lines).encode("utf-8"), b"")), returncode=0
    )
    with (
        patch("shutil.which", return_value="rg"),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_ok)),
    ):
        rg_res = await code_search_tool._search_with_ripgrep("hit", ".", None, 1, 0, True)
        assert len(rg_res) == 1

    # Cap break inside _search_with_ripgrep (max_results=1 -> candidate cap 5)
    rg_many = "\n".join(
        json.dumps(
            {"type": "match", "data": {"path": {"text": f"d{i}/f.py"}, "line_number": i, "lines": {"text": "hit\n"}}}
        )
        for i in range(7)
    ).encode("utf-8")
    proc_many = SimpleNamespace(communicate=AsyncMock(return_value=(rg_many, b"")), returncode=0)
    with (
        patch("shutil.which", return_value="rg"),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_many)),
    ):
        assert len(await code_search_tool._search_with_ripgrep("hit", ".", None, 1, 0, True)) == 1

    # Small rg result (len <= max_results) + handle_search_files formatting matches
    proc_one = SimpleNamespace(
        communicate=AsyncMock(
            return_value=(
                json.dumps(
                    {
                        "type": "match",
                        "data": {"path": {"text": "a/f.py"}, "line_number": 1, "lines": {"text": "hit\n"}},
                    }
                ).encode("utf-8"),
                b"",
            )
        ),
        returncode=0,
    )
    with (
        patch("shutil.which", return_value="rg"),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_one)),
    ):
        ok_search = await code_search_tool.handle_search_files(
            code_search_tool.CodeSearchInput(pattern="hit", path=str(tmp_path), max_results=5)
        )
        assert "[SEARCH RESULTS] Found 1 matches" in ok_search

    with monkeypatch.context() as mp:
        mp.setattr(code_search_tool, "_search_with_ripgrep", AsyncMock(side_effect=ValueError("bad regex")))
        err_search = await code_search_tool.handle_search_files(
            code_search_tool.CodeSearchInput(pattern="x", path=str(tmp_path))
        )
        assert "[ERROR]" in err_search

    with monkeypatch.context() as mp, patch.object(code_search_tool.CodeSearchEngine, "search", return_value=[]):
        mp.setattr(code_search_tool, "_search_with_ripgrep", AsyncMock(return_value=None))
        none_search = await code_search_tool.handle_search_files(
            code_search_tool.CodeSearchInput(pattern="x", path=str(tmp_path))
        )
        assert "No matches" in none_search


# ---------------------------------------------------------------------------
# computer_use_tool.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_computer_use_tool_full(tmp_path, monkeypatch):
    # get_snapshot_metadata_store & record/validate_snapshot_metadata
    store = computer_use_tool.get_snapshot_metadata_store(session_id="cua_s1")
    store.clear()
    assert "Stale or unknown" in computer_use_tool.validate_snapshot_metadata(
        "missing", 1, (0, 0, 10, 10), session_id="cua_s1"
    )

    computer_use_tool.record_snapshot_metadata("old_snap", 1, (0, 0, 10, 10), session_id="cua_s1")
    store["old_snap"] = (time.monotonic() - 500.0, 1, (0, 0, 10, 10), (1.0, 1.0))
    assert "Stale or unknown" in computer_use_tool.validate_snapshot_metadata(
        "old_snap", 1, (0, 0, 10, 10), session_id="cua_s1"
    )

    computer_use_tool.record_snapshot_metadata("cur_snap", 1, (0, 0, 10, 10), (1.0, 1.0), session_id="cua_s1")
    assert "mismatch" in computer_use_tool.validate_snapshot_metadata(
        "cur_snap", 2, (0, 0, 10, 10), (1.0, 1.0), session_id="cua_s1"
    )
    assert (
        computer_use_tool.validate_snapshot_metadata("cur_snap", 1, (0, 0, 10, 10), (1.0, 1.0), session_id="cua_s1")
        is None
    )

    # Non-win32 branches for Win32 helpers
    monkeypatch.setattr(sys, "platform", "linux")
    assert computer_use_tool._get_foreground_hwnd() is None
    assert computer_use_tool._get_window_dpi_scale(1) == (1.0, 1.0)
    computer_use_tool.ensure_dpi_awareness()
    assert computer_use_tool.get_window_visual_rect(1) is None
    assert computer_use_tool._get_virtual_screen_bounds(800, 600) == (0, 0, 800, 600)
    assert computer_use_tool._is_hwnd_uipi_blocked(1) is False
    assert computer_use_tool.find_and_focus_window("MT5") is None
    lw_lin = json.loads(
        await computer_use_tool.handle_computer_use(computer_use_tool.ComputerUseInput(action="list_windows"))
    )
    assert lw_lin["windows"] == []

    # Win32 helper branches with mocked ctypes.windll
    monkeypatch.setattr(sys, "platform", "win32")
    import ctypes

    fake_user32 = MagicMock()
    fake_user32.GetForegroundWindow.return_value = 123
    fake_user32.GetDpiForWindow.return_value = 192
    fake_user32.GetSystemMetrics.side_effect = [0, 0, 1920, 1080]
    fake_user32.GetWindowRect.return_value = 1
    fake_user32.IsWindowVisible.return_value = 1
    fake_user32.GetWindowTextLengthW.return_value = 4
    fake_dwmapi = MagicMock()
    fake_dwmapi.DwmGetWindowAttribute.return_value = 1  # fallback to GetWindowRect
    fake_k32 = MagicMock()
    fake_k32.OpenProcess.return_value = 0
    fake_k32.GetLastError.return_value = 5

    fake_user32.GetWindowThreadProcessId.side_effect = lambda h, p_ptr: setattr(p_ptr._obj, "value", 42)
    fake_windll = SimpleNamespace(user32=fake_user32, dwmapi=fake_dwmapi, kernel32=fake_k32)

    def _fake_winfunc(*_args: object) -> object:
        return lambda fn: fn

    with (
        patch.object(ctypes, "windll", fake_windll, create=True),
        patch.object(ctypes, "WINFUNCTYPE", _fake_winfunc, create=True),
    ):
        assert computer_use_tool._get_foreground_hwnd() == 123
        assert computer_use_tool._get_window_dpi_scale(123) == (2.0, 2.0)
        computer_use_tool.ensure_dpi_awareness()
        computer_use_tool.get_window_visual_rect(123)
        assert computer_use_tool._get_virtual_screen_bounds(800, 600) == (0, 0, 1920, 1080)
        assert computer_use_tool._is_hwnd_uipi_blocked(123) is True

        # _is_hwnd_uipi_blocked False when OpenProcess succeeds + windll None
        fake_k32.OpenProcess.return_value = 99
        assert computer_use_tool._is_hwnd_uipi_blocked(123) is False
        fake_k32.OpenProcess.return_value = 0

        # find_and_focus_window UIPI PermissionError on foreground
        with pytest.raises(PermissionError, match="CUA_ELEVATED_TARGET_DENIED"):
            computer_use_tool.find_and_focus_window(None)

        # list_windows on win32
        def _fake_enum(cb, _extra):
            cb(123, 0)
            return True

        fake_user32.EnumWindows.side_effect = _fake_enum
        with patch("ctypes.create_unicode_buffer", return_value=SimpleNamespace(value="MT5 ")):
            lw_win = json.loads(
                await computer_use_tool.handle_computer_use(computer_use_tool.ComputerUseInput(action="list_windows"))
            )
            assert lw_win["status"] == "ok"
            # find_and_focus_window matching target_name -> UIPI PermissionError
            with pytest.raises(PermissionError, match="CUA_ELEVATED_TARGET_DENIED"):
                computer_use_tool.find_and_focus_window("mt5")
            # find_and_focus_window success when UIPI not blocked
            fake_k32.OpenProcess.return_value = 99
            assert computer_use_tool.find_and_focus_window("mt5") is not None
            assert computer_use_tool.find_and_focus_window(None) is not None

        # Win32 helper edge branches: windll=None, exceptions, SetProcessDPIAware, DWM hr=0, pid=0, enum mismatches
        with patch.object(ctypes, "windll", None, create=True):
            assert computer_use_tool._get_foreground_hwnd() is None
            assert computer_use_tool._get_window_dpi_scale(123) == (1.0, 1.0)
            computer_use_tool.ensure_dpi_awareness()
            assert computer_use_tool.get_window_visual_rect(123) is None
            assert computer_use_tool._get_virtual_screen_bounds(800, 600) == (0, 0, 800, 600)
            assert computer_use_tool._is_hwnd_uipi_blocked(123) is False
            assert computer_use_tool.find_and_focus_window("mt5") is None
            lw_no_windll = json.loads(
                await computer_use_tool.handle_computer_use(computer_use_tool.ComputerUseInput(action="list_windows"))
            )
            assert lw_no_windll["windows"] == []

        # user32 without DPI fns, dwmapi=None with GetWindowRect=0, GetDpiForWindow=0, GetForegroundWindow=0
        min_u32 = SimpleNamespace(
            GetDpiForWindow=lambda h: 0,
            GetWindowRect=lambda h, r: 0,
            GetForegroundWindow=lambda: 0,
        )
        with patch.object(
            ctypes, "windll", SimpleNamespace(user32=min_u32, dwmapi=None, kernel32=fake_k32), create=True
        ):
            assert computer_use_tool._get_window_dpi_scale(123) == (1.0, 1.0)
            computer_use_tool.ensure_dpi_awareness()
            assert computer_use_tool.get_window_visual_rect(123) is None
            assert computer_use_tool.find_and_focus_window(None) is None

        # SetProcessDPIAware fallback + DWM hr==0 valid rect + non-matching enum windows + blank list_windows
        class LegacyUser32:
            def SetProcessDPIAware(self):
                return 1

            def GetForegroundWindow(self):
                raise RuntimeError("fg err")

            def GetDpiForWindow(self, h):
                raise RuntimeError("dpi err")

            def GetSystemMetrics(self, idx):
                return 0

            def GetWindowRect(self, h, r):
                return 0

            def GetWindowThreadProcessId(self, h, p_ptr):
                setattr(p_ptr._obj, "value", 0)

            def IsWindowVisible(self, h):
                return 0 if h == 1 else 1

            def GetWindowTextLengthW(self, h):
                return 0 if h == 2 else 5

            def GetWindowTextW(self, h, b, n):
                pass

            def EnumWindows(self, cb, _extra):
                cb(1, 0)
                cb(2, 0)
                cb(3, 0)
                return True

        def _dwm_ok(hwnd, attr, ptr, sz):
            ptr._obj.left = 0
            ptr._obj.top = 0
            ptr._obj.right = 100
            ptr._obj.bottom = 100
            return 0

        legacy_windll = SimpleNamespace(
            user32=LegacyUser32(),
            dwmapi=SimpleNamespace(DwmGetWindowAttribute=_dwm_ok),
            kernel32=fake_k32,
        )
        with patch.object(ctypes, "windll", legacy_windll, create=True):
            assert computer_use_tool._get_foreground_hwnd() is None
            assert computer_use_tool._get_window_dpi_scale(123) == (1.0, 1.0)
            computer_use_tool.ensure_dpi_awareness()
            assert computer_use_tool.get_window_visual_rect(123) == (0, 0, 100, 100)
            assert computer_use_tool._get_virtual_screen_bounds(800, 600) == (0, 0, 800, 600)
            assert computer_use_tool._is_hwnd_uipi_blocked(123) is False
            with patch("ctypes.create_unicode_buffer", return_value=SimpleNamespace(value="   ")):
                assert computer_use_tool.find_and_focus_window("mt5") is None
                lw_blank = json.loads(
                    await computer_use_tool.handle_computer_use(
                        computer_use_tool.ComputerUseInput(action="list_windows")
                    )
                )
                assert lw_blank["windows"] == []

        # Exception branches in ensure_dpi_awareness, get_window_visual_rect, _get_virtual_screen_bounds, _is_hwnd_uipi_blocked, find_and_focus_window
        boom_u32 = MagicMock()
        boom_u32.SetProcessDpiAwarenessContext.side_effect = RuntimeError("dpi")
        boom_u32.GetWindowRect.side_effect = RuntimeError("rect")
        boom_u32.GetSystemMetrics.side_effect = RuntimeError("metrics")
        boom_u32.GetWindowThreadProcessId.side_effect = RuntimeError("pid")
        boom_u32.EnumWindows.side_effect = RuntimeError("enum")
        with patch.object(
            ctypes, "windll", SimpleNamespace(user32=boom_u32, dwmapi=None, kernel32=fake_k32), create=True
        ):
            computer_use_tool.ensure_dpi_awareness()
            assert computer_use_tool.get_window_visual_rect(123) is None
            assert computer_use_tool._get_virtual_screen_bounds(800, 600) == (0, 0, 800, 600)
            assert computer_use_tool._is_hwnd_uipi_blocked(123) is False
            assert computer_use_tool.find_and_focus_window("mt5") is None

    # normalize_to_screen_coords
    assert computer_use_tool.normalize_to_screen_coords([1200, 500], None, 1000, 1000) == (1200, 500)
    assert computer_use_tool.normalize_to_screen_coords([500, 500], (10, 20, 110, 220), 1000, 1000) == (60, 120)
    assert computer_use_tool.normalize_to_screen_coords([500, 500], None, 1000, 1000) == (500, 500)

    # handle_computer_use: stale snapshot_id, ApprovalHub denied, pyautogui unavailable (PIL fallback ok + error + non-screenshot)
    snap_err_res = await computer_use_tool.handle_computer_use(
        computer_use_tool.ComputerUseInput(action="left_click", coordinate=[100, 100], snapshot_id="missing_snap")
    )
    assert "Stale or unknown" in snap_err_res

    fake_hub = MagicMock()
    fake_hub.request_approval.return_value = SimpleNamespace(status=ApprovalStatus.PENDING, token="tok")
    fake_hub.await_decision = AsyncMock(return_value=(False, "denied"))
    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance", return_value=fake_hub):
        denied_res = await computer_use_tool.handle_computer_use(
            computer_use_tool.ComputerUseInput(action="left_click", coordinate=[10, 10])
        )
        assert "denied by ApprovalHub" in denied_res

        fake_hub.await_decision = AsyncMock(return_value=(True, "approved"))
        with patch("monika.core.container.resolve_port", side_effect=RuntimeError("no gui")):
            assert "pyautogui' is required" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="left_click", coordinate=[10, 10])
            )

    # pyautogui unavailable -> PIL fallback success, PIL error, non-screenshot unavailable
    with patch("monika.core.container.resolve_port", side_effect=RuntimeError("no gui")):
        fake_img = SimpleNamespace(width=100, height=100, save=MagicMock())
        with patch("PIL.ImageGrab.grab", return_value=fake_img):
            assert "SCREENSHOT CAPTURED via PIL" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="screenshot")
            )
        with patch("PIL.ImageGrab.grab", side_effect=RuntimeError("pil err")):
            assert "GUI Automation Unavailable" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="screenshot")
            )
        fake_hub.request_approval.return_value = SimpleNamespace(status=ApprovalStatus.APPROVED, token="tok")
        with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance", return_value=fake_hub):
            assert "pyautogui' is required" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="type_text", text="hi")
            )

    # Full pyautogui actions: UIPI error, screenshot (with crop), coords missing/out-of-bounds, mouse_move, left/double/right_click, type_text, key_press (single & hotkey), unrecognized, exception
    fake_shot = SimpleNamespace(
        width=800,
        height=600,
        crop=MagicMock(return_value=SimpleNamespace(width=100, height=100, save=MagicMock())),
        save=MagicMock(),
    )
    fake_pyauto = SimpleNamespace(
        size=lambda: (1920, 1080),
        screenshot=lambda: fake_shot,
        moveTo=MagicMock(),
        click=MagicMock(),
        doubleClick=MagicMock(),
        write=MagicMock(),
        press=MagicMock(),
        hotkey=MagicMock(),
    )
    fake_rt_gui = SimpleNamespace(load_gui_automation_module=lambda: fake_pyauto)
    with (
        patch("monika.core.container.resolve_port", return_value=fake_rt_gui),
        patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance", return_value=fake_hub),
        monkeypatch.context() as mp,
    ):
        mp.setattr(ctypes, "windll", None, raising=False)
        mp.setattr(computer_use_tool, "_get_virtual_screen_bounds", lambda w, h: (0, 0, 1920, 1080))
        with patch.object(
            computer_use_tool, "find_and_focus_window", side_effect=PermissionError("CUA_ELEVATED_TARGET_DENIED")
        ):
            assert "CUA_ELEVATED_TARGET_DENIED" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="screenshot")
            )

        with patch.object(computer_use_tool, "find_and_focus_window", return_value=None):
            computer_use_tool.record_snapshot_metadata("ok_snap", None, None, (1.0, 1.0), session_id="default")
            assert "SCREENSHOT CAPTURED" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="screenshot")
            )
            assert "Left clicked" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="left_click", coordinate=[500, 500], snapshot_id="ok_snap")
            )

        with patch.object(computer_use_tool, "find_and_focus_window", return_value=(10, 10, 110, 110)):
            assert "SCREENSHOT CAPTURED" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="screenshot", target_window="MT5")
            )
            assert "requires [x, y]" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="mouse_move")
            )
            assert "out of virtual screen bounds" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="mouse_move", coordinate=[5000, 5000])
            )
            assert "Moved cursor" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="mouse_move", coordinate=[500, 500])
            )
            assert "Left clicked" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="left_click", coordinate=[500, 500])
            )
            assert "Double clicked" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="double_click", coordinate=[500, 500])
            )
            assert "Right clicked" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="right_click", coordinate=[500, 500])
            )
            assert "requires 'text'" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="type_text")
            )
            assert "Typed 2 characters" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="type_text", text="hi")
            )
            assert "requires 'key'" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="key_press")
            )
            assert "Pressed key 'ctrl+s'" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="key_press", key="ctrl+s")
            )
            assert "Pressed key 'enter'" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="key_press", key="enter")
            )
            assert "Unrecognized" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="weird")
            )

        with patch.object(computer_use_tool, "find_and_focus_window", side_effect=RuntimeError("boom")):
            assert "Error executing GUI action" in await computer_use_tool.handle_computer_use(
                computer_use_tool.ComputerUseInput(action="screenshot")
            )


# ---------------------------------------------------------------------------
# cron_tool.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cron_tool_full(tmp_path, monkeypatch):
    empty_reg = cron_tool.CronRegistry(file_path=str(tmp_path / "nonexistent_cron.json"))
    assert empty_reg.list_jobs() == []

    cp_file = str(tmp_path / "cron.json")
    Path(cp_file).write_text("{bad json", encoding="utf-8")
    reg = cron_tool.CronRegistry(file_path=cp_file)
    rec = cron_tool.CronJobRecord("j1", "0 9 * * *", "do", "desc", True, 1.0)
    reg.add_job(rec)
    reg.add_job("j2", "*/5 * * * *", "check")
    assert len(reg.list_jobs()) == 2

    reg2 = cron_tool.CronRegistry(file_path=cp_file)
    assert len(reg2.list_jobs()) == 2
    assert reg2.remove_job("j1") is True
    assert reg2.remove_job("missing") is False
    assert reg2.clear() == 1

    with patch.object(reg2._store(), "upsert_job", side_effect=OSError("disk err")):
        with pytest.raises(OSError, match="disk err"):
            reg2.add_job("j_fail", "*/5 * * * *", "check")

    fake_engine = MagicMock()
    fake_engine.list_jobs.return_value = [SimpleNamespace(job_id="j2")]
    fake_engine.unregister_job.return_value = True

    with (
        monkeypatch.context() as mp,
        patch("monika.application.scheduler.unified_cron_engine.get_unified_cron_engine", return_value=fake_engine),
    ):
        mp.setattr(cron_tool, "_cron_registry", reg2)
        assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="add")))["success"] is False
        assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="add", name="a")))[
            "success"
        ] is False
        assert (
            await cron_tool.handle_manage_cron(
                cron_tool.CronActionInput(action="add", name="a", cron_expression="*/15 * * * *")
            )
        )["success"] is False
        assert (
            await cron_tool.handle_manage_cron(
                cron_tool.CronActionInput(action="add", name="a", cron_expression="*/15 * * * *", instruction="run")
            )
        )["success"] is True
        assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="list")))["total"] == 1
        assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="remove")))["success"] is False
        assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="remove", name="a")))[
            "success"
        ] is True
        fake_engine.unregister_job.return_value = False
        assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="remove", name="missing")))[
            "success"
        ] is False
        assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="clear")))["success"] is True
        assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="bogus")))["success"] is False

        # Engine exceptions
        fake_engine.register_job.side_effect = RuntimeError("reg fail")
        assert (
            await cron_tool.handle_manage_cron(
                cron_tool.CronActionInput(action="add", name="b", cron_expression="*/15 * * * *", instruction="run")
            )
        )["success"] is False

        with patch(
            "monika.application.scheduler.unified_cron_engine.get_unified_cron_engine",
            side_effect=RuntimeError("eng down"),
        ):
            assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="remove", name="missing")))[
                "success"
            ] is False
            assert (await cron_tool.handle_manage_cron(cron_tool.CronActionInput(action="clear")))["success"] is True

        # ManageCronHandler wrapper
        h = cron_tool.ManageCronHandler()
        assert (await h.execute({"action": "list"}, None))["success"] is True


# ---------------------------------------------------------------------------
# delegate_tool.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delegate_tool_full(tmp_path):
    # _prune_active_subagents (expired + overflow)
    delegate_tool._ACTIVE_SUBAGENTS.clear()
    delegate_tool._ACTIVE_SUBAGENTS["exp"] = {"status": "completed", "completed_at": 1.0}
    for i in range(delegate_tool.MAX_TRACKED_SUBAGENTS + 2):
        delegate_tool._ACTIVE_SUBAGENTS[f"s{i}"] = {"status": "running"}
    delegate_tool._prune_active_subagents()
    assert "exp" not in delegate_tool._ACTIVE_SUBAGENTS
    assert len(delegate_tool._ACTIVE_SUBAGENTS) < delegate_tool.MAX_TRACKED_SUBAGENTS
    delegate_tool._ACTIVE_SUBAGENTS.clear()

    # _resolve_delegate_role_profile branches
    assert delegate_tool._resolve_delegate_role_profile("code_reviewer")[1] == "coding"
    assert delegate_tool._resolve_delegate_role_profile("cua_desktop_operator")[1] == "cua"
    assert delegate_tool._resolve_delegate_role_profile("deep_research")[1] == "research"
    assert delegate_tool._resolve_delegate_role_profile("specialist_macro")[1] == "subagent"
    assert delegate_tool._resolve_delegate_role_profile("custom audit")[0] == "code_reviewer"
    assert delegate_tool._resolve_delegate_role_profile("custom plan")[0] == "plan_architect"
    assert delegate_tool._resolve_delegate_role_profile("custom repo")[0] == "repo_researcher"
    assert delegate_tool._resolve_delegate_role_profile("custom debug")[0] == "coding_agent"
    assert delegate_tool._resolve_delegate_role_profile("custom gui")[0] == "cua_desktop_operator"
    assert delegate_tool._resolve_delegate_role_profile("custom macro")[0] == "specialist_macro"
    assert delegate_tool._resolve_delegate_role_profile("custom quant")[0] == "deep_research"
    assert delegate_tool._resolve_delegate_role_profile("totally_unknown")[0] == "deep_research"

    # _RegistrySubagentToolExecutor & _WorkspaceBoundExecutor
    reg_ex = delegate_tool._RegistrySubagentToolExecutor(
        context=SimpleNamespace(x=1), workspace_cwd=tmp_path, session_id="sid1"
    )
    assert reg_ex.get_tool_schema("nonexistent_t") is None
    assert "forbidden" in await reg_ex.execute("place_order", {})
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry.dispatch",
        AsyncMock(return_value="ok"),
    ):
        assert await reg_ex.execute_tool("read_file", {"path": "a.py"}) == "ok"
        reg_plain = delegate_tool._RegistrySubagentToolExecutor(context={"k": 1}, workspace_cwd=None, session_id=None)
        assert await reg_plain.execute("read_file", {}) == "ok"
        reg_dict_ws = delegate_tool._RegistrySubagentToolExecutor(
            context={"k": 1}, workspace_cwd=tmp_path, session_id=None
        )
        assert await reg_dict_ws.execute("read_file", {}) == "ok"
        reg_sid = delegate_tool._RegistrySubagentToolExecutor(context={"k": 1}, workspace_cwd=None, session_id="s2")
        assert await reg_sid.execute("read_file", {}) == "ok"

    async def _exec_no_sess(tool_name, arguments):
        return "res_ns"

    async def _exec_with_sess(tool_name, arguments, session=None):
        return "res_ws"

    inner_no_sess = SimpleNamespace(get_tool_schema=lambda n: {"name": n}, execute=_exec_no_sess)
    wb_ex = delegate_tool._WorkspaceBoundExecutor(inner_no_sess, tmp_path)
    assert wb_ex.get_tool_schema("t")["name"] == "t"
    assert "forbidden" in await wb_ex.execute("place_order", {})
    assert await wb_ex.execute_tool("bash", {"command": "ls"}) == "res_ns"
    assert await wb_ex.execute("read_file", {"cwd": "sub"}) == "res_ns"

    wb_ws = delegate_tool._WorkspaceBoundExecutor(SimpleNamespace(execute=_exec_with_sess), tmp_path)
    assert await wb_ws.execute("read_file", {}) == "res_ws"

    wb_bad = delegate_tool._WorkspaceBoundExecutor(SimpleNamespace(), tmp_path)
    with pytest.raises(AttributeError):
        await wb_bad.execute("read_file", {})

    # handle_delegate_task: list (empty & non-empty), status (missing & found), cancel (running & done), steer (with & without live_writer)
    assert "No active" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="list")
    )
    fake_fut = MagicMock(done=MagicMock(return_value=False))
    fake_worker = SimpleNamespace(steer=MagicMock(return_value=True))
    fake_lw = SimpleNamespace(emit_event=MagicMock(), close=MagicMock())
    delegate_tool._ACTIVE_SUBAGENTS["sub_1"] = {
        "role": "r",
        "task": "t",
        "status": "running",
        "async_task": fake_fut,
        "worker": fake_worker,
        "live_writer": fake_lw,
    }
    done_fut = MagicMock(done=MagicMock(return_value=True))
    delegate_tool._ACTIVE_SUBAGENTS["sub_2"] = {
        "role": "r",
        "task": "t",
        "status": "running",
        "async_task": done_fut,
        "worker": fake_worker,
        "live_writer": None,
    }

    assert "sub_1" in await delegate_tool.handle_delegate_task(delegate_tool.DelegateTaskInput(task="t", action="list"))
    assert "not found" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="status", subagent_id="nope")
    )
    assert "Status: running" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="status", subagent_id="sub_1")
    )
    assert "not found" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="steer", subagent_id="nope")
    )
    assert "live_harness" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="steer", subagent_id="sub_1", steer_message="go")
    )
    assert "live_harness" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="steer", subagent_id="sub_2", steer_message="go")
    )
    assert "not found" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="cancel", subagent_id="nope")
    )
    assert "CANCELLED" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="cancel", subagent_id="sub_1")
    )
    assert "CANCELLED" in await delegate_tool.handle_delegate_task(
        delegate_tool.DelegateTaskInput(task="t", action="cancel", subagent_id="sub_2")
    )
    fake_fut.cancel.assert_called_once()
    done_fut.cancel.assert_not_called()

    # spawn: max_depth blocked, isolated_worktree landing (applied, non-dict, empty diff, patch saved), success/failure/cancel/exception
    tok = delegate_tool._subagent_depth.set(99)
    try:
        assert "Maximum subagent" in await delegate_tool.handle_delegate_task(delegate_tool.DelegateTaskInput(task="t"))
    finally:
        delegate_tool._subagent_depth.reset(tok)

    fake_wt = MagicMock()
    fake_wt.setup.return_value = tmp_path
    fake_wt.get_diff.return_value = "diff --git a b"
    fake_wt.land_changes.return_value = {"status": "applied", "applied": True, "files": ["a.py"]}
    fake_coord = SimpleNamespace(
        max_depth=3,
        wait_subagent=AsyncMock(return_value=SimpleNamespace(success=False, error="worker err", content="")),
    )
    fake_tracker = SimpleNamespace(coordinator=fake_coord)

    with (
        patch(
            "monika.application.analysis.subagent.isolated_harness.TreeBudgetTracker.get_instance",
            return_value=fake_tracker,
        ),
        patch.object(delegate_tool, "SubagentWorktree", return_value=fake_wt),
        patch.object(
            delegate_tool, "SubagentWorker", return_value=SimpleNamespace(run=MagicMock(return_value="coro_tok"))
        ),
        patch("monika.application.analysis.tools.unified_registry.unified_tool_registry.get_toolset", return_value=[]),
    ):
        # Worker returns failure + landing applied
        res_fail = await delegate_tool.handle_delegate_task(
            delegate_tool.DelegateTaskInput(task="t", context="ctx info", isolated_worktree=True),
            context=None,
        )
        assert "Status: Failed" in res_fail and "merged to workspace" in res_fail

        # Worker returns success + empty diff
        fake_coord.wait_subagent.return_value = SimpleNamespace(success=True, error="", content="all good")
        fake_wt.get_diff.return_value = ""
        res_ok = await delegate_tool.handle_delegate_task(
            delegate_tool.DelegateTaskInput(task="t", isolated_worktree=True),
            context={"tool_executor": inner_no_sess},
        )
        assert "Status: Success" in res_ok and "all good" in res_ok

        # Non-empty diff + land_changes returns non-dict (None)
        fake_wt.get_diff.return_value = "diff --git x y"
        fake_wt.land_changes.return_value = None
        res_nondict = await delegate_tool.handle_delegate_task(
            delegate_tool.DelegateTaskInput(task="t", isolated_worktree=True),
            context={"tool_executor": inner_no_sess},
        )
        assert "File Changes" in res_nondict

        # Landing patch saved + CancelledError
        fake_wt.land_changes.return_value = {
            "status": "conflict",
            "applied": False,
            "patch_path": "p.patch",
            "error": "merge err",
        }
        fake_coord.wait_subagent = AsyncMock(side_effect=asyncio.CancelledError())
        res_can = await delegate_tool.handle_delegate_task(
            delegate_tool.DelegateTaskInput(task="t", isolated_worktree=True),
            context=SimpleNamespace(tool_executor=inner_no_sess),
        )
        assert "was cancelled" in res_can and "patch saved" in res_can

        # Generic worker exception without worktree
        fake_coord.wait_subagent = AsyncMock(side_effect=RuntimeError("w crash"))
        res_werr = await delegate_tool.handle_delegate_task(
            delegate_tool.DelegateTaskInput(task="t", isolated_worktree=False),
            context={"tool_executor": inner_no_sess},
        )
        assert "Failed to execute task" in res_werr

        # Outer exception during worktree setup
        fake_wt.setup.side_effect = RuntimeError("wt fail")
        res_outer = await delegate_tool.handle_delegate_task(
            delegate_tool.DelegateTaskInput(task="t", isolated_worktree=True),
        )
        assert "wt fail" in res_outer

    # Near-ceiling depth strips recursive delegate_task tool while keeping safe sibling tools
    captured_specs: list[object] = []

    class _CaptureWorker:
        def __init__(self, spec: object) -> None:
            captured_specs.append(spec)

        def run(self) -> str:
            return "coro_tok"

    fake_coord.wait_subagent = AsyncMock(return_value=SimpleNamespace(success=True, error="", content="leaf"))
    tok_near = delegate_tool._subagent_depth.set(2)
    try:
        with (
            patch(
                "monika.application.analysis.subagent.isolated_harness.TreeBudgetTracker.get_instance",
                return_value=fake_tracker,
            ),
            patch.object(delegate_tool, "SubagentWorker", _CaptureWorker),
            patch(
                "monika.application.analysis.tools.unified_registry.unified_tool_registry.get_toolset",
                return_value=[{"name": "delegate_task"}, {"name": "read_file"}],
            ),
        ):
            res_leaf = await delegate_tool.handle_delegate_task(
                delegate_tool.DelegateTaskInput(task="leaf task", isolated_worktree=False),
            )
            assert "Status: Success" in res_leaf
            assert len(captured_specs) == 1
            leaf_tool_names = [t.get("name") for t in getattr(captured_specs[0], "tools", [])]
            assert "delegate_task" not in leaf_tool_names
            assert "read_file" in leaf_tool_names
    finally:
        delegate_tool._subagent_depth.reset(tok_near)
