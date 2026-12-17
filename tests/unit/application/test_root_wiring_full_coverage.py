from __future__ import annotations

import errno
import logging
import os
import runpy
import selectors
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import monika.application.bootstrap as bootstrap_mod
import monika.application.bootstrap_resolvers as resolvers_mod
import monika.application.bootstrap_runtime_net as net_mod
import monika.application.main as app_main
from monika.application.execution.broker_registry import BrokerAdapterRegistry, _register_builtins
from monika.core.container import ServiceContainer
from monika.domain.ports import (
    get_context_fact_extractor,
    get_llm_plugin_hook_emitter,
    get_mcp_quant_intel_handlers,
    get_prompt_section_formatter,
)
from monika.domain.ports.risk_ports import emit_risk_hook, get_strategy_factor_family
from monika.infrastructure.di_registry import get_infra_runtime_bindings, register_canonical_infrastructure_ports


def _reset_broker_registry() -> None:
    BrokerAdapterRegistry.reset()
    _register_builtins()


# ---------------------------------------------------------------------------
# 1. infrastructure/di_registry.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_di_registry_bindings_and_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    container = ServiceContainer()
    register_canonical_infrastructure_ports(container)
    assert container.has("unit_of_work")
    assert container.has("graph_runtime_port")

    fake_maintenance = SimpleNamespace(
        ensure_tables=AsyncMock(),
        check_health=AsyncMock(return_value=SimpleNamespace(healthy=True, detail="ok")),
    )
    fake_adapter = SimpleNamespace(maintenance=fake_maintenance)
    monkeypatch.setattr("monika.infrastructure.adapters.SqlAlchemyPersistenceAdapter", lambda: fake_adapter)

    bindings = get_infra_runtime_bindings()
    await bindings["ensure_db_tables"]()
    fake_maintenance.ensure_tables.assert_awaited_once()

    await bindings["check_db_connectivity"]()
    fake_maintenance.check_health.assert_awaited_once()

    fake_maintenance.check_health = AsyncMock(return_value=SimpleNamespace(healthy=False, detail="db offline"))
    with pytest.raises(RuntimeError, match="db offline"):
        await bindings["check_db_connectivity"]()

    fake_maintenance.check_health = AsyncMock(return_value=SimpleNamespace(healthy=False, detail=""))
    with pytest.raises(RuntimeError, match="Database connectivity check failed"):
        await bindings["check_db_connectivity"]()


# ---------------------------------------------------------------------------
# 2. application/main.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_app_main_runtime_and_db_helpers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    orig_init = app_main._PROCESS_RUNTIME_INITIALIZED
    app_main._PROCESS_RUNTIME_INITIALIZED = False
    try:
        boot_mock = MagicMock()
        setup_mock = MagicMock()
        monkeypatch.setattr("monika.application.bootstrap.bootstrap_runtime", boot_mock)
        monkeypatch.setattr("monika.core.paths.get_logs_dir", lambda: tmp_path / "logs")
        monkeypatch.setattr("monika.core.telemetry.activity_logger.setup_logging", setup_mock)

        app_main.init_process_runtime()
        assert app_main._PROCESS_RUNTIME_INITIALIZED is True
        boot_mock.assert_called_once()
        setup_mock.assert_called_once_with(log_dir=str(tmp_path / "logs"), level=logging.INFO)

        # Idempotent second call returns immediately
        app_main.init_process_runtime(log_level=logging.DEBUG)
        boot_mock.assert_called_once()

        # Explicit log level branch
        app_main._PROCESS_RUNTIME_INITIALIZED = False
        app_main.init_process_runtime(log_level=logging.DEBUG)
        assert setup_mock.call_args_list[-1].kwargs["level"] == logging.DEBUG
    finally:
        app_main._PROCESS_RUNTIME_INITIALIZED = orig_init

    fake_persistence = SimpleNamespace(
        maintenance=SimpleNamespace(initialize=AsyncMock(), close=AsyncMock()),
    )
    monkeypatch.setattr("monika.core.container.resolve_port", lambda _name, _iface: fake_persistence)
    await app_main.init_db()
    await app_main.close_db()
    fake_persistence.maintenance.initialize.assert_awaited_once()
    fake_persistence.maintenance.close.assert_awaited_once()


