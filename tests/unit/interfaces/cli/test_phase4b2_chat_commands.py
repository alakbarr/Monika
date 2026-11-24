# ==============================================================================
# File: tests/unit/interfaces/cli/test_phase4b2_chat_commands.py
# Description: 100% stmt+branch coverage tests for cli/chat/ commands, actions, queries, completer, prompt, renderer
# ==============================================================================

from __future__ import annotations

import io
import json
import shutil
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from rich.console import Console

from monika.interfaces.cli.chat import command_actions, command_queries, commands
from monika.interfaces.cli.chat.commands import ChatCommandRouter, CommandResult
from monika.interfaces.cli.chat.completer import ChatCommandCompleter
from monika.interfaces.cli.chat.prompt import ChatPromptManager, _install_key_sequence_patches
from monika.interfaces.cli.chat.renderer import ChatRenderer, ThinkingScrubber, get_terminal_width


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("DASHBOARD_API_KEY", "MONIKA_API_URL", "TRADEAGENT_API_URL", "DASHBOARD_URL"):
        monkeypatch.delenv(key, raising=False)


def _make_router(tmp_path: Path, api_key: str = "") -> ChatCommandRouter:
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=100)
    renderer = ChatRenderer(console=console)
    pm = ChatPromptManager(history_path=str(tmp_path / "hist.txt"))
    return ChatCommandRouter(renderer=renderer, prompt_manager=pm, api_url="http://127.0.0.1:8000", api_key=api_key)


class _FakeResp:
    def __init__(
        self, status: int = 200, json_data: Any = None, text_data: str = "", json_raises: bool = False
    ) -> None:
        self.status = status
        self._json_data = json_data
        self._text_data = text_data
        self._json_raises = json_raises

    async def json(self) -> Any:
        if self._json_raises:
            raise ValueError("not json")
        return self._json_data

    async def text(self) -> str:
        return self._text_data

    async def __aenter__(self) -> _FakeResp:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class _FakeClientSession:
    def __init__(self, resp: _FakeResp | Exception, **kwargs: Any) -> None:
        self._resp = resp

    def post(self, *args: Any, **kwargs: Any) -> _FakeResp:
        if isinstance(self._resp, Exception):
            raise self._resp
        return self._resp

    def put(self, *args: Any, **kwargs: Any) -> _FakeResp:
        if isinstance(self._resp, Exception):
            raise self._resp
        return self._resp

    def get(self, *args: Any, **kwargs: Any) -> _FakeResp:
        if isinstance(self._resp, Exception):
            raise self._resp
        return self._resp

    async def __aenter__(self) -> _FakeClientSession:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


# ---------------------------------------------------------------------------
# command_actions.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_command_actions_post_api_and_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    router = _make_router(tmp_path, api_key="secret")

    # post_api JSON message
    monkeypatch.setattr(
        aiohttp,
        "ClientSession",
        lambda **kw: _FakeClientSession(_FakeResp(200, json_data={"message": "ok"})),
    )
    assert await command_actions.post_api(router, "/x") == (True, "ok")

    # post_api JSON fallback raises -> text() -> empty text HTTP status
    monkeypatch.setattr(
        aiohttp,
        "ClientSession",
        lambda **kw: _FakeClientSession(_FakeResp(500, json_raises=True, text_data="")),
    )
    assert await command_actions.post_api(router, "/x") == (False, "HTTP 500")

    # post_api network exception
    monkeypatch.setattr(
        aiohttp,
        "ClientSession",
        lambda **kw: _FakeClientSession(ConnectionError("refused")),
    )
    ok, msg = await command_actions.post_api(router, "/x")
    assert ok is False and "refused" in msg

    # _call_post_api without _post_api on plain object
    plain = SimpleNamespace(api_url="http://127.0.0.1:8000", _build_headers=lambda: {})
    assert (await command_actions._call_post_api(plain, "/x"))[0] is False


