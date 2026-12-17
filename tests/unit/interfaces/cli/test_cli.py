"""
Unit Tests for Trading Agent CLI Entrypoint (cli/main.py).
"""

import pytest
import yaml
from unittest.mock import ANY, AsyncMock, MagicMock, patch
from tests.conftest import create_mock_async_session
from monika.interfaces.cli.main import parse_args, _acli_run


def test_cli_parse_args_defaults():
    """Verify default CLI arguments."""
    args = parse_args([])
    assert args.mode == "paper"
    assert args.config is None


def test_cli_parse_args_custom():
    """Verify custom CLI arguments."""
    args = parse_args(["--mode", "live", "--config", "custom_settings.yaml"])
    assert args.mode == "live"
    assert args.config == "custom_settings.yaml"


@pytest.mark.asyncio
async def test_acli_run_paper_mode():
    """Verify _acli_run properly configures paper mode and calls TradingAgent."""
    args = parse_args(["--mode", "paper"])

    mock_settings = {"trading": {}, "paper_trading": {}}
    mock_agent = MagicMock()
    mock_agent.start = AsyncMock()

    with (
        patch("monika.interfaces.cli.main.acquire_single_instance_lock", return_value=True),
        patch("monika.interfaces.cli.main.load_all_config", return_value=mock_settings),
        patch("monika.interfaces.cli.main.init_db", AsyncMock()),
        patch("monika.interfaces.cli.main.run_startup_checks", AsyncMock(return_value=True)),
        patch("monika.interfaces.cli.main.TradingAgent", return_value=mock_agent) as MockAgentClass,
    ):
        await _acli_run(args)

        # Verify TradingAgent instantiation
        MockAgentClass.assert_called_once_with(settings=mock_settings, dry_run=True, container=ANY)
        assert mock_settings["paper_trading"]["enabled"] is True
        mock_agent.start.assert_awaited_once()


@pytest.mark.asyncio
async def test_acli_run_live_mode():
    """Verify _acli_run properly configures live mode with dry_run=False."""
    args = parse_args(["--mode", "live", "--confirm-live"])

    mock_settings = {"trading": {}}
    mock_agent = MagicMock()
    mock_agent.start = AsyncMock()

    with (
        patch("monika.interfaces.cli.main.acquire_single_instance_lock", return_value=True),
        patch("monika.interfaces.cli.main.load_all_config", return_value=mock_settings),
        patch("monika.interfaces.cli.main.init_db", AsyncMock()),
        patch("monika.interfaces.cli.main.run_startup_checks", AsyncMock(return_value=True)),
        patch("monika.interfaces.cli.main.TradingAgent", return_value=mock_agent) as MockAgentClass,
    ):
        await _acli_run(args)

        # Verify TradingAgent instantiation (must not silently force auto_execute=True)
        MockAgentClass.assert_called_once_with(settings=mock_settings, dry_run=False, container=ANY)
        assert mock_settings["paper_trading"]["enabled"] is False
        assert "auto_execute" not in mock_settings["trading"]
        mock_agent.start.assert_awaited_once()