def test_app_main_entrypoint_watchdog_and_env_fence(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_path = os.environ.get("PATH", "")
    monkeypatch.setenv("PATH", orig_path)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setenv("MONIKA_ARM_STARTUP_WATCHDOG", "1")
    monkeypatch.setattr(sys, "argv", ["monika"])

    watchdog_calls: list[float] = []
    main_calls: list[bool] = []

    def _fake_arm(*, timeout_s: float) -> None:
        watchdog_calls.append(timeout_s)

    def _fake_load_dotenv(*_args: object, **_kwargs: object) -> bool:
        os.environ["PATH"] = "hijacked_path"
        return True

    def _fake_orch_main() -> None:
        main_calls.append(True)

    monkeypatch.setattr("monika.application.agent.monitors.startup_watchdog.arm_startup_watchdog", _fake_arm)
    monkeypatch.setattr("dotenv.load_dotenv", _fake_load_dotenv)
    monkeypatch.setattr("monika.application.orchestrator.main", _fake_orch_main)

    main_file = str(Path(app_main.__file__).resolve())
    runpy.run_path(main_file, run_name="__main__")

    assert watchdog_calls == [180.0]
    assert main_calls == [True]
    assert os.environ["PATH"] == orig_path


# ---------------------------------------------------------------------------
# 3. application/bootstrap_runtime_net.py
# ---------------------------------------------------------------------------


class _FakeSocket:
    def __init__(
        self,
        af: int,
        socktype: int,
        proto: int,
        *,
        connect_err: int = 0,
        so_error: int = 0,
        close_raises: bool = False,
        bind_raises: bool = False,
    ) -> None:
        self.af = af
        self.socktype = socktype
        self.proto = proto
        self.connect_err = connect_err
        self.so_error = so_error
        self.close_raises = close_raises
        self.bind_raises = bind_raises
        self.bound_to: tuple[str, int] | None = None
        self.blocking: bool | None = None
        self.timeout_val: float | None = None
        self.closed = False

    def bind(self, addr: tuple[str, int]) -> None:
        if self.bind_raises:
            raise OSError("bind failed")
        self.bound_to = addr

    def setblocking(self, flag: bool) -> None:
        self.blocking = flag

    def settimeout(self, timeout: float | None) -> None:
        self.timeout_val = timeout

    def connect_ex(self, _sa: object) -> int:
        return self.connect_err

    def getsockopt(self, _lvl: int, _opt: int) -> int:
        return self.so_error

    def close(self) -> None:
        self.closed = True
        if self.close_raises:
            raise RuntimeError("close error")


def test_race_dual_stack_socket_validation_and_immediate_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(OSError, match="No valid socket targets"):
        net_mod.race_dual_stack_socket([])

    # First target stays in-flight (EINPROGRESS) and fails close; second connects immediately (err==0)
    s1 = _FakeSocket(socket.AF_INET6, socket.SOCK_STREAM, 0, connect_err=errno.EINPROGRESS, close_raises=True)
    s2 = _FakeSocket(socket.AF_INET, socket.SOCK_STREAM, 0, connect_err=0)
    created = [s1, s2]

    class _ImmediateSelector:
        def register(self, *_a: object, **_kw: object) -> None:
            return None

        def unregister(self, *_a: object, **_kw: object) -> None:
            return None

        def select(self, timeout: float = 0.0) -> list[object]:
            return []

        def close(self) -> None:
            return None

    ticks = iter([0.0, 0.0, 0.05, 0.30, 0.30, 0.30])
    monkeypatch.setattr(net_mod.selectors, "DefaultSelector", _ImmediateSelector)
    monkeypatch.setattr(net_mod.socket, "socket", lambda af, st, pr: created.pop(0))
    monkeypatch.setattr(net_mod.time, "monotonic", lambda: next(ticks, 0.40))

    addr_info = [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::1", 443, 0, 0)),
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::2", 443, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.2.3.4", 443)),
    ]
    winner = net_mod.race_dual_stack_socket(addr_info, effective_timeout=5.0, source_address=("0.0.0.0", 0))
    assert winner is s2
    assert s2.blocking is True
    assert s1.bound_to == ("0.0.0.0", 0)
    assert s1.closed is True


def test_race_dual_stack_socket_selector_winner_loser_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    # Real socket.socket subclass check is needed for isinstance(sock, socket.socket)
    orig_socket_cls = socket.socket

    class _SockProxy(orig_socket_cls):
        _queue: list[_SockProxy] = []

        def __new__(cls, *_args: object, **_kwargs: object) -> _SockProxy:
            if cls._queue:
                return cls._queue.pop(0)
            return orig_socket_cls.__new__(cls)

        def __init__(self, *_args: object, so_error: int = 0, close_raises: bool = False) -> None:
            if getattr(self, "_ready", False):
                return
            self._ready = True
            self._so_error = so_error
            self._close_raises = close_raises
            self.blocking_calls: list[bool] = []
            self.timeout_calls: list[float | None] = []
            self.closed_flag = False

        def setblocking(self, flag: bool) -> None:
            self.blocking_calls.append(flag)

        def settimeout(self, timeout: float | None) -> None:
            self.timeout_calls.append(timeout)

        def connect_ex(self, _sa: object) -> int:
            return errno.EINPROGRESS

        def getsockopt(self, _lvl: int, _opt: int) -> int:
            return self._so_error

        def close(self) -> None:
            self.closed_flag = True
            if self._close_raises:
                raise RuntimeError("close boom")

    loser_err_sock = _SockProxy(so_error=errno.ECONNREFUSED, close_raises=True)
    winner_sock = _SockProxy(so_error=0)
    other_inflight = _SockProxy(so_error=0, close_raises=True)
    stray_sock = _SockProxy(so_error=errno.ECONNREFUSED)
    _SockProxy._queue = [loser_err_sock, winner_sock, other_inflight]

    class _SelectOnceSelector:
        def __init__(self) -> None:
            self._step = 0

        def register(self, *_a: object, **_kw: object) -> None:
            return None

        def unregister(self, sock: object) -> None:
            if sock is other_inflight:
                raise RuntimeError("unregister boom")

        def select(self, timeout: float = 0.0) -> list[tuple[SimpleNamespace, int]]:
            self._step += 1
            if self._step == 1:
                return [(SimpleNamespace(fileobj="not-a-socket"), selectors.EVENT_WRITE)]
            if self._step == 2:
                return [(SimpleNamespace(fileobj=loser_err_sock), selectors.EVENT_WRITE)]
            if self._step == 3:
                return []
            if self._step == 4:
                return [
                    (SimpleNamespace(fileobj=stray_sock), selectors.EVENT_WRITE),
                    (SimpleNamespace(fileobj=winner_sock), selectors.EVENT_WRITE),
                ]
            return []

        def close(self) -> None:
            return None

    # Include a small tick (0.10) before next_launch_time (0.25) to cover 81->109 False branch
    ticks = iter([0.0, 0.0, 0.0, 0.05, 0.05, 0.10, 0.10, 0.10, 0.10, 0.30, 0.30, 0.35, 0.35, 0.60, 0.60, 0.65])
    monkeypatch.setattr(net_mod.selectors, "DefaultSelector", _SelectOnceSelector)
    monkeypatch.setattr(net_mod.socket, "socket", _SockProxy)
    monkeypatch.setattr(net_mod.time, "monotonic", lambda: next(ticks, 1.0))

    addr_info = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("2.2.2.2", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("3.3.3.3", 443)),
    ]
    res = net_mod.race_dual_stack_socket(addr_info, effective_timeout=10.0)
    assert res is winner_sock
    assert loser_err_sock.closed_flag is True
    assert other_inflight.closed_flag is True


