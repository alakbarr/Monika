# ==============================================================================
# File: interfaces/cli/context.py
# ==============================================================================

"""
CLI Runtime Context and Daemon Process Management.
Provides environment setup, daemon process lifecycle, and shared infrastructure helpers
without circular dependencies on interfaces.cli.main.
"""

import logging
import os
import subprocess
import sys
import time
from typing import Any, Optional

_repo_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
)
_parent_dir = _repo_root


def _onboarding_service() -> Any:
    from monika.application.services.onboarding_service import OnboardingService

    return OnboardingService


def load_all_config(*args: Any, **kwargs: Any) -> Any:
    from monika.core.config.settings import load_all_config as _load_all_config

    return _load_all_config(*args, **kwargs)


def load_settings(*args: Any, **kwargs: Any) -> Any:
    from monika.core.config.settings import load_settings as _load_settings

    return _load_settings(*args, **kwargs)


async def init_db() -> None:
    await _onboarding_service().init_db()


async def close_db() -> None:
    await _onboarding_service().close_db()


def get_session() -> Any:
    return _onboarding_service().get_session()


_THEME_SYMBOLS = frozenset(
    {
        "BEAR_LOSS",
        "BRASS",
        "BULL_PROFIT",
        "LEDGER_BOX",
        "MUTED",
        "PAPER",
        "PHOSPHOR_AMBER",
        "get_console",
        "get_ledger_box",
        "stamp_err",
        "stamp_exec",
        "stamp_info",
        "stamp_ok",
        "stamp_warn",
    }
)


def _theme_attr(name: str) -> Any:
    from monika.interfaces.cli import theme as _theme

    return getattr(_theme, name)


def silence_cli_console_logs() -> None:
    """Silence console stream handlers attached by monika.application.main or root loggers.

    Non-daemon CLI commands must display Rich terminal formatting without raw Python INFO/DEBUG
    logging lines polluting stdout, while FileHandlers (agent.log) preserve full INFO telemetry.
    """
    for logger_name in (
        None,
        "TradingAgent",
        "TradingAgent.Main",
        "TradingAgent.Config",
        "TradingAgent.CLI",
        "TradingAgent.CLI.Context",
        "monika",
    ):
        log = logging.getLogger(logger_name)
        for h in list(log.handlers):
            if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
                h.setLevel(logging.WARNING)

    for noisy_db_logger in ("monika.infrastructure.database.db", "alembic", "sqlalchemy.engine"):
        logging.getLogger(noisy_db_logger).setLevel(logging.WARNING)

    try:
        from monika.core.telemetry.activity_logger import LoggingRuntime

        if LoggingRuntime.queue_listener is not None:
            for h in LoggingRuntime.queue_listener.handlers:
                if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
                    h.setLevel(logging.WARNING)
    except Exception as exc:
        logging.getLogger("TradingAgent.CLI.Context").debug("CLI console log silencing skipped: %s", exc)


def _get_root_main() -> Any:
    if "_root_main" not in globals():
        from monika.application import main as _rm

        silence_cli_console_logs()
        globals()["_root_main"] = _rm
    return globals()["_root_main"]


def __getattr__(name: str) -> Any:
    if name in (
        "TradingAgent",
        "acquire_single_instance_lock",
        "run_startup_checks",
        "release_single_instance_lock",
        "PID_FILE",
        "_root_main",
    ):
        rm = _get_root_main()
        val = getattr(rm, name, None) if name != "_root_main" else rm
        globals()[name] = val
        return val
    if name in _THEME_SYMBOLS:
        val = _theme_attr(name)
        globals()[name] = val
        return val
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


logger = logging.getLogger("TradingAgent.CLI.Context")

from monika.core.endpoints import resolve_dashboard_api_url

DEFAULT_API_URL = resolve_dashboard_api_url()


def get_pid_file_path() -> str:
    """Resolve active or expected PID file path for the trading daemon."""
    import importlib

    from monika.core import paths as core_paths

    try:
        rm = importlib.import_module("monika.application.main")
    except Exception:
        rm = None
    pid_file = getattr(rm, "PID_FILE", None) if rm else None
    if pid_file and os.path.exists(pid_file):
        return pid_file
    if core_paths._is_isolated_runtime():
        return str(core_paths.get_logs_dir() / "trading_agent.pid")
    for cand in [
        os.path.join(_parent_dir, "logs", "trading_agent.pid"),
        os.path.join(os.getcwd(), "logs", "trading_agent.pid"),
        "logs/trading_agent.pid",
    ]:
        if os.path.exists(cand):
            return cand
    return os.path.join(_parent_dir, "logs", "trading_agent.pid")