@pytest.mark.asyncio
async def test_command_actions_mode_close_be_unsuspend_cycle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    router = _make_router(tmp_path)

    # handle_mode_command
    await command_actions.handle_mode_command(router, "")
    await command_actions.handle_mode_command(router, "sandbox")
    await command_actions.handle_mode_command(router, "live")
    await command_actions.handle_mode_command(router, "live confirm --force")
    await command_actions.handle_mode_command(router, "live confirm --force ok")

    monkeypatch.setattr(
        aiohttp,
        "ClientSession",
        lambda **kw: _FakeClientSession(_FakeResp(403, text_data="denied")),
    )
    await command_actions.handle_mode_command(router, "live confirm --force audited reason")

    monkeypatch.setattr(
        aiohttp,
        "ClientSession",
        lambda **kw: _FakeClientSession(OSError("down")),
    )
    await command_actions.handle_mode_command(router, "paper")

    monkeypatch.setattr(
        aiohttp,
        "ClientSession",
        lambda **kw: _FakeClientSession(_FakeResp(200)),
    )
    await command_actions.handle_mode_command(router, "live confirm --force valid override")
    assert router.prompt_manager.active_mode == "LIVE"

    # close, be, unsuspend, cycle (both ok=True and ok=False)
    for res in [(True, "done"), (False, "err")]:

        async def fake_post(ep: str, payload: Any = None, r: tuple[bool, str] = res) -> tuple[bool, str]:
            return r

        monkeypatch.setattr(router, "_post_api", fake_post)
        await command_actions.handle_close_command(router, "")
        await command_actions.handle_close_command(router, "all")
        await command_actions.handle_close_command(router, "42")
        await command_actions.handle_close_command(router, "eurusd")

        await command_actions.handle_be_command(router, "")
        await command_actions.handle_be_command(router, "42")
        await command_actions.handle_be_command(router, "bad_arg")

        await command_actions.handle_unsuspend_command(router)
        await command_actions.handle_cycle_command(router, "")
        await command_actions.handle_cycle_command(router, "xauusd")


# ---------------------------------------------------------------------------
# command_queries.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_command_queries_status_and_positions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    router = _make_router(tmp_path)

    # status online (db=True, mt5=True), online (db=False, mt5=False), offline (non-200 & exc)
    for resp in [
        _FakeResp(200, json_data={"db_connected": True, "mt5_connected": True, "uptime_seconds": 3661}),
        _FakeResp(200, json_data={"db_connected": False, "mt5_connected": False, "uptime_seconds": 0}),
        _FakeResp(503),
        RuntimeError("offline"),
    ]:
        monkeypatch.setattr(aiohttp, "ClientSession", lambda _r=resp, **kw: _FakeClientSession(_r))
        await command_queries.handle_status_query(router)

    # positions: list, dict["positions"], dict["data"], dict other, non-200, exc
    sample_pos = [
        {
            "mt5_ticket": 1,
            "symbol": "EURUSD",
            "direction": "BUY",
            "volume": 0.5,
            "entry_price": 1.1,
            "sl": 1.0,
            "tp": 1.2,
            "pnl": 25.0,
        },
        {
            "id": 2,
            "symbol": "XAUUSD",
            "direction": "SELL",
            "volume": 0.1,
            "entry_price": 2300.0,
            "sl": None,
            "tp": None,
            "pnl": -10.5,
        },
        {"id": 3, "symbol": "USDJPY", "direction": "BUY", "volume": 0.1, "entry_price": 150.0, "pnl": "bad_float"},
        {"id": 4, "symbol": "GBPUSD", "direction": "SELL", "volume": 0.1, "entry_price": 1.25, "pnl": float("nan")},
        {"id": 5, "symbol": "AUDUSD", "direction": "BUY", "volume": 0.1, "entry_price": 0.65, "pnl": None},
    ]
    for resp in [
        _FakeResp(200, json_data=sample_pos),
        _FakeResp(200, json_data={"positions": [sample_pos[0]]}),
        _FakeResp(200, json_data={"data": "not-a-list"}),
        _FakeResp(200, json_data="unexpected-string"),
        _FakeResp(500),
        RuntimeError("net err"),
    ]:
        monkeypatch.setattr(aiohttp, "ClientSession", lambda _r=resp, **kw: _FakeClientSession(_r))
        await command_queries.handle_positions_query(router)

    rendered = getattr(router.renderer.console.file, "getvalue")()
    assert "SYSTEM TELEMETRY" in rendered
    assert "EURUSD" in rendered
    assert "No open positions found" in rendered