def test_race_dual_stack_socket_timeouts_and_failure_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Socket creation raises -> last_err re-raised after loop exits
    monkeypatch.setattr(net_mod.socket, "socket", lambda *_a: (_ for _ in ()).throw(OSError("socket creation fail")))
    monkeypatch.setattr(net_mod.time, "sleep", lambda _s: None)
    ticks_err = iter([0.0, 0.0, 0.01, 0.02, 0.03])
    monkeypatch.setattr(net_mod.time, "monotonic", lambda: next(ticks_err, 0.05))
    with pytest.raises(OSError, match="socket creation fail"):
        net_mod.race_dual_stack_socket(
            [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", 80))], effective_timeout=5.0
        )

    # 2. Immediate non-EINPROGRESS connect_ex error -> s.close(), no last_err -> TimeoutError
    bad_sock = _FakeSocket(socket.AF_INET, socket.SOCK_STREAM, 0, connect_err=errno.ECONNREFUSED)
    monkeypatch.setattr(net_mod.socket, "socket", lambda *_a: bad_sock)
    ticks_to = iter([0.0, 0.0, 0.01, 0.02, 0.03])
    monkeypatch.setattr(net_mod.time, "monotonic", lambda: next(ticks_to, 0.05))
    with pytest.raises(TimeoutError, match="timed out"):
        net_mod.race_dual_stack_socket(
            [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", 80))], effective_timeout=2.0
        )
    assert bad_sock.closed is True

    # 3. Deadline expires with in-flight sockets -> finally closes remaining sockets (including close raising)
    rem_ok = _FakeSocket(socket.AF_INET, socket.SOCK_STREAM, 0, connect_err=errno.EINPROGRESS, close_raises=False)
    rem_err = _FakeSocket(socket.AF_INET, socket.SOCK_STREAM, 0, connect_err=errno.EINPROGRESS, close_raises=True)
    rem_list = [rem_ok, rem_err]

    class _EmptySelector:
        def register(self, *_a: object, **_kw: object) -> None:
            return None

        def select(self, timeout: float = 0.0) -> list[object]:
            return []

        def close(self) -> None:
            return None

    ticks_rem = iter([0.0, 0.0, 0.01, 0.02, 0.03, 0.30, 0.30, 0.31, 0.32, 5.0])
    monkeypatch.setattr(net_mod.selectors, "DefaultSelector", _EmptySelector)
    monkeypatch.setattr(net_mod.socket, "socket", lambda *_a: rem_list.pop(0))
    monkeypatch.setattr(net_mod.time, "monotonic", lambda: next(ticks_rem, 10.0))
    with pytest.raises(TimeoutError):
        net_mod.race_dual_stack_socket(
            [
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", 80)),
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("2.2.2.2", 80)),
            ],
            effective_timeout=1.0,
        )
    assert rem_ok.closed is True
    assert rem_err.closed is True


def test_install_happy_eyeballs_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_create = socket.create_connection
    orig_installed = net_mod._HAPPY_EYEBALLS_INSTALLED
    try:
        orig_calls: list[tuple[object, object]] = []
        fake_orig_sock = object()

        def _fake_orig(addr: object, timeout: object = None, *_a: object, **_kw: object) -> object:
            orig_calls.append((addr, timeout))
            return fake_orig_sock

        monkeypatch.setattr(net_mod.socket, "create_connection", _fake_orig)
        net_mod._HAPPY_EYEBALLS_INSTALLED = False

        net_mod._install_happy_eyeballs()
        assert net_mod._HAPPY_EYEBALLS_INSTALLED is True
        installed_fn = net_mod.socket.create_connection
        # Idempotent call keeps same wrapper
        net_mod._install_happy_eyeballs()
        assert net_mod.socket.create_connection is installed_fn

        # Localhost bypasses racer
        assert net_mod.socket.create_connection(("localhost", 8080)) is fake_orig_sock
        assert net_mod.socket.create_connection(("127.0.0.1", 8080)) is fake_orig_sock

        # getaddrinfo failure falls back to original
        monkeypatch.setattr(net_mod.socket, "getaddrinfo", lambda *_a: (_ for _ in ()).throw(socket.gaierror("dns")))
        assert net_mod.socket.create_connection(("example.com", 443)) is fake_orig_sock

        # Successful race
        monkeypatch.setattr(
            net_mod.socket,
            "getaddrinfo",
            lambda *_a: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))],
        )
        raced_sock = object()
        monkeypatch.setattr(net_mod, "race_dual_stack_socket", lambda *_a, **_kw: raced_sock)
        assert net_mod.socket.create_connection(("example.com", 443), timeout=3.0) is raced_sock

        # OSError from racer is re-raised
        monkeypatch.setattr(net_mod, "race_dual_stack_socket", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("net")))
        with pytest.raises(OSError, match="net"):
            net_mod.socket.create_connection(("example.com", 443), timeout=None)

        # Non-OSError from racer falls back to original
        monkeypatch.setattr(
            net_mod, "race_dual_stack_socket", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("unexpected"))
        )
        assert net_mod.socket.create_connection(("example.com", 443)) is fake_orig_sock
        assert len(orig_calls) == 4
    finally:
        socket.create_connection = orig_create
        net_mod._HAPPY_EYEBALLS_INSTALLED = orig_installed