def get_daemon_pid() -> Optional[int]:
    """Retrieve daemon PID if process is actively running."""
    import psutil

    pid_file = get_pid_file_path()
    if os.path.exists(pid_file):
        try:
            with open(pid_file, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    pid = int(content)
                    if psutil.pid_exists(pid):
                        proc = psutil.Process(pid)
                        if proc.is_running() and "python" in proc.name().lower():
                            try:
                                cmdline = " ".join(proc.cmdline()).lower()
                            except Exception:
                                cmdline = ""
                            if not cmdline or "monika" in cmdline:
                                return pid
        except Exception as exc:
            logger.debug("Process PID scan fallback skipped: %s", exc)
    return None


def is_daemon_running(api_url: Optional[str] = None) -> bool:
    """Check if Monika trading daemon is actively running."""
    import importlib

    try:
        main_mod = importlib.import_module("monika.interfaces.cli.main")
    except Exception:
        main_mod = None
    pid_fn = getattr(main_mod, "get_daemon_pid", None) if main_mod is not None else None
    if pid_fn is None:
        pid_fn = get_daemon_pid
    if pid_fn() is not None:
        return True

    url = (api_url or DEFAULT_API_URL).rstrip("/")
    import urllib.request

    try:
        req = urllib.request.Request(f"{url}/api/v1/overview", headers={"User-Agent": "Monika-CLI"})
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            if resp.status == 200:
                return True
    except Exception as exc:
        logger.debug("Dashboard HTTP readiness probe not ready: %s", exc)

    return False


def spawn_daemon_background(mode: str = "paper", config_path: Optional[str] = None) -> Optional[int]:
    """Spawn the Monika trading daemon as a persistent background process."""
    cmd = [sys.executable, "-m", "monika.interfaces.cli.main", "run", "--mode", mode]
    if mode == "live":
        # Fail-closed: Never auto-confirm live mode in background spawn
        pass
    if config_path:
        cmd.extend(["--config", config_path])

    from monika.core import paths as core_paths

    log_dir = str(core_paths.get_logs_dir()) if core_paths._is_isolated_runtime() else os.path.join(_parent_dir, "logs")
    os.makedirs(log_dir, exist_ok=True)
    daemon_log_path = os.path.join(log_dir, "daemon.log")

    log_file = open(daemon_log_path, "a", encoding="utf-8")

    creationflags = 0
    start_new_session = False
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    else:
        start_new_session = True

    env = os.environ.copy()
    if _parent_dir not in env.get("PYTHONPATH", ""):
        env["PYTHONPATH"] = _parent_dir + os.pathsep + env.get("PYTHONPATH", "")

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=_parent_dir,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=start_new_session,
            close_fds=True,
            env=env,
        )
        return proc.pid
    finally:
        log_file.close()


def ensure_daemon_running(args: Any, console: Any = None) -> bool:
    """Ensure that Monika trading daemon is active before executing client commands."""
    if getattr(args, "no_daemon", False) or getattr(args, "standalone", False) or getattr(args, "offline", False):
        return True

    api_url = getattr(args, "url", DEFAULT_API_URL)
    if is_daemon_running(api_url):
        return True

    try:
        from monika.core.config.env_file_manager import EnvFileManager

        if not EnvFileManager.is_configured():
            return False
    except Exception as exc:
        logger.debug("EnvFileManager configuration probe skipped: %s", exc)

    if console is None:
        console = _theme_attr("get_console")()

    mode = getattr(args, "mode", "paper")
    cfg_path = getattr(args, "config", None)
    if mode == "live":
        console.print(
            f"{_theme_attr('stamp_err')('SAFETY')} Monika daemon cannot be auto-spawned in LIVE trading mode."
        )
        console.print(
            f"[{_theme_attr('MUTED')}]Please run explicitly with confirmation: python -m monika.interfaces.cli.main run --mode live[/]\n"
        )
        return False

    console.print(f"{_theme_attr('stamp_info')('DAEMON')} Monika trading daemon is not running.")
    console.print(f"[{_theme_attr('MUTED')}]Starting Monika daemon in background (mode: {mode.upper()})...[/]")

    try:
        pid = spawn_daemon_background(mode=mode, config_path=cfg_path)
    except Exception as e:
        console.print(f"{_theme_attr('stamp_err')('DAEMON')} Failed to start background daemon: {e}")
        return False

    console.print(f"[{_theme_attr('MUTED')}]Waiting for daemon to initialize (PID: {pid})...[/]")

    start_t = time.time()
    ready = False
    while time.time() - start_t < 10.0:
        time.sleep(1.0)
        if is_daemon_running(api_url):
            ready = True
            break

    if ready:
        console.print(f"{_theme_attr('stamp_ok')('DAEMON')} Monika daemon aktif & siap (PID: {pid}).\n")
        return True
    else:
        console.print(
            f"{_theme_attr('stamp_warn')('DAEMON')} Daemon telah di-spawn (PID {pid}), log: logs/daemon.log. Melanjutkan perintah...\n"
        )
        return True


