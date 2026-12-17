"""Comprehensive unit tests covering all remaining lines and branches in src/monika/core/config/."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.scalarstring import SingleQuotedScalarString

from monika.core.config import atomic_writer, key_validator, protocols, risk_defaults, role_profiles, security
from monika.core.config._schemas_trading import VixThresholdsConfig
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.config_manager import ConfigManager
from monika.core.config.env_file_manager import EnvFileManager
from monika.core.config.hot_reload import ConfigReloader
from monika.core.config.profile_applicator import ProfileApplicator
from monika.core.config.schemas import TradingAgentConfig
from monika.core.config.strategy_profiles import StrategyProfileService


# ---------------------------------------------------------------------------
# _schemas_trading, key_validator, protocols, risk_defaults, security, schemas
# ---------------------------------------------------------------------------


def test_subscriptable_config_missing_key_raises_keyerror() -> None:
    cfg = VixThresholdsConfig()
    with pytest.raises(KeyError):
        _ = cfg["nonexistent_field"]


def test_key_validator_unknown_without_close_matches() -> None:
    msg = key_validator.validate_config_key("zzzz_totally_unknown_section")
    assert msg == "Unknown configuration section 'zzzz_totally_unknown_section'."
    suggestion_msg = key_validator.validate_config_key("tradng")
    assert suggestion_msg is not None and "Did you mean" in suggestion_msg


def test_protocols_listener_lifecycle_and_credential_resolver() -> None:
    class _ValidResolver:
        base_cooldown_seconds: float = 1.0
        max_cooldown_seconds: float = 10.0

    class _InvalidResolver:
        base_cooldown_seconds: float = 1.0

    assert isinstance(_ValidResolver(), protocols.CredentialResolver)
    assert not isinstance(_InvalidResolver(), protocols.CredentialResolver)

    received: list[dict[str, Any]] = []

    def _good_listener(cfg: dict[str, Any]) -> None:
        received.append(cfg)

    def _bad_listener(_cfg: dict[str, Any]) -> None:
        raise RuntimeError("listener boom")

    try:
        protocols.register_config_listener(_good_listener)
        protocols.register_config_listener(_good_listener)
        protocols.register_config_listener(_bad_listener)

        protocols.notify_config_listeners({"k": "v"})
        assert received == [{"k": "v"}]
    finally:
        protocols.unregister_config_listener(_good_listener)
        protocols.unregister_config_listener(_good_listener)
        protocols.unregister_config_listener(_bad_listener)


def test_risk_defaults_get_timesfm_config_branches() -> None:
    assert risk_defaults.get_timesfm_config(None) == {}
    assert risk_defaults.get_timesfm_config({}) == {}
    assert risk_defaults.get_timesfm_config({"timesfm": {"horizon": 24}}) == {"horizon": 24}

    merged = risk_defaults.get_timesfm_config(
        {
            "trading": {"timesfm": {"nested": {"a": 1, "shared": "base"}}},
            "timesfm": {"nested": {"b": 2, "shared": "override"}},
        }
    )
    assert merged == {"nested": {"a": 1, "b": 2, "shared": "override"}}


def test_security_validate_env_mutation_bootstrap_database_url() -> None:
    security.validate_env_mutation("DATABASE_URL", "sqlite+aiosqlite:///local.db", allow_bootstrap_vars=True)
    security.validate_env_mutation("DATABASE_URL", "postgresql+asyncpg://localhost/monika", allow_bootstrap_vars=True)
    security.validate_env_mutation("DATABASE_URL", None, allow_bootstrap_vars=True)

    with pytest.raises(ValueError, match="sqlite\\+aiosqlite"):
        security.validate_env_mutation("DATABASE_URL", "mysql://user:pass@host/db", allow_bootstrap_vars=True)

    with pytest.raises(ValueError, match="dilarang"):
        security.validate_env_mutation("DATABASE_URL", "sqlite+aiosqlite:///local.db", allow_bootstrap_vars=False)


def test_schemas_trading_agent_config_extra_and_risk_branches() -> None:
    cfg = TradingAgentConfig.model_validate(
        {
            "custom_unmanaged_ns": {"flag": True},
            "risk": {"max_daily_drawdown_percent": 3.5},
            "observability": None,
        }
    )
    assert cfg.risk is not None
    assert cfg.observability is None

    with pytest.raises(ValueError, match="Deprecated root config section"):
        TradingAgentConfig.model_validate({"token_budget": {"daily_limit_usd": 5}})

    with pytest.raises(ValueError, match="Unknown root configuration key"):
        TradingAgentConfig.model_validate({"tradiing": {}})


# ---------------------------------------------------------------------------
# ConfigManager
# ---------------------------------------------------------------------------


def test_config_manager_get_instance_mtimes_publish_and_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text("app_name: m1\n", encoding="utf-8")
    missing_file = tmp_path / "missing.yaml"

    saved_subs = ConfigManager._subscribers
    saved_mtimes = ConfigManager._last_mtimes
    ConfigManager._subscribers = {}
    ConfigManager._last_mtimes = {}
    ConfigManager._instance = None
    try:
        cm = ConfigManager.get_instance(config_paths=[str(cfg_file), str(missing_file)])
        assert ConfigManager.get_instance() is cm

        # _record_mtimes OSError tolerance
        monkeypatch.setattr(os.path, "getmtime", lambda _p: (_ for _ in ()).throw(OSError("stat fail")))
        cm._record_mtimes()
        monkeypatch.undo()

        # publish handles failing subscriber without aborting others
        seen: list[dict[str, Any]] = []
        ConfigManager.subscribe("risk", lambda _p: (_ for _ in ()).throw(RuntimeError("sub err")))
        ConfigManager.subscribe("risk", lambda p: seen.append(p))
        ConfigManager.publish("risk", {"ok": True})
        assert seen == [{"ok": True}]

        # check_for_updates: getmtime raises -> unchanged -> {}
        monkeypatch.setattr(os.path, "getmtime", lambda _p: (_ for _ in ()).throw(OSError("stat fail")))
        assert cm.check_for_updates() == {}
        monkeypatch.undo()

        # check_for_updates: mtime unchanged -> {}
        assert cm.check_for_updates() == {}

        # check_for_updates: mtime advanced, load_settings raises -> {}
        cm._last_mtimes[str(cfg_file)] = 0.0
        monkeypatch.setattr(
            "monika.core.config.settings.load_settings",
            lambda **_kw: (_ for _ in ()).throw(ValueError("bad cfg")),
        )
        assert cm.check_for_updates() == {}

        # check_for_updates: trading.risk + trading + llm + scheduler + scraping + failing protocol listener
        topics: list[tuple[str, Any]] = []
        for topic in ("risk", "trading", "llm", "scheduler", "scraping", "all"):
            ConfigManager.subscribe(topic, lambda payload, t=topic: topics.append((t, payload)))

        cm._last_mtimes[str(cfg_file)] = 0.0
        full_payload = {
            "trading": {"risk": {"max_daily_drawdown_percent": 3.0}},
            "llm": {"active_profile": "low_latency_cheap"},
            "scheduler": {"cycle_interval_hours": 4},
            "scraping": {"enabled": True},
        }
        monkeypatch.setattr("monika.core.config.settings.load_settings", lambda **_kw: full_payload)
        monkeypatch.setattr(
            "monika.core.config.protocols.notify_config_listeners",
            lambda _cfg: (_ for _ in ()).throw(RuntimeError("notify fail")),
        )
        assert cm.check_for_updates() == full_payload
        assert [t for t, _ in topics] == ["risk", "trading", "llm", "scheduler", "scraping", "all"]

        # check_for_updates: root risk only, no trading/llm/scheduler/scraping
        topics.clear()
        cm._last_mtimes[str(cfg_file)] = 0.0
        root_risk_payload = {"risk": {"max_daily_drawdown_percent": 2.5}}
        monkeypatch.setattr("monika.core.config.settings.load_settings", lambda **_kw: root_risk_payload)
        assert cm.check_for_updates() == root_risk_payload
        assert [t for t, _ in topics] == ["risk", "all"]

        # check_for_updates: no risk/trading/llm/scheduler/scraping
        topics.clear()
        cm._last_mtimes[str(cfg_file)] = 0.0
        minimal_payload = {"app_name": "only"}
        monkeypatch.setattr("monika.core.config.settings.load_settings", lambda **_kw: minimal_payload)
        assert cm.check_for_updates() == minimal_payload
        assert [t for t, _ in topics] == ["all"]
    finally:
        ConfigManager._subscribers = saved_subs
        ConfigManager._last_mtimes = saved_mtimes
        ConfigManager._instance = None


@pytest.mark.asyncio
async def test_config_manager_watcher_lifecycle_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    cm = ConfigManager(config_paths=[])
    cm._is_watching = False
    cm._watch_task = None
    if hasattr(cm, "_stop_event"):
        delattr(cm, "_stop_event")

    # stop_watcher before start_watcher (no _stop_event, no _watch_task)
    cm.stop_watcher()
    assert not cm.is_running

    # Already watching early return
    cm._is_watching = True
    await cm.start_watcher(interval_seconds=0.01)
    cm._is_watching = False

    # Run watcher loop hitting TimeoutError, check_for_updates error, and CancelledError
    calls = 0

    def _flaky_check() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient check failure")
        return {}

    monkeypatch.setattr(cm, "check_for_updates", _flaky_check)
    task = asyncio.create_task(cm.start_watcher(interval_seconds=0.001))
    cm._watch_task = task
    while calls < 2:
        await asyncio.sleep(0.002)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cm.is_running is False
    assert cm._running is False

    # stop() with already done _watch_task
    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    cm._watch_task = done_task
    cm.stop()

    # stop() with pending _watch_task
    pending_task = asyncio.create_task(asyncio.sleep(10))
    cm._watch_task = pending_task
    cm.stop()
    assert cm._watch_task is None
    with pytest.raises(asyncio.CancelledError):
        await pending_task


# ---------------------------------------------------------------------------
# ConfigReloader (hot_reload.py)
# ---------------------------------------------------------------------------


def test_config_reloader_edge_cases_and_sync_notifications(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Empty config_path branch
    empty_reloader = ConfigReloader(config_path="")
    assert empty_reloader._watched_paths() == [""]
    assert empty_reloader.check_and_reload() is False

    cfg_path = tmp_path / "settings.yaml"
    reloader_missing = ConfigReloader(config_path=str(cfg_path))
    assert reloader_missing.last_mtime is None
    assert reloader_missing.check_and_reload() is False

    cfg_path.write_text("app_name: monika\n", encoding="utf-8")

    # _collect_mtimes OSError handling
    monkeypatch.setattr(os.path, "getmtime", lambda _p: (_ for _ in ()).throw(OSError("perm")))
    assert reloader_missing._collect_mtimes() == {}
    monkeypatch.undo()

    # subscribe deduplication
    seen: list[dict[str, Any]] = []

    def _sub_fn(cfg: dict[str, Any]) -> None:
        seen.append(cfg)

    reloader = ConfigReloader(config_path=str(cfg_path))
    reloader.subscribe(_sub_fn)
    reloader.subscribe(_sub_fn)
    assert len(reloader.subscribers) == 1

    # load_settings returns empty dict -> False
    reloader._watched_mtimes[str(cfg_path)] = -1.0
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda *_a, **_kw: {})
    assert reloader.check_and_reload() is False

    # risk_gate is None + object subscriber + non-callable without on_config_reloaded + failing subscriber
    class _ObjSub:
        def __init__(self) -> None:
            self.configs: list[dict[str, Any]] = []

        def on_config_reloaded(self, cfg: dict[str, Any]) -> None:
            self.configs.append(cfg)

    obj_sub = _ObjSub()
    reloader.subscribe(obj_sub)
    reloader.subscribe(object())
    reloader.subscribe(lambda _c: (_ for _ in ()).throw(RuntimeError("sub fail")))
    reloader._watched_mtimes[str(cfg_path)] = -1.0
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda *_a, **_kw: {"app_name": "ok"})
    assert reloader.check_and_reload() is True
    assert len(seen) == 1 and len(obj_sub.configs) == 1

    # risk_gate with invalid risk config -> False
    gate = SimpleNamespace(settings={"existing": True}, update_parameters=lambda _cfg: None)
    reloader_rg = ConfigReloader(config_path=str(cfg_path), risk_gate=gate)
    reloader_rg._watched_mtimes[str(cfg_path)] = -1.0
    monkeypatch.setattr(
        "monika.core.config.settings.load_settings",
        lambda *_a, **_kw: {"risk": {"max_daily_drawdown_percent": -50.0}},
    )
    assert reloader_rg.check_and_reload() is False

    # risk_gate with empty risk -> skipped
    reloader_rg._watched_mtimes[str(cfg_path)] = -1.0
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda *_a, **_kw: {"app_name": "no_risk"})
    assert reloader_rg.check_and_reload() is True

    # risk_gate without settings dict
    gate_no_settings = SimpleNamespace(update_parameters=lambda _cfg: None)
    reloader_no_s = ConfigReloader(config_path=str(cfg_path), risk_gate=gate_no_settings)
    reloader_no_s._watched_mtimes[str(cfg_path)] = -1.0
    monkeypatch.setattr(
        "monika.core.config.settings.load_settings",
        lambda *_a, **_kw: {"risk": {"max_daily_drawdown_percent": 3.0}},
    )
    assert reloader_no_s.check_and_reload() is True

    # risk_gate updating agent_architecture + trading + risk
    reloader_rg._watched_mtimes[str(cfg_path)] = -1.0
    monkeypatch.setattr(
        "monika.core.config.settings.load_settings",
        lambda *_a, **_kw: {
            "agent_architecture": {"mode": "fast"},
            "trading": {"risk": {"max_daily_drawdown_percent": 2.5}},
            "risk": {"max_daily_drawdown_percent": 2.5},
        },
    )
    assert reloader_rg.check_and_reload() is True
    assert gate.settings["agent_architecture"]["mode"] == "fast"
    assert gate.settings["risk"]["max_daily_drawdown_percent"] == 2.5

    # risk_gate with root risk only (no agent_architecture, no trading)
    reloader_rg._watched_mtimes[str(cfg_path)] = -1.0
    monkeypatch.setattr(
        "monika.core.config.settings.load_settings",
        lambda *_a, **_kw: {"risk": {"max_daily_drawdown_percent": 4.0}},
    )
    assert reloader_rg.check_and_reload() is True
    assert gate.settings["risk"]["max_daily_drawdown_percent"] == 4.0

    # Sync _dispatch_notification branches (outside event loop)
    def _coro_returning_sync(_msg: str):
        async def _inner() -> None:
            return None

        return _inner()

    async def _async_fn(_msg: str) -> None:
        return None

    # 1) _loop running -> call_soon_threadsafe succeeds
    reloader_rg.notifier = SimpleNamespace(send_info=lambda _m: None)
    fake_loop_ok: Any = SimpleNamespace(is_running=lambda: True, call_soon_threadsafe=lambda fn: fn())
    reloader_rg._loop = fake_loop_ok
    reloader_rg._dispatch_notification("via loop")

    # 2) _loop running -> call_soon_threadsafe raises RuntimeError -> falls through
    def _raise_rt(_fn: Any) -> None:
        raise RuntimeError("loop closed")

    fake_loop_err: Any = SimpleNamespace(is_running=lambda: True, call_soon_threadsafe=_raise_rt)
    reloader_rg._loop = fake_loop_err
    reloader_rg.notifier = SimpleNamespace(send_info=_coro_returning_sync)
    reloader_rg._dispatch_notification("coro closed cleanly")

    # 3) sync send_info raises
    reloader_rg._loop = None
    reloader_rg.notifier = SimpleNamespace(send_info=lambda _m: (_ for _ in ()).throw(RuntimeError("send err")))
    reloader_rg._dispatch_notification("err ignored")

    # 4) sync send_info returning None outside loop
    reloader_rg._loop = None
    reloader_rg.notifier = SimpleNamespace(send_info=lambda _m: None)
    reloader_rg._dispatch_notification("sync none")

    # 5) async send_info outside loop (iscoroutinefunction True)
    reloader_rg.notifier = SimpleNamespace(send_info=_async_fn)
    reloader_rg._dispatch_notification("async skipped outside loop")


@pytest.mark.asyncio
async def test_config_reloader_async_dispatch_and_watch_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text("app_name: m\n", encoding="utf-8")

    sent: list[str] = []

    async def _async_send(msg: str) -> None:
        sent.append(msg)

    reloader = ConfigReloader(
        config_path=str(cfg_path),
        notifier=SimpleNamespace(send_info=_async_send),
        check_interval_seconds=0.001,
    )
    reloader._dispatch_notification("hello async")
    if reloader._background_tasks:
        await asyncio.gather(*list(reloader._background_tasks))
    assert sent == ["hello async"]

    # Sync send_info inside running loop (non-coroutine result) + raising send_info
    sync_msgs: list[str] = []
    reloader.notifier = SimpleNamespace(send_info=lambda msg: sync_msgs.append(msg))
    reloader._dispatch_notification("hello sync")
    assert sync_msgs == ["hello sync"]

    reloader.notifier = SimpleNamespace(send_info=lambda _msg: (_ for _ in ()).throw(RuntimeError("boom")))
    reloader._dispatch_notification("boom")

    # watch_and_reload with shutdown_event and transient check_and_reload error
    shutdown_evt = asyncio.Event()
    calls = 0

    def _step() -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("watch err")
        shutdown_evt.set()
        return False

    monkeypatch.setattr(reloader, "check_and_reload", _step)
    await reloader.watch_and_reload(shutdown_event=shutdown_evt)
    assert calls >= 2

    # watch_and_reload with shutdown_event=None cancelled via CancelledError inside asyncio.sleep
    entered_sleep = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _fast_check() -> bool:
        loop.call_soon_threadsafe(entered_sleep.set)
        return False

    reloader.check_interval_seconds = 10.0
    monkeypatch.setattr(reloader, "check_and_reload", _fast_check)
    task = asyncio.create_task(reloader.watch_and_reload(shutdown_event=None))
    await entered_sleep.wait()
    await asyncio.sleep(0.01)
    task.cancel()
    await task


# ---------------------------------------------------------------------------
# EnvFileManager
# ---------------------------------------------------------------------------


def test_env_file_manager_paths_updates_and_is_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("monika.core.config.env_file_manager.get_repo_root", lambda: tmp_path)
    assert EnvFileManager.get_default_env_path() == str(tmp_path / ".env")

    # get_active_env_path branches
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    monkeypatch.setattr("monika.core.config.env_file_manager.get_profiles_dir", lambda: profiles_dir)

    # No active_profile marker -> default .env
    assert EnvFileManager.get_active_env_path() == str(tmp_path / ".env")

    marker = profiles_dir / "active_profile"
    marker.write_text("default", encoding="utf-8")
    assert EnvFileManager.get_active_env_path() == str(tmp_path / ".env")

    marker.write_text("missing_prof", encoding="utf-8")
    assert EnvFileManager.get_active_env_path() == str(tmp_path / ".env")

    custom_dir = profiles_dir / "custom_prof"
    custom_dir.mkdir()
    marker.write_text("custom_prof", encoding="utf-8")
    assert EnvFileManager.get_active_env_path() == str(custom_dir / ".env")

    # read_text OSError handled cleanly
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("io")))
    assert EnvFileManager.get_active_env_path() == str(tmp_path / ".env")
    monkeypatch.undo()
    monkeypatch.setattr("monika.core.config.env_file_manager.get_repo_root", lambda: tmp_path)
    monkeypatch.setattr("monika.core.config.env_file_manager.get_profiles_dir", lambda: profiles_dir)
    monkeypatch.chdir(workdir)

    # update_env_values validation + new file creation + non-string value + lock initialization
    if hasattr(EnvFileManager, "_write_lock"):
        delattr(EnvFileManager, "_write_lock")
    env_file = tmp_path / "sub" / ".env"

    with pytest.raises(ValueError, match="newline"):
        EnvFileManager.update_env_values({"FOO": "line1\nline2"}, str(env_file))

    assert EnvFileManager.update_env_values({"PORT_NUM": 8080, "GREETING": "hi"}, str(env_file)) is True
    assert "PORT_NUM=8080" in env_file.read_text(encoding="utf-8")

    # Update all existing keys without adding any new keys (remaining_updates empty)
    assert EnvFileManager.update_env_values({"PORT_NUM": "9090"}, str(env_file)) is True

    # Append new key when existing file ends with blank line
    env_file.write_text("PORT_NUM=9090\n\n", encoding="utf-8")
    assert EnvFileManager.update_env_values({"NEW_KEY": "val"}, str(env_file)) is True

    # Failure reading existing env file -> returns False
    real_open = open

    def _fail_read(file: Any, mode: str = "r", *args: Any, **kwargs: Any):
        if str(file) == str(env_file) and "r" in mode:
            raise OSError("cannot read")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _fail_read)
    assert EnvFileManager.update_env_values({"NEW_KEY": "x"}, str(env_file)) is False
    monkeypatch.undo()
    monkeypatch.setattr("monika.core.config.env_file_manager.get_repo_root", lambda: tmp_path)

    # Vault import failure + _restrict_file_permissions failure + os.replace retry
    monkeypatch.setitem(sys.modules, "monika.core.security.credential_vault", None)
    assert EnvFileManager.update_env_values({"A": "1"}, str(env_file)) is True
    monkeypatch.undo()
    monkeypatch.setattr("monika.core.config.env_file_manager.get_repo_root", lambda: tmp_path)

    from monika.core.security.credential_vault import _EncryptedFileVault

    monkeypatch.setattr(
        _EncryptedFileVault,
        "_restrict_file_permissions",
        staticmethod(lambda _p: (_ for _ in ()).throw(OSError("chmod err"))),
    )
    monkeypatch.setattr("time.sleep", lambda _s: None)
    replace_attempts = 0
    real_replace = os.replace

    def _flaky_replace(src: str, dst: str) -> None:
        nonlocal replace_attempts
        replace_attempts += 1
        if replace_attempts < 2:
            raise OSError("locked")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    assert EnvFileManager.update_env_values({"A": "2"}, str(env_file)) is True
    assert replace_attempts == 2

    # Permanent os.replace failure + os.remove failure cleanup
    monkeypatch.setattr(os, "replace", lambda _s, _d: (_ for _ in ()).throw(OSError("always fail")))
    monkeypatch.setattr(os, "remove", lambda _p: (_ for _ in ()).throw(OSError("cannot remove")))
    assert EnvFileManager.update_env_values({"A": "3"}, str(env_file)) is False

    # tempfile.mkstemp failure (tmp_path is None)
    monkeypatch.setattr(tempfile, "mkstemp", lambda **_kw: (_ for _ in ()).throw(OSError("no tmp")))
    assert EnvFileManager.update_env_values({"A": "4"}, str(env_file)) is False
    monkeypatch.undo()
    monkeypatch.setattr("monika.core.config.env_file_manager.get_repo_root", lambda: tmp_path)

    # is_configured branches: os.environ missing -> file missing -> file malformed -> file valid
    for k in (
        "MT5_ACCOUNT",
        "PAPER_TRADING_MODE",
        "EXECUTION_ADAPTER",
        "DATABASE_URL",
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GROQ_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)

    assert EnvFileManager.is_configured() is False

    monkeypatch.setenv("MT5_ACCOUNT", "12345")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///x.db")
    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    assert EnvFileManager.is_configured() is True

    missing_env = tmp_path / "does_not_exist.env"
    assert EnvFileManager.is_configured(str(missing_env)) is False

    bad_env = tmp_path / "check.env"
    bad_env.write_text(
        '# comment\nMALFORMED_LINE\nEMPTY_VAL=""\nMT5_ACCOUNT=123\nDATABASE_URL=db\nOPENAI_API_KEY=ok\n',
        encoding="utf-8",
    )
    assert EnvFileManager.is_configured(str(bad_env)) is True

    monkeypatch.setattr("builtins.open", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("read err")))
    assert EnvFileManager.is_configured(str(bad_env)) is False


# ---------------------------------------------------------------------------
# AtomicConfigWriter
# ---------------------------------------------------------------------------


def test_atomic_writer_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # _single_quote_representer via PyYAML SafeDumper
    dumped = yaml.safe_dump({"time_str": SingleQuotedScalarString("15:00")})
    assert "'15:00'" in dumped

    # Module-level ImportError branch via isolated spec load (preserves AtomicConfigWriter identity)
    orig_scalar_mod = sys.modules.get("ruamel.yaml.scalarstring")
    try:
        sys.modules["ruamel.yaml.scalarstring"] = None
        spec = importlib.util.spec_from_file_location("_tmp_atomic_writer_no_ruamel", atomic_writer.__file__)
        assert spec is not None and spec.loader is not None
        isolated_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(isolated_mod)
        assert isolated_mod.AtomicConfigWriter._sanitize_scalars("15:00") == "15:00"
    finally:
        if orig_scalar_mod is not None:
            sys.modules["ruamel.yaml.scalarstring"] = orig_scalar_mod
        else:
            sys.modules.pop("ruamel.yaml.scalarstring", None)

    # _atomic_replace retries & failure
    src_f = tmp_path / "src.txt"
    dst_f = tmp_path / "dst.txt"
    src_f.write_text("hello", encoding="utf-8")
    monkeypatch.setattr("time.sleep", lambda _s: None)
    calls = 0
    real_replace = os.replace

    def _flaky_replace(s: str, d: str) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("retry once")
        real_replace(s, d)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    AtomicConfigWriter._atomic_replace(str(src_f), str(dst_f), max_retries=3)
    assert dst_f.read_text(encoding="utf-8") == "hello"

    monkeypatch.setattr(os, "replace", lambda _s, _d: (_ for _ in ()).throw(OSError("fatal")))
    with pytest.raises(OSError, match="fatal"):
        AtomicConfigWriter._atomic_replace(str(src_f), str(dst_f), max_retries=2)
    monkeypatch.undo()

    # update_setting relative & absolute + bool/int/float/str coercions
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: tmp_path)
    rel_cfg = tmp_path / "cfg" / "settings.yaml"
    rel_cfg.parent.mkdir()
    rel_cfg.write_text("trading:\n  enabled: false\n", encoding="utf-8")

    writer_rel = AtomicConfigWriter("cfg/settings.yaml")
    assert writer_rel.update_setting("trading.enabled", "true") is True
    assert writer_rel.update_setting("trading.enabled", "false") is True
    writer_abs = AtomicConfigWriter(str(rel_cfg))
    assert writer_abs.update_setting("trading.retries", "5") is True
    assert writer_abs.update_setting("trading.ratio", "1.25") is True
    assert writer_abs.update_setting("trading.label", "alpha") is True
    assert writer_abs.update_setting("trading.count", 7) is True
    loaded = yaml.safe_load(rel_cfg.read_text(encoding="utf-8"))
    assert loaded["trading"] == {"enabled": False, "retries": 5, "ratio": 1.25, "label": "alpha", "count": 7}

    # _sync_dict_to_ruamel branches
    AtomicConfigWriter._sync_dict_to_ruamel(["not_a_dict"], {"a": 1})
    dest_map = {"token": "${OLD}", "obsolete": 1}
    AtomicConfigWriter._sync_dict_to_ruamel(dest_map, {"token": "${NEW}", "added": 2})
    assert dest_map == {"token": "${NEW}", "added": 2}

    # backup: nonexistent, pruning with unlink error, copy2 error
    assert AtomicConfigWriter.backup(tmp_path / "nope.yaml") is None
    bdir = rel_cfg.parent / "backups"
    bdir.mkdir(exist_ok=True)
    for i in range(3):
        (bdir / f"settings_20250101_00000{i}.yaml").write_text("x: 1\n", encoding="utf-8")
    real_unlink = Path.unlink

    def _fail_first_unlink(self: Path, missing_ok: bool = False) -> None:
        if "20250101_000000" in self.name:
            raise OSError("locked")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _fail_first_unlink)
    assert AtomicConfigWriter.backup(rel_cfg, max_backups=1) is not None
    monkeypatch.undo()

    monkeypatch.setattr(shutil, "copy2", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("copy err")))
    assert AtomicConfigWriter.backup(rel_cfg) is None
    monkeypatch.undo()

    # write(): non-dict existing YAML, invalid existing YAML, ruamel dump fail -> PyYAML fallback
    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- a\n- b\n", encoding="utf-8")
    AtomicConfigWriter.write(list_yaml, {"a": 1}, create_backup=False)

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("a: [unclosed\n", encoding="utf-8")
    AtomicConfigWriter.write(bad_yaml, {"a": 2}, create_backup=False)

    monkeypatch.setattr(YAML, "dump", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ruamel fail")))
    AtomicConfigWriter.write(bad_yaml, {"a": 3}, create_backup=False)
    assert yaml.safe_load(bad_yaml.read_text(encoding="utf-8")) == {"a": 3}

    # ruamel cleanup with os.remove failing + PyYAML fallback failure + cleanup
    monkeypatch.setattr(
        AtomicConfigWriter,
        "_atomic_replace",
        staticmethod(lambda _s, _d: (_ for _ in ()).throw(OSError("replace fail"))),
    )
    monkeypatch.setattr(os, "remove", lambda _p: (_ for _ in ()).throw(OSError("rm fail")))
    with pytest.raises(OSError, match="replace fail"):
        AtomicConfigWriter.write(bad_yaml, {"a": 4}, create_backup=False)
    monkeypatch.undo()

    # ruamel NamedTemporaryFile fails on 1st call (temp_name is None) -> PyYAML fallback succeeds
    real_ntf = tempfile.NamedTemporaryFile
    ntf_first_calls = 0

    def _ntf_fail_first(*args: Any, **kwargs: Any):
        nonlocal ntf_first_calls
        ntf_first_calls += 1
        if ntf_first_calls == 1:
            raise OSError("ruamel tmp fail")
        return real_ntf(*args, **kwargs)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _ntf_fail_first)
    AtomicConfigWriter.write(bad_yaml, {"a": 6}, create_backup=False)
    monkeypatch.undo()

    # PyYAML fallback where NamedTemporaryFile fails on 2nd call (fallback_temp is None)
    monkeypatch.setattr(YAML, "dump", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ruamel fail")))
    ntf_calls = 0

    def _ntf_fail_second(*args: Any, **kwargs: Any):
        nonlocal ntf_calls
        ntf_calls += 1
        if ntf_calls == 2:
            raise OSError("tmp fail")
        return real_ntf(*args, **kwargs)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _ntf_fail_second)
    with pytest.raises(OSError, match="tmp fail"):
        AtomicConfigWriter.write(bad_yaml, {"a": 5}, create_backup=False)
    monkeypatch.undo()

    # update_in_place: new file (not exists), create_backup=False, env template preservation, error cleanup
    fresh_yaml = tmp_path / "fresh.yaml"
    AtomicConfigWriter.update_in_place(fresh_yaml, {"secret": "${ENV_VAL}"}, create_backup=False)
    AtomicConfigWriter.update_in_place(fresh_yaml, {"secret": "plain_override", "other": 1}, create_backup=False)
    assert "${ENV_VAL}" in fresh_yaml.read_text(encoding="utf-8")

    monkeypatch.setattr(
        AtomicConfigWriter,
        "_atomic_replace",
        staticmethod(lambda _s, _d: (_ for _ in ()).throw(OSError("uip fail"))),
    )
    with pytest.raises(OSError, match="uip fail"):
        AtomicConfigWriter.update_in_place(fresh_yaml, {"other": 2}, create_backup=False)

    monkeypatch.setattr(os, "remove", lambda _p: (_ for _ in ()).throw(OSError("rm err")))
    with pytest.raises(OSError, match="uip fail"):
        AtomicConfigWriter.update_in_place(fresh_yaml, {"other": 3}, create_backup=False)


# ---------------------------------------------------------------------------
# StrategyProfileService
# ---------------------------------------------------------------------------


def test_strategy_profile_service_apply_profile_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Nonexistent target path + preserve_paper_trading=True (no root or nested paper_trading)
    new_cfg = tmp_path / "new_settings.yaml"
    saved_subs = ConfigManager._subscribers
    ConfigManager._subscribers = {}
    ConfigManager._instance = None
    try:
        cm = ConfigManager.get_instance(config_paths=[])
        written = StrategyProfileService.apply_profile("penta_multi_asset", target_path=new_cfg, publish_reload=True)
        assert written == new_cfg.resolve()
        assert str(written) in cm.config_paths

        # Calling again when path is already in cm.config_paths
        StrategyProfileService.apply_profile("penta_multi_asset", target_path=new_cfg, publish_reload=True)
    finally:
        ConfigManager._subscribers = saved_subs
        ConfigManager._instance = None

    # Existing empty (None) YAML + preserve_paper_trading=False
    empty_cfg = tmp_path / "empty.yaml"
    empty_cfg.write_text("", encoding="utf-8")
    StrategyProfileService.apply_profile(
        "penta_multi_asset", target_path=empty_cfg, preserve_paper_trading=False, publish_reload=False
    )

    # Existing non-dict trading + root paper_trading dict + ConfigManager.get_instance raises
    bad_trading_cfg = tmp_path / "bad_trading.yaml"
    bad_trading_cfg.write_text("trading: invalid\npaper_trading:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setattr(
        ConfigManager, "get_instance", classmethod(lambda _cls: (_ for _ in ()).throw(RuntimeError("cm")))
    )
    written2 = StrategyProfileService.apply_profile(
        "penta_multi_asset", target_path=bad_trading_cfg, publish_reload=True
    )
    data = yaml.safe_load(written2.read_text(encoding="utf-8"))
    assert data["paper_trading"] == {"enabled": True}

    # Existing non-dict, non-None paper_trading hits fallback validation error
    bool_pt_cfg = tmp_path / "bool_pt.yaml"
    bool_pt_cfg.write_text("paper_trading: true\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        StrategyProfileService.apply_profile("penta_multi_asset", target_path=bool_pt_cfg, publish_reload=False)


# ---------------------------------------------------------------------------
# role_profiles & ProfileApplicator
# ---------------------------------------------------------------------------


def test_role_profiles_all_remaining_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.warns(DeprecationWarning, match="Deprecated task_role"):
        assert role_profiles.resolve_canonical_task_role("judge", warn=True) == "debate_judge"
    assert role_profiles.resolve_canonical_task_role("judge", warn=False) == "debate_judge"
    assert role_profiles.resolve_canonical_task_role("debate_judge") == "debate_judge"
    assert role_profiles.resolve_canonical_task_role("") == ""

    assert role_profiles.get_role_capability_profile("debate_judge").role_name == "debate_judge"
    assert role_profiles.get_role_capability_profile("nonexistent_role").role_name == "nonexistent_role"
    assert role_profiles.get_role_capability_profile("").role_name == "unknown"

    # Generic fallback branch in _build_profile for _SUBAGENT_ROLES
    monkeypatch.setattr(
        role_profiles,
        "_SUBAGENT_ROLES",
        role_profiles._SUBAGENT_ROLES | {"custom_generic_subagent"},
    )
    sub_prof = role_profiles._build_profile("custom_generic_subagent")
    assert sub_prof.domain_profile == "subagent"
    assert "POSITION" in sub_prof.allowed_tool_categories
    monkeypatch.undo()

    # validate_all_role_profiles & validate_all_62_role_profiles + every error branch
    assert role_profiles.validate_all_62_role_profiles() == role_profiles.ROLE_CAPABILITY_PROFILES

    incomplete = dict(role_profiles.ROLE_CAPABILITY_PROFILES)
    first_role = next(iter(incomplete))
    incomplete.pop(first_role)
    monkeypatch.setattr(role_profiles, "ROLE_CAPABILITY_PROFILES", incomplete)
    with pytest.raises(ValueError, match="Missing RoleCapabilityProfile"):
        role_profiles.validate_all_role_profiles()
    monkeypatch.undo()

    bad_writer = role_profiles.RoleCapabilityProfile(
        role_name=first_role,
        domain_profile="trading",
        allowed_tool_categories=("CORE",),
        allow_broker_write=True,
    )
    with_broker = dict(role_profiles.ROLE_CAPABILITY_PROFILES)
    with_broker[first_role] = bad_writer
    monkeypatch.setattr(role_profiles, "ROLE_CAPABILITY_PROFILES", with_broker)
    with pytest.raises(ValueError, match="allow_broker_write=True"):
        role_profiles.validate_all_role_profiles()
    monkeypatch.undo()

    cyclic = dict(role_profiles.LEGACY_ROLE_ALIASES)
    cyclic[first_role] = first_role
    monkeypatch.setattr(role_profiles, "LEGACY_ROLE_ALIASES", cyclic)
    with pytest.raises(ValueError, match="cycle risk"):
        role_profiles.validate_all_role_profiles()
    monkeypatch.undo()

    bad_target = dict(role_profiles.LEGACY_ROLE_ALIASES)
    bad_target["bad_alias_key"] = "non_canonical_target"
    monkeypatch.setattr(role_profiles, "LEGACY_ROLE_ALIASES", bad_target)
    with pytest.raises(ValueError, match="non-canonical targets"):
        role_profiles.validate_all_role_profiles()
    monkeypatch.undo()

    # resolve_benchmark_tier_name & normalize_task_roles_dict branches
    assert role_profiles.resolve_benchmark_tier_name(None) is None
    assert role_profiles.resolve_benchmark_tier_name("") == ""
    assert role_profiles.resolve_benchmark_tier_name("system_one") == "decision_model"
    assert role_profiles.resolve_benchmark_tier_name("decision_model") == "decision_model"
    assert role_profiles.resolve_benchmark_tier_name("cheap_smart") == "cheap_smart"

    roles_preserve: dict[str, object] = {
        "jev_news_realtime": {"primary": "m1"},
        "jev_position_guard": {"primary": "old"},
        "decision_position_guard": {"primary": "canon"},
    }
    msgs_preserve = role_profiles.normalize_task_roles_dict(roles_preserve, pop_legacy=False)
    assert "jev_news_realtime" in roles_preserve and "decision_news_realtime" in roles_preserve
    assert roles_preserve["decision_position_guard"] == {"primary": "canon"}
    assert len(msgs_preserve) == 1

    roles_pop: dict[str, object] = {
        "jev_news_realtime": {"primary": "m1"},
        "jev_position_guard": {"primary": "old"},
        "decision_position_guard": {"primary": "canon"},
    }
    msgs_pop = role_profiles.normalize_task_roles_dict(roles_pop, pop_legacy=True)
    assert "jev_news_realtime" not in roles_pop and "jev_position_guard" not in roles_pop
    assert len(msgs_pop) == 2

    # AST scanner validate_literal_task_roles_in_src
    broken_py = tmp_path / "broken.py"
    broken_py.write_text("def bad(:\n", encoding="utf-8")
    sample_py = tmp_path / "sample.py"
    sample_py.write_text(
        "\n".join(
            [
                "x = 1 + 2",
                "get_client_for_task('bad_pos')",
                "obj.get_role_capability_profile(role_name='debate_judge')",
                "get_role_capability_profile(task_role='bad_kw', other=1)",
                "other_call(task_role='debate_judge')",
                "other_call(task_role='bad_other_kw')",
                "get_client_for_task(dynamic_var)",
                "get_client_for_task(123)",
                "some_func()()",
            ]
        ),
        encoding="utf-8",
    )
    violations = role_profiles.validate_literal_task_roles_in_src(tmp_path)
    roles_found = [v[3] for v in violations]
    assert "bad_pos" in roles_found
    assert "bad_kw" in roles_found
    assert "bad_other_kw" in roles_found
    monkeypatch.setattr(Path, "rglob", lambda _self, _pat: [sample_py])
    assert isinstance(role_profiles.validate_literal_task_roles_in_src(), list)


def test_profile_applicator_all_provider_cascades_and_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_detected = ProfileApplicator.detect_available_providers(env_dict={"GEMINI_API_KEY": "k"})
    assert env_detected["gemini"] is True

    try:
        ProfileApplicator.register_credential_probe(
            lambda _env: {"opencode": True, "codex": True, "claude_agent": True}
        )
        monkeypatch.setattr(
            "monika.core.security.credential_vault.vault.get_secret",
            lambda _k: (_ for _ in ()).throw(RuntimeError("vault locked")),
        )
        detected = ProfileApplicator.detect_available_providers()
        assert detected["opencode"] is True
        assert detected["codex"] is True
        assert detected["claude_agent"] is True

        ProfileApplicator.register_credential_probe(lambda _env: (_ for _ in ()).throw(RuntimeError("probe err")))
        ProfileApplicator.detect_available_providers()
    finally:
        ProfileApplicator.register_credential_probe(None)
        monkeypatch.undo()

    # Verify single-provider dynamic cascade never emits empty slots
    single_roles = ProfileApplicator.build_task_roles_config("low_latency_cheap", {"openrouter": True})
    assert single_roles["stage1_fundamental"]["primary"] != ""

    # Unknown profile fallback
    unknown_roles = ProfileApplicator.build_task_roles_config("unknown_profile", {"gemini": True})
    assert "debate_judge" in unknown_roles

    # Every single provider-cascade branch across profiles
    all_false = {
        "gemini": False,
        "anthropic": False,
        "openai": False,
        "deepseek": False,
        "zai": False,
        "openrouter": False,
        "ollama": False,
        "openai_compatible": False,
        "9router": False,
        "groq": False,
    }
    for prof, overrides in [
        ("high_analysis_high_freq", {"anthropic": True}),
        ("high_analysis_low_freq", {"gemini": True}),
        ("low_latency_cheap", {"anthropic": True}),
        ("low_latency_cheap", {"openai": True}),
        ("low_latency_cheap", {"deepseek": True}),
        ("low_latency_cheap", {"zai": True}),
        ("low_latency_cheap", {"openrouter": True}),
        ("low_latency_cheap", {"ollama": True}),
        ("low_latency_cheap", {"openai_compatible": True}),
        ("low_latency_cheap", {"9router": True}),
        ("simple_task_high_freq", {"groq": True}),
        ("high_analysis_high_freq", {"groq": True}),
        ("low_latency_cheap", {}),
    ]:
        provs = {**all_false, **overrides}
        cfg = ProfileApplicator.build_task_roles_config(prof, provs)
        assert cfg["voice_transcription"]["primary"]

    # apply_profile_to_settings success & error
    target = tmp_path / "settings.yaml"
    target.write_text("llm: {}\n", encoding="utf-8")
    assert ProfileApplicator.apply_profile_to_settings(str(target), "low_latency_cheap", {"gemini": True}) is True

    monkeypatch.setattr(
        AtomicConfigWriter,
        "update_in_place",
        classmethod(lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full"))),
    )
    assert ProfileApplicator.apply_profile_to_settings(str(target), "low_latency_cheap", {"gemini": True}) is False


def test_audit_task_role_references_skips_unparseable_python_files(tmp_path: Path) -> None:
    from monika.core.config.role_profiles import validate_literal_task_roles_in_src

    broken = tmp_path / "broken_role.py"
    broken.write_text("task_role = (\n", encoding="utf-8")
    assert validate_literal_task_roles_in_src(tmp_path) == []


def test_scraping_config_wave3_fields() -> None:
    from monika.core.config._schemas_platform import ScrapingConfig

    cfg = ScrapingConfig()
    assert cfg.browser_idle_ttl_seconds == 30
    assert cfg.min_browser_free_ram_mb == 350
    assert cfg.browser_tier_mode == "auto"
    assert cfg.twitter_quarantine_ttl_hours == 6

    custom = ScrapingConfig(
        browser_idle_ttl_seconds=120,
        min_browser_free_ram_mb=512,
        browser_tier_mode="chromium",
        twitter_quarantine_ttl_hours=12,
    )
    assert custom.browser_tier_mode == "chromium"
    with pytest.raises(ValidationError):
        ScrapingConfig(min_browser_free_ram_mb=32)
    with pytest.raises(ValidationError):
        ScrapingConfig.model_validate({"browser_tier_mode": "opera"})


def test_is_placeholder_secret_and_resolve_execution_adapter_type(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core.config.settings import is_placeholder_secret, resolve_execution_adapter_type

    assert is_placeholder_secret(None) is True
    assert is_placeholder_secret("") is True
    assert is_placeholder_secret("dummy") is True
    assert is_placeholder_secret("your_gemini_api_key_here") is True
    assert is_placeholder_secret("change_me_to_a_secure_password") is True
    assert is_placeholder_secret("1234567890:ABCdefGHIjklMNOpqrsTUVwxyz") is True
    assert is_placeholder_secret("sk-real-prod-token-999") is False

    monkeypatch.delenv("EXECUTION_ADAPTER", raising=False)
    assert resolve_execution_adapter_type(None) == "live"
    assert resolve_execution_adapter_type(None, default="") == ""
    assert resolve_execution_adapter_type({"execution": "not-a-dict"}) == "live"
    assert resolve_execution_adapter_type({"execution": {"adapter_type": "remote_gateway"}}) == "remote_gateway"

    monkeypatch.setenv("EXECUTION_ADAPTER", "ibkr")
    assert resolve_execution_adapter_type({"execution": {"adapter_type": "live"}}) == "ibkr"

    monkeypatch.setenv("EXECUTION_ADAPTER", "invalid_broker")
    with pytest.raises(ValueError, match="Invalid EXECUTION_ADAPTER"):
        resolve_execution_adapter_type({})


def test_trading_roles_web_multi_agent_alignment_and_browser_isolation() -> None:
    """Verify Stage 1/2/debate roles allow WEB+MULTI_AGENT+skill meta tools while blocking CUA/BROWSER/mutations."""
    from monika.application.analysis.tools.definitions.groups import (
        ASSET_CORE_TOOLS,
        ASSET_EXPANDED_TOOLS,
        MACRO_ANALYSIS_TOOLS,
        MACRO_BUNDLED_TOOLS,
        PER_ASSET_ANALYSIS_TOOLS,
    )
    from monika.application.analysis.tools.unified_registry import unified_tool_registry
    from monika.core.config.role_profiles import get_role_capability_profile
    from monika.core.security.tool_classification import CORE_META_TOOLS, is_tool_category_allowed

    assert {"skills_list", "skill_view"}.issubset(CORE_META_TOOLS)

    trading_roles = (
        "stage1_fundamental",
        "stage1_escalation",
        "stage1_delta_revision",
        "stage2_per_asset_primary",
        "stage2_per_asset_secondary",
        "stage2_session_trigger",
        "portfolio_synthesis",
        "debate_bull",
        "debate_bear",
        "debate_judge",
    )
    assert get_role_capability_profile("unknown_role").allowed_tool_categories == ("CORE",)
    for role_name in trading_roles:
        profile = get_role_capability_profile(role_name)
        assert profile.allow_broker_write is False
        assert profile.allow_filesystem_write is False
        assert profile.allow_cua is False
        assert "WEB" in profile.allowed_tool_categories
        assert "MULTI_AGENT" in profile.allowed_tool_categories
        assert "BROWSER" not in profile.allowed_tool_categories
        assert is_tool_category_allowed("WEB", profile.allowed_tool_categories, tool_name="web_search") is True
        assert (
            is_tool_category_allowed(
                "MULTI_AGENT", profile.allowed_tool_categories, tool_name="delegate_specialist_analysis"
            )
            is True
        )
        for blocked_tool, blocked_cat in (
            ("browser", "BROWSER"),
            ("browser_session_navigate", "BROWSER"),
            ("browser_session_click", "BROWSER"),
            ("browser_session_type", "BROWSER"),
            ("browser_session_snapshot", "BROWSER"),
            ("browser_session_close", "BROWSER"),
            ("terminal", "TERMINAL"),
            ("write_file", "FILE"),
            ("computer_use", "CUA"),
        ):
            assert (
                is_tool_category_allowed(blocked_cat, profile.allowed_tool_categories, tool_name=blocked_tool) is False
            )

    macro_names = {t["name"] for t in MACRO_ANALYSIS_TOOLS}
    asset_core_names = {t["name"] for t in ASSET_CORE_TOOLS}
    per_asset_names = {t["name"] for t in PER_ASSET_ANALYSIS_TOOLS}
    assert "create_skill" not in macro_names
    assert "create_skill" not in asset_core_names
    assert "run_model_benchmark" not in per_asset_names

    role_toolsets = (
        ("stage1_fundamental", (MACRO_BUNDLED_TOOLS, MACRO_ANALYSIS_TOOLS)),
        ("stage2_per_asset_primary", (PER_ASSET_ANALYSIS_TOOLS, ASSET_CORE_TOOLS, ASSET_EXPANDED_TOOLS)),
    )
    for role_name, tool_groups in role_toolsets:
        allowed_cats = get_role_capability_profile(role_name).allowed_tool_categories
        for group in tool_groups:
            for schema in group:
                t_name = str(schema["name"])
                tool_def = unified_tool_registry.get_tool(t_name)
                if tool_def is not None:
                    assert is_tool_category_allowed(tool_def.category, allowed_cats, tool_name=t_name) is True, (
                        f"Role '{role_name}' schema mismatch on tool '{t_name}' (cat={tool_def.category})"
                    )

    from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
    from monika.application.analysis.tools import _registry_schema_views
    from monika.application.analysis.tools.definitions import groups as def_groups

    assert DynamicToolLoader.resolve_registered_tool_category("delegate_specialist_analysis") == "MULTI_AGENT"
    assert isinstance(unified_tool_registry.list_tools(category="MACRO", only_available=False), list)
    _registry_schema_views.run_security_interceptors_impl("custom_tool", {"path": "docs/note.md"})

    class _NoEnsureReg:
        @staticmethod
        def register_post_domain_hook(_hook: object) -> None:
            return None

        @staticmethod
        def list_tools(only_available: bool = False) -> list[object]:
            return []

    import monika.application.analysis.tools.unified_registry as ur_mod

    assert ur_mod.UnifiedToolRegistry().list_tools(category="NONEXISTENT_CAT_XYZ", only_available=False) == []

    orig_reg = ur_mod.unified_tool_registry
    try:
        ur_mod.unified_tool_registry = _NoEnsureReg()  # monkeypatch-free deterministic restore
        assert def_groups._sync_unified_interactive_tools() == []
    finally:
        ur_mod.unified_tool_registry = orig_reg