def test_install_console_guards_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Non-win32 returns early
    monkeypatch.setattr(net_mod.sys, "platform", "linux")
    net_mod._install_console_guards()

    # win32 with missing reconfigure on stdout, raising reconfigure on stderr, and platform without _syscmd_ver
    class _BrokenStream:
        def reconfigure(self, **_kw: object) -> None:
            raise RuntimeError("reconfigure fail")

    class _GoodStream:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def reconfigure(self, **kw: object) -> None:
            self.calls.append(kw)

    monkeypatch.setattr(net_mod.sys, "platform", "win32")
    monkeypatch.setattr(net_mod.sys, "stdout", None)
    monkeypatch.setattr(net_mod.sys, "stderr", _BrokenStream())
    monkeypatch.setattr(net_mod, "platform", SimpleNamespace())
    net_mod._install_console_guards()

    # win32 with good stream and read-only platform._syscmd_ver raising on setattr
    good_stream = _GoodStream()

    class _ReadOnlyPlatform:
        _syscmd_ver = staticmethod(lambda *_a, **_k: ("Windows", "10", "", ""))

        def __setattr__(self, name: str, value: object) -> None:
            raise AttributeError("read-only")

    monkeypatch.setattr(net_mod.sys, "stdout", good_stream)
    monkeypatch.setattr(net_mod.sys, "stderr", good_stream)
    monkeypatch.setattr(net_mod, "platform", _ReadOnlyPlatform())
    net_mod._install_console_guards()
    assert len(good_stream.calls) == 2

    # win32 with writable platform._syscmd_ver
    writable_plat = SimpleNamespace(_syscmd_ver=lambda *_a, **_k: ("", "", "", ""))
    monkeypatch.setattr(net_mod, "platform", writable_plat)
    net_mod._install_console_guards()
    assert writable_plat._syscmd_ver() == ("Windows", "10.0.0", "", "")


def test_kill_switch_and_estop_helpers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path))
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: data_dir)

    estop_state = {"active": False, "disarmed": 0}
    monkeypatch.setattr("monika.application.agent.estop.is_estop_active", lambda: estop_state["active"])
    monkeypatch.setattr(
        "monika.application.agent.estop.disarm_estop",
        lambda: estop_state.__setitem__("disarmed", estop_state["disarmed"] + 1),
    )

    assert net_mod.default_is_kill_switch_active() is False
    net_mod.clear_kill_switch_and_estop()
    assert estop_state["disarmed"] == 1

    flag = data_dir / "kill_switch.flag"
    flag.write_text("1", encoding="utf-8")
    assert net_mod.default_is_kill_switch_active() is True
    net_mod.clear_kill_switch_and_estop()
    assert not flag.exists()
    assert estop_state["disarmed"] == 2

    estop_state["active"] = True
    assert net_mod.default_is_kill_switch_active() is True


# ---------------------------------------------------------------------------
# 4. application/bootstrap_resolvers.py
# ---------------------------------------------------------------------------


def test_interface_overrides_builder_and_settings_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_builder = resolvers_mod._INTERFACE_OVERRIDES_BUILDER
    try:
        resolvers_mod._INTERFACE_OVERRIDES_BUILDER = None
        assert resolvers_mod.get_registered_interface_overrides(is_dry_run=True) == {"dry_run": True}

        resolvers_mod.register_interface_overrides_builder(lambda *, is_dry_run: {"dry_run": is_dry_run, "x": 1})
        assert resolvers_mod.get_registered_interface_overrides(is_dry_run=False) == {"dry_run": False, "x": 1}

        resolvers_mod.register_interface_overrides_builder(lambda *, is_dry_run: "not-a-dict")
        assert resolvers_mod.get_registered_interface_overrides(is_dry_run=False) == {"dry_run": False}
    finally:
        resolvers_mod._INTERFACE_OVERRIDES_BUILDER = orig_builder

    empty_c = ServiceContainer()
    assert resolvers_mod._settings_compatible_with_container(empty_c, None) is True
    assert resolvers_mod._settings_compatible_with_container(empty_c, {"a": 1}) is False

    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {"loaded": True})
    loaded = resolvers_mod._ensure_bootstrap_settings(empty_c, None)
    assert loaded == {"loaded": True}
    assert resolvers_mod._settings_compatible_with_container(empty_c, {"loaded": True}) is True
    assert resolvers_mod._settings_compatible_with_container(empty_c, {"loaded": False}) is False


