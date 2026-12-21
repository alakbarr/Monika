"""Full statement and branch coverage tests for core root modules (container, paths, platform, process_compat)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import threading
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

import monika.core.container as container_mod
import monika.core.paths as paths_mod
import monika.core.platform as platform_mod
import monika.core.process_compat as process_compat_mod
from monika.core.container import (
    ContainerSingletonMeta,
    ServiceContainer,
    clear_container_singleton,
    get_container,
    get_container_singleton,
    resolve_container_singleton,
    set_container_singleton,
)


def _snapshot_container_state() -> tuple[Any, dict[str, Any], dict[str, Any]]:
    return (
        ServiceContainer._instance,
        dict(ServiceContainer._catalog_singletons),
        dict(ServiceContainer._preserved_ports),
    )


def _restore_container_state(snap: tuple[Any, dict[str, Any], dict[str, Any]]) -> None:
    inst, cat, ports = snap
    ServiceContainer._instance = inst
    ServiceContainer._catalog_singletons.clear()
    ServiceContainer._catalog_singletons.update(cat)
    ServiceContainer._preserved_ports.clear()
    ServiceContainer._preserved_ports.update(ports)


def test_container_singleton_meta_and_service_container_full() -> None:
    snap = _snapshot_container_state()
    try:
        ServiceContainer.reset()
        ServiceContainer._catalog_singletons.clear()
        ServiceContainer._preserved_ports.clear()

        class AutoKeyService(metaclass=ContainerSingletonMeta):
            pass

        class ExplicitCatalogService(metaclass=ContainerSingletonMeta):
            _singleton_key = "custom.catalog.svc"
            _singleton_catalog = True

        assert AutoKeyService._instance is None
        svc1 = AutoKeyService()
        AutoKeyService._instance = svc1
        assert AutoKeyService._instance is svc1
        AutoKeyService._instance = None
        assert AutoKeyService._instance is None
        AutoKeyService._instance = svc1
        del AutoKeyService._instance
        assert AutoKeyService._instance is None

        cat_svc = ExplicitCatalogService()
        ExplicitCatalogService._instance = cat_svc
        assert ExplicitCatalogService._instance is cat_svc
        assert get_container_singleton("custom.catalog.svc", catalog=True) is cat_svc
        del ExplicitCatalogService._instance
        assert ExplicitCatalogService._instance is None

        # Catalog pre-population when root container initializes
        ServiceContainer.set_catalog_singleton("pre.cat", "val1")
        root = ServiceContainer()
        assert root.get("pre.cat") == "val1"
        ServiceContainer.set_catalog_singleton("pre.cat", None)
        assert ServiceContainer.get_catalog_singleton("pre.cat") is None

        # Circular parent chain detection
        p1 = ServiceContainer()
        p2 = ServiceContainer(parent=p1)
        p1._parent = p2
        with pytest.raises(ValueError, match="Circular ServiceContainer parent chain"):
            ServiceContainer(parent=p2)
        p1._parent = None

        # resolve_singleton (catalog + normal + lock + hit paths)
        c = get_container()
        c.clear()
        custom_lock = threading.RLock()
        assert c.resolve_singleton("k1", lambda: "created1", lock=custom_lock) == "created1"
        assert c.resolve_singleton("k1", lambda: "ignored", lock=custom_lock) == "created1"
        assert c.resolve_singleton("cat1", lambda: "cat_val", catalog=True) == "cat_val"
        assert c.resolve_singleton("cat1", lambda: "ignored", catalog=True) == "cat_val"

        # Module-level singleton helpers
        assert get_container_singleton("k1") == "created1"
        set_container_singleton("k2", "v2")
        assert get_container_singleton("k2") == "v2"
        set_container_singleton("k2", None)
        assert get_container_singleton("k2") is None
        set_container_singleton("cat2", "cv2", catalog=True)
        assert get_container_singleton("cat2", catalog=True) == "cv2"
        set_container_singleton("cat2", None, catalog=True)
        assert resolve_container_singleton("rk", lambda: "rv") == "rv"
        clear_container_singleton("rk", lock=custom_lock)
        clear_container_singleton("cat1", catalog=True)
        assert get_container_singleton("rk") is None

        # Ports hierarchy and preserved ports
        c.set_port("broker", "mt5")
        assert c.list_ports() == {"broker": "mt5"}
        child = c.extend()
        assert child.get_port("broker") == "mt5"
        child.set_port("local_port", "lp")
        assert child.get_port("local_port") == "lp"
        c.set_port("broker", None)
        assert c.get_port("missing_port", "fallback") == "fallback"
        c.reset_ports()
        assert c.list_ports() == {}

        # Factories & circular factory detection
        c.register_factory("a", lambda ctr: ctr.get("b"))
        c.register_factory("b", lambda ctr: ctr.get("a"))
        with pytest.raises(RuntimeError, match="Circular service factory dependency"):
            c.get("a")

        c.register_factory("good", lambda ctr: "built")
        assert c.resolve("good") == "built"
        assert c.has("good") is True
        assert child.has("good") is True
        assert child.has("nonexistent") is False
        assert child.resolve("nonexistent", "def") == "def"

        isolated = c.isolate("ns1")
        assert isolated.get("_scope_name") == "ns1"
        intercepted = c.intercept({"settings": {"k": 1}})
        assert intercepted.settings == {"k": 1}
        assert c.activity_logger is None
        assert c.mt5_client is None
        assert c.plugin_engine is None
        assert container_mod.Context is ServiceContainer
    finally:
        _restore_container_state(snap)


def test_container_get_instance_double_check(monkeypatch: pytest.MonkeyPatch) -> None:
    snap = _snapshot_container_state()
    try:

        class RacyLock:
            def __enter__(self) -> None:
                ServiceContainer._instance = ServiceContainer()

            def __exit__(self, *_a: object) -> None:
                pass

        ServiceContainer.reset()
        monkeypatch.setattr(ServiceContainer, "_instance_lock", RacyLock())
        inst = ServiceContainer.get_instance()
        assert inst is ServiceContainer._instance
    finally:
        _restore_container_state(snap)


def test_container_port_initializer_and_runtime_hooks() -> None:
    snap = _snapshot_container_state()
    prev_init = ServiceContainer._port_initializer
    prev_hooks = dict(ServiceContainer._runtime_hooks)
    try:
        ServiceContainer.reset()
        ServiceContainer._runtime_hooks.clear()

        # register_runtime_hook / get_runtime_hook / invoke_runtime_hook fail-closed & success
        assert container_mod.get_runtime_hook("missing") is None
        with pytest.raises(RuntimeError, match="is not registered"):
            container_mod.invoke_runtime_hook("missing")

        seen: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        for hook_name in (
            "ensure_infra_ports",
            "ensure_risk_ports",
            "resolve_position_sizer",
            "resolve_risk_gate",
            "resolve_execution_service",
            "bootstrap_application",
        ):
            container_mod.register_runtime_hook(
                hook_name,
                lambda *a, _n=hook_name, **kw: seen.append((_n, a, kw)) or _n,
            )

        assert container_mod.get_runtime_hook("ensure_infra_ports") is not None
        container_mod.ensure_infra_ports_registered({"x": 1})
        container_mod.ensure_risk_ports_registered({"y": 2})
        assert container_mod.resolve_shared_position_sizer({"a": 1}) == "resolve_position_sizer"
        assert container_mod.resolve_shared_risk_gate({"b": 2}) == "resolve_risk_gate"
        assert container_mod.resolve_shared_execution_service({"c": 3}) == "resolve_execution_service"
        assert container_mod.bootstrap_application({"d": 4}, {"e": 5}) == "bootstrap_application"
        assert len(seen) == 6

        container_mod.register_runtime_hook("ensure_infra_ports", None)
        assert container_mod.get_runtime_hook("ensure_infra_ports") is None

        # resolve_port explicit, lazy initializer, uninitialized fallback, and type failure
        assert container_mod.resolve_port("anything", str, explicit="ok") == "ok"
        container_mod.register_port_initializer(None)
        with pytest.raises(RuntimeError, match="is not an instance of str"):
            container_mod.resolve_port("unregistered_port", str)

        container_mod.register_port_initializer(lambda ctr: ctr.register("lazy_port", "ready"))
        assert container_mod.resolve_port("lazy_port", str) == "ready"
        assert container_mod.resolve_port("lazy_port", str) == "ready"
    finally:
        container_mod.register_port_initializer(prev_init)
        ServiceContainer._runtime_hooks.clear()
        ServiceContainer._runtime_hooks.update(prev_hooks)
        _restore_container_state(snap)


def test_paths_resolution_and_atomic_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for env_key in (
        "MONIKA_DATA_DIR",
        "MONIKA_LOGS_DIR",
        "MONIKA_CONFIG_DIR",
        "MONIKA_HOME",
        "MONIKA_RUNTIME_DATA_DIR",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # _resolve_repo_root fallback when marker files are hidden
    with monkeypatch.context() as m:
        m.setattr(Path, "is_file", lambda self: False)
        fallback_root = paths_mod._resolve_repo_root()
        assert fallback_root.name != ""

    # get_default_monika_home across Windows & POSIX branches
    with monkeypatch.context() as m:
        from pathlib import PurePosixPath, PureWindowsPath

        class FakeWinPath(PureWindowsPath):
            @classmethod
            def home(cls) -> "FakeWinPath":
                return cls("C:/Users/monika")

        m.setattr(paths_mod, "Path", FakeWinPath)
        m.setattr(paths_mod.os, "name", "nt")
        m.setenv("LOCALAPPDATA", r"C:\Users\monika\AppData\Local")
        assert paths_mod.get_default_monika_home() == PureWindowsPath(r"C:\Users\monika\AppData\Local") / "Monika"
        m.delenv("LOCALAPPDATA", raising=False)
        assert paths_mod.get_default_monika_home().name == "Monika"

        class FakePosixPath(PurePosixPath):
            @classmethod
            def home(cls) -> "FakePosixPath":
                return cls("/home/monika")

        m.setattr(paths_mod, "Path", FakePosixPath)
        m.setattr(paths_mod.os, "name", "posix")
        m.setenv("XDG_DATA_HOME", "/tmp/xdg")
        assert paths_mod.get_default_monika_home() == PurePosixPath("/tmp/xdg") / "monika"
        m.delenv("XDG_DATA_HOME", raising=False)
        assert paths_mod.get_default_monika_home() == PurePosixPath("/home/monika/.local/share/monika")

    # _resolve_base_dir with MONIKA_HOME
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome"))
    assert paths_mod._resolve_base_dir() == (tmp_path / "mhome").resolve()
    monkeypatch.delenv("MONIKA_HOME", raising=False)
    assert paths_mod._resolve_base_dir() == paths_mod.REPO_ROOT

    assert paths_mod.get_repo_root() == paths_mod.REPO_ROOT
    assert paths_mod.get_base_dir() == paths_mod.BASE_DIR

    # get_data_dir / get_logs_dir / get_config_dir env priority
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "data_env"))
    assert paths_mod.get_data_dir() == (tmp_path / "data_env").resolve()
    monkeypatch.delenv("MONIKA_DATA_DIR", raising=False)
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome"))
    assert paths_mod.get_data_dir() == (tmp_path / "mhome").resolve() / "data"
    assert paths_mod.get_logs_dir() == (tmp_path / "mhome").resolve() / "logs"
    assert paths_mod.get_config_dir() == (tmp_path / "mhome").resolve() / "config"

    monkeypatch.setenv("MONIKA_LOGS_DIR", str(tmp_path / "logs_env"))
    assert paths_mod.get_logs_dir() == (tmp_path / "logs_env").resolve()
    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(tmp_path / "cfg_env"))
    assert paths_mod.get_config_dir() == (tmp_path / "cfg_env").resolve()

    monkeypatch.delenv("MONIKA_LOGS_DIR", raising=False)
    monkeypatch.delenv("MONIKA_CONFIG_DIR", raising=False)
    monkeypatch.delenv("MONIKA_HOME", raising=False)
    assert paths_mod.get_data_dir() == paths_mod.DATA_DIR
    assert paths_mod.get_logs_dir() == paths_mod.LOGS_DIR
    assert paths_mod.get_config_dir() == paths_mod.CONFIG_DIR

    monkeypatch.setattr(paths_mod, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(paths_mod, "SUBAGENT_LOGS_DIR", tmp_path / "subagents")
    monkeypatch.setattr(paths_mod, "SKILLS_DIR", tmp_path / "skills")
    assert paths_mod.get_profiles_dir().is_dir()
    assert paths_mod.get_subagent_logs_dir().is_dir()
    assert paths_mod.get_builtin_skills_dir().is_dir()
    assert paths_mod.get_skills_dir().is_dir()
    assert paths_mod.get_static_skills_dir() == paths_mod.STATIC_SKILLS_DIR
    assert paths_mod.get_static_strategies_dir() == paths_mod.STATIC_STRATEGIES_DIR

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "rt_base_data"))
    assert paths_mod.get_runtime_skills_dir() == (tmp_path / "rt_base_data").resolve() / "runtime_skills"
    assert paths_mod.get_runtime_strategies_dir() == (tmp_path / "rt_base_data").resolve() / "runtime_strategies"
    monkeypatch.setenv("MONIKA_RUNTIME_DATA_DIR", str(tmp_path / "rt"))
    assert paths_mod.get_runtime_skills_dir() == (tmp_path / "rt").resolve() / "runtime_skills"
    assert paths_mod.get_runtime_strategies_dir() == (tmp_path / "rt").resolve() / "runtime_strategies"
    assert paths_mod.get_runtime_playbooks_dir() == (tmp_path / "rt").resolve() / "runtime_skills" / "playbooks"

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "state_data"))
    assert paths_mod.get_session_db_path() == (tmp_path / "state_data").resolve() / "state" / "session_db.sqlite"
    assert paths_mod.get_checkpoints_db_path() == (tmp_path / "state_data").resolve() / "state" / "checkpoints.sqlite"
    assert paths_mod.get_harness_state_db_path() == (tmp_path / "state_data").resolve() / "state" / "harness_state.db"

    # atomic_write_text: normal, transient retry, exhaustion + unlink OSError suppression
    target = tmp_path / "sub" / "file.txt"
    paths_mod.atomic_write_text(target, "hello")
    assert target.read_text(encoding="utf-8") == "hello"
    paths_mod.atomic_write_text(target, "zero_retries", max_retries=0)
    assert target.read_text(encoding="utf-8") == "hello"

    orig_replace = os.replace
    attempts = {"n": 0}

    def flaky_replace(src: Any, dst: Any) -> None:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise PermissionError("locked")
        orig_replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(paths_mod.time, "sleep", lambda _s: None)
        m.setattr(paths_mod.os, "replace", flaky_replace)
        paths_mod.atomic_write_text(target, "retried")
        assert target.read_text(encoding="utf-8") == "retried"

        def always_fail_replace(src: Any, dst: Any) -> None:
            raise OSError("perm denied")

        m.setattr(paths_mod.os, "replace", always_fail_replace)
        with pytest.raises(OSError, match="perm denied"):
            paths_mod.atomic_write_text(target, "fail1", max_retries=2)

        # Trigger OSError when unlinking leftover tmp file in finally block
        orig_unlink = Path.unlink

        def fail_tmp_unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name.startswith(".tmp_"):
                raise OSError("cannot unlink")
            orig_unlink(self, missing_ok=missing_ok)

        m.setattr(Path, "unlink", fail_tmp_unlink)
        with pytest.raises(OSError, match="perm denied"):
            paths_mod.atomic_write_text(target, "fail2", max_retries=1)

    # resolve_data_path and resolve_config_path
    active_data = tmp_path / "active_data"
    active_cfg = tmp_path / "active_cfg"
    repo_root_fake = tmp_path / "fake_repo"
    (repo_root_fake / "data").mkdir(parents=True)
    (repo_root_fake / "data" / "repo_only.txt").write_text("rdata", encoding="utf-8")
    (repo_root_fake / "config").mkdir(parents=True)
    (repo_root_fake / "config" / "repo_only.yaml").write_text("k: v", encoding="utf-8")
    active_data.mkdir()
    (active_data / "local.txt").write_text("ldata", encoding="utf-8")
    active_cfg.mkdir()
    (active_cfg / "local.yaml").write_text("k: local", encoding="utf-8")

    monkeypatch.setenv("MONIKA_DATA_DIR", str(active_data))
    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(active_cfg))
    monkeypatch.setattr(paths_mod, "REPO_ROOT", repo_root_fake)

    with pytest.raises(ValueError, match="Path traversal"):
        paths_mod.resolve_data_path("../../escape.txt")
    with pytest.raises(ValueError, match="Path traversal"):
        paths_mod.resolve_config_path("../../escape.yaml")

    assert paths_mod.resolve_data_path("local.txt") == (active_data / "local.txt").resolve()
    assert paths_mod.resolve_data_path("repo_only.txt") == (repo_root_fake / "data" / "repo_only.txt").resolve()
    assert paths_mod.resolve_data_path("missing.txt") == (active_data / "missing.txt").resolve()

    assert paths_mod.resolve_config_path("local.yaml") == (active_cfg / "local.yaml").resolve()
    assert paths_mod.resolve_config_path("repo_only.yaml") == (repo_root_fake / "config" / "repo_only.yaml").resolve()
    assert paths_mod.resolve_config_path("missing.yaml") == (active_cfg / "missing.yaml").resolve()

    # load_curated_equity_universe_file edge cases
    paths_mod.load_curated_equity_universe_file.cache_clear()
    exact_real, canon_real = paths_mod.load_curated_equity_universe_file()
    assert isinstance(exact_real, frozenset)
    assert len(exact_real) > 0 or len(canon_real) == 0

    monkeypatch.setattr(paths_mod, "get_repo_root", lambda: tmp_path / "empty_repo")
    paths_mod.load_curated_equity_universe_file.cache_clear()
    assert paths_mod.load_curated_equity_universe_file() == (frozenset(), frozenset())

    uni_dir = tmp_path / "custom_repo" / "config" / "universes"
    uni_dir.mkdir(parents=True)
    (uni_dir / "us_equities_303.json").write_text(
        json.dumps(
            {
                "symbols": [
                    {"symbol": "", "canonical": ""},
                    {"symbol": "_", "canonical": ""},
                    {"symbol": "#AAPL.US", "canonical": "AAPL.NAS"},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(paths_mod, "get_repo_root", lambda: tmp_path / "custom_repo")
    paths_mod.load_curated_equity_universe_file.cache_clear()
    ex, ca = paths_mod.load_curated_equity_universe_file()
    assert "#AAPL.US" in ex
    assert "AAPL" in ca
    paths_mod.load_curated_equity_universe_file.cache_clear()


@pytest.mark.asyncio
async def test_platform_helpers_cross_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio.proactor_events as pe

    # patch_proactor_connection_lost non-Windows branch
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", False)
    assert platform_mod.patch_proactor_connection_lost() is False

    # patch_proactor_connection_lost Windows branches with fake transport class
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", True)

    class FakeSock:
        def __init__(self, fd: int = 5, fail_shutdown: bool = False) -> None:
            self._fd = fd
            self._fail = fail_shutdown
            self.closed = False

        def fileno(self) -> int:
            return self._fd

        def shutdown(self, _how: int) -> None:
            if self._fail:
                raise OSError("RST")

        def close(self) -> None:
            self.closed = True

    class FakeServer:
        def __init__(self) -> None:
            self.detached: list[Any] = []

        def _detach(self, tr: Any) -> None:
            self.detached.append(tr)

    class FakeTransport:
        def _call_connection_lost(self, exc: Any) -> None:
            pass

    monkeypatch.setattr(pe, "_ProactorBasePipeTransport", FakeTransport, raising=False)
    assert platform_mod.patch_proactor_connection_lost() is True
    assert platform_mod.patch_proactor_connection_lost() is True  # already patched

    tr_done = FakeTransport()
    tr_done._called_connection_lost = True
    tr_done._call_connection_lost(None)

    tr_ok = FakeTransport()
    tr_ok._called_connection_lost = False
    tr_ok._protocol = MagicMock()
    sock_ok = FakeSock(fd=7, fail_shutdown=True)
    tr_ok._sock = sock_ok
    srv = FakeServer()
    tr_ok._server = srv
    tr_ok._call_connection_lost(RuntimeError("boom"))
    assert sock_ok.closed is True
    assert tr_ok._sock is None
    assert srv.detached == [tr_ok]
    assert tr_ok._called_connection_lost is True

    tr_none = FakeTransport()
    tr_none._called_connection_lost = False
    tr_none._protocol = MagicMock()
    tr_none._sock = None
    tr_none._server = None
    tr_none._call_connection_lost(None)
    assert tr_none._called_connection_lost is True

    class NoMethodTransport:
        pass

    monkeypatch.setattr(pe, "_ProactorBasePipeTransport", NoMethodTransport, raising=False)
    assert platform_mod.patch_proactor_connection_lost() is False
    monkeypatch.setattr(pe, "_ProactorBasePipeTransport", None, raising=False)
    assert platform_mod.patch_proactor_connection_lost() is False

    orig_import = __import__

    def fail_pe_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "asyncio.proactor_events":
            raise ImportError("missing")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fail_pe_import)
    assert platform_mod.patch_proactor_connection_lost() is False
    monkeypatch.undo()

    # configure_event_loop & get_loop_factory & run_async across versions & OSes
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_mod, "patch_proactor_connection_lost", lambda: True)
    monkeypatch.setattr(platform_mod.sys, "version_info", (3, 12, 0))
    monkeypatch.setattr(asyncio, "ProactorEventLoop", object, raising=False)
    assert "loop_factory" in platform_mod.get_loop_factory()
    monkeypatch.setattr(asyncio, "ProactorEventLoop", None, raising=False)
    assert platform_mod.configure_event_loop() == {}

    monkeypatch.setattr(platform_mod, "IS_WINDOWS", False)
    fake_uv = types.ModuleType("uvloop")
    fake_new_loop = lambda: None
    setattr(fake_uv, "new_event_loop", fake_new_loop)
    monkeypatch.setitem(sys.modules, "uvloop", fake_uv)
    assert platform_mod.configure_event_loop()["loop_factory"] is fake_new_loop

    def fail_uv_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "uvloop":
            raise ImportError("no uvloop")
        return orig_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "uvloop", raising=False)
    monkeypatch.setattr("builtins.__import__", fail_uv_import)
    assert platform_mod.configure_event_loop() == {}
    monkeypatch.undo()

    monkeypatch.setattr(platform_mod.sys, "version_info", (3, 11, 0))
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", False)
    assert platform_mod.configure_event_loop() == {}

    called_run: list[Any] = []
    monkeypatch.setattr(asyncio, "run", lambda coro, **kw: called_run.append((coro, kw)) or "ran")
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", True)
    monkeypatch.setattr(asyncio, "WindowsProactorEventLoopPolicy", lambda: "pol", raising=False)
    monkeypatch.setattr(asyncio, "set_event_loop_policy", lambda _p: (_ for _ in ()).throw(RuntimeError("fail")))
    assert platform_mod.configure_event_loop() == {}
    assert platform_mod.run_async("coro_obj") == "ran"
    monkeypatch.setattr(asyncio, "set_event_loop_policy", lambda _p: None)
    assert platform_mod.configure_event_loop() == {}
    assert platform_mod.run_async("coro_obj2") == "ran"
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", False)
    assert platform_mod.run_async("coro_311_posix") == "ran"
    monkeypatch.setattr(platform_mod.sys, "version_info", (3, 12, 0))
    monkeypatch.setattr(platform_mod, "get_loop_factory", lambda: {})
    assert platform_mod.run_async("coro_obj3") == "ran"
    monkeypatch.undo()

    assert platform_mod.normalize_path("") == Path(".")
    assert platform_mod.normalize_path(tmp_path) == tmp_path.resolve()

    # safe_subprocess_run: Windows path (env=None and explicit env) and Linux path + fallback
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", True)
    env_none_cmd = [sys.executable, "-c", "print('hi')"] if sys.platform == "win32" else ["echo", "hi"]
    rc, out, err = await platform_mod.safe_subprocess_run(env_none_cmd)
    assert rc == 0
    assert "hi" in out
    env_clean = {k: v for k, v in os.environ.items() if k != "COVERAGE_PROCESS_START" and not k.startswith("COV_CORE_")}
    rc2, out2, err2 = await platform_mod.safe_subprocess_run(
        [sys.executable, "-c", "print('env_ok')"], cwd=tmp_path, env=env_clean, timeout=10.0
    )
    assert rc2 == 0 and "env_ok" in out2 and err2 == ""

    monkeypatch.setattr(platform_mod, "IS_WINDOWS", False)

    class FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"out_bytes", b"err_bytes"

    async def fake_create_sub(*_a: Any, **_kw: Any) -> FakeProc:
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_sub)
    assert await platform_mod.safe_subprocess_run(["echo", "1"], env={}, timeout=2.0) == (0, "out_bytes", "err_bytes")
    assert await platform_mod.safe_subprocess_run(["echo", "2"], env={}, capture_output=False) == (
        0,
        "out_bytes",
        "err_bytes",
    )

    async def raise_not_impl(*_a: Any, **_kw: Any) -> Any:
        raise NotImplementedError("selector loop")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", raise_not_impl)
    ld_lib = os.environ.get("LD_LIBRARY_PATH", "")
    fb_env = {"LD_LIBRARY_PATH": ld_lib} if sys.platform != "win32" and ld_lib else {}
    rc3, out3, _ = await platform_mod.safe_subprocess_run(
        [sys.executable, "-c", "print('fb')"], cwd=tmp_path, env=fb_env
    )
    assert rc3 == 0 and "fb" in out3

    # get_platform_info
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", True)
    assert platform_mod.get_platform_info()["os_name"] == "Windows"
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_mod, "IS_LINUX", True)
    assert platform_mod.get_platform_info()["os_name"] == "Linux"
    monkeypatch.setattr(platform_mod, "IS_LINUX", False)
    monkeypatch.setattr(platform_mod, "IS_DARWIN", True)
    assert platform_mod.get_platform_info()["os_name"] == "macOS"
    monkeypatch.setattr(platform_mod, "IS_DARWIN", False)
    assert platform_mod.get_platform_info()["os_name"] == "Unix"

    # normalize_shell_command_for_platform
    assert platform_mod.normalize_shell_command_for_platform("cat foo.txt") == "cat foo.txt"
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", True)
    assert platform_mod.normalize_shell_command_for_platform("") == ""
    assert "Substring(0, 50)" in platform_mod.normalize_shell_command_for_platform("cat a.txt | head -c 50")
    assert "Select-Object -First 5" in platform_mod.normalize_shell_command_for_platform("cat a.txt | head -n 5")
    assert "Select-Object -First 7" in platform_mod.normalize_shell_command_for_platform("head -n 7 a.txt")
    assert "Select-Object -Last 8" in platform_mod.normalize_shell_command_for_platform("tail -n 8 a.txt")
    assert "Substring(0, 20)" in platform_mod.normalize_shell_command_for_platform("ls | head -c 20")
    assert "Select-Object -First 3" in platform_mod.normalize_shell_command_for_platform("ls | head -n 3")
    assert "Select-Object -Last 4" in platform_mod.normalize_shell_command_for_platform("ls | tail -n 4")
    assert "Select-String" in platform_mod.normalize_shell_command_for_platform('ls | grep "foo"')
    assert platform_mod.normalize_shell_command_for_platform("echo plain") == "echo plain"

    # set_thread_execution_state & prevent_system_sleep
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", False)
    assert platform_mod.set_thread_execution_state(True) is False
    monkeypatch.setattr(platform_mod, "IS_WINDOWS", True)
    with platform_mod.prevent_system_sleep():
        pass
    async with platform_mod.prevent_system_sleep():
        pass

    import ctypes

    monkeypatch.setattr(ctypes, "windll", None, raising=False)
    assert platform_mod.set_thread_execution_state(False) is False

    fake_windll = MagicMock()
    fake_windll.kernel32.SetThreadExecutionState.side_effect = RuntimeError("ctypes err")
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)
    assert platform_mod.set_thread_execution_state(True) is False

    import importlib

    monkeypatch.setattr(sys, "platform", "linux")
    try:
        reloaded_plat = importlib.reload(platform_mod)
        assert reloaded_plat.IS_WINDOWS is False
    finally:
        monkeypatch.undo()
        importlib.reload(platform_mod)


@pytest.mark.asyncio
async def test_process_compat_wrappers(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()

    # _PopenStdin
    buf = io.BytesIO()
    stdin_wrap = process_compat_mod._PopenStdin(buf, loop)
    await stdin_wrap.drain()  # empty early return
    stdin_wrap.write(b"abc")
    await stdin_wrap.drain()
    assert buf.getvalue() == b"abc"
    stdin_wrap.close()

    broken_pipe = MagicMock()
    broken_pipe.close.side_effect = OSError("already closed")
    process_compat_mod._PopenStdin(broken_pipe, loop).close()
    process_compat_mod._PopenStdin(None, loop).close()

    # _PopenStreamReader: normal lines, oversized lines, QueueFull drops, exceptions, remainder handling
    chunks = [
        b"short1\n",
        b"X" * 2048 + b"\n",  # triggers oversized line (> 1024)
        b"rest_of_oversized\n",
        b"chunk_two_lines\nsecond\n",
        b"",
    ]

    class FakePipe:
        def __init__(self, items: list[bytes]) -> None:
            self._items = list(items)

        def readline(self, _limit: int = -1) -> bytes:
            if not self._items:
                return b""
            return self._items.pop(0)

    # First exercise _safe_put saturation and loop runtime exception in reader thread
    fake_pipe_err = MagicMock()
    fake_pipe_err.readline.side_effect = RuntimeError("pipe broken")
    closed_loop = MagicMock()
    closed_loop.call_soon_threadsafe.side_effect = RuntimeError("loop closed")
    r_err = process_compat_mod._PopenStreamReader(fake_pipe_err, closed_loop, max_line_bytes=512)
    r_err._thread.join(timeout=2.0)

    # Direct QueueFull drop path
    r_err._queue = asyncio.Queue(maxsize=1)
    r_err._queue.put_nowait(b"1")
    r_err._safe_put(b"drop1")
    r_err._safe_put(b"drop2")
    r_err._dropped_chunks = 9
    r_err._safe_put(b"drop10")
    assert r_err._dropped_chunks == 10

    # Oversized line spanning two readline calls (without newline then with newline)
    pipe_span = FakePipe([b"A" * 1025, b"B" * 10 + b"\n", b"hello_world\n", b""])
    reader = process_compat_mod._PopenStreamReader(pipe_span, loop, max_line_bytes=1024)
    reader._thread.join(timeout=2.0)
    assert await reader.read(5) == b"hello"
    assert await reader.read(2) == b"_w"
    assert await reader.read(-1) == b"orld\n"
    assert await reader.read(-1) == b""
    assert await reader.read(4) == b""  # EOF cached

    # Readline with remainder containing newline and without newline
    r_line = process_compat_mod._PopenStreamReader(FakePipe([b"a\nb\n", b"end", b""]), loop)
    r_line._thread.join(timeout=2.0)
    assert await r_line.read(1) == b"a"  # leaves remainder b"\nb\n"
    assert await r_line.readline() == b"\n"
    assert await r_line.readline() == b"b\n"
    assert await r_line.read(1) == b"e"  # leaves remainder b"nd" without newline
    assert await r_line.readline() == b"nd"
    assert await r_line.readline() == b""
    assert await r_line.readline() == b""  # EOF cached

    r_direct = process_compat_mod._PopenStreamReader(FakePipe([b"direct\n", b""]), loop)
    r_direct._thread.join(timeout=2.0)
    assert await r_direct.readline() == b"direct\n"

    # Exception in readline with working loop
    ex_pipe = MagicMock()
    ex_pipe.readline.side_effect = ValueError("read fail")
    r_ex_ok = process_compat_mod._PopenStreamReader(ex_pipe, loop)
    r_ex_ok._thread.join(timeout=2.0)
    assert await r_ex_ok.read() == b""

    # _PopenStdioProcess with real fast python process
    proc = process_compat_mod._PopenStdioProcess(
        [
            sys.executable,
            "-c",
            "import sys; data = sys.stdin.buffer.read(); sys.stdout.buffer.write(data); sys.stdout.buffer.flush()",
        ],
        dict(os.environ),
        loop,
    )
    assert proc.pid > 0
    assert proc.returncode is None
    proc.stdin.write(b"ping\n")
    await proc.stdin.drain()
    proc.stdin.close()
    out = await proc.stdout.read()
    assert out == b"ping\n"
    rc = await proc.wait()
    assert rc == 0

    proc2 = process_compat_mod._PopenStdioProcess(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        dict(os.environ),
        loop,
    )
    proc2.terminate()
    proc2.kill()
    await proc2.wait()
