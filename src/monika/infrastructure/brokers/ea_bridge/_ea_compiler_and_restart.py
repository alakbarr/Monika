"""Headless MQL5 compilation, text decoding, and exposure-guarded MT5 restart helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

import psutil

from monika.core.paths import PACKAGE_ROOT, get_data_dir, get_repo_root, is_packaged_runtime
from monika.domain.ports.onboarding_infra_port import EaCompileResultDTO

logger = logging.getLogger("TradingAgent.Broker.EaSync")

EA_SOURCE_FILENAME = "AIAgent_EA.mq5"
EA_BINARY_FILENAME = "AIAgent_EA.ex5"
_MTIME_SLACK_NS = 2_000_000_000
_COMPILE_ZERO_ERR_RE = re.compile(r"Result:\s*0\s+error", re.IGNORECASE)
_WINDOWS_DETACHED_FLAGS = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def decode_mql5_text_file(path: Path) -> str:
    """Decode UTF-16LE/BE BOM, NUL-padded UTF-16LE, or UTF-8 MetaQuotes files without mojibake."""
    raw = path.read_bytes()
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace").lstrip("\ufeff")
    if b"\x00" in raw[:512]:
        return raw.decode("utf-16-le", errors="replace").lstrip("\ufeff").replace("\x00", "")
    return raw.decode("utf-8-sig", errors="replace").lstrip("\ufeff")


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def find_default_ea_source(override: Optional[Path] = None) -> Optional[Path]:
    """Locate canonical `AIAgent_EA.mq5` source file cleanly across dev and packaged roots."""
    candidates: list[Path] = []
    if override is not None:
        candidates.append(Path(override))
    else:
        candidates.extend(
            [
                Path(__file__).resolve().parent / EA_SOURCE_FILENAME,
                PACKAGE_ROOT / "infrastructure" / "brokers" / "ea_bridge" / EA_SOURCE_FILENAME,
                get_repo_root() / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / EA_SOURCE_FILENAME,
            ]
        )
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand
    return None


def find_metaeditor_binary(
    *,
    mt5_path: Optional[str] = None,
    install_dirs: tuple[Path, ...] = (),
) -> Optional[Path]:
    """Locate `MetaEditor64.exe` / `metaeditor64.exe` from MT5 path, terminal origins, or defaults."""
    candidates: list[Path] = []
    raw_mt5 = (mt5_path or os.getenv("MT5_PATH", "")).strip()
    if raw_mt5:
        mt5_dir = Path(raw_mt5).parent
        candidates.extend(
            [
                mt5_dir / "MetaEditor64.exe",
                mt5_dir / "metaeditor64.exe",
                mt5_dir / "metaeditor.exe",
            ]
        )
    for idir in install_dirs:
        candidates.extend(
            [
                idir / "MetaEditor64.exe",
                idir / "metaeditor64.exe",
                idir / "metaeditor.exe",
            ]
        )
    candidates.extend(
        [
            Path("C:/Program Files/MetaTrader 5/MetaEditor64.exe"),
            Path("C:/Program Files/MetaTrader 5/metaeditor64.exe"),
            Path("C:/Program Files/MetaTrader 5/metaeditor.exe"),
            Path("C:/Program Files (x86)/MetaTrader 5/metaeditor.exe"),
        ]
    )
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand

    for exe_name in ("metaeditor64.exe", "MetaEditor64.exe", "metaeditor.exe"):
        which_path = shutil.which(exe_name)
        if which_path:
            p = Path(which_path)
            if p.exists() and p.is_file():
                return p
    return None


def _default_stamp_path() -> Path:
    return get_data_dir() / "cache" / "ea_compile_stamp.json"


def _read_compile_stamp(stamp_path: Path) -> dict[str, str]:
    if not stamp_path.is_file():
        return {}
    try:
        loaded = json.loads(stamp_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return {str(k): str(v) for k, v in loaded.items() if isinstance(k, str)}
    except Exception as exc:
        logger.debug("Ignoring invalid EA compile stamp at %s: %s", stamp_path, exc)
    return {}


def _write_compile_stamp(stamp_path: Path, mq5_sha256: str, ex5_sha256: str) -> None:
    stamp_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"mq5_sha256": mq5_sha256, "ex5_sha256": ex5_sha256}
    stamp_path.write_text(json.dumps(payload), encoding="utf-8")


def _atomic_restore_bytes(dst: Path, payload: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dst.parent), prefix=f".{dst.name}_", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dst)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def compile_mql5_source(
    *,
    source_path: Optional[Path] = None,
    force: bool = False,
    mt5_path: Optional[str] = None,
    install_dirs: tuple[Path, ...] = (),
    stamp_path: Optional[Path] = None,
    editor_override: Optional[Path] = None,
) -> EaCompileResultDTO:
    """Compile MQL5 `.mq5` -> `.ex5` with fail-closed zero-error verification and backup restoration."""
    resolved_src = find_default_ea_source(source_path)
    if resolved_src is None:
        return EaCompileResultDTO(
            compiled=False,
            skipped_up_to_date=False,
            source_path=str(source_path or ""),
            output_binary=None,
            binary_sha256="",
            editor_path=None,
            log="",
            message=f"MQL5 source file not found: {source_path or EA_SOURCE_FILENAME}",
        )

    if resolved_src.suffix.lower() != ".mq5":
        return EaCompileResultDTO(
            compiled=False,
            skipped_up_to_date=False,
            source_path=str(resolved_src),
            output_binary=None,
            binary_sha256="",
            editor_path=None,
            log="",
            message=f"File must be an MQL5 source file (.mq5): {resolved_src.name}",
        )

    ex5_path = resolved_src.with_suffix(".ex5")
    mq5_sha = compute_file_sha256(resolved_src)
    eff_stamp_path = stamp_path if stamp_path is not None else _default_stamp_path()
    ex5_valid = ex5_path.exists() and ex5_path.is_file() and ex5_path.stat().st_size > 0

    if not force and ex5_valid:
        ex5_sha = compute_file_sha256(ex5_path)
        stamp = _read_compile_stamp(eff_stamp_path)
        if stamp.get("mq5_sha256") == mq5_sha and stamp.get("ex5_sha256") == ex5_sha:
            return EaCompileResultDTO(
                compiled=False,
                skipped_up_to_date=True,
                source_path=str(resolved_src),
                output_binary=str(ex5_path),
                binary_sha256=ex5_sha,
                editor_path=None,
                log="",
                message="AIAgent_EA.ex5 is already up to date (stamp match)",
            )
        if not stamp and resolved_src.stat().st_mtime_ns <= (ex5_path.stat().st_mtime_ns + _MTIME_SLACK_NS):
            _write_compile_stamp(eff_stamp_path, mq5_sha, ex5_sha)
            return EaCompileResultDTO(
                compiled=False,
                skipped_up_to_date=True,
                source_path=str(resolved_src),
                output_binary=str(ex5_path),
                binary_sha256=ex5_sha,
                editor_path=None,
                log="",
                message="AIAgent_EA.ex5 is already up to date (mtime match)",
            )

    if is_packaged_runtime() and editor_override is None and not force:
        return EaCompileResultDTO(
            compiled=False,
            skipped_up_to_date=True,
            source_path=str(resolved_src),
            output_binary=str(ex5_path) if ex5_valid else None,
            binary_sha256=compute_file_sha256(ex5_path) if ex5_valid else "",
            editor_path=None,
            log="",
            message="Packaged runtime uses bundled .ex5 binary",
        )

    editor = (
        editor_override
        if editor_override is not None
        else find_metaeditor_binary(mt5_path=mt5_path, install_dirs=install_dirs)
    )
    if editor is None or not (editor.exists() and editor.is_file()):
        return EaCompileResultDTO(
            compiled=False,
            skipped_up_to_date=False,
            source_path=str(resolved_src),
            output_binary=str(ex5_path) if ex5_valid else None,
            binary_sha256=compute_file_sha256(ex5_path) if ex5_valid else "",
            editor_path=None,
            log="",
            message="metaeditor64.exe not found; MetaTrader 5 compiler unavailable",
        )

    prior_ex5_bytes = ex5_path.read_bytes() if ex5_valid else None
    fd, tmp_log_str = tempfile.mkstemp(prefix="monika_ea_compile_", suffix=".log")
    os.close(fd)
    tmp_log = Path(tmp_log_str)
    tmp_log.unlink(missing_ok=True)
    if ex5_path.exists():
        ex5_path.unlink(missing_ok=True)

    try:
        proc = subprocess.run(
            [str(editor), f"/compile:{resolved_src}", f"/log:{tmp_log}"],
            capture_output=True,
            timeout=60,
            check=False,
        )
        log_text = decode_mql5_text_file(tmp_log) if tmp_log.is_file() else ""
        if not log_text and proc.stdout:
            log_text = proc.stdout.decode("utf-8", errors="replace")

        has_zero_errors = bool(_COMPILE_ZERO_ERR_RE.search(log_text))
        new_valid = ex5_path.is_file() and ex5_path.stat().st_size > 0
        if not (has_zero_errors and new_valid):
            if prior_ex5_bytes is not None:
                _atomic_restore_bytes(ex5_path, prior_ex5_bytes)
            else:
                ex5_path.unlink(missing_ok=True)
            return EaCompileResultDTO(
                compiled=False,
                skipped_up_to_date=False,
                source_path=str(resolved_src),
                output_binary=None,
                binary_sha256="",
                editor_path=str(editor),
                log=log_text.strip(),
                message="MQL5 compilation failed fail-closed verification",
            )

        new_sha = compute_file_sha256(ex5_path)
        _write_compile_stamp(eff_stamp_path, mq5_sha, new_sha)
        return EaCompileResultDTO(
            compiled=True,
            skipped_up_to_date=False,
            source_path=str(resolved_src),
            output_binary=str(ex5_path),
            binary_sha256=new_sha,
            editor_path=str(editor),
            log=log_text.strip(),
            message="Compiled MQL5 EA successfully with 0 errors",
        )
    except Exception as exc:
        if prior_ex5_bytes is not None:
            _atomic_restore_bytes(ex5_path, prior_ex5_bytes)
        return EaCompileResultDTO(
            compiled=False,
            skipped_up_to_date=False,
            source_path=str(resolved_src),
            output_binary=None,
            binary_sha256="",
            editor_path=str(editor),
            log="",
            message=f"Compilation error: {exc}",
        )
    finally:
        tmp_log.unlink(missing_ok=True)


def find_running_terminal_processes(terminal_exe: Path) -> tuple[list[Any], list[str], str, Optional[str]]:
    """Find running `terminal64.exe`/`terminal.exe` processes matching `terminal_exe`, preserving args."""
    target_norm = os.path.normcase(str(terminal_exe))
    matched: list[Any] = []
    launch_cmdline: list[str] = []
    launch_cwd = ""

    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            proc_exe = proc.info.get("exe") or proc.exe()
            if not proc_exe or os.path.normcase(str(proc_exe)) != target_norm:
                continue
            if not launch_cmdline:
                try:
                    raw_cmd = proc.cmdline()
                    launch_cmdline = [str(x) for x in raw_cmd] if raw_cmd else [str(terminal_exe)]
                except psutil.AccessDenied:
                    return [], [], "", "process_access_denied"
                try:
                    launch_cwd = str(proc.cwd() or terminal_exe.parent)
                except psutil.AccessDenied, OSError:
                    launch_cwd = str(terminal_exe.parent)
            matched.append(proc)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            proc_name = str(proc.info.get("name") or "").lower()
            if proc_name in ("terminal64.exe", "terminal.exe"):
                return [], [], "", "process_access_denied"
            continue

    return matched, launch_cmdline, launch_cwd or str(terminal_exe.parent), None


def probe_terminal_exposure_isolated(
    terminal_exe: Path,
    *,
    reauth: bool = False,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Probe target terminal exposure & account state inside an isolated child process."""
    cmd = [
        sys.executable,
        "-m",
        "monika.infrastructure.brokers.ea_bridge._mt5_probe",
        "--terminal-exe",
        str(terminal_exe),
    ]
    if reauth:
        cmd.append("--reauth")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        raw_out = (proc.stdout or "").strip()
        if not raw_out:
            return {"ok": False, "error": (proc.stderr or "").strip() or f"probe exited with {proc.returncode}"}
        parsed = json.loads(raw_out)
        if isinstance(parsed, dict):
            return parsed
        return {"ok": False, "error": "invalid probe JSON payload"}
    except Exception as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__}