def test_resolve_shared_position_sizer_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {"mode": "default"})
    ServiceContainer.reset()
    c = ServiceContainer.get_instance()
    mt5_a = object()
    mt5_b = object()

    # 1. Empty container with explicit settings differing from container after registration
    s1 = resolvers_mod.resolve_shared_position_sizer(settings={"s": 1}, mt5_client=mt5_a)
    assert c.get("position_sizer") is s1
    assert c.get("mt5_client") is mt5_a

    # 2. Existing matches (including explicit mt5_a matching _mt5) -> same singleton
    assert resolvers_mod.resolve_shared_position_sizer(settings={"s": 1}) is s1
    assert resolvers_mod.resolve_shared_position_sizer(settings={"s": 1}, mt5_client=mt5_a) is s1

    # 2b. Explicit mt5_client=None MUST NOT match live singleton with _mt5=mt5_a (isolation guarantee)
    iso_none = resolvers_mod.resolve_shared_position_sizer(settings={"s": 1}, mt5_client=None)
    assert iso_none is not s1
    assert getattr(iso_none, "_mt5", "missing") is None

    # 3. Existing mismatch -> isolated instance
    iso1 = resolvers_mod.resolve_shared_position_sizer(settings={"s": 2}, mt5_client=mt5_b)
    assert iso1 is not s1

    # 4. No existing position_sizer, container has settings -> settings mismatch -> isolated
    ServiceContainer.reset()
    c = ServiceContainer.get_instance()
    c.register("settings", {"s": 1})
    iso2 = resolvers_mod.resolve_shared_position_sizer(settings={"s": 2})
    assert not c.has("position_sizer")
    assert iso2 is not None

    # 5. No existing position_sizer, container has mt5_a, caller passes mt5_b -> isolated
    c.register("mt5_client", mt5_a)
    iso3 = resolvers_mod.resolve_shared_position_sizer(mt5_client=mt5_b)
    assert not c.has("position_sizer")
    assert iso3 is not None

    # 6. No existing position_sizer, default mt5_client=_UNSET -> hits 85->91 False branch and registers singleton
    ServiceContainer.reset()
    c_fresh = ServiceContainer.get_instance()
    s_default = resolvers_mod.resolve_shared_position_sizer()
    assert c_fresh.get("position_sizer") is s_default


def test_resolve_shared_risk_gate_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {"mode": "default"})
    ServiceContainer.reset()
    c = ServiceContainer.get_instance()
    mt5_a = object()
    mt5_b = object()
    dp = object()
    fc = object()

    ensure_calls: list[object] = []

    def _fake_ensure(cfg: object) -> None:
        ensure_calls.append(cfg)

    def _fake_build(
        cont: ServiceContainer, *, data_provider: object = None, flash_crash_detector: object = resolvers_mod._UNSET
    ) -> SimpleNamespace:
        return SimpleNamespace(
            _mt5=cont.get("mt5_client"),
            _data_provider=data_provider,
            flash_crash_detector=None if flash_crash_detector is resolvers_mod._UNSET else flash_crash_detector,
        )

    # 1. Fresh container with mt5_a and no position_sizer -> registers mt5_client, position_sizer, risk_gate
    rg1 = resolvers_mod.resolve_shared_risk_gate(
        settings={"k": 1},
        mt5_client=mt5_a,
        build_risk_gate_fn=_fake_build,
        ensure_risk_ports_fn=_fake_ensure,
    )
    assert c.get("risk_gate") is rg1
    assert c.has("position_sizer")
    assert c.get("mt5_client") is mt5_a

    # 2. Existing matches -> returns rg1
    assert (
        resolvers_mod.resolve_shared_risk_gate(
            settings={"k": 1},
            mt5_client=mt5_a,
            build_risk_gate_fn=_fake_build,
            ensure_risk_ports_fn=_fake_ensure,
        )
        is rg1
    )

    # 3. Existing mismatch -> isolated
    rg_iso = resolvers_mod.resolve_shared_risk_gate(
        settings={"k": 2},
        mt5_client=mt5_b,
        data_provider=dp,
        flash_crash_detector=fc,
        build_risk_gate_fn=_fake_build,
        ensure_risk_ports_fn=_fake_ensure,
    )
    assert rg_iso is not rg1
    assert rg_iso._data_provider is dp

    # 4. No existing risk_gate, custom_deps or settings mismatch -> isolated
    ServiceContainer.reset()
    c = ServiceContainer.get_instance()
    c.register("settings", {"k": 1})
    rg_custom = resolvers_mod.resolve_shared_risk_gate(
        data_provider=dp,
        build_risk_gate_fn=_fake_build,
        ensure_risk_ports_fn=_fake_ensure,
    )
    assert rg_custom._data_provider is dp
    assert not c.has("risk_gate")

    # 5. No existing risk_gate, mt5_client differs from container's mt5_client -> isolated
    c.register("mt5_client", mt5_a)
    rg_diff_mt5 = resolvers_mod.resolve_shared_risk_gate(
        mt5_client=mt5_b,
        build_risk_gate_fn=_fake_build,
        ensure_risk_ports_fn=_fake_ensure,
    )
    assert rg_diff_mt5._mt5 is mt5_b
    assert not c.has("risk_gate")

    # 6. No existing risk_gate, position_sizer ALREADY registered -> skips position_sizer creation
    c.register_instance("position_sizer", object())
    rg2 = resolvers_mod.resolve_shared_risk_gate(
        build_risk_gate_fn=_fake_build,
        ensure_risk_ports_fn=_fake_ensure,
    )
    assert c.get("risk_gate") is rg2