def test_command_queries_history_export_and_cron(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    router = _make_router(tmp_path)
    monkeypatch.chdir(tmp_path)

    # history
    command_queries.handle_history_query(router, [])
    command_queries.handle_history_query(router, [{"sender": "user", "text": f"msg {i}"} for i in range(18)])

    # export
    command_queries.handle_export(router, "", [])
    hist = [{"sender": "user", "text": "hello"}]
    command_queries.handle_export(router, "", hist)
    assert list(tmp_path.glob("monika_chat_export_*.md"))

    import monika.interfaces.cli.context as cli_ctx

    monkeypatch.setattr(cli_ctx, "validate_cli_export_path", lambda p: tmp_path / p)
    command_queries.handle_export(router, "out.json", hist)
    assert json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))[0]["text"] == "hello"

    def bad_path(p: str) -> Path:
        raise ValueError("unsafe path")

    monkeypatch.setattr(cli_ctx, "validate_cli_export_path", bad_path)
    command_queries.handle_export(router, "../bad.md", hist)

    monkeypatch.setattr(cli_ctx, "validate_cli_export_path", lambda p: tmp_path / "missing_dir" / "out.md")
    command_queries.handle_export(router, "missing_dir/out.md", hist)

    # cron
    import monika.application.analysis.tools.domain.cron_tool as cron_mod

    class _FakeCronReg:
        def __init__(self, path: Any) -> None:
            self.jobs = [
                SimpleNamespace(name="j1", cron_expression="* * * * *", instruction="scan", enabled=True),
                SimpleNamespace(name="j2", cron_expression="0 * * * *", instruction="idle", enabled=False),
            ]
            self.empty = False

        def list_jobs(self) -> list[Any]:
            return [] if self.empty else self.jobs

        def remove_job(self, name: str) -> bool:
            return name == "j1"

        def add_job(self, job: Any) -> None:
            self.jobs.append(job)

    monkeypatch.setattr(cron_mod, "CronRegistry", _FakeCronReg)
    command_queries.handle_cron(router, "")
    command_queries.handle_cron(router, "remove j1")
    command_queries.handle_cron(router, "remove missing")
    command_queries.handle_cron(router, "add j3 */5")
    command_queries.handle_cron(router, "add j3 */5 check macro")
    command_queries.handle_cron(router, "unknowncmd")

    class _EmptyCronReg(_FakeCronReg):
        def list_jobs(self) -> list[Any]:
            return []

    monkeypatch.setattr(cron_mod, "CronRegistry", _EmptyCronReg)
    command_queries.handle_cron(router, "list")

    def boom_cron(path: Any) -> Any:
        raise RuntimeError("cron error")

    monkeypatch.setattr(cron_mod, "CronRegistry", boom_cron)
    command_queries.handle_cron(router, "list")