def _send_graceful_wm_close(procs: list[Any], *, wait_timeout: float = 15.0) -> bool:
    """Close Windows GUI processes gracefully via `taskkill /PID` (no `/F`) and wait for exit."""
    for proc in procs:
        if platform.system() == "Windows":
            taskkill_exe = shutil.which("taskkill") or r"C:\Windows\System32\taskkill.exe"
            subprocess.run([taskkill_exe, "/PID", str(proc.pid)], capture_output=True, timeout=10, check=False)
        else:
            proc.terminate()
    _gone, alive = psutil.wait_procs(procs, timeout=wait_timeout)
    return len(alive) == 0


def _launch_detached_terminal(terminal_exe: Path, launch_cmd: list[str], launch_cwd: str) -> None:
    """Launch MT5 terminal cleanly detached from caller's process tree and Windows Job Object."""
    eff_cmd = launch_cmd or [str(terminal_exe)]
    eff_cwd = launch_cwd or str(terminal_exe.parent)
    if platform.system() == "Windows" and len(eff_cmd) <= 1:
        explorer = shutil.which("explorer.exe")
        if explorer:
            subprocess.Popen([explorer, str(terminal_exe)], close_fds=True)
            return
    creationflags = _WINDOWS_DETACHED_FLAGS if platform.system() == "Windows" else 0
    subprocess.Popen(eff_cmd, cwd=eff_cwd, creationflags=creationflags, close_fds=True)