def test_resolve_shared_execution_service_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {"paper_trading": {"enabled": True}})
    ServiceContainer.reset()
    c = ServiceContainer.get_instance()
    c.register("settings", {"paper_trading": {"enabled": True}})

    # Avoid heavy risk port wiring inside resolve_shared_risk_gate
    fake_rg = MagicMock()
    fake_sizer = MagicMock()
    monkeypatch.setattr(resolvers_mod, "resolve_shared_risk_gate", lambda *_a, **_kw: fake_rg)
    monkeypatch.setattr(resolvers_mod, "resolve_shared_position_sizer", lambda *_a, **_kw: fake_sizer)

    # 1. Default args -> registers execution_service singleton
    svc1 = resolvers_mod.resolve_shared_execution_service()
    assert c.get("execution_service") is svc1

    # 2. Existing matches -> same singleton
    assert resolvers_mod.resolve_shared_execution_service() is svc1

    # 3. Existing mismatch (dry_run=False) -> isolated ExecutionService
    svc_iso = resolvers_mod.resolve_shared_execution_service(dry_run=False)
    assert svc_iso is not svc1

    # 4. No existing, explicit dry_run=True -> does NOT register singleton
    ServiceContainer.reset()
    c = ServiceContainer.get_instance()
    svc_explicit = resolvers_mod.resolve_shared_execution_service(dry_run=True)
    assert svc_explicit is not None
    assert not c.has("execution_service")

    # resolve_execution_environment branches
    env_calls: list[tuple[str, bool]] = []

    def _fake_get_env(*, backend: str, allow_fallback: bool) -> str:
        env_calls.append((backend, allow_fallback))
        return f"{backend}:{allow_fallback}"

    monkeypatch.setattr(
        "monika.application.analysis.tools.environments.tier3_docker.get_execution_environment",
        _fake_get_env,
    )
    ServiceContainer.reset()
    assert resolvers_mod.resolve_execution_environment() == "host:False"
    ServiceContainer.get_instance().register("settings", {"sandbox": {"prefer_docker": True, "allow_fallback": True}})
    assert resolvers_mod.resolve_execution_environment() == "docker:True"
    resolve_env_untyped = getattr(resolvers_mod, "resolve_execution_environment")
    assert resolve_env_untyped("not-a-dict") == "host:False"


def test_resolve_shared_execution_service_preserves_explicit_none_mt5_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {"paper_trading": {"enabled": True}})
    seen_rg_mt5: list[object] = []
    seen_sizer_mt5: list[object] = []

    def _rec_rg(*_a: object, mt5_client: object = resolvers_mod._UNSET, **_kw: object) -> MagicMock:
        seen_rg_mt5.append(mt5_client)
        return MagicMock()

    def _rec_sizer(*_a: object, mt5_client: object = resolvers_mod._UNSET, **_kw: object) -> MagicMock:
        seen_sizer_mt5.append(mt5_client)
        return MagicMock()

    monkeypatch.setattr(resolvers_mod, "resolve_shared_risk_gate", _rec_rg)
    monkeypatch.setattr(resolvers_mod, "resolve_shared_position_sizer", _rec_sizer)

    # 1. Container holds live_mt5, caller passes explicit mt5_client=None -> child resolvers get None (not _UNSET)
    live_mt5 = object()
    ServiceContainer.reset()
    c = ServiceContainer.get_instance()
    c.register("settings", {"paper_trading": {"enabled": True}})
    c.register("mt5_client", live_mt5)
    resolvers_mod.resolve_shared_execution_service(mt5_client=None, dry_run=True)
    assert seen_rg_mt5[-1] is None and seen_sizer_mt5[-1] is None

    # 2. Container holds live_mt5, caller leaves mt5_client=_UNSET -> child resolvers get live_mt5
    resolvers_mod.resolve_shared_execution_service()
    assert seen_rg_mt5[-1] is live_mt5 and seen_sizer_mt5[-1] is live_mt5

    # 3. Existing execution_service has mt5=None, caller leaves mt5_client=_UNSET -> child resolvers get _UNSET
    ServiceContainer.reset()
    c = ServiceContainer.get_instance()
    c.register("settings", {"paper_trading": {"enabled": True}})
    c.register_instance(
        "execution_service", SimpleNamespace(mt5=None, dry_run=True, broker_adapter=None, gate=None, sizer=None)
    )
    resolvers_mod.resolve_shared_execution_service(dry_run=False)
    assert seen_rg_mt5[-1] is resolvers_mod._UNSET and seen_sizer_mt5[-1] is resolvers_mod._UNSET


# ---------------------------------------------------------------------------
# 5. application/bootstrap.py
# ---------------------------------------------------------------------------


def test_bootstrap_runtime_fault_tolerance(monkeypatch: pytest.MonkeyPatch) -> None:
    orig = bootstrap_mod.BootstrapRuntime.is_initialized()
    bootstrap_mod.BootstrapRuntime.reset()
    try:
        monkeypatch.setattr(bootstrap_mod, "_install_console_guards", lambda: None)
        monkeypatch.setattr(bootstrap_mod, "_install_happy_eyeballs", lambda: None)
        monkeypatch.setattr(
            "monika.core.config.profile_applicator.ProfileApplicator.register_credential_probe",
            lambda _fn: (_ for _ in ()).throw(RuntimeError("probe fail")),
        )
        bootstrap_mod.bootstrap_runtime()
        assert bootstrap_mod.BootstrapRuntime.is_initialized() is True
    finally:
        bootstrap_mod.BootstrapRuntime.set_initialized(orig)