@pytest.mark.asyncio
async def test_cli_subcommand_status(capsys, db_session, monkeypatch: pytest.MonkeyPatch):
    """Verify _cmd_status prints system configs and open position counts."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db
    from monika.interfaces.cli.main import _cmd_status

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(database_db, "get_engine", lambda: db_session.bind)
    monkeypatch.setattr(database_db, "engine", db_session.bind)

    args = parse_args(["status"])
    await _cmd_status(args)

    captured = capsys.readouterr().out
    assert "AI TRADING AGENT STATUS" in captured
    assert "Open Real Positions" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_pause(capsys):
    """Verify _cmd_pause sets system_paused = true in database."""
    from monika.interfaces.cli.main import _cmd_pause

    args = parse_args(["pause"])

    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()
    mock_cfg = None
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = mock_cfg
    mock_session.execute = AsyncMock(return_value=mock_res)

    with (
        patch("monika.interfaces.cli.main.init_db", AsyncMock()),
        patch("monika.interfaces.cli.main.get_session") as mock_get_sess,
    ):
        mock_get_sess.return_value.__aenter__.return_value = mock_session
        await _cmd_pause(args)

    mock_session.add.assert_called_once()
    mock_session.commit.assert_awaited_once()
    captured = capsys.readouterr().out
    assert "System trading paused successfully" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_resume_with_yes(capsys):
    """Verify _cmd_resume with -y clears pause flags without interactive prompt."""
    from monika.interfaces.cli.main import _cmd_resume

    args = parse_args(["resume", "-y"])

    mock_session = create_mock_async_session()
    mock_cfg = MagicMock()
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = mock_cfg
    mock_session.execute = AsyncMock(return_value=mock_res)

    with (
        patch("monika.interfaces.cli.main.init_db", AsyncMock()),
        patch("monika.interfaces.cli.main.get_session") as mock_get_sess,
    ):
        mock_get_sess.return_value.__aenter__.return_value = mock_session
        await _cmd_resume(args)

    assert mock_cfg.value == "false"
    mock_session.commit.assert_awaited_once()
    captured = capsys.readouterr().out
    assert "System trading resumed" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_kill(capsys):
    """Verify _cmd_kill with -y sets kill_switch = true."""
    from monika.interfaces.cli.main import _cmd_kill

    args = parse_args(["kill", "-y"])

    mock_session = create_mock_async_session()
    mock_cfg = MagicMock()
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = mock_cfg
    mock_session.execute = AsyncMock(return_value=mock_res)

    mock_http_resp = MagicMock(status=200)
    mock_post_cm = MagicMock()
    mock_post_cm.__aenter__ = AsyncMock(return_value=mock_http_resp)
    mock_post_cm.__aexit__ = AsyncMock(return_value=None)

    mock_http_sess = MagicMock()
    mock_http_sess.post = MagicMock(return_value=mock_post_cm)
    mock_http_sess.__aenter__ = AsyncMock(return_value=mock_http_sess)
    mock_http_sess.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("monika.interfaces.cli.main.init_db", AsyncMock()),
        patch("monika.interfaces.cli.main.get_session") as mock_get_sess,
        patch("aiohttp.ClientSession", return_value=mock_http_sess),
    ):
        mock_get_sess.return_value.__aenter__.return_value = mock_session
        await _cmd_kill(args)

    assert mock_cfg.value == "true"
    mock_session.commit.assert_awaited_once()
    captured = capsys.readouterr().out
    assert "EMERGENCY KILL SWITCH" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_positions(capsys):
    """Verify _cmd_positions prints real and paper positions."""
    from monika.interfaces.cli.main import _cmd_positions

    args = parse_args(["positions"])

    mock_session = create_mock_async_session()
    mock_scalars = MagicMock()
    mock_scalars.all.return_value = []
    mock_res = MagicMock()
    mock_res.scalars.return_value = mock_scalars
    mock_session.execute = AsyncMock(return_value=mock_res)

    with (
        patch("monika.interfaces.cli.main.init_db", AsyncMock()),
        patch("monika.interfaces.cli.main.get_session") as mock_get_sess,
    ):
        mock_get_sess.return_value.__aenter__.return_value = mock_session
        await _cmd_positions(args)

    captured = capsys.readouterr().out
    assert "OPEN REAL POSITIONS" in captured
    assert "OPEN PAPER POSITIONS" in captured


def test_cli_parse_args_tui():
    """Verify parse_args for tui subcommand."""
    args = parse_args(["tui", "--url", "http://127.0.0.1:9000", "--refresh", "10", "--token", "secret123"])
    assert args.command == "tui"
    assert args.url == "http://127.0.0.1:9000"
    assert args.refresh == 10
    assert args.token == "secret123"


def test_cli_parse_args_chat():
    """Verify parse_args for chat subcommand."""
    args = parse_args(["chat", "--model", "analyze", "--offline", "--session-id", "test_sess"])
    assert args.command == "chat"
    assert args.model == "analyze"
    assert args.offline is True
    assert args.session_id == "test_sess"


def test_cli_parse_args_config_show():
    """Verify parse_args for config show."""
    args = parse_args(["config", "show", "trading.risk", "--json"])
    assert args.command == "config"
    assert args.config_action == "show"
    assert args.section == "trading.risk"
    assert args.json is True


def test_cli_parse_args_config_set():
    """Verify parse_args for config set."""
    args = parse_args(["config", "set", "trading.risk.max_daily_drawdown_percent=4.0", "--reason", "audit test"])
    assert args.command == "config"
    assert args.config_action == "set"
    assert args.assignments == ["trading.risk.max_daily_drawdown_percent=4.0"]
    assert args.reason == "audit test"


def test_cli_parse_args_sessions():
    """Verify parse_args for sessions subcommand."""
    args = parse_args(["sessions", "--source", "dashboard", "--limit", "15"])
    assert args.command == "sessions"
    assert args.source == "dashboard"
    assert args.limit == 15


def test_cli_parse_args_logs():
    """Verify parse_args for logs subcommand."""
    args = parse_args(["logs", "-n", "50", "-f", "--category", "trade"])
    assert args.command == "logs"
    assert args.lines == 50
    assert args.follow is True
    assert args.category == "trade"


@pytest.mark.asyncio
async def test_cli_subcommand_config_show(capsys):
    """Verify _cmd_config_show prints configuration sections."""
    from monika.interfaces.cli.main import _cmd_config_show

    args = parse_args(["config", "show", "trading.risk"])

    mock_settings = {
        "trading": {
            "risk": {
                "max_daily_drawdown_percent": 3.0,
                "max_concurrent_positions": 5,
            }
        }
    }

    with patch("monika.interfaces.cli.main.load_settings", return_value=mock_settings):
        await _cmd_config_show(args)

    captured = capsys.readouterr().out
    assert "Configuration: trading.risk" in captured
    assert "max_daily_drawdown_percent" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_config_show_missing_section(capsys):
    """Verify _cmd_config_show handles non-existent section gracefully."""
    from monika.interfaces.cli.main import _cmd_config_show

    args = parse_args(["config", "show", "nonexistent.section"])

    with patch("monika.interfaces.cli.main.load_settings", return_value={"trading": {}}):
        await _cmd_config_show(args)

    captured = capsys.readouterr().out
    assert "not found" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_config_set_validation(tmp_path, capsys):
    """Verify _cmd_config_set validates configuration schema before writing."""
    from monika.interfaces.cli.main import _cmd_config_set

    args = parse_args(["config", "set", "invalid_assignment_without_equals"])
    await _cmd_config_set(args)
    captured = capsys.readouterr().out
    assert "Invalid assignment" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_config_set_local_success(tmp_path, capsys):
    """Verify _cmd_config_set updates configuration file on disk and creates backup."""
    from monika.interfaces.cli.main import _cmd_config_set

    dummy_settings = {
        "trading": {
            "risk": {
                "max_daily_drawdown_percent": 3.0,
                "max_concurrent_positions": 5,
                "max_weekly_drawdown_percent": 8.0,
            }
        }
    }

    dummy_file = tmp_path / "settings.yaml"
    dummy_file.write_text(yaml.dump(dummy_settings), encoding="utf-8")

    args = parse_args(["config", "set", "trading.risk.max_daily_drawdown_percent=4.0", "--config", str(dummy_file)])

    with (
        patch("monika.interfaces.cli.main.load_settings", return_value=dummy_settings),
        patch("monika.interfaces.cli.main.init_db", AsyncMock()),
        patch("monika.interfaces.cli.main.get_session") as mock_sess,
    ):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_sess.return_value.__aenter__.return_value = mock_session
        await _cmd_config_set(args)

    captured = capsys.readouterr().out
    assert "Configuration updated and verified" in captured
    persisted = yaml.safe_load(dummy_file.read_text(encoding="utf-8"))
    assert persisted["trading"]["risk"]["max_daily_drawdown_percent"] == 4.0
    assert (tmp_path / "backups").exists()


@pytest.mark.asyncio
async def test_cli_subcommand_sessions(capsys):
    """Verify _cmd_sessions formats and prints active sessions."""
    from monika.interfaces.cli.main import _cmd_sessions

    args = parse_args(["sessions", "--source", "all"])
    rows = [
        {
            "session_id": "dash:admin",
            "source": "dashboard",
            "message_count": 10,
            "last_active": "2026-11-22T01:00:00",
            "last_message": "Recent message test",
        }
    ]

    with patch(
        "monika.application.services.cli_runtime_service.CliRuntimeService.get_cli_sessions",
        AsyncMock(return_value=rows),
    ) as mock_get_sessions:
        await _cmd_sessions(args)

    captured = capsys.readouterr().out
    assert mock_get_sessions.await_args is not None
    assert mock_get_sessions.await_args.kwargs["source"] == "all"
    assert "Conversation Sessions" in captured
    assert "dash:admin" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_logs(capsys):
    """Verify _cmd_logs fetches and renders activity entries."""
    from monika.interfaces.cli.main import _cmd_logs

    args = parse_args(["logs", "-n", "5"])
    items = [
        {
            "id": 1,
            "timestamp": "2026-11-22T01:00:00",
            "category": "trade",
            "actor": "guardian",
            "description": "Trailing stop modified for EURUSD",
        }
    ]

    with patch(
        "monika.application.services.cli_runtime_service.CliRuntimeService.get_cli_logs",
        AsyncMock(return_value=items),
    ) as mock_get_logs:
        await _cmd_logs(args)

    captured = capsys.readouterr().out
    assert mock_get_logs.await_args is not None
    assert mock_get_logs.await_args.kwargs["lines"] == 5
    assert "TRADE" in captured
    assert "guardian" in captured
    assert "Trailing stop" in captured


@pytest.mark.asyncio
async def test_tui_dashboard_mount():
    """Verify TradingDashboard mounts cleanly in headless mode."""
    from monika.interfaces.cli.tui import TradingDashboard, LiveTickerBanner, StatusBar
    from textual.widgets import DataTable, RichLog, Input

    mock_db_data = {
        "source": "mock",
        "overview": {},
        "positions": [],
        "activity": [],
        "tokens": {},
        "signals": [],
    }
    with (
        patch(
            "monika.interfaces.cli.tui_app.controllers.data_sync.TuiDataSyncController.fetch_data_from_db",
            AsyncMock(return_value=mock_db_data),
        ),
        patch.object(TradingDashboard, "refresh_benchmark_table", AsyncMock()),
        patch.object(TradingDashboard, "refresh_plugins_table", AsyncMock()),
    ):
        app = TradingDashboard(standalone=True)
        async with app.run_test() as pilot:
            # Check widgets mounted
            assert app.query_one("#ticker", LiveTickerBanner) is not None
            assert app.query_one("#positions_table", DataTable) is not None
            assert app.query_one("#activity_log", RichLog) is not None
            assert app.query_one("#status_bar", StatusBar) is not None

            # Verify command execution in TUI
            input_widget = app.query_one("#cmd_input", Input)
            app.post_message(Input.Submitted(input_widget, "help"))
            await pilot.pause(0.1)

            # Check activity log received help
            log = app.query_one("#activity_log", RichLog)
            assert len(log.lines) > 0


@pytest.mark.asyncio
async def test_tui_chat_screen_actions():
    """Verify ChatScreen mounts and actions work properly."""
    from monika.interfaces.cli.tui_chat import ChatScreen
    from textual.app import App, ComposeResult
    from textual.widgets import RichLog, Static

    class DummyChatApp(App):
        def compose(self) -> ComposeResult:
            yield Static("Root")

    app = DummyChatApp()
    async with app.run_test() as pilot:
        chat_screen = ChatScreen(api_url="http://127.0.0.1:8000")
        await app.push_screen(chat_screen)

        transcript = chat_screen.query_one("#transcript", RichLog)
        assert transcript is not None

        # Clear transcript action
        await chat_screen.action_clear_transcript()
        assert len(transcript.lines) > 0


@pytest.mark.asyncio
async def test_cli_subcommand_config_set_api_permission_error(capsys):
    """Verify _cmd_config_set halts on 401/403 API response and does not touch local files."""
    from monika.interfaces.cli.main import _cmd_config_set

    args = parse_args(["config", "set", "trading.risk.max_concurrent_positions=10", "--token", "viewer_token"])

    mock_resp = MagicMock()
    mock_resp.status = 403

    mock_session = create_mock_async_session()
    mock_session.__aenter__.return_value = mock_session
    mock_session.put = AsyncMock(return_value=mock_resp)

    with patch("aiohttp.ClientSession", return_value=mock_session), patch("builtins.open") as mock_file:
        await _cmd_config_set(args)
        # Verify local file was NOT opened for writing
        mock_file.assert_not_called()

    captured = capsys.readouterr().out
    assert "Permission denied" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_config_set_json_list(tmp_path, capsys):
    """Verify _cmd_config_set parses JSON arrays for settings like symbols."""
    from monika.interfaces.cli.main import _cmd_config_set

    dummy_settings = {
        "trading": {
            "symbols": ["EURUSD"],
            "risk": {"max_daily_drawdown_percent": 3.0, "max_concurrent_positions": 5},
        }
    }

    dummy_file = tmp_path / "settings.yaml"
    dummy_file.write_text(yaml.dump(dummy_settings), encoding="utf-8")

    args = parse_args(["config", "set", 'trading.symbols=["EURUSD","XAUUSD"]', "--config", str(dummy_file)])

    with (
        patch("monika.interfaces.cli.main.load_settings", return_value=dummy_settings),
        patch("monika.interfaces.cli.main.init_db", AsyncMock()),
        patch("monika.interfaces.cli.main.get_session") as mock_sess,
    ):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_sess.return_value.__aenter__.return_value = mock_session
        await _cmd_config_set(args)

    captured = capsys.readouterr().out
    assert "Configuration updated and verified" in captured
    persisted = yaml.safe_load(dummy_file.read_text(encoding="utf-8"))
    assert persisted["trading"]["symbols"] == ["EURUSD", "XAUUSD"]


@pytest.mark.asyncio
async def test_cli_subcommand_sessions_source_cli(capsys):
    """Verify _cmd_sessions correctly filters for CLI sessions with source='cli'."""
    from monika.interfaces.cli.main import _cmd_sessions

    args = parse_args(["sessions", "--source", "cli"])
    rows = [
        {
            "session_id": "cli:tui_user",
            "source": "cli",
            "message_count": 5,
            "last_active": "2026-11-22T01:00:00",
            "last_message": "Hello from CLI",
        }
    ]

    with patch(
        "monika.application.services.cli_runtime_service.CliRuntimeService.get_cli_sessions",
        AsyncMock(return_value=rows),
    ) as mock_get_sessions:
        await _cmd_sessions(args)

    captured = capsys.readouterr().out
    assert mock_get_sessions.await_args is not None
    assert mock_get_sessions.await_args.kwargs["source"] == "cli"
    assert "Conversation Sessions" in captured
    assert "cli:tui_user" in captured
    assert "CLI" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_sessions_source_telegram(capsys):
    """Verify _cmd_sessions excludes dashboard and CLI sessions when source='telegram'."""
    from monika.interfaces.cli.main import _cmd_sessions

    args = parse_args(["sessions", "--source", "telegram"])
    rows = [
        {
            "session_id": "123456789",
            "source": "telegram",
            "message_count": 12,
            "last_active": "2026-11-22T01:00:00",
            "last_message": "Telegram message",
        }
    ]

    with patch(
        "monika.application.services.cli_runtime_service.CliRuntimeService.get_cli_sessions",
        AsyncMock(return_value=rows),
    ) as mock_get_sessions:
        await _cmd_sessions(args)

    captured = capsys.readouterr().out
    assert mock_get_sessions.await_args is not None
    assert mock_get_sessions.await_args.kwargs["source"] == "telegram"
    assert "Conversation Sessions" in captured
    assert "123456789" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_logs_with_severity(capsys):
    """Verify _cmd_logs filters by severity level when provided."""
    from monika.interfaces.cli.main import _cmd_logs

    args = parse_args(["logs", "-n", "10", "--level", "error"])
    items = [
        {
            "id": 42,
            "timestamp": "2026-11-22T01:00:00",
            "category": "error",
            "actor": "circuit_breaker",
            "description": "Critical threshold exceeded",
        }
    ]

    with patch(
        "monika.application.services.cli_runtime_service.CliRuntimeService.get_cli_logs",
        AsyncMock(return_value=items),
    ) as mock_get_logs:
        await _cmd_logs(args)

    captured = capsys.readouterr().out
    assert mock_get_logs.await_args is not None
    assert mock_get_logs.await_args.kwargs["severity"] == "error"
    assert mock_get_logs.await_args.kwargs["lines"] == 10
    assert "ERROR" in captured
    assert "circuit_breaker" in captured


@pytest.mark.asyncio
async def test_cli_subcommand_chat_invocation():
    """Verify _cmd_chat passes arguments to run_cli_chat."""
    from monika.interfaces.cli.main import _cmd_chat

    args = parse_args(["chat", "--model", "fast", "--offline", "--session-id", "sess_abc"])

    with patch("monika.interfaces.cli.tui_chat.run_cli_chat", AsyncMock(return_value=None)) as mock_run:
        res = await _cmd_chat(args)
        assert res == 0
        assert mock_run.await_count == 1
        assert mock_run.await_args is not None
        assert mock_run.await_args.kwargs == {
            "api_url": "http://127.0.0.1:8000",
            "api_key": None,
            "session_id": "sess_abc",
            "offline": True,
            "model": "fast",
        }


@pytest.mark.asyncio
async def test_tui_command_bar_autocomplete_and_commands():
    """Verify TUI command bar has autocomplete suggester and handles config, sessions, logs commands."""
    from monika.interfaces.cli.tui import TradingDashboard, LiveTickerBanner, StatusBar
    from textual.widgets import Input, RichLog, DataTable

    mock_db_data = {
        "source": "mock",
        "overview": {},
        "positions": [],
        "activity": [],
        "tokens": {},
        "signals": [],
    }
    with (
        patch(
            "monika.interfaces.cli.tui_app.controllers.data_sync.TuiDataSyncController.fetch_data_from_db",
            AsyncMock(return_value=mock_db_data),
        ),
        patch.object(TradingDashboard, "refresh_benchmark_table", AsyncMock()),
        patch.object(TradingDashboard, "refresh_plugins_table", AsyncMock()),
    ):
        app = TradingDashboard(standalone=True)
        async with app.run_test() as pilot:
            input_widget = app.query_one("#cmd_input", Input)

            # 1. Check autocomplete suggester is attached
            assert input_widget.suggester is not None

            # 2. Test navigation actions
            await app.action_focus_input()
            await pilot.pause(0.05)
            assert input_widget.has_focus

            await app.action_blur_input()
            await pilot.pause(0.05)
            assert not input_widget.has_focus

            # 3. Test config command in TUI
            app.post_message(Input.Submitted(input_widget, "config trading.risk"))
            await pilot.pause(0.1)

            # 4. Test sessions command in TUI
            with patch("monika.infrastructure.database.db.get_session") as mock_get_sess:
                mock_sess = AsyncMock()
                mock_res = MagicMock()
                mock_res.all.return_value = []
                mock_sess.execute.return_value = mock_res
                mock_get_sess.return_value.__aenter__.return_value = mock_sess
                app.post_message(Input.Submitted(input_widget, "sessions"))
                await pilot.pause(0.1)

            # 5. Test logs command in TUI
            app.post_message(Input.Submitted(input_widget, "logs"))
            await pilot.pause(0.1)

            log = app.query_one("#activity_log", RichLog)
            assert len(log.lines) > 0


@pytest.mark.asyncio
async def test_tui_ws_event_tick_preserves_position_counts():
    """Verify _handle_ws_event with tick updates quotes and preserves real/paper position counts."""
    from monika.interfaces.cli.tui import TradingDashboard, LiveTickerBanner

    mock_db_data = {
        "source": "mock",
        "overview": {},
        "positions": [],
        "activity": [],
        "tokens": {},
        "signals": [],
    }
    with (
        patch(
            "monika.interfaces.cli.tui_app.controllers.data_sync.TuiDataSyncController.fetch_data_from_db",
            AsyncMock(return_value=mock_db_data),
        ),
        patch.object(TradingDashboard, "refresh_benchmark_table", AsyncMock()),
        patch.object(TradingDashboard, "refresh_plugins_table", AsyncMock()),
    ):
        app = TradingDashboard(standalone=True)
        async with app.run_test() as pilot:
            # Simulate populated counts
            app.real_count = 3
            app.paper_count = 5

            # Handle a tick event
            tick_event = {
                "type": "tick",
                "payload": {"symbol": "EURUSD", "bid": 1.0875},
            }
            await app._handle_ws_event(tick_event)
            await pilot.pause(0.1)

            # Verify quote updated
            assert app._quotes.get("EURUSD") == 1.0875
            # Verify counts preserved on self
            assert app.real_count == 3
            assert app.paper_count == 5


@pytest.mark.asyncio
async def test_tui_chat_screen_streaming():
    """Verify ChatScreen token streaming updates streaming_output widget and finalizes to transcript."""
    from monika.interfaces.cli.tui_chat import ChatScreen
    from textual.app import App, ComposeResult
    from textual.widgets import RichLog, Static

    class DummyChatApp(App):
        def compose(self) -> ComposeResult:
            yield Static("Root")

    app = DummyChatApp()
    async with app.run_test() as pilot:
        chat_screen = ChatScreen(api_url="http://127.0.0.1:8000")
        await app.push_screen(chat_screen)

        streaming_widget = chat_screen.query_one("#streaming_output", Static)
        assert streaming_widget is not None

        # Test local turn execution with live streaming to streaming_output
        mock_agent = MagicMock()
        mock_agent.handle = AsyncMock(return_value=("This is a streaming test reply.", None))
        chat_screen._local_agent = mock_agent

        await chat_screen._run_local_turn("Hello agent")
        await pilot.pause(0.1)

        # Verify streaming widget was cleared after completion
        assert str(streaming_widget.render()) == ""

        # Verify transcript contains completed reply
        transcript = chat_screen.query_one("#transcript", RichLog)
        assert len(transcript.lines) > 0


@pytest.mark.asyncio
async def test_run_cli_chat_fallback_on_ws_disconnect(capsys):
    """Verify run_cli_chat lazily instantiates local_agent when WebSocket drops mid-session."""
    from monika.interfaces.cli.tui_chat import run_cli_chat
    from monika.interfaces.cli.chat.prompt import ChatPromptManager

    mock_agent = MagicMock()
    mock_agent.handle = AsyncMock(return_value=("Fallback response from local agent", None))

    inputs = ["Test message", "/exit"]

    with (
        patch.object(ChatPromptManager, "prompt_async", AsyncMock(side_effect=inputs)),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=mock_agent),
        patch("monika.core.config.settings.load_settings", return_value={}),
    ):
        # Run with offline=True to trigger local engine directly
        await run_cli_chat(offline=True)

    captured = capsys.readouterr().out
    assert mock_agent.handle.await_count == 1
    assert mock_agent.handle.await_args is not None
    assert mock_agent.handle.await_args.args == ("Test message",)
    assert "Fallback response from local agent" in captured


def test_is_ws_alive():
    """Verify is_ws_alive handles None, closed, closing transport, and open transport."""
    from monika.interfaces.cli.tui_chat import is_ws_alive

    # 1. None
    assert is_ws_alive(None) is False

    # 2. ws.closed == True
    mock_ws = MagicMock()
    mock_ws.closed = True
    assert is_ws_alive(mock_ws) is False

    # 3. ws.closed == False, but transport is closing (idle timeout scenario)
    mock_ws.closed = False
    mock_writer = MagicMock()
    mock_transport = MagicMock()
    mock_transport.is_closing.return_value = True
    mock_writer.transport = mock_transport
    mock_ws._writer = mock_writer
    assert is_ws_alive(mock_ws) is False

    # 4. ws fully alive
    mock_transport.is_closing.return_value = False
    assert is_ws_alive(mock_ws) is True


@pytest.mark.asyncio
async def test_tui_chat_auto_reconnect_on_stale_ws():
    """Verify ChatScreen automatically reconnects when sending on a stale/closing WebSocket."""
    from monika.interfaces.cli.tui_chat import ChatScreen
    import aiohttp

    chat_screen = ChatScreen(api_url="http://127.0.0.1:8000")

    # Setup stale ws: closed=False but transport.is_closing()=True
    stale_ws = MagicMock()
    stale_ws.closed = False
    stale_writer = MagicMock()
    stale_transport = MagicMock()
    stale_transport.is_closing.return_value = True
    stale_writer.transport = stale_transport
    stale_ws._writer = stale_writer
    chat_screen._ws = stale_ws

    # New fresh ws
    fresh_ws = MagicMock()
    fresh_ws.closed = False
    fresh_ws.send_json = AsyncMock()
    fresh_msg = MagicMock()
    fresh_msg.type = aiohttp.WSMsgType.TEXT
    fresh_msg.data = '{"type": "complete", "text": "OK reply"}'
    fresh_ws.receive = AsyncMock(side_effect=[MagicMock(), fresh_msg])

    mock_http_session = MagicMock()
    mock_http_session.ws_connect = AsyncMock(return_value=fresh_ws)
    mock_http_session.close = AsyncMock()

    with (
        patch("aiohttp.ClientSession", return_value=mock_http_session),
        patch.object(chat_screen, "query_one") as mock_query,
    ):
        mock_log = MagicMock()
        mock_query.return_value = mock_log

        await chat_screen._run_ws_turn("Halo Monika")

        assert chat_screen._ws is fresh_ws
        assert mock_http_session.ws_connect.await_count == 1
        assert fresh_ws.send_json.await_args is not None
        assert fresh_ws.send_json.await_args.args == ({"type": "message", "text": "Halo Monika"},)
        written_text = " ".join(str(c.args[0]) for c in mock_log.write.call_args_list if c.args)
        assert "OK reply" in written_text


@pytest.mark.asyncio
async def test_tui_chat_fallback_to_local_on_ws_error():
    """Verify ChatScreen falls back to local execution if WebSocket connection permanently fails."""
    from monika.interfaces.cli.tui_chat import ChatScreen

    chat_screen = ChatScreen(api_url="http://127.0.0.1:8000")
    chat_screen._ws = None
    local_agent = MagicMock()
    local_agent.handle = AsyncMock(return_value=("Local fallback reply", None))
    chat_screen._local_agent = local_agent

    failing_session = MagicMock()
    failing_session.ws_connect = AsyncMock(side_effect=ConnectionError("Dashboard offline"))
    failing_session.close = AsyncMock()

    with (
        patch("aiohttp.ClientSession", return_value=failing_session),
        patch.object(chat_screen, "query_one") as mock_query,
    ):
        mock_query.return_value = MagicMock()

        await chat_screen._run_ws_turn("Test fallback")

        assert chat_screen._ws is None
        assert local_agent.handle.await_count == 1
        assert local_agent.handle.await_args is not None
        assert local_agent.handle.await_args.args == ("Test fallback",)


@pytest.mark.asyncio
async def test_tui_chat_action_interrupt_via_ws():
    """Verify action_interrupt sends interrupt JSON signal through active WebSocket."""
    from monika.interfaces.cli.tui_chat import ChatScreen

    chat_screen = ChatScreen(api_url="http://127.0.0.1:8000")
    mock_ws = MagicMock()
    mock_ws.closed = False
    mock_ws._writer = MagicMock()
    mock_ws._writer.transport = MagicMock()
    mock_ws._writer.transport.is_closing.return_value = False
    mock_ws.send_json = AsyncMock()
    chat_screen._ws = mock_ws

    with patch.object(chat_screen, "query_one") as mock_query:
        mock_log = MagicMock()
        mock_query.return_value = mock_log
        await chat_screen.action_interrupt()

        assert mock_ws.send_json.await_args is not None
        assert mock_ws.send_json.await_args.args == ({"type": "interrupt"},)
        assert mock_log.write.call_count >= 1
        assert "interrupt" in str(mock_log.write.call_args[0][0]).lower()


@pytest.mark.asyncio
async def test_tui_chat_action_interrupt_local_fallback():
    """Verify action_interrupt interrupts local agent when WebSocket is inactive."""
    from monika.interfaces.cli.tui_chat import ChatScreen

    chat_screen = ChatScreen(api_url="http://127.0.0.1:8000")
    chat_screen._ws = None
    mock_agent = MagicMock()
    chat_screen._local_agent = mock_agent

    with patch.object(chat_screen, "query_one") as mock_query:
        mock_log = MagicMock()
        mock_query.return_value = mock_log
        await chat_screen.action_interrupt()

        assert mock_agent.interrupt.call_args is not None
        assert mock_agent.interrupt.call_args.args == ("Turn interrupted by user.",)
        assert mock_log.write.call_count >= 1
        assert "interrupt" in str(mock_log.write.call_args[0][0]).lower()


@pytest.mark.asyncio
async def test_tui_chat_handle_approval_decision_via_ws():
    """Verify _handle_approval_decision sends approval response payload through active WebSocket."""
    from monika.interfaces.cli.tui_chat import ChatScreen

    chat_screen = ChatScreen(api_url="http://127.0.0.1:8000")
    mock_ws = MagicMock()
    mock_ws.closed = False
    mock_ws._writer = MagicMock()
    mock_ws._writer.transport = MagicMock()
    mock_ws._writer.transport.is_closing.return_value = False
    mock_ws.send_json = AsyncMock()
    chat_screen._ws = mock_ws
    chat_screen._pending_action_id = "act-999"

    with patch.object(chat_screen, "query_one") as mock_query:
        mock_log = MagicMock()
        mock_query.return_value = mock_log
        await chat_screen._handle_approval_decision("act-999", "allow_once")

        mock_ws.send_json.assert_awaited_once_with(
            {
                "type": "approval_response",
                "action_id": "act-999",
                "decision": "allow_once",
            }
        )
        assert chat_screen._pending_action_id is None


def test_clean_terminal_input():
    """Verify clean_terminal_input strips bracketed-paste sequences."""
    from monika.interfaces.cli.wizard.probes import clean_terminal_input

    assert clean_terminal_input("\x1b[200~my_secret_key\x1b[201~") == "my_secret_key"
    assert clean_terminal_input("  normal_text  ") == "normal_text"
    assert clean_terminal_input("") == ""


def test_cli_parse_args_query_flag():
    """Verify -q / --query flag sets command to 'ask' with question list."""
    from monika.interfaces.cli.main import parse_args

    args = parse_args(["-q", "Analyze XAUUSD market structure"])
    assert args.command == "ask"
    assert args.question == ["Analyze XAUUSD market structure"]


@pytest.mark.asyncio
async def test_cli_cmd_ask_one_shot_with_json_output(tmp_path):
    """Verify _cmd_ask executes agent inquiry and writes output-json."""
    from monika.interfaces.cli.main import _cmd_ask

    out_file = str(tmp_path / "result.json")

    mock_args = MagicMock()
    mock_args.question = ["ping"]
    mock_args.raw = True
    mock_args.output_json = out_file

    with (
        patch("monika.application.agent.chat_agent.ChatAgent.handle", new_callable=AsyncMock) as mock_handle,
        patch("monika.core.config.settings.load_all_config", return_value={}),
    ):
        mock_handle.return_value = ("pong response", None)
        await _cmd_ask(mock_args)

    import os

    assert os.path.exists(out_file)
    import json

    with open(out_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["query"] == "ping"
    assert data["response"] == "pong response"
    assert not data["has_pending_action"]


def test_cli_parse_args_mcp_serve():
    """Verify parse_args recognizes mcp-serve command."""
    args = parse_args(["mcp-serve", "--config", "custom_config.yaml"])
    assert args.command == "mcp-serve"
    assert args.config == "custom_config.yaml"


def test_cli_parse_args_stop_and_no_daemon():
    """Verify parse_args handles stop command and --no-daemon flag."""
    args1 = parse_args(["stop", "--force"])
    assert args1.command == "stop"
    assert args1.force is True

    args2 = parse_args(["tui", "--no-daemon"])
    assert args2.command == "tui"
    assert args2.no_daemon is True


def test_is_daemon_running(monkeypatch):
    """Verify is_daemon_running detects active PID and falls back properly."""
    from monika.interfaces.cli.main import is_daemon_running

    # Case 1: PID is None and API fails -> False
    monkeypatch.setattr("monika.interfaces.cli.main.get_daemon_pid", lambda: None)
    monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=Exception("Connection refused")))
    assert is_daemon_running("http://127.0.0.1:8999") is False

    # Case 2: get_daemon_pid returns an active PID -> True
    monkeypatch.setattr("monika.interfaces.cli.main.get_daemon_pid", lambda: 12345)
    assert is_daemon_running("http://127.0.0.1:8999") is True


def test_ensure_daemon_running_bypasses(monkeypatch):
    """Verify ensure_daemon_running respects bypass flags."""
    from monika.interfaces.cli.main import ensure_daemon_running

    args = MagicMock()
    args.no_daemon = True
    assert ensure_daemon_running(args) is True

    args.no_daemon = False
    args.standalone = True
    assert ensure_daemon_running(args) is True


def test_ensure_daemon_running_when_already_running(monkeypatch):
    """Verify ensure_daemon_running returns True immediately if daemon is already up."""
    from monika.interfaces.cli.main import ensure_daemon_running

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr("monika.interfaces.cli.main.is_daemon_running", lambda url=None: True)
    monkeypatch.setattr("monika.interfaces.cli.context.is_daemon_running", lambda url=None: True)

    args = MagicMock()
    args.no_daemon = False
    args.standalone = False
    args.offline = False
    assert ensure_daemon_running(args) is True


def test_ensure_daemon_running_spawns_process(monkeypatch):
    """Verify ensure_daemon_running triggers spawn when daemon is down."""
    from monika.interfaces.cli.main import ensure_daemon_running

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr("monika.core.config.env_file_manager.EnvFileManager.is_configured", lambda: True)
    mock_is_daemon = MagicMock(side_effect=[False, True, True])
    monkeypatch.setattr("monika.interfaces.cli.main.is_daemon_running", mock_is_daemon)
    monkeypatch.setattr("monika.interfaces.cli.context.is_daemon_running", mock_is_daemon)
    mock_spawn = MagicMock(return_value=99999)
    monkeypatch.setattr("monika.interfaces.cli.main.spawn_daemon_background", mock_spawn)
    monkeypatch.setattr("monika.interfaces.cli.context.spawn_daemon_background", mock_spawn)
    monkeypatch.setattr("time.sleep", lambda s: None)

    args = MagicMock()
    args.no_daemon = False
    args.standalone = False
    args.offline = False
    args.mode = "paper"
    args.config = None

    mock_console = MagicMock()
    result = ensure_daemon_running(args, console=mock_console)
    assert result is True


@pytest.mark.asyncio
async def test_cmd_stop_when_no_daemon(monkeypatch):
    """Verify _cmd_stop handles when no daemon is active."""
    from monika.interfaces.cli.main import _cmd_stop

    monkeypatch.setattr("monika.interfaces.cli.main.get_daemon_pid", lambda: None)
    mock_console = MagicMock()
    monkeypatch.setattr("monika.interfaces.cli.main.get_console", lambda: mock_console)

    args = MagicMock()
    args.force = False
    rc = await _cmd_stop(args)
    assert rc == 0
    assert mock_console.print.call_count >= 1
    assert "No active Monika daemon" in str(mock_console.print.call_args[0][0])


@pytest.mark.asyncio
async def test_cmd_stop_terminates_process(monkeypatch, tmp_path):
    """Verify _cmd_stop terminates the active process and cleans PID file."""
    from monika.interfaces.cli.main import _cmd_stop

    pid_file = str(tmp_path / "trading_agent.pid")
    with open(pid_file, "w", encoding="utf-8") as f:
        f.write("54321")

    monkeypatch.setattr("monika.interfaces.cli.main.get_daemon_pid", lambda: 54321)
    monkeypatch.setattr("monika.interfaces.cli.main.get_pid_file_path", lambda: pid_file)

    mock_proc = MagicMock()
    mock_proc.is_running.return_value = True
    monkeypatch.setattr("psutil.pid_exists", lambda pid: True)
    monkeypatch.setattr("psutil.Process", lambda pid: mock_proc)

    mock_console = MagicMock()
    monkeypatch.setattr("monika.interfaces.cli.main.get_console", lambda: mock_console)

    args = MagicMock()
    args.force = True
    await _cmd_stop(args)

    mock_proc.kill.assert_called()
    import os

    assert not os.path.exists(pid_file)