def restart_mt5_terminal_safely(
    *,
    terminal_exe: Path,
    allow_with_open_positions: bool = False,
    check_heartbeat_fn: Callable[[], tuple[bool, bool]],
    heartbeat_file_path: Optional[Path] = None,
    exposure_probe_fn: Optional[Callable[[Path, bool], dict[str, Any]]] = None,
    poll_timeout_seconds: float = 25.0,
    reauth_probe_delay_seconds: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[bool, str, bool, bool]:
    """Safely restart running MT5 terminal after EA update and verify re-auth + fresh heartbeat."""
    alive, magic_ok = check_heartbeat_fn()
    procs, launch_cmd, launch_cwd, find_err = find_running_terminal_processes(terminal_exe)
    if find_err is not None:
        return False, find_err, alive, magic_ok
    if not procs:
        return False, "terminal_not_running", alive, magic_ok

    probe_fn = (
        exposure_probe_fn
        if exposure_probe_fn is not None
        else (lambda exe, reauth: probe_terminal_exposure_isolated(exe, reauth=reauth))
    )
    if not allow_with_open_positions:
        probe = probe_fn(terminal_exe, False)
        if not probe.get("ok"):
            return False, f"broker_probe_failed:{probe.get('error', 'unknown')}", alive, magic_ok
        if int(probe.get("positions_total") or 0) > 0 or int(probe.get("orders_total") or 0) > 0:
            return False, "deferred_active_positions", alive, magic_ok

    restart_started = time.time()
    if not _send_graceful_wm_close(procs, wait_timeout=15.0):
        return False, "graceful_shutdown_timeout", alive, magic_ok

    sleep_fn(1.0)
    _launch_detached_terminal(terminal_exe, launch_cmd, launch_cwd)

    start_mono = time.monotonic()
    deadline = start_mono + max(1.0, poll_timeout_seconds)
    reauth_done = False
    next_probe_at = start_mono + max(0.0, reauth_probe_delay_seconds)
    while time.monotonic() < deadline:
        sleep_fn(0.5)
        now_mono = time.monotonic()
        running_now, _, _, _ = find_running_terminal_processes(terminal_exe)
        if running_now and not reauth_done and now_mono >= next_probe_at:
            next_probe_at = now_mono + 2.0
            reauth_res = probe_fn(terminal_exe, True)
            if reauth_res.get("ok"):
                reauth_done = True
        hb_alive, hb_magic = check_heartbeat_fn()
        hb_fresh = True
        if heartbeat_file_path is not None:
            hb_fresh = heartbeat_file_path.is_file() and (
                heartbeat_file_path.stat().st_mtime >= (restart_started - 1.0)
            )
        if hb_alive and hb_fresh:
            return True, "", hb_alive, hb_magic

    hb_alive_end, hb_magic_end = check_heartbeat_fn()
    return True, "restarted_heartbeat_pending", hb_alive_end, hb_magic_end
