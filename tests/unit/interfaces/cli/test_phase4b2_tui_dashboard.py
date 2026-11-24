# ==============================================================================
# File: tests/unit/interfaces/cli/test_phase4b2_tui_dashboard.py
# Description: 100% stmt+branch coverage tests for cli/tui_app/ entrypoints, dashboard, actions, plugins_benchmark
# ==============================================================================

from __future__ import annotations

import asyncio
import runpy
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from textual.widgets import DataTable, Input, RichLog, TabbedContent

from monika.interfaces.cli.busy_input import BusyInputBuffer
from monika.interfaces.cli.theme import get_theme
from monika.interfaces.cli.tui_app import TradingDashboard, entrypoints, run_tui
from monika.interfaces.cli.tui_app.controllers.actions import TuiActionDispatcher
from monika.interfaces.cli.tui_app.controllers.plugins_benchmark import TuiPluginsBenchmarkController


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("DASHBOARD_API_KEY", "MONIKA_API_URL", "TRADEAGENT_API_URL", "DASHBOARD_URL"):
        monkeypatch.delenv(k, raising=False)


# ---------------------------------------------------------------------------
# entrypoints.py
# ---------------------------------------------------------------------------


def test_entrypoints_run_tui_and_main(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[bool] = []
    monkeypatch.setattr(TradingDashboard, "run", lambda self: runs.append(True))
    run_tui(api_url="http://127.0.0.1:8000", refresh_interval=3, theme_name="obsidian")
    assert runs == [True]

    monkeypatch.setattr(entrypoints, "TradingDashboard", TradingDashboard)
    runpy.run_module("monika.interfaces.cli.tui_app.entrypoints", run_name="__main__")
    assert len(runs) == 2


# ---------------------------------------------------------------------------
# plugins_benchmark.py & actions.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plugins_benchmark_controller_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.plugins.engine import installer
    from monika.application.services.cli_runtime_service import CliRuntimeService

    notifies: list[tuple[str, str]] = []
    pushed: list[Any] = []
    table_plug = SimpleNamespace(
        row_count=0,
        cursor_row=0,
        cursor_coordinate=(0, 0),
        clear=lambda: None,
        add_row=lambda *a, **k: None,
        coordinate_to_cell_key=lambda c: SimpleNamespace(row_key=SimpleNamespace(value="p1")),
    )
    table_bench = SimpleNamespace(row_count=0, clear=lambda: None, add_row=lambda *a, **k: None)
    tabs = SimpleNamespace(active="tab_overview")

    app = SimpleNamespace(
        standalone=False,
        api_url="http://127.0.0.1:8000",
        api_key="k1",
        _is_input_focused=lambda: False,
        notify=lambda msg, severity="information": notifies.append((msg, severity)),
        push_screen=lambda scr, cb=None: pushed.append((scr, cb)),
        query_one=lambda sel, *a: {"#plugins_table": table_plug, "#benchmark_table": table_bench, "#main_tabs": tabs}[
            sel
        ],
    )
    ctrl = TuiPluginsBenchmarkController(app)

    # Benchmark REST 200, dedup, non-200, exception
    class _BResp:
        def __init__(self, status: int, data: Any) -> None:
            self.status = status
            self._data = data

        async def json(self) -> Any:
            return self._data

        async def __aenter__(self) -> _BResp:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

    class _BHTTP:
        def __init__(self, status: int = 200, boom: bool = False) -> None:
            self.status = status
            self.boom = boom

        def get(self, url: str) -> _BResp:
            if self.boom:
                raise RuntimeError("http err")
            return _BResp(
                self.status,
                {
                    "leaderboard": [
                        {
                            "model_name": "m1",
                            "avg_score": 0.8,
                            "pass_rate_pct": 80,
                            "avg_latency_s": 0.5,
                            "avg_cost_usd": 0.01,
                            "total_tasks": 5,
                        }
                    ]
                },
            )

        async def __aenter__(self) -> _BHTTP:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: _BHTTP(200))
    await ctrl.refresh_benchmark_table()
    table_bench.row_count = 1
    await ctrl.refresh_benchmark_table()  # snapshot hit

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: _BHTTP(500))
    await ctrl.refresh_benchmark_table()

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: _BHTTP(boom=True))
    await ctrl.refresh_benchmark_table()

    # Benchmark DB standalone: empty & populated & dedup
    app.standalone = True
    monkeypatch.setattr(
        CliRuntimeService,
        "get_latest_benchmark_results",
        staticmethod(lambda: asyncio.sleep(0, result={"results": []})),
    )
    await ctrl.refresh_benchmark_table()

    db_rows = [
        {"model_name": "m1", "overall_score": 0.8, "cost_usd": 0.01, "latency_s": 0.5, "error": None},
        {"model_name": "m1", "overall_score": 0.5, "cost_usd": 0.01, "latency_s": 0.5, "error": None},
        {"model_name": "m2", "overall_score": None, "error": "err"},
    ]
    monkeypatch.setattr(
        CliRuntimeService,
        "get_latest_benchmark_results",
        staticmethod(lambda: asyncio.sleep(0, result={"results": db_rows})),
    )
    table_bench.row_count = 0
    await ctrl.refresh_benchmark_table()
    table_bench.row_count = 1
    await ctrl.refresh_benchmark_table()  # snapshot hit

    # Plugins table: uncached, cached, dedup, exception
    plugs = [
        {
            "id": "p1",
            "name": "Plug1",
            "category": "cat",
            "version": "1.0",
            "origin": "core",
            "enabled": True,
            "status": "ACTIVE",
            "description": "short",
            "can_toggle": False,
        },
        {
            "id": "p2",
            "name": "Plug2",
            "category": "cat",
            "version": "1.0",
            "origin": "comm",
            "enabled": False,
            "status": "DEGRADED: x",
            "description": "x" * 60,
            "can_toggle": True,
        },
        {
            "id": "p3",
            "name": "Plug3",
            "category": "cat",
            "version": "1.0",
            "origin": "comm",
            "enabled": False,
            "status": "DISABLED",
            "description": "",
            "can_toggle": True,
        },
    ]
    monkeypatch.setattr(installer, "list_all_plugins_status", lambda: plugs)
    await ctrl.refresh_plugins_table(force=True)
    table_plug.row_count = 3
    await ctrl.refresh_plugins_table(force=False)  # cached + snapshot hit

    monkeypatch.setattr(installer, "list_all_plugins_status", lambda: (_ for _ in ()).throw(RuntimeError("plug err")))
    await ctrl.refresh_plugins_table(force=True)

    # action_toggle_plugin
    monkeypatch.setattr(installer, "list_all_plugins_status", lambda: plugs)
    app._is_input_focused = lambda: True
    await ctrl.action_toggle_plugin()
    ctrl.action_install_plugin()
    app._is_input_focused = lambda: False

    # Not on tab_plugins -> switches tab
    await ctrl.action_toggle_plugin()
    assert tabs.active == "tab_plugins"

    # cursor_row is None
    table_plug.cursor_row = None
    await ctrl.action_toggle_plugin()
    table_plug.cursor_row = 0

    # falsy row_key.value
    table_plug.coordinate_to_cell_key = lambda c: SimpleNamespace(row_key=SimpleNamespace(value=None))
    await ctrl.action_toggle_plugin()

    # can_toggle=False
    table_plug.coordinate_to_cell_key = lambda c: SimpleNamespace(row_key=SimpleNamespace(value="p1"))
    await ctrl.action_toggle_plugin()

    # can_toggle=True: ok=True & ok=False
    table_plug.coordinate_to_cell_key = lambda c: SimpleNamespace(row_key=SimpleNamespace(value="p2"))
    monkeypatch.setattr(installer, "toggle_plugin_state", lambda pid, cat, en: (True, "toggled"))
    await ctrl.action_toggle_plugin()
    monkeypatch.setattr(installer, "toggle_plugin_state", lambda pid, cat, en: (False, "fail"))
    await ctrl.action_toggle_plugin()

    # Missing plugin_id & exception
    table_plug.coordinate_to_cell_key = lambda c: SimpleNamespace(row_key=SimpleNamespace(value="missing"))
    await ctrl.action_toggle_plugin()
    table_plug.coordinate_to_cell_key = lambda c: (_ for _ in ()).throw(RuntimeError("coord err"))
    await ctrl.action_toggle_plugin()

    # action_install_plugin & modal closed callback
    ctrl.action_install_plugin()
    assert len(pushed) == 1
    await ctrl._on_plugin_install_modal_closed(None)


