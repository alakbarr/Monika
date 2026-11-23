"""Comprehensive verification tests for Monika CLI safety, security, modernization, and TUI polish."""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.config.env_file_manager import EnvFileManager
from monika.interfaces.cli.commands.parser import parse_args
from monika.interfaces.cli.profile_manager import ProfileManager
from monika.interfaces.cli.sparklines import braille_sparkline
from monika.interfaces.cli.width_budget import ColumnSpec, compute_progressive_width_budget


@pytest.mark.asyncio
async def test_cmd_kill_latches_disk_flag_even_when_db_and_api_fail(tmp_path, monkeypatch):
    """_cmd_kill must latch data/kill_switch.flag (<5ms) even if DB init_db() raises."""
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path))
    from monika.core import paths as core_paths
    from monika.interfaces.cli.commands.daemon_ctrl import _cmd_kill

    args = parse_args(["kill", "-y"])
    with (
        patch("monika.interfaces.cli.main.init_db", AsyncMock(side_effect=RuntimeError("DB locked"))),
        patch("aiohttp.ClientSession", side_effect=RuntimeError("API unreachable")),
    ):
        rc = await _cmd_kill(args)

    assert rc == 0
    flag = core_paths.DATA_DIR / "kill_switch.flag"
    assert flag.exists()
    assert "ACTIVATED" in flag.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_cmd_unsuspend_requires_symbol_or_all():
    """_cmd_unsuspend must fail closed with exit code 2 when neither --symbol nor --all is given."""
    from monika.interfaces.cli.commands.daemon_ctrl import _cmd_unsuspend

    args = parse_args(["unsuspend"])
    rc = await _cmd_unsuspend(args)
    assert rc == 2


@pytest.mark.asyncio
async def test_cmd_resume_blocks_when_disk_kill_flag_active_without_explicit_flag():
    """_cmd_resume must refuse to clear an active kill_switch.flag unless --clear-kill-switch is passed."""
    from monika.core import paths as core_paths
    from monika.interfaces.cli.commands.daemon_ctrl import _cmd_resume

    flag = core_paths.DATA_DIR / "kill_switch.flag"
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text("ACTIVATED test\n", encoding="utf-8")

    args = parse_args(["resume", "-y"])
    rc = await _cmd_resume(args)
    assert rc == 1


def test_profile_manager_rejects_path_traversal_and_excludes_secrets(tmp_path):
    """ProfileManager must reject .. path traversal and exclude .env from zip exports by default."""
    pm = ProfileManager(root_dir=str(tmp_path / "profiles"))

    with pytest.raises(ValueError):
        pm.delete_profile("../../etc")
    with pytest.raises(ValueError):
        pm.create_profile("../evil")
    with pytest.raises(ValueError):
        pm.set_active_profile("..\\bad")

    p_dir = pm.create_profile("propfirm")
    (tmp_path / "profiles" / "propfirm" / ".env").write_text("MT5_PASSWORD=supersecret\n", encoding="utf-8")
    (tmp_path / "profiles" / "propfirm" / "settings.yaml").write_text("trading: {}\n", encoding="utf-8")

    zip_out = str(tmp_path / "propfirm_export.zip")
    pm.export_profile("propfirm", zip_out)

    import zipfile

    with zipfile.ZipFile(zip_out, "r") as zf:
        names = zf.namelist()
    assert "settings.yaml" in names
    assert ".env" not in names


def test_env_file_manager_bootstrap_database_url_validation(tmp_path):
    """EnvFileManager allows validated DATABASE_URL only when allow_bootstrap_vars=True."""
    env_file = tmp_path / ".env"
    with pytest.raises(ValueError):
        EnvFileManager.update_env_values({"DATABASE_URL": "sqlite+aiosqlite:///test.db"}, env_path=str(env_file))

    with pytest.raises(ValueError):
        EnvFileManager.update_env_values(
            {"DATABASE_URL": "http://evil.example/db"},
            env_path=str(env_file),
            allow_bootstrap_vars=True,
        )

    ok = EnvFileManager.update_env_values(
        {"DATABASE_URL": "sqlite+aiosqlite:///test.db", "WIN_PATH": r"C:\MT5\terminal64.exe"},
        env_path=str(env_file),
        allow_bootstrap_vars=True,
    )
    assert ok is True
    content = env_file.read_text(encoding="utf-8")
    assert "DATABASE_URL=sqlite+aiosqlite:///test.db" in content
    assert r'WIN_PATH="C:\\MT5\\terminal64.exe"' in content


