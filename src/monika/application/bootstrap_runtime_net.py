# ==============================================================================
# File: application/bootstrap_runtime_net.py
# ==============================================================================

"""Process console hardening, RFC 8305 Happy Eyeballs socket racer, and kill-switch primitives."""

from __future__ import annotations

import errno
import itertools
import logging
import os
import platform
import selectors
import socket
import sys
import time
from typing import Any, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.Bootstrap")


class BootstrapRuntime:
    """Encapsulates runtime bootstrap state and reset hooks."""

    _initialized: bool = False

    @classmethod
    def is_initialized(cls) -> bool:
        return cls._initialized

    @classmethod
    def set_initialized(cls, val: bool = True) -> None:
        cls._initialized = val

    @classmethod
    def reset(cls) -> None:
        cls._initialized = False


_DEFAULT_TIMEOUT: Any = getattr(socket, "_GLOBAL_DEFAULT_TIMEOUT", object())
_HAPPY_EYEBALLS_DELAY_S = 0.25
_HAPPY_EYEBALLS_INSTALLED = False


def race_dual_stack_socket(
    addr_info: List[Tuple[Any, ...]],
    effective_timeout: float = 15.0,
    source_address: Optional[Tuple[str, int]] = None,
) -> socket.socket:
    """
    True non-blocking RFC 8305 Happy Eyeballs socket connection racer.
    Interleaves IPv6 and IPv4 addresses and launches connection attempts
    with a 250ms stagger. Returns the first socket that connects successfully.
    """
    v4_targets = [ai for ai in addr_info if ai[0] == socket.AF_INET]
    v6_targets = [ai for ai in addr_info if ai[0] == socket.AF_INET6]

    interleaved: List[Tuple[Any, ...]] = []
    for pair in itertools.zip_longest(v6_targets, v4_targets):
        for item in pair:
            if item is not None:
                interleaved.append(item)

    if not interleaved:
        raise OSError("No valid socket targets found.")

    selector = selectors.DefaultSelector()
    in_flight_socks: List[socket.socket] = []
    start_time = time.monotonic()
    deadline = start_time + effective_timeout

    target_idx = 0
    next_launch_time = start_time
    last_err: Optional[Exception] = None

    try:
        while time.monotonic() < deadline and (target_idx < len(interleaved) or in_flight_socks):
            now = time.monotonic()

            if target_idx < len(interleaved) and now >= next_launch_time:
                af, socktype, proto, _, sa = interleaved[target_idx]
                target_idx += 1
                next_launch_time = now + _HAPPY_EYEBALLS_DELAY_S

                try:
                    s = socket.socket(af, socktype, proto)
                    if source_address:
                        s.bind(source_address)
                    s.setblocking(False)

                    err = s.connect_ex(sa)
                    if err == 0:
                        s.setblocking(True)
                        for pending in in_flight_socks:
                            try:
                                pending.close()
                            except Exception as exc:
                                logger.debug("Pending dual-stack probe socket close skipped: %s", exc)
                        return s
                    if err in (errno.EINPROGRESS, errno.EWOULDBLOCK, 10035):
                        selector.register(s, selectors.EVENT_WRITE, data=sa)
                        in_flight_socks.append(s)
                    else:
                        s.close()
                except Exception as ex:
                    last_err = ex

            timeout_poll = max(
                0.01,
                min(
                    next_launch_time - time.monotonic() if target_idx < len(interleaved) else 0.5,
                    deadline - time.monotonic(),
                ),
            )
            if in_flight_socks:
                events = selector.select(timeout=timeout_poll)
            else:
                time.sleep(timeout_poll)
                events = []

            for key, _ in events:
                sock = key.fileobj
                if not isinstance(sock, socket.socket):
                    continue
                selector.unregister(sock)
                if sock in in_flight_socks:
                    in_flight_socks.remove(sock)

                err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if err == 0:
                    sock.setblocking(True)
                    sock.settimeout(effective_timeout)
                    for loser in in_flight_socks:
                        try:
                            selector.unregister(loser)
                        except Exception as exc:
                            logger.debug("Dual-stack selector unregister skipped: %s", exc)
                        try:
                            loser.close()
                        except Exception as exc:
                            logger.debug("Dual-stack loser socket close skipped: %s", exc)
                    return sock
                last_err = OSError(err, os.strerror(err) if hasattr(os, "strerror") else f"Socket error {err}")
                try:
                    sock.close()
                except Exception as exc:
                    logger.debug("Dual-stack errored socket close skipped: %s", exc)

        if last_err:
            raise last_err
        raise TimeoutError(f"RFC 8305 connection race timed out after {effective_timeout}s.")
    finally:
        selector.close()
        for remaining in in_flight_socks:
            try:
                remaining.close()
            except Exception as exc:
                logger.debug("Remaining dual-stack socket close skipped: %s", exc)


def _install_happy_eyeballs() -> None:
    """Install RFC 8305 Dual-Stack Socket Connection Racer into socket.create_connection (idempotent)."""
    global _HAPPY_EYEBALLS_INSTALLED
    if _HAPPY_EYEBALLS_INSTALLED:
        return
    orig_create_connection = socket.create_connection

    def happy_eyeballs_create_connection(
        address: Any,
        timeout: Any = _DEFAULT_TIMEOUT,
        source_address: Any = None,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        host, port = address[:2]
        if host in ("localhost", "127.0.0.1", "::1"):
            return orig_create_connection(address, timeout, source_address, *args, **kwargs)

        try:
            addr_info = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except Exception:
            return orig_create_connection(address, timeout, source_address, *args, **kwargs)

        effective_timeout = 60.0 if (timeout is _DEFAULT_TIMEOUT or timeout is None) else float(timeout)

        try:
            return race_dual_stack_socket(addr_info, effective_timeout=effective_timeout, source_address=source_address)
        except OSError:
            raise
        except Exception:
            return orig_create_connection(address, timeout, source_address, *args, **kwargs)

    socket.create_connection = happy_eyeballs_create_connection
    _HAPPY_EYEBALLS_INSTALLED = True


def _install_console_guards() -> None:
    """Harden Windows console and prevent process flashing."""
    if sys.platform != "win32":
        return

    os.environ["PYTHONUTF8"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"

    for s_name in ("stdout", "stderr"):
        stream = getattr(sys, s_name, None)
        if stream and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception as exc:
                logger.debug("Runtime stream UTF-8 reconfigure skipped: %s", exc)

    if hasattr(platform, "_syscmd_ver"):
        try:
            setattr(platform, "_syscmd_ver", lambda *a, **k: ("Windows", "10.0.0", "", ""))
        except Exception as exc:
            logger.debug("Platform _syscmd_ver WMI hang workaround skipped: %s", exc)


def default_is_kill_switch_active() -> bool:
    from monika.application.agent.estop import is_estop_active
    from monika.core.paths import get_data_dir

    return (get_data_dir() / "kill_switch.flag").exists() or is_estop_active()


def clear_kill_switch_and_estop() -> None:
    from monika.application.agent.estop import disarm_estop
    from monika.core.paths import get_data_dir

    flag_path = get_data_dir() / "kill_switch.flag"
    if flag_path.exists():
        flag_path.unlink(missing_ok=True)
    disarm_estop()