@pytest.mark.asyncio
async def test_actions_controller_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.services.cli_runtime_service import CliRuntimeService
    import monika.core.config.settings as cfg_settings
    import monika.interfaces.cli.context as cli_ctx

    # _resolve_api_base_url branches
    app_url = SimpleNamespace(api_url="http://x:1/", settings=None)
    assert TuiActionDispatcher(app_url)._resolve_api_base_url() == "http://x:1"

    app_dash_url = SimpleNamespace(api_url="", settings={"dashboard": {"url": "http://y:2/"}})
    assert TuiActionDispatcher(app_dash_url)._resolve_api_base_url() == "http://y:2"

    app_port = SimpleNamespace(api_url=None, settings={"dashboard": {"port": 9000}})
    assert TuiActionDispatcher(app_port)._resolve_api_base_url() == "http://127.0.0.1:9000"

    app_empty_dash = SimpleNamespace(api_url=None, settings={"dashboard": {}})
    assert TuiActionDispatcher(app_empty_dash)._resolve_api_base_url().startswith("http://")

    import monika.interfaces.cli.tui_app.controllers.actions as actions_mod

    monkeypatch.setattr(actions_mod, "load_settings", lambda: (_ for _ in ()).throw(RuntimeError("no yaml")))
    app_fallback = SimpleNamespace(api_url=None, settings=None)
    assert TuiActionDispatcher(app_fallback)._resolve_api_base_url().startswith("http://")
    monkeypatch.setattr(actions_mod, "load_settings", lambda: {"trading": {"mode": "paper"}})

    # safe_write_log without ws_client (screen_stack & error)
    logs: list[str] = []
    app_nolog = SimpleNamespace(
        screen_stack=[SimpleNamespace(query_one=lambda s, t: SimpleNamespace(write=logs.append))]
    )
    TuiActionDispatcher(app_nolog).safe_write_log("hi")
    assert logs == ["hi"]
    TuiActionDispatcher(
        SimpleNamespace(screen_stack=None, query_one=lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    ).safe_write_log("err")

    # Full action tests on mock app
    class _AResp:
        def __init__(self, status: int) -> None:
            self.status = status

        async def __aenter__(self) -> _AResp:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

    class _AHTTP:
        def __init__(self, status: int = 200, boom: bool = False) -> None:
            self.closed = False
            self.status = status
            self.boom = boom

        def post(self, *a: Any, **kw: Any) -> _AResp:
            if self.boom:
                raise RuntimeError("post err")
            return _AResp(self.status)

        async def close(self) -> None:
            self.closed = True

    act_log = SimpleNamespace(lines=[], clear=lambda: None, write=lambda m: act_log.lines.append(m))
    inline_log = SimpleNamespace(lines=[], write=lambda m: inline_log.lines.append(m))
    cmd_inp = SimpleNamespace(value="", focus=lambda: None)
    tabs = SimpleNamespace(active="tab_overview")
    app = SimpleNamespace(
        api_url="http://127.0.0.1:8000",
        api_key="k",
        standalone=False,
        theme_pack=get_theme(),
        daily_pnl=0.0,
        kill_switch=False,
        system_paused=False,
        vix=None,
        busy_buffer=BusyInputBuffer(),
        _inline_chat_agent=None,
        _is_input_focused=lambda: False,
        refresh_data=lambda: asyncio.sleep(0),
        _refresh_status_bar=lambda: None,
        _track_task=lambda t: t,
        notify=lambda *a, **k: None,
        exit=lambda: None,
        action_help=lambda: None,
        action_chat=lambda: asyncio.sleep(0),
        action_tab_plugins=lambda: None,
        set_theme=lambda th: th == "obsidian",
        push_screen=lambda scr, cb: cb(True),
        nav_ctrl=SimpleNamespace(switch_to=lambda *a, **k: None),
        query_one=lambda sel, *a: {
            "#activity_log": act_log,
            "#inline_chat_log": inline_log,
            "#cmd_input": cmd_inp,
            "#main_tabs": tabs,
        }[sel],
    )
    disp = TuiActionDispatcher(app)

    # dispatch_steer: REST 200, REST 500 -> DB ok, DB error, & standalone=True
    disp._http_session = _AHTTP(200)
    await disp.dispatch_steer("go")
    disp._http_session = _AHTTP(500)
    monkeypatch.setattr(CliRuntimeService, "inject_tui_steer", staticmethod(lambda m, mode: asyncio.sleep(0)))
    await disp.dispatch_steer("go2")
    app.standalone = True
    monkeypatch.setattr(CliRuntimeService, "resume_trading", staticmethod(lambda **kw: asyncio.sleep(0)))
    await disp.dispatch_steer("go_standalone")
    await disp._resume_trading()
    app.standalone = False
    monkeypatch.setattr(
        CliRuntimeService,
        "inject_tui_steer",
        staticmethod(lambda m, mode: (_ for _ in ()).throw(RuntimeError("db err"))),
    )
    await disp.dispatch_steer("go3")

    # action_pause: input focused skip, standalone, API 500 & DB error + notify error
    app._is_input_focused = lambda: True
    await disp.action_pause(force_hotkey=False)
    disp.action_kill(force_hotkey=False)
    app._is_input_focused = lambda: False

    app.standalone = True
    monkeypatch.setattr(CliRuntimeService, "pause_trading", staticmethod(lambda **kw: asyncio.sleep(0)))
    await disp.action_pause(force_hotkey=True)

    app.standalone = False
    disp._http_session = _AHTTP(500)
    monkeypatch.setattr(
        CliRuntimeService, "pause_trading", staticmethod(lambda **kw: (_ for _ in ()).throw(RuntimeError("db fail")))
    )
    app.notify = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("notify err"))
    await disp.action_pause(force_hotkey=True)

    # action_kill & execute_kill
    disp.action_kill(force_hotkey=True)
    app.push_screen = lambda scr, cb: cb(False)
    disp.action_kill(force_hotkey=True)
    await asyncio.sleep(0)

    monkeypatch.setattr(cli_ctx, "latch_disk_kill_switch", lambda r: False)
    monkeypatch.setattr(
        CliRuntimeService, "emergency_kill", staticmethod(lambda **kw: (_ for _ in ()).throw(RuntimeError("db kill")))
    )
    await disp.execute_kill()

    monkeypatch.setattr(cli_ctx, "latch_disk_kill_switch", lambda r: True)
    monkeypatch.setattr(CliRuntimeService, "emergency_kill", staticmethod(lambda **kw: asyncio.sleep(0)))
    disp._http_session = _AHTTP(200)
    await disp.execute_kill()

    # execute_palette_command all cases
    for pcmd in (None, "overview", "pause", "resume", "kill", "refresh", "help", "quit", "theme", "unknown"):
        monkeypatch.setattr(CliRuntimeService, "resume_trading", staticmethod(lambda **kw: asyncio.sleep(0)))
        await disp.execute_palette_command(pcmd)

    # theme palette command query error & _resume_trading API error
    app.standalone = False
    disp._http_session = _AHTTP(boom=True)
    await disp._resume_trading()
    orig_q = app.query_one
    app.query_one = lambda *a: (_ for _ in ()).throw(RuntimeError("no inp"))
    await disp.execute_palette_command("theme")
    app.query_one = orig_q

    # send_inline_chat: init ChatAgent, pending truthy & None, exception
    import monika.application.agent.chat_agent as chat_agent_mod

    class _FakeInlineAgent:
        async def handle(self, p: str) -> tuple[str, Any]:
            return "reply", SimpleNamespace(description="buy")

    monkeypatch.setattr(actions_mod, "load_settings", lambda: {"trading": {"mode": "paper"}})
    monkeypatch.setattr(chat_agent_mod, "ChatAgent", lambda **kw: _FakeInlineAgent())
    await disp.send_inline_chat("hello")
    app._inline_chat_agent = SimpleNamespace(handle=lambda p: asyncio.sleep(0, result=("ok", None)))
    await disp.send_inline_chat("hello2")
    app._inline_chat_agent = SimpleNamespace(handle=lambda p: (_ for _ in ()).throw(RuntimeError("chat fail")))
    await disp.send_inline_chat("hello3")

    # handle_input_submitted all commands
    class _Evt:
        def __init__(self, v: str) -> None:
            self.value = v
            self.input = SimpleNamespace(value=v)

    monkeypatch.setattr(
        CliRuntimeService,
        "get_tui_active_sessions_summary",
        staticmethod(lambda limit=5: asyncio.sleep(0, result=[{"session_id": "s1", "count": 2}])),
    )
    monkeypatch.setattr(cli_ctx, "resolve_api_headers", lambda **kw: {})
    import monika.interfaces.cli.commands.config_ctrl as cfg_ctrl

    monkeypatch.setattr(cfg_ctrl, "_mask_config_secrets", lambda c: {"trading": {"mode": "paper"}})
    for cmd_str in (
        "",
        "help",
        "q",
        "p",
        "res",
        "k",
        "c",
        "c analyze",
        "r",
        "clear",
        "s",
        "theme",
        "theme obsidian",
        "theme bad",
        "steer go",
        "queue next",
        "dequeue",
        "config",
        "config trading.mode",
        "config missing.key",
        "sessions",
        "logs",
        "plugin",
        "free_steer_msg",
    ):
        await disp.handle_input_submitted(_Evt(cmd_str))
    await asyncio.sleep(0)

    # tab_chat routing & errors in clear/sessions/config
    tabs.active = "tab_chat"
    await disp.handle_input_submitted(_Evt("ask something"))
    tabs.active = "tab_overview"

    monkeypatch.setattr(
        CliRuntimeService,
        "get_tui_active_sessions_summary",
        staticmethod(lambda limit=5: (_ for _ in ()).throw(RuntimeError("sess err"))),
    )
    await disp.handle_input_submitted(_Evt("sessions"))
    monkeypatch.setattr(actions_mod, "load_settings", lambda: (_ for _ in ()).throw(RuntimeError("cfg err")))
    await disp.handle_input_submitted(_Evt("config"))
    app.query_one = lambda *a: (_ for _ in ()).throw(RuntimeError("no log"))
    await disp.handle_input_submitted(_Evt("clear"))

    # _get_http_session & close
    disp._http_session = None
    sess = await disp._get_http_session()
    assert sess is not None
    await disp.close()