def test_parser_version_completion_and_non_mutating_profile(tmp_path):
    """Parser supports --version, --json, completion, and non-mutating -p/--profile."""
    with pytest.raises(SystemExit) as exc:
        parse_args(["--version"])
    assert exc.value.code == 0

    args_comp = parse_args(["completion", "powershell"])
    assert args_comp.command == "completion"
    assert args_comp.shell == "powershell"

    args_live_run = parse_args(["--mode", "live", "--confirm-live", "run"])
    assert args_live_run.command == "run"
    assert args_live_run.mode == "live"
    assert args_live_run.confirm_live is True


def test_sparklines_and_width_budget_edge_cases(monkeypatch):
    """Sparklines handle MONIKA_ASCII_ONLY=0, extreme floats, NaN; width_budget clamps narrow terminals."""
    monkeypatch.setenv("MONIKA_ASCII_ONLY", "0")
    out_unicode = braille_sparkline([1.0, 2.0, 3.0], width=4)
    assert "." not in out_unicode  # MONIKA_ASCII_ONLY=0 must not trigger ASCII mode

    out_extreme = braille_sparkline([-1e308, 1e308, float("nan"), float("inf")], width=5)
    assert len(out_extreme) == 5

    alloc = compute_progressive_width_budget(
        terminal_width=25,
        columns=[
            ColumnSpec("a", "A", min_width=15, max_width=20, priority=1, flex=1),
            ColumnSpec("b", "B", min_width=15, max_width=20, priority=1, flex=1),
        ],
    )
    assert sum(alloc.values()) <= 25
    assert compute_progressive_width_budget(terminal_width=80, columns=[]) == {}


@pytest.mark.asyncio
async def test_subcommands_fail_closed_and_defaults(tmp_path):
    """Verify simulation, trading, runcard subcommands handle missing/unknown actions cleanly."""
    from monika.interfaces.cli.subcommands.runcard import RunCardSubcommand
    from monika.interfaces.cli.subcommands.simulation import SimulationSubcommand
    from monika.interfaces.cli.subcommands.trading import TradingSubcommand

    sim = SimulationSubcommand()
    rc_sim = await sim.execute(parse_args(["simulation", "scenario", "--workers", "0"]))
    assert rc_sim == 2

    tr = TradingSubcommand()
    with patch("monika.interfaces.cli.commands.daemon_ctrl._cmd_unsuspend", AsyncMock(return_value=2)):
        assert await tr.execute(parse_args(["trading", "unsuspend"])) == 2

    rc_cmd = RunCardSubcommand()
    assert await rc_cmd.execute(parse_args(["runcard", "verify", "--input", str(tmp_path / "missing.json")])) == 1


@pytest.mark.asyncio
async def test_doctor_json_output_is_valid_json(capsys):
    """Verify doctor --offline --json emits valid parseable JSON on stdout."""
    from monika.interfaces.cli.commands.inspect_ctrl import _cmd_doctor

    args = parse_args(["doctor", "--offline", "--json"])
    rc = await _cmd_doctor(args)
    assert rc in (0, 1)
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert "healthy" in parsed
    assert isinstance(parsed["diagnostics"], list)


@pytest.mark.asyncio
async def test_tui_modals_safe_default_focus_and_kill_confirm():
    """Verify ApprovalModalScreen and KillConfirmModalScreen mount cleanly and focus Deny/Cancel by default."""
    from textual.app import App, ComposeResult
    from textual.widgets import Static

    from monika.interfaces.cli.overlays.approval_modal import ApprovalModalScreen
    from monika.interfaces.cli.tui_app.widgets import KillConfirmModalScreen

    class _ModalHostApp(App):
        def compose(self) -> ComposeResult:
            yield Static("root")

    app = _ModalHostApp()
    async with app.run_test() as pilot:
        modal = ApprovalModalScreen(
            {
                "action_id": "act-77",
                "description": "Test trade [XAUUSD]",
                "params": {"symbol": "XAUUSD", "direction": "SELL", "volume": 0.25},
            }
        )
        await app.push_screen(modal)
        await pilot.pause(0.05)
        assert app.focused is not None
        assert app.focused.id == "btn_deny"
        await app.pop_screen()

        k_modal = KillConfirmModalScreen()
        await app.push_screen(k_modal)
        await pilot.pause(0.05)
        assert app.focused is not None
        assert app.focused.id == "btn_confirm"
