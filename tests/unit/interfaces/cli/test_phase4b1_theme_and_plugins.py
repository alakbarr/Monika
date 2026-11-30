"""Phase 4B-1 unit tests for theme, plugins, and profile_manager (100% stmt+branch)."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich import box
from rich.console import Console

import monika.interfaces.cli.plugins as plugins_mod
import monika.interfaces.cli.profile_manager as pm_mod
import monika.interfaces.cli.theme as theme_mod
from monika.application.plugins.engine.contract import PluginCategory, PluginOrigin


def test_theme_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("MONIKA_THEME", raising=False)
    monkeypatch.delenv("MONIKA_COLOR_SYSTEM", raising=False)
    monkeypatch.delenv("COLORTERM", raising=False)
    monkeypatch.delenv("TERM", raising=False)
    monkeypatch.delenv("MONIKA_ASCII_ONLY", raising=False)

    assert theme_mod.get_ledger_box() == box.ROUNDED
    monkeypatch.setenv("MONIKA_ASCII_ONLY", "1")
    assert theme_mod.get_ledger_box() == box.ASCII
    assert theme_mod.ThemePack().warning == theme_mod.ThemePack().warn

    monkeypatch.setenv("NO_COLOR", "1")
    assert theme_mod.resolve_terminal_color_system() == "no_color"
    assert theme_mod.get_theme("obsidian").name == "no_color"
    monkeypatch.delenv("NO_COLOR", raising=False)

    for mode, expected in [
        ("none", "no_color"),
        ("256color", "256"),
        ("ansi", "16"),
        ("24bit", "truecolor"),
    ]:
        assert theme_mod.resolve_terminal_color_system(mode) == expected

    monkeypatch.setenv("COLORTERM", "24bit")
    assert theme_mod.resolve_terminal_color_system() == "truecolor"
    monkeypatch.setenv("COLORTERM", "")
    monkeypatch.setenv("TERM", "xterm-256color")
    assert theme_mod.resolve_terminal_color_system() == "256"
    monkeypatch.setenv("TERM", "vt100")
    assert theme_mod.resolve_terminal_color_system() == "16"
    monkeypatch.setenv("TERM", "kitty")
    assert theme_mod.resolve_terminal_color_system() == "truecolor"

    assert theme_mod.get_theme().name == "swiss_precision"
    assert theme_mod.get_theme("daylight", color_system="256").name == "daylight"
    assert theme_mod.get_theme("high_contrast", color_system="16").name == "high_contrast"
    assert theme_mod.get_theme("obsidian", color_system="256").name == "obsidian"
    assert theme_mod.get_theme("obsidian", color_system="standard").name == "obsidian"
    assert theme_mod.get_theme("obsidian", color_system="none").name == "no_color"

    theme_mod.reset_console()
    c1 = theme_mod.get_console()
    c2 = theme_mod.get_console()
    assert c1 is c2
    e1 = theme_mod.get_err_console()
    e2 = theme_mod.get_err_console()
    assert e1 is e2

    assert "OK" in theme_mod.stamp_ok()
    assert "FAILED" in theme_mod.stamp_err()
    assert "WARNING" in theme_mod.stamp_warn()
    assert "INFO" in theme_mod.stamp_info()
    assert "EXECUTE" in theme_mod.stamp_exec()
    assert "ChatScreen" in theme_mod.get_textual_css("obsidian") or "Screen" in theme_mod.get_textual_css("obsidian")

    assert theme_mod.persist_theme_to_settings("nonexistent_theme") is False

    monkeypatch.delenv("SETTINGS_PATH", raising=False)
    monkeypatch.setattr("monika.core.paths.resolve_config_path", lambda name: tmp_path / "missing.yaml")
    assert theme_mod.persist_theme_to_settings("obsidian") is False

    cfg = tmp_path / "settings.yaml"
    cfg.write_text("ui:\n  theme: daylight\n", encoding="utf-8")
    assert theme_mod.persist_theme_to_settings("obsidian", config_path=str(cfg)) is True

    import monika.core.config.atomic_writer as aw_mod

    monkeypatch.setattr(
        aw_mod.AtomicConfigWriter, "update_in_place", lambda *a, **kw: (_ for _ in ()).throw(OSError("err"))
    )
    assert theme_mod.persist_theme_to_settings("obsidian", config_path=str(cfg)) is False


def test_plugins_cli_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rec_console = Console(width=120, record=True)
    monkeypatch.setattr(plugins_mod, "console", rec_console)

    # _mask_plugin_config
    masked = plugins_mod._mask_plugin_config(
        {"api_key": "secret", "empty_token": "", "nested": [{"webhook_url": "https://x", "ok": 1}]}
    )
    assert masked["api_key"] == "********"
    assert masked["empty_token"] == ""
    assert masked["nested"][0]["webhook_url"] == "********"
    assert masked["nested"][0]["ok"] == 1

    p1 = SimpleNamespace(
        metadata=SimpleNamespace(
            id="p_active",
            name="ActivePlugin",
            category=PluginCategory.NOTIFICATION,
            version="1.0.0",
            origin=PluginOrigin.PIP_PACKAGE,
            author="Tester",
            is_core=False,
            description="A" * 60,
            dependencies=["dep1"],
            required_packages=["pkg1"],
        ),
        is_enabled=True,
        status="ACTIVE",
        config={"token": "abc"},
    )
    p2 = SimpleNamespace(
        metadata=SimpleNamespace(
            id="p_disabled",
            name="DisabledPlugin",
            category="custom_cat",
            version="0.1.0",
            origin="directory",
            author="",
            is_core=True,
            description="Short",
            dependencies=[],
            required_packages=[],
        ),
        is_enabled=False,
        status="DISABLED",
        config={},
    )
    p3 = SimpleNamespace(
        metadata=SimpleNamespace(
            id="p_degraded",
            name="DegradedPlugin",
            category=PluginCategory.STRATEGY,
            version="0.2.0",
            origin=PluginOrigin.BUILTIN,
            author=None,
            is_core=False,
            description="",
            dependencies=[],
            required_packages=["missing_pkg"],
        ),
        is_enabled=True,
        status="DEGRADED_MISSING_DEPENDENCIES",
        config={},
    )

    class FakeEngine:
        def __init__(self) -> None:
            self.plugins = {"p_active": p1, "p_disabled": p2, "p_degraded": p3}

        def discover_entrypoints(self):
            return [p1]

        def discover_directory_plugins(self, d: str):
            return [p2]

        def register_plugin_instance(self, p) -> None:
            self.plugins[p.metadata.id] = p

        def apply_settings_overrides(self, cfg) -> None:
            return None

        def check_required_packages(self, p) -> None:
            return None

        def get_plugin(self, pid: str):
            return self.plugins.get(pid)

    monkeypatch.setattr(plugins_mod, "PluginEngine", FakeEngine)
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: tmp_path)
    monkeypatch.setattr(
        plugins_mod,
        "load_all_config",
        lambda: {
            "plugins": {
                "directories": [
                    str(tmp_path / "abs_p"),
                    "rel_p",
                    "rel_p",
                    str(tmp_path / "src" / "monika" / "application" / "plugins"),
                ]
            }
        },
    )

    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="list")) == 0
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="unknown")) == 1

    # info
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="info", package_name=None)) == 1
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="info", package_name="missing")) == 1
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="info", package_name="p_active")) == 0

    # install
    import monika.application.plugins.engine.installer as installer_mod
    from rich.prompt import Confirm

    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="install", package_name=None)) == 1
    monkeypatch.setattr(installer_mod, "validate_package_spec", lambda name: (False, "blocked"))
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="install", package_name="bad", yes=True)) == 1
    )

    monkeypatch.setattr(installer_mod, "validate_package_spec", lambda name: (True, ""))
    monkeypatch.setattr(plugins_mod.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="install", package_name="demo", yes=False)) == 1
    )

    monkeypatch.setattr(plugins_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(Confirm, "ask", lambda *a, **kw: False)
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="install", package_name="demo", yes=False)) == 1
    )

    monkeypatch.setattr(Confirm, "ask", lambda *a, **kw: True)
    monkeypatch.setattr(installer_mod, "run_pip_install", lambda name: (False, "pip err"))
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="install", package_name="demo", yes=False)) == 1
    )

    monkeypatch.setattr(installer_mod, "run_pip_install", lambda name: (True, "ok"))
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="install", package_name="demo", yes=True)) == 0
    )

    # No matching pip plugins branch
    class EmptyEngine(FakeEngine):
        def __init__(self) -> None:
            self.plugins = {"p_disabled": p2}

        def discover_entrypoints(self):
            return []

        def discover_directory_plugins(self, d: str):
            return []

    monkeypatch.setattr(plugins_mod, "PluginEngine", EmptyEngine)
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="install", package_name="demo", yes=True)) == 0
    )

    # uninstall
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="uninstall", package_name=None)) == 1
    monkeypatch.setattr(plugins_mod.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="uninstall", package_name="demo", yes=False))
        == 1
    )
    monkeypatch.setattr(plugins_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(Confirm, "ask", lambda *a, **kw: False)
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="uninstall", package_name="demo", yes=False))
        == 1
    )
    monkeypatch.setattr(Confirm, "ask", lambda *a, **kw: True)
    monkeypatch.setattr(installer_mod, "run_pip_uninstall", lambda name: (True, "ok"))
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="uninstall", package_name="demo", yes=False))
        == 0
    )
    monkeypatch.setattr(installer_mod, "run_pip_uninstall", lambda name: (False, "fail"))
    assert (
        plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="uninstall", package_name="demo", yes=True))
        == 1
    )

    # enable / disable
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="enable")) == 1
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="disable")) == 1

    monkeypatch.setattr(installer_mod, "list_all_plugins_status", lambda: [{"id": "p1", "category": "cat"}])
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="enable", plugin_name="missing")) == 1
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="disable", plugin_name="missing")) == 1

    monkeypatch.setattr(installer_mod, "toggle_plugin_state", lambda pid, cat, state: (True, "ok"))
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="enable", plugin_name="p1")) == 0
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="disable", plugin_name="p1")) == 0

    monkeypatch.setattr(installer_mod, "toggle_plugin_state", lambda pid, cat, state: (False, "bad"))
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="enable", plugin_name="p1")) == 1
    assert plugins_mod.handle_plugin_command(SimpleNamespace(plugin_action="disable", plugin_name="p1")) == 1


def test_profile_manager_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    profiles_root = tmp_path / "profiles"
    repo_root = tmp_path / "repo"
    (repo_root / "config").mkdir(parents=True)
    (repo_root / "config" / "settings.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    (repo_root / "data" / "vault").mkdir(parents=True)
    (repo_root / "data" / "normal.txt").write_text("hello", encoding="utf-8")
    (repo_root / "data" / "vault" / "secret.key").write_text("sec", encoding="utf-8")
    (repo_root / ".env.example").write_text("FOO=bar\n", encoding="utf-8")

    monkeypatch.setattr("monika.core.paths.get_profiles_dir", lambda: profiles_root)
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: repo_root)
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: repo_root / "data")

    pm_default = pm_mod.ProfileManager()
    assert pm_default.root_dir == str(profiles_root)
    assert pm_default.get_active_profile_name() == "default"
    assert pm_default.get_settings_path_for_active() is None
    assert pm_default.get_env_path_for_active() is None
    assert pm_default.get_data_dir_for_active() == str(repo_root / "data")

    # Unreadable/empty active_profile marker
    Path(pm_default.active_marker_file).mkdir()
    assert pm_default.get_active_profile_name() == "default"
    Path(pm_default.active_marker_file).rmdir()
    Path(pm_default.active_marker_file).write_text("   ", encoding="utf-8")
    assert pm_default.get_active_profile_name() == "default"

    # Validation and path escape checks
    with pytest.raises(ValueError):
        pm_default.create_profile("default")
    with pytest.raises(ValueError):
        pm_default.create_profile("invalid name!")
    with pytest.raises(ValueError):
        pm_default._safe_profile_dir("")
    with pytest.raises(FileNotFoundError):
        pm_default.set_active_profile("missing")
    with pytest.raises(FileNotFoundError):
        pm_default.delete_profile("missing")

    # Create, clone, list, switch
    p_dir = pm_default.create_profile("desk1")
    assert os.path.exists(p_dir)
    with pytest.raises(FileExistsError):
        pm_default.create_profile("desk1")

    p2_dir = pm_default.create_profile("desk2", clone_from="desk1")
    assert os.path.exists(p2_dir)
    (Path(profiles_root) / "__pycache__").mkdir()
    listed = pm_default.list_profiles()
    assert any(p.name == "desk1" for p in listed)

    # Create profile when settings.yaml and .env.example do not exist
    (repo_root / "config" / "settings.yaml").unlink()
    (repo_root / ".env.example").unlink()
    pm_default.create_profile("bare")
    pm_default.create_profile("from_bare", clone_from="bare")
    pm_default.set_active_profile("desk1")
    assert pm_default.get_active_profile_name() == "desk1"
    assert pm_default.get_settings_path_for_active() is not None
    assert pm_default.get_env_path_for_active() is not None
    assert "desk1" in pm_default.get_data_dir_for_active()

    # Active profile without settings/.env
    os.remove(os.path.join(p_dir, "settings.yaml"))
    os.remove(os.path.join(p_dir, ".env"))
    assert pm_default.get_settings_path_for_active() is None
    assert pm_default.get_env_path_for_active() is None

    # Secret checks
    assert pm_default._is_secret_file(".env", ".env") is True
    assert pm_default._is_secret_file(".env.prod", ".env.prod") is True
    assert pm_default._is_secret_file(".env.example", ".env.example") is False
    assert pm_default._is_secret_file("credentials.json", "credentials.json") is True
    assert pm_default._is_secret_file("a.txt", "vault/a.txt") is True
    assert pm_default._is_secret_file("a.txt", "data/a.txt") is False

    # Export default & named
    (repo_root / "config" / "settings.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    zip_def = tmp_path / "def.zip"
    pm_default.export_profile("default", str(zip_def), include_secrets=False)
    with zipfile.ZipFile(zip_def, "r") as zf:
        assert "data/normal.txt" in zf.namelist()
        assert "data/vault/secret.key" not in zf.namelist()

    # Export default when config/data missing
    (repo_root / "config" / "settings.yaml").unlink()
    for p in sorted((repo_root / "data").rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        else:
            p.rmdir()
    (repo_root / "data").rmdir()
    pm_default.export_profile("default", str(tmp_path / "def_empty.zip"), include_secrets=True)

    with pytest.raises(FileNotFoundError):
        pm_default.export_profile("nope", str(tmp_path / "nope.zip"))

    Path(p_dir, ".env").write_text("SECRET=1", encoding="utf-8")
    zip_d1 = tmp_path / "d1.zip"
    pm_default.export_profile("desk1", str(zip_d1), include_secrets=False)
    zip_d1_sec = tmp_path / "d1_sec.zip"
    pm_default.export_profile("desk1", str(zip_d1_sec), include_secrets=True)

    # Import profile branches
    with pytest.raises(FileNotFoundError):
        pm_default.import_profile(str(tmp_path / "missing.zip"))
    with pytest.raises(FileExistsError):
        pm_default.import_profile(str(zip_d1), new_name="desk1")

    bad_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../evil.txt", "bad")
    with pytest.raises(ValueError):
        pm_default.import_profile(str(bad_zip), new_name="safe_name")

    imported_dir = pm_default.import_profile(str(zip_d1), new_name="imported_desk")
    assert os.path.exists(imported_dir)

    dot_zip = tmp_path / "dot.zip"
    with zipfile.ZipFile(dot_zip, "w") as zf:
        zf.writestr("./", b"")
    pm_default.import_profile(str(dot_zip), new_name="dot_desk")

    # Delete active profile reverts to default
    assert pm_default.delete_profile("desk1") is True
    assert pm_default.get_active_profile_name() == "default"

    # Also test list_profiles when root_dir is removed
    import shutil

    shutil.rmtree(pm_default.root_dir)
    assert any(p.name == "default" for p in pm_default.list_profiles())