# ---------------------------------------------------------------------------
# dashboard.py (Headless Textual run_test)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_full_lifecycle_and_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.interfaces.cli.tui_app.dashboard as dashboard_mod

    monkeypatch.setattr(dashboard_mod, "load_settings", lambda: (_ for _ in ()).throw(RuntimeError("no cfg")))

    # Prevent real network/DB/background loops during dashboard mount
    from monika.interfaces.cli.tui_app.controllers.data_sync import TuiDataSyncController
    from monika.interfaces.cli.tui_app.controllers.ws_client import TuiWsClient

    monkeypatch.setattr(
        TuiDataSyncController,
        "fetch_overview_data",
        lambda self: asyncio.sleep(
            0, result={"source": "db", "overview": {}, "positions": [], "activity": [], "tokens": {}, "signals": []}
        ),
    )
    monkeypatch.setattr(
        TuiDataSyncController,
        "fetch_data_from_db",
        lambda self: asyncio.sleep(
            0, result={"source": "db", "overview": {}, "positions": [], "activity": [], "tokens": {}, "signals": []}
        ),
    )
    monkeypatch.setattr(TuiWsClient, "run", lambda self: asyncio.sleep(0))
    monkeypatch.setattr(
        TuiPluginsBenchmarkController, "refresh_plugins_table", lambda self, force=False: asyncio.sleep(0)
    )
    monkeypatch.setattr(TuiPluginsBenchmarkController, "refresh_benchmark_table", lambda self: asyncio.sleep(0))

    # 1. Narrow (<130) & standalone=False
    app = TradingDashboard(standalone=False, theme_name=None, refresh_interval=60)
    async with app.run_test(size=(100, 35)) as pilot:
        await pilot.pause()

        # Cover _track_task with exception & cancelled
        async def fail_coro() -> None:
            raise RuntimeError("task boom")

        t_fail = app._track_task(asyncio.create_task(fail_coro()))
        await asyncio.sleep(0.02)
        assert t_fail.done()

        # Tab & action delegates
        app.action_switch_tab()
        app.action_prev_tab()
        app.action_tab_overview()
        app.action_tab_analysis()
        app.action_tab_signals()
        app.action_tab_risk()
        app.action_tab_performance()
        app.action_tab_market()
        app.action_tab_plugins()
        app.action_tab_benchmark()
        app.action_tab_chat()
        app.set_theme("obsidian", persist=False)
        await app.action_refresh()
        await app._fetch_overview_data()
        await app._fetch_data_from_db()
        await app._handle_ws_event({"type": "unknown", "payload": {}})
        await app._dispatch_steer("hi")

        # Dequeue empty & populated
        app.action_dequeue()
        from monika.interfaces.cli.busy_input import InputDelivery

        app.busy_buffer.submit("queued msg", InputDelivery.STEER)
        app.action_dequeue()

        # _get_action_ctrl when None
        delattr(app, "action_ctrl")
        assert app._get_action_ctrl() is not None

        # Help, command palette + callback, toggle/install plugin, chat, pause, kill, focus/blur, quit
        app.action_help()
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()

        app.action_command_palette()
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()

        # Trigger palette callback directly with cmd
        pushed_cbs: list[Any] = []
        orig_push = app.push_screen
        app.push_screen = lambda scr, callback=None: pushed_cbs.append(callback)
        app.action_command_palette()
        pushed_cbs[0]("overview")
        pushed_cbs[0](None)
        app.push_screen = orig_push

        await app.action_focus_input()
        assert app._is_input_focused() is True
        await app.action_quit()  # blocked while input focused
        await app.action_refresh()  # blocked while input focused
        await app.action_chat()  # blocked while input focused
        await app.action_blur_input()
        assert app._is_input_focused() is False

        # Mock ChatScreen for action_chat
        import monika.interfaces.cli.tui_chat as tui_chat_mod

        monkeypatch.setattr(tui_chat_mod, "ChatScreen", lambda **kw: SimpleNamespace(is_modal=True))
        app.push_screen = lambda scr, callback=None: asyncio.sleep(0)
        await app.action_chat()
        app.push_screen = orig_push

        monkeypatch.setattr(app.action_ctrl, "action_pause", lambda force_hotkey=False: asyncio.sleep(0))
        monkeypatch.setattr(app.action_ctrl, "action_kill", lambda force_hotkey=False: None)
        monkeypatch.setattr(app.action_ctrl, "execute_kill", lambda: asyncio.sleep(0))
        monkeypatch.setattr(app.action_ctrl, "send_inline_chat", lambda p: asyncio.sleep(0))
        monkeypatch.setattr(app.pb_ctrl, "action_toggle_plugin", lambda: asyncio.sleep(0))
        monkeypatch.setattr(app.pb_ctrl, "action_install_plugin", lambda: None)

        await app.action_toggle_pause()
        await app.action_toggle_pause_force()
        app.action_emergency_kill()
        app.action_emergency_kill_force()
        await app._execute_kill()
        await app._send_inline_chat("hi")
        await app.action_toggle_plugin()
        app.action_install_plugin()
        await app.on_input_submitted(Input.Submitted(app.query_one("#cmd_input", Input), ""))
        app._scheduled_refresh()

        # Leave a pending task to exercise on_unmount cancel loop
        app._ws_task = asyncio.create_task(asyncio.sleep(10))
        app._track_task(asyncio.create_task(asyncio.sleep(10)))
        monkeypatch.setattr(app, "_is_input_focused", lambda: False)
        await app.action_quit()
        await app.action_force_quit()

    # 2. Wide (>=130) & standalone=True & size.width==0 & done background task on unmount
    app_wide = TradingDashboard(standalone=True, theme_name="obsidian", refresh_interval=60)
    async with app_wide.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app_wide._positions_narrow_mode is False
        done_task = asyncio.create_task(asyncio.sleep(0))
        await done_task
        app_wide._background_tasks.add(done_task)
        app_wide._ws_task = done_task

    # Also exercise on_mount when size.width == 0
    mock_widget = SimpleNamespace(
        clear=lambda **k: None,
        add_columns=lambda *a: None,
        add_row=lambda *a, **k: None,
        write=lambda *a: None,
        cursor_type="row",
    )

    class _ZeroApp(TradingDashboard):
        @property
        def size(self) -> Any:
            return SimpleNamespace(width=0)

    z = _ZeroApp(standalone=True, theme_name="obsidian")
    z.query_one = lambda sel, *a: mock_widget
    z.set_focus = lambda *a: None
    z.set_interval = lambda *a: None
    z.refresh_data = lambda: asyncio.sleep(0)
    z.refresh_plugins_table = lambda: asyncio.sleep(0)
    z.refresh_benchmark_table = lambda: asyncio.sleep(0)
    await z.on_mount()
    for t in list(z._background_tasks):
        await t