def test_sync_broker_registry_and_build_risk_gate_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    BrokerAdapterRegistry.reset()
    try:
        # Empty registry triggers _register_builtins()
        monkeypatch.setattr(
            "monika.infrastructure.brokers.broker_factory.create_broker_adapter_from_settings",
            lambda _cfg: None,
        )
        res1 = bootstrap_mod._sync_broker_registry({"execution": {"adapter_type": "simulated"}})
        assert res1 is not None

        # Explicit adapter with custom raw_type registers into BrokerAdapterRegistry
        custom_adapter = object()
        res2 = bootstrap_mod._sync_broker_registry(
            {"execution": {"adapter_type": "custom_x"}},
            adapter=custom_adapter,
        )
        assert res2 is custom_adapter
        assert BrokerAdapterRegistry.get("custom_x") is custom_adapter

        # Missing active_key skips set_active
        res3 = bootstrap_mod._sync_broker_registry({"execution": {"adapter_type": "nonexistent_x"}})
        assert res3 is None
    finally:
        _reset_broker_registry()

    # _build_risk_gate with explicit flash_crash_detector and no position_sizer
    c = ServiceContainer()
    c.register("settings", {})
    c.register_instance("risk_repository", MagicMock())
    fc_explicit = MagicMock()
    rg = bootstrap_mod._build_risk_gate(c, flash_crash_detector=fc_explicit, position_sizer=None)
    assert rg.flash_crash_detector is fc_explicit
    assert c.has("position_sizer")

    from monika.core.container import get_runtime_hook, register_runtime_hook, resolve_shared_risk_gate

    prev_build_rg = get_runtime_hook("build_risk_gate")
    try:
        register_runtime_hook("build_risk_gate", None)
        with pytest.raises(RuntimeError, match="build_risk_gate"):
            resolve_shared_risk_gate(settings={})
    finally:
        register_runtime_hook("build_risk_gate", prev_build_rg)


def test_build_application_container_env_and_credential_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_MANDATE_SECRET", "test-secret-123")
    monkeypatch.setenv("MONIKA_MANDATE_PREVIOUS_SECRET", "prev-secret-456")
    mandate_calls: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(
        "monika.domain.risk.approval_hub.configure_mandate_secret",
        lambda sec, previous_secret=None: mandate_calls.append((sec, previous_secret)),
    )
    monkeypatch.setattr("monika.core.config.settings.load_all_config", lambda: {"loaded_all": True})

    # settings=None loads all config
    c1 = bootstrap_mod.build_application_container(settings=None)
    assert c1.get("settings") == {"loaded_all": True}
    assert mandate_calls == [("test-secret-123", "prev-secret-456")]

    # Credential pool configuration (all keys present, keys omitted, and exception branch)
    fake_pool = SimpleNamespace(base_cooldown_seconds=1.0, max_cooldown_seconds=2.0)
    monkeypatch.setattr("monika.infrastructure.credentials.credential_pool.get_credential_pool", lambda: fake_pool)
    bootstrap_mod.build_application_container(
        settings={"llm": {"credential_pool": {"base_cooldown_seconds": 7.5, "max_cooldown_seconds": 99.0}}}
    )
    assert fake_pool.base_cooldown_seconds == 7.5
    assert fake_pool.max_cooldown_seconds == 99.0

    bootstrap_mod.build_application_container(settings={"llm": {"credential_pool": {}}})
    bootstrap_mod.build_application_container(settings={"llm": {"credential_pool": "not-a-dict"}})

    monkeypatch.setattr(
        "monika.infrastructure.credentials.credential_pool.get_credential_pool",
        lambda: (_ for _ in ()).throw(RuntimeError("pool fail")),
    )
    bootstrap_mod.build_application_container(settings={"llm": {"credential_pool": {"base_cooldown_seconds": 3.0}}})