def latch_disk_kill_switch(reason: str = "CLI emergency kill switch") -> bool:
    """Atomically write and fsync data/kill_switch.flag and arm in-memory ESTOP (<5ms).

    Fail-closed: never blocks on database or network calls.
    """
    from datetime import UTC, datetime

    from monika.core import paths as core_paths

    try:
        from monika.application.agent.estop import arm_estop

        arm_estop(reason)
    except Exception as exc:
        logger.warning("In-memory ESTOP arm failed before disk kill_switch.flag write: %s", exc)

    data_dir = core_paths.get_data_dir()
    flag_path = data_dir / "kill_switch.flag"
    tmp_flag = data_dir / "kill_switch.flag.tmp"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        payload = f"ACTIVATED {datetime.now(UTC).isoformat()} {reason}\n"
        with open(tmp_flag, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_flag, flag_path)
        return True
    except Exception as exc:
        logger.error("Failed to latch disk kill_switch.flag: %s", exc)
        return False
    finally:
        if tmp_flag.exists():
            try:
                tmp_flag.unlink()
            except OSError as exc:
                logger.debug("Failed removing temporary kill_switch.flag.tmp: %s", exc)


def resolve_api_headers(
    token: Optional[str] = None,
    settings: Optional[dict[str, Any]] = None,
    api_url: Optional[str] = None,
) -> dict[str, str]:
    """Resolve X-API-Key header from explicit token, env, settings, or per-boot local admin token."""
    from monika.core.security.http_auth import LocalAdminTokenManager, is_localhost_url

    key = (token or "").strip() or os.getenv("DASHBOARD_API_KEY", "").strip()
    if not key and isinstance(settings, dict):
        key = str(settings.get("dashboard", {}).get("api_key", "") or "").strip()
    if not key and (api_url is None or is_localhost_url(api_url)):
        key = (LocalAdminTokenManager.read_token() or "").strip()
    return {"X-API-Key": key} if key else {}


class CliMainProxy:
    """Transparent proxy for CLI command modules to access runtime context.

    If an attribute has been monkeypatched or defined on monika.interfaces.cli.main,
    that attribute is returned; otherwise falls back to context.py.
    This eliminates circular imports between interfaces.cli.commands and interfaces.cli.main
    while preserving test patch compatibility without leaving stale shadows on teardown.
    """

    def __init__(self) -> None:
        object.__setattr__(self, "_overrides", {})

    def _resolve_underlying(self, name: str) -> Any:
        import importlib

        try:
            main_mod = importlib.import_module("monika.interfaces.cli.main")
            main_dict = getattr(main_mod, "__dict__", {})
            if name in main_dict:
                return main_dict[name]
        except Exception as exc:
            logger.debug("CLI main module attribute proxy lookup fell back: %s", exc)
        import monika.interfaces.cli.context as ctx

        ctx_dict = getattr(ctx, "__dict__", {})
        if name in ctx_dict:
            return ctx_dict[name]
        if hasattr(ctx, name):
            return getattr(ctx, name)
        raise AttributeError(f"module 'monika.interfaces.cli.context' has no attribute '{name}'")

    def __getattr__(self, name: str) -> Any:
        overrides: dict[str, Any] = object.__getattribute__(self, "_overrides")
        if name in overrides:
            return overrides[name]
        return self._resolve_underlying(name)

    def __setattr__(self, name: str, value: Any) -> None:
        overrides: dict[str, Any] = object.__getattribute__(self, "_overrides")
        try:
            underlying = self._resolve_underlying(name)
        except AttributeError:
            overrides[name] = value
            return
        if value is underlying:
            overrides.pop(name, None)
            return
        overrides[name] = value

    def __delattr__(self, name: str) -> None:
        overrides: dict[str, Any] = object.__getattribute__(self, "_overrides")
        overrides.pop(name, None)


def validate_cli_export_path(raw_path: str) -> Any:
    """Validate that a CLI export/output path stays inside CWD or get_data_dir() and avoids protected files."""
    import tempfile
    from pathlib import Path
    from monika.core.paths import get_data_dir

    candidate = Path(raw_path).expanduser().resolve()
    name_lower = candidate.name.lower()
    if (
        name_lower in (".env", "settings.yaml", "kill_switch.flag", "monika.db", "trading_agent.db")
        or name_lower.startswith(".env.")
        or name_lower.endswith((".pem", ".key"))
    ):
        raise ValueError(f"Refusing to overwrite protected file: {candidate.name}")

    allowed_roots: tuple[Path, ...] = (
        Path.cwd().resolve(),
        get_data_dir().resolve(),
        Path(tempfile.gettempdir()).resolve(),
    )
    if not any(candidate.is_relative_to(root) for root in allowed_roots):
        raise ValueError(f"Export path '{raw_path}' escapes working directory and Monika data directory.")
    return candidate


cli_main: Any = CliMainProxy()