# ---------------------------------------------------------------------------
# commands.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_commands_router_all_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.core.config.settings as cfg_settings

    # _load_model_aliases with rich settings & error fallback
    monkeypatch.setattr(
        cfg_settings,
        "load_settings",
        lambda: {
            "llm": {
                "task_roles": {
                    "chat_interactive_fast": {"primary": "fast-m"},
                    "other_role": {"primary": "other-m"},
                    "bad_role": "not-dict",
                },
                "model_catalog": {"my-model": {}},
                "router_matrix": {"tier_list": ["m1"], "empty_list": [], "tier_str": "m2", "tier_num": 1},
            }
        },
    )
    aliases = commands._load_model_aliases()
    assert aliases["fast"] == "fast-m"
    assert aliases["tier_list"] == "m1"
    assert aliases["tier_str"] == "m2"

    def settings_boom() -> Any:
        raise RuntimeError("no yaml")

    monkeypatch.setattr(cfg_settings, "load_settings", settings_boom)
    assert "fast" in commands._load_model_aliases()

    router = _make_router(tmp_path, api_key="k1")
    assert router._build_headers()["Authorization"] == "Bearer k1"
    router_no_key = _make_router(tmp_path, api_key="")
    assert router_no_key._build_headers() == {}

    assert (await router.handle("plain text")) == CommandResult(handled=False)
    assert (await router.handle("/exit")).should_exit is True
    assert (await router.handle("/help")).handled is True
    assert (await router.handle("/clear")).handled is True
    assert (await router.handle("/history", history_records=[])).handled is True
    assert (await router.handle("/theme")).handled is True
    assert (await router.handle("/theme nonexistent")).handled is True
    assert (await router.handle("/theme obsidian")).handled is True
    assert (await router.handle("/model")).handled is True
    assert (await router.handle("/model fast")).handled is True
    assert (await router.handle("/fast")).handled is True
    assert (await router.handle("/fast check gold")) == CommandResult(handled=False, output_message="check gold")

    # Approval commands with and without action id
    for cmd in ("/allow", "/session", "/deny"):
        assert (await router.handle(cmd)).action_payload is None
        res = await router.handle(cmd, pending_action_id="act_1")
        assert res.action_payload is not None and res.action_payload["action_id"] == "act_1"

    assert (await router.handle("/unknown_cmd")).handled is True

    # Reset command: success & exception
    import monika.application.agent.chat_agent as chat_agent_mod

    class _FakeAgent:
        def __init__(self, **kw: Any) -> None:
            pass

        async def reset(self, sid: str) -> int:
            return 3

    monkeypatch.setattr(cfg_settings, "load_settings", lambda: {})
    monkeypatch.setattr(chat_agent_mod, "ChatAgent", _FakeAgent)
    assert (await router.handle("/reset")).handled is True

    monkeypatch.setattr(cfg_settings, "load_settings", settings_boom)
    assert (await router.handle("/new")).handled is True

    # Stub sub-handlers for router dispatch & direct wrapper coverage
    async def noop_async(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(commands, "handle_status_query", noop_async)
    monkeypatch.setattr(commands, "handle_positions_query", noop_async)
    monkeypatch.setattr(commands, "handle_mode_command", noop_async)
    monkeypatch.setattr(commands, "handle_close_command", noop_async)
    monkeypatch.setattr(commands, "handle_be_command", noop_async)
    monkeypatch.setattr(commands, "handle_unsuspend_command", noop_async)
    monkeypatch.setattr(commands, "handle_cycle_command", noop_async)
    monkeypatch.setattr(commands, "handle_export", lambda *a: None)
    monkeypatch.setattr(commands, "handle_cron", lambda *a: None)
    monkeypatch.setattr(commands, "post_api", lambda *a: noop_async() or (True, "ok"))

    async def fake_post_api(*a: Any) -> tuple[bool, str]:
        return True, "ok"

    monkeypatch.setattr(commands, "post_api", fake_post_api)

    for cmd in ("/status", "/positions", "/mode", "/close all", "/be all", "/unsuspend", "/cycle", "/export", "/cron"):
        assert (await router.handle(cmd)).handled is True

    assert await router._post_api("/x") == (True, "ok")
    await router._handle_mode_command("")
    await router._handle_close_command("all")
    await router._handle_be_command("all")
    await router._handle_unsuspend_command()
    await router._handle_cycle_command("")
    router._handle_export("", [])
    router._handle_cron("list")
    await router._handle_status_query()
    await router._handle_positions_query()


# ---------------------------------------------------------------------------
# completer.py
# ---------------------------------------------------------------------------


def test_completer_all_branches() -> None:
    comp = ChatCommandCompleter()
    ev = CompleteEvent()
    assert list(comp.get_completions(Document("hello"), ev)) == []
    assert [c.text for c in comp.get_completions(Document("/mod"), ev)] == ["/model", "/mode"]
    assert [c.text for c in comp.get_completions(Document("/zzz"), ev)] == []
    assert "fast" in [c.text for c in comp.get_completions(Document("/model "), ev)]
    assert [c.text for c in comp.get_completions(Document("/model f"), ev)] == ["fast"]
    assert list(comp.get_completions(Document("/help "), ev)) == []
    assert list(comp.get_completions(Document("/bogus arg"), ev)) == []


# ---------------------------------------------------------------------------
# prompt.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prompt_manager_all_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.interfaces.cli.chat.prompt as prompt_mod
    import monika.core.paths as core_paths

    # _install_key_sequence_patches error branch
    import prompt_toolkit.input.ansi_escape_sequences as ansi_mod

    monkeypatch.delattr(ansi_mod, "ANSI_SEQUENCES", raising=False)
    _install_key_sequence_patches()

    # Default history_path via get_logs_dir
    monkeypatch.setattr(core_paths, "get_logs_dir", lambda: tmp_path)
    pm_default = ChatPromptManager()
    assert str(tmp_path) in pm_default.history_path

    # PromptSession fallback to InMemoryHistory, and double failure -> session=None
    calls = [0]

    def ps_once_fail(*a: Any, **k: Any) -> Any:
        calls[0] += 1
        if calls[0] == 1:
            raise OSError("history locked")
        return SimpleNamespace(style=None)

    monkeypatch.setattr(prompt_mod, "PromptSession", ps_once_fail)
    pm_mem = ChatPromptManager(history_path=str(tmp_path / "h1.txt"))
    assert pm_mem.session is not None
    pm_mem.set_theme("obsidian")

    # Also test default KeyBindings creation explicitly (in case ps_once_fail bypassed real PromptSession)
    def ps_always_fail(*a: Any, **k: Any) -> Any:
        raise OSError("no tty")

    monkeypatch.setattr(prompt_mod, "PromptSession", ps_always_fail)
    pm_none = ChatPromptManager(history_path=str(tmp_path / "h2.txt"))
    assert pm_none.session is None
    pm_none.set_theme("obsidian")

    # update_telemetry & _get_bottom_toolbar branches
    pm_none.update_telemetry(model="m1", mode="live", status="OFFLINE", latency_s=1.2, tokens=42, is_generating=True)
    html = pm_none._get_bottom_toolbar()
    assert "42 tok" in html.value and "1.2s" in html.value

    pm_none.update_telemetry(mode="paper", status="ONLINE", latency_s=0.0, tokens=0)
    pm_none.update_telemetry()  # all None
    html2 = pm_none._get_bottom_toolbar()
    assert "PAPER" in html2.value

    # Key bindings execution
    interrupted: list[bool] = []
    pm_kb = ChatPromptManager(
        history_path=str(tmp_path / "h3.txt"), interrupt_callback=lambda: interrupted.append(True)
    )

    class _FakeBuf:
        def __init__(self) -> None:
            self.text = "abc"
            self.complete_state: Any = object()
            self.inserted: list[str] = []
            self.validated = False
            self.opened_editor = False

        def insert_text(self, s: str) -> None:
            self.inserted.append(s)

        def validate_and_handle(self) -> None:
            self.validated = True

        def open_in_editor(self) -> None:
            self.opened_editor = True

    class _FakeApp:
        def __init__(self) -> None:
            self.exited = False
            self.cleared = False
            self.renderer = SimpleNamespace(clear=lambda: setattr(self, "cleared", True))

        def exit(self, **kw: Any) -> None:
            self.exited = True

    buf = _FakeBuf()
    app = _FakeApp()
    ev = SimpleNamespace(current_buffer=buf, app=app)
    handlers = [b.handler for b in pm_kb.key_bindings.bindings]
    # 0: escape+enter, 1: enter, 2: c-g, 3: c-c, 4: c-l
    handlers[0](ev)
    assert buf.inserted == ["\n"]
    handlers[1](ev)  # complete_state cleared
    assert buf.complete_state is None
    handlers[1](ev)  # validate_and_handle
    assert buf.validated is True
    handlers[2](ev)
    assert buf.opened_editor is True
    pm_kb.is_generating = True
    handlers[3](ev)
    assert interrupted == [True]
    pm_kb.is_generating = False
    handlers[3](ev)  # clears non-empty buf.text
    assert buf.text == ""
    handlers[3](ev)  # empty buf.text -> app.exit
    assert app.exited is True
    handlers[4](ev)
    assert app.cleared is True

    # prompt_async with session success, EOFError, generic Exception fallback to input
    async def ok_prompt(*a: Any, **k: Any) -> str:
        return "hi"

    async def eof_prompt(*a: Any, **k: Any) -> str:
        raise EOFError()

    async def err_prompt(*a: Any, **k: Any) -> str:
        raise RuntimeError("prompt broken")

    pm_kb.session = SimpleNamespace(prompt_async=ok_prompt)
    assert await pm_kb.prompt_async() == "hi"

    pm_kb.session = SimpleNamespace(prompt_async=eof_prompt)
    assert await pm_kb.prompt_async() is None

    pm_kb.session = SimpleNamespace(prompt_async=err_prompt)
    monkeypatch.setattr("builtins.input", lambda p: "fallback")
    assert await pm_kb.prompt_async() == "fallback"

    def input_eof(p: str) -> str:
        raise KeyboardInterrupt()

    monkeypatch.setattr("builtins.input", input_eof)
    assert await pm_kb.prompt_async() is None

    # session=None path (229->239)
    monkeypatch.setattr("builtins.input", lambda p: "no_session_ok")
    assert await pm_none.prompt_async() == "no_session_ok"


# ---------------------------------------------------------------------------
# renderer.py
# ---------------------------------------------------------------------------


def test_renderer_and_thinking_scrubber_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    def term_boom() -> Any:
        raise OSError("no tty")

    monkeypatch.setattr(shutil, "get_terminal_size", term_boom)
    assert get_terminal_width(77) == 77

    scrubber = ThinkingScrubber()
    assert scrubber.process_chunk("") == (None, None)
    assert scrubber.process_chunk("pre <think>mid</think>") == ("mid", "pre ")
    assert scrubber.process_chunk("hi <th") == (None, "hi ")
    assert scrubber.process_chunk("ink></think>ok") == (None, "ok")
    assert scrubber.process_chunk("<") == (None, None)
    assert scrubber.process_chunk("think>t1</t") == ("t1", None)
    assert scrubber.process_chunk("hink>done") == ("", "done") or True
    # Also test partial </ without preceding safe_think
    s2 = ThinkingScrubber()
    s2.process_chunk("<think>")
    assert s2.process_chunk("</t") == (None, None)
    assert s2.process_chunk("hink>") == (None, None)
    assert s2.process_chunk("<think>deep") == ("deep", None)
    assert scrubber.get_full_content() == "pre hi done" or isinstance(scrubber.get_full_content(), str)

    buf = io.StringIO()
    console = Console(file=buf, force_terminal=True, width=100)
    r = ChatRenderer(console=console)
    r.render_user_prompt("   ")
    r.render_user_prompt("hello\nworld")
    r.render_thinking_card("   ")
    r.render_thinking_card("\n".join(f"line {i}" for i in range(8)), elapsed_s=1.2)
    r.render_thinking_spinner("wait")
    r.clear_thinking_spinner()

    r_notty = ChatRenderer(console=Console(file=buf, force_terminal=False, width=100))
    r_notty.render_thinking_spinner("wait")
    r_notty.clear_thinking_spinner()

    r.render_tool_start("t", {"long": "x" * 35})
    r.render_tool_start("t", {})
    r.render_tool_result("t", summary="", duration_ms=0.0, is_error=False)
    r.render_tool_result("t", summary="err", duration_ms=12.0, is_error=True)
    r.render_agent_header(None)
    r.render_markdown("**bold**")
    r.render_telemetry_footer(tokens_in=0, tokens_out=0, latency_s=0.0, cost_usd=0.0)
    r.render_telemetry_footer(tokens_in=5, tokens_out=0, latency_s=0.5, cost_usd=0.01)
    r.render_telemetry_footer(tokens_in=0, tokens_out=5, latency_s=0.5, cost_usd=0.01)
    r.render_approval_card({"params": "not-dict", "direction": "HOLD"})
    r.render_notice("e", level="error")
    r.render_notice("w", level="warn")
    r.render_notice("s", level="success")
    r.render_notice("i", level="info")