@pytest.mark.asyncio
async def test_bootstrap_callbacks_resolve_port_and_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    # _on_bar_closed_snapshot
    snap_mock = MagicMock()
    monkeypatch.setattr(
        "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance",
        lambda: snap_mock,
    )
    bootstrap_mod._on_bar_closed_snapshot(
        SimpleNamespace(
            symbol="EURUSD",
            timeframe="H1",
            timestamp="2026-01-01T00:00:00Z",
            open=1.1,
            high=1.2,
            low=1.0,
            close=1.15,
            volume=100.0,
        )
    )
    snap_mock.set_snapshot.assert_called_once()

    # Ensure infra + risk ports registered cleanly, then exercise all registered closures
    fake_pm = SimpleNamespace(emit=AsyncMock())
    monkeypatch.setattr("monika.application.plugins.engine.hooks.get_plugin_manager", lambda: fake_pm)
    ServiceContainer.reset()
    bootstrap_mod.ensure_risk_ports_registered()

    # _emit_llm_plugin_hook (engine=None and engine present)
    emitter = get_llm_plugin_hook_emitter()
    assert emitter is not None
    monkeypatch.setattr("monika.application.plugins.engine.engine.get_plugin_engine", lambda: None)
    await emitter("before_turn", x=1)
    fake_engine = SimpleNamespace(emit_hook=AsyncMock())
    monkeypatch.setattr("monika.application.plugins.engine.engine.get_plugin_engine", lambda: fake_engine)
    await emitter("before_turn", x=2)
    fake_engine.emit_hook.assert_awaited_once_with("before_turn", x=2)

    # _format_prompt_sections & _extract_context_facts
    formatter = get_prompt_section_formatter()
    assert formatter is not None
    fake_reg = SimpleNamespace(format_full_prompt=lambda sys_txt, ctx: f"{sys_txt}:{len(ctx)}")
    monkeypatch.setattr(
        "monika.application.analysis.prompt.prompt_section_registry.get_prompt_section_registry",
        lambda: fake_reg,
    )
    assert formatter("sys", {"a": 1}) == "sys:1"

    extractor = get_context_fact_extractor()
    assert extractor is not None
    assert isinstance(extractor([{"role": "user", "content": "hello"}], "trading"), list)

    # QuantIntelHandlers closures
    class _FakeSessionCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_a: object) -> None:
            return None

    fake_mgr = SimpleNamespace(
        _detect_regime=AsyncMock(return_value="risk_on"),
        get_core_memory=AsyncMock(return_value="summary"),
    )
    monkeypatch.setattr("monika.infrastructure.database.db.get_session", lambda: _FakeSessionCtx())
    # Re-register so get_sess inside closure captures fake get_session
    bootstrap_mod.ensure_infra_ports_registered()
    monkeypatch.setattr("monika.application.analysis.memory.layered_memory.LayeredMemoryManager", lambda _cfg: fake_mgr)
    monkeypatch.setattr(
        "monika.application.analysis.tools.handlers.macro_tools.handle_get_economic_calendar",
        AsyncMock(return_value={"events": []}),
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.handlers.skills_tools.handle_skills_list",
        AsyncMock(return_value=["pb1"]),
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.handlers.skills_tools.handle_skill_view",
        AsyncMock(return_value={"name": "pb1"}),
    )
    handlers = get_mcp_quant_intel_handlers()
    assert handlers is not None
    assert await handlers.get_macro_regime({}) == {"regime": "risk_on", "core_summary": "summary"}
    assert await handlers.get_economic_calendar({}) == {"events": []}
    assert await handlers.list_playbooks() == ["pb1"]
    assert await handlers.get_playbook("pb1") == {"name": "pb1"}

    # _resolve_family & _emit_hook in ensure_risk_ports_registered
    assert get_strategy_factor_family(None) == "trend"
    monkeypatch.setattr(
        "monika.application.analysis.strategies.registry.StrategyRegistry.get_strategy",
        lambda sid: SimpleNamespace(factor_family="momentum") if sid == "mom" else None,
    )
    assert get_strategy_factor_family("mom") == "momentum"
    assert get_strategy_factor_family("missing") == "trend"

    await emit_risk_hook("PRE_RISK_GATE", symbol="EURUSD")
    fake_pm.emit.assert_awaited_once()
    await emit_risk_hook("NONEXISTENT_HOOK_NAME")

    # resolve_port branches
    explicit_obj = "explicit-str"
    assert bootstrap_mod.resolve_port("anything", str, explicit=explicit_obj) == explicit_obj
    ServiceContainer.reset()
    with pytest.raises(RuntimeError, match="is not an instance of"):
        bootstrap_mod.resolve_port("unit_of_work", int)

    # Fault-injection fail-closed checks
    with patch.object(bootstrap_mod, "get_infra_runtime_bindings", side_effect=RuntimeError("infra boom")):
        with pytest.raises(RuntimeError, match="infra boom"):
            bootstrap_mod.ensure_infra_ports_registered()

    with patch.object(bootstrap_mod, "ensure_infra_ports_registered"):
        with patch.object(bootstrap_mod, "get_infra_runtime_bindings", side_effect=RuntimeError("risk boom")):
            with pytest.raises(RuntimeError, match="risk boom"):
                bootstrap_mod.ensure_risk_ports_registered()


@pytest.mark.asyncio
async def test_bootstrap_application_fault_logs_and_preseed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootstrap_mod, "bootstrap_runtime", lambda: None)
    monkeypatch.setattr(
        "monika.application.analysis.strategies.load_all_strategies",
        lambda: (_ for _ in ()).throw(RuntimeError("strat err")),
    )
    monkeypatch.setattr(
        "monika.infrastructure.database.telemetry_sinks.enable_batched_telemetry",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("telemetry err")),
    )
    monkeypatch.setattr(bootstrap_mod, "build_application_container", lambda **_kw: "ok-container")
    assert bootstrap_mod.bootstrap_application(settings={"a": 1}) == "ok-container"

    # preseed_market_state: disconnected / missing client
    c_no_client = ServiceContainer()
    await bootstrap_mod.preseed_market_state(c_no_client)

    # preseed_market_state: connected with fetch_and_save_all and compute_all_symbols
    class _WriteSessCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_a: object) -> None:
            return None

    client_full = SimpleNamespace(
        ensure_connected=AsyncMock(return_value=True),
        fetch_and_save_all=AsyncMock(),
    )
    svc_full = SimpleNamespace(compute_all_symbols=AsyncMock())
    monkeypatch.setattr("monika.infrastructure.database.db.get_write_session", lambda: _WriteSessCtx())
    monkeypatch.setattr(
        "monika.application.services.technical_indicator_service.TechnicalIndicatorService",
        lambda **_kw: svc_full,
    )
    c_full = ServiceContainer()
    c_full.register("settings", {"trading": {"asset_universe": ["EURUSD"]}})
    c_full.register("mt5_client", client_full)
    await bootstrap_mod.preseed_market_state(c_full)
    client_full.fetch_and_save_all.assert_awaited_once()
    svc_full.compute_all_symbols.assert_awaited_once()

    # preseed_market_state: connected without optional methods on client/svc
    client_min = SimpleNamespace(ensure_connected=AsyncMock(return_value=True))
    svc_min = SimpleNamespace()
    monkeypatch.setattr(
        "monika.application.services.technical_indicator_service.TechnicalIndicatorService",
        lambda **_kw: svc_min,
    )
    c_min = ServiceContainer()
    c_min.register("mt5_client", client_min)
    await bootstrap_mod.preseed_market_state(c_min)
