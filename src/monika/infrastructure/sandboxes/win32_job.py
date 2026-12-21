# ==============================================================================
# File: infrastructure/sandboxes/win32_job.py
# ==============================================================================

"""
Win32 Suspended Job Object Process Confinement Utilities.

Eliminates child-process breakaway races on Windows by spawning child processes
suspended (`CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP`), binding them to a
64-bit-safe Win32 Job Object (`KILL_ON_JOB_CLOSE` + configurable job memory /
active-process caps), and only then resuming execution via `ntdll.NtResumeProcess`.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
from typing import Any, Dict, Iterable, Optional, Tuple

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"

DEFAULT_JOB_MEMORY_LIMIT_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safe default for Python/NumPy/Chrome
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    _JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _PROCESS_ACCESS_RIGHTS = 0x1F0FFF  # PROCESS_ALL_ACCESS (SetQuota + Terminate + SetInfo + Query)

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _windll = ctypes.__dict__["windll"]
    _kernel32 = _windll.kernel32
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.SetPriorityClass.restype = wintypes.BOOL

    _ntdll = _windll.ntdll
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    _ntdll.NtResumeProcess.restype = ctypes.c_long

    def create_confined_job_object(
        *,
        memory_limit_bytes: Optional[int] = DEFAULT_JOB_MEMORY_LIMIT_BYTES,
        active_process_limit: Optional[int] = None,
    ) -> Optional[int]:
        """Create a 64-bit-safe Win32 Job Object enforcing KILL_ON_JOB_CLOSE and optional limits."""
        try:
            h_job = _kernel32.CreateJobObjectW(None, None)
            if not h_job:
                return None

            flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            if active_process_limit is not None and active_process_limit > 0:
                flags |= _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                info.BasicLimitInformation.ActiveProcessLimit = int(active_process_limit)
            if memory_limit_bytes is not None and memory_limit_bytes > 0:
                flags |= _JOB_OBJECT_LIMIT_JOB_MEMORY
                info.JobMemoryLimit = int(memory_limit_bytes)

            info.BasicLimitInformation.LimitFlags = flags
            ok = _kernel32.SetInformationJobObject(
                wintypes.HANDLE(int(h_job)),
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                _kernel32.CloseHandle(wintypes.HANDLE(int(h_job)))
                return None
            return int(h_job)
        except Exception as exc:
            logger.debug(f"[Win32Job] CreateJobObjectW failed: {exc}")
            return None

    def assign_process_to_job(h_job: Optional[int], proc: subprocess.Popen[Any]) -> bool:
        """Bind a Popen child handle cleanly to a Win32 Job Object."""
        if not h_job:
            return False
        raw_handle = getattr(proc, "_handle", None)
        if raw_handle is None:
            return False
        try:
            return bool(
                _kernel32.AssignProcessToJobObject(wintypes.HANDLE(int(h_job)), wintypes.HANDLE(int(raw_handle)))
            )
        except Exception as exc:
            logger.debug(f"[Win32Job] AssignProcessToJobObject failed: {exc}")
            return False

    def resume_process(proc: subprocess.Popen[Any]) -> bool:
        """Resume a suspended Popen child process via ntdll.NtResumeProcess."""
        raw_handle = getattr(proc, "_handle", None)
        if raw_handle is None:
            return False
        try:
            status = _ntdll.NtResumeProcess(wintypes.HANDLE(int(raw_handle)))
            return status == 0
        except Exception as exc:
            logger.debug(f"[Win32Job] NtResumeProcess failed: {exc}")
            return False

    def terminate_and_close_job(h_job: Optional[int]) -> None:
        """Terminate all processes inside the Job Object and close the kernel handle."""
        if not h_job:
            return
        job_handle = wintypes.HANDLE(int(h_job))
        try:
            _kernel32.TerminateJobObject(job_handle, 1)
        except Exception as exc:
            logger.debug("Win32 TerminateJobObject skipped: %s", exc)
        try:
            _kernel32.CloseHandle(job_handle)
        except Exception as exc:
            logger.debug("Win32 CloseHandle(job) skipped: %s", exc)

    def assign_existing_pid_with_priority(
        pid: int,
        *,
        memory_limit_bytes: Optional[int] = DEFAULT_JOB_MEMORY_LIMIT_BYTES,
        priority_class: int = BELOW_NORMAL_PRIORITY_CLASS,
    ) -> Optional[int]:
        """Bind an already-started PID (e.g., Playwright node driver) to a 2 GiB Job + BELOW_NORMAL priority."""
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return None
        h_proc = None
        try:
            h_proc = _kernel32.OpenProcess(_PROCESS_ACCESS_RIGHTS, False, int(pid))
            if not h_proc:
                return None
            try:
                _kernel32.SetPriorityClass(wintypes.HANDLE(int(h_proc)), wintypes.DWORD(int(priority_class)))
            except Exception as prio_err:
                logger.debug(f"[Win32Job] SetPriorityClass failed for PID {pid}: {prio_err}")

            h_job = create_confined_job_object(memory_limit_bytes=memory_limit_bytes)
            if h_job is None:
                return None
            try:
                ok = bool(_kernel32.AssignProcessToJobObject(wintypes.HANDLE(int(h_job)), wintypes.HANDLE(int(h_proc))))
            except Exception as assign_err:
                logger.debug(f"[Win32Job] AssignProcessToJobObject failed for PID {pid}: {assign_err}")
                ok = False
            if not ok:
                try:
                    _kernel32.CloseHandle(wintypes.HANDLE(int(h_job)))
                except Exception as exc:
                    logger.debug("Win32 CloseHandle(unassigned job) skipped: %s", exc)
                return None
            return int(h_job)
        except Exception as exc:
            logger.debug(f"[Win32Job] assign_existing_pid_with_priority failed for PID {pid}: {exc}")
            return None
        finally:
            if h_proc:
                try:
                    _kernel32.CloseHandle(wintypes.HANDLE(int(h_proc)))
                except Exception as exc:
                    logger.debug("Win32 CloseHandle(proc) skipped: %s", exc)

else:

    def create_confined_job_object(
        *,
        memory_limit_bytes: Optional[int] = DEFAULT_JOB_MEMORY_LIMIT_BYTES,
        active_process_limit: Optional[int] = None,
    ) -> Optional[int]:
        return None

    def assign_process_to_job(h_job: Optional[int], proc: subprocess.Popen[Any]) -> bool:
        return False

    def resume_process(proc: subprocess.Popen[Any]) -> bool:
        return True

    def terminate_and_close_job(h_job: Optional[int]) -> None:
        pass

    def assign_existing_pid_with_priority(
        pid: int,
        *,
        memory_limit_bytes: Optional[int] = DEFAULT_JOB_MEMORY_LIMIT_BYTES,
        priority_class: int = BELOW_NORMAL_PRIORITY_CLASS,
    ) -> Optional[int]:
        return None


def spawn_in_confined_job(
    cmd: list[str],
    *,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    memory_limit_bytes: Optional[int] = DEFAULT_JOB_MEMORY_LIMIT_BYTES,
    active_process_limit: Optional[int] = None,
    stdin: Any = subprocess.PIPE,
    stdout: Any = subprocess.PIPE,
    stderr: Any = subprocess.PIPE,
    text: bool = False,
    encoding: Optional[str] = None,
    errors: Optional[str] = None,
    pass_fds: Iterable[int] = (),
    bufsize: int = -1,
) -> Tuple[subprocess.Popen[Any], Optional[int]]:
    """
    Spawn a subprocess inside an isolated OS process group / suspended Win32 Job Object.
    On Windows: CREATE_SUSPENDED -> AssignProcessToJobObject -> NtResumeProcess.
    """
    popen_kwargs: Dict[str, Any] = {
        "stdin": stdin,
        "stdout": stdout,
        "stderr": stderr,
        "cwd": cwd,
        "env": env,
        "bufsize": bufsize,
    }
    if text:
        popen_kwargs["text"] = True
        if encoding:
            popen_kwargs["encoding"] = encoding
        if errors:
            popen_kwargs["errors"] = errors
    if pass_fds:
        popen_kwargs["pass_fds"] = tuple(pass_fds)

    if _IS_WINDOWS:
        create_suspended = getattr(subprocess, "CREATE_SUSPENDED", 0x00000004)
        create_new_pg = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        popen_kwargs["creationflags"] = create_suspended | create_new_pg
        proc = subprocess.Popen(cmd, **popen_kwargs)
        h_job = create_confined_job_object(
            memory_limit_bytes=memory_limit_bytes,
            active_process_limit=active_process_limit,
        )
        if h_job is not None:
            if not assign_process_to_job(h_job, proc):
                logger.debug(
                    "[Win32Job] Could not bind process to Job Object (parent may hold nested job); resuming anyway."
                )
                terminate_and_close_job(h_job)
                h_job = None
        if not resume_process(proc):
            try:
                proc.kill()
            except Exception as exc:
                logger.debug("Win32 resume-failure process kill skipped: %s", exc)
            if h_job is not None:
                terminate_and_close_job(h_job)
            raise RuntimeError("Failed to resume suspended confined child process.")
        return proc, h_job

    popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kwargs)
    return proc, None


def _apply_linux_nice(increment: int = 10) -> bool:
    """Lower process scheduling priority via os.nice without setting RLIMIT_AS."""
    nice_fn = getattr(os, "nice", None)
    if not callable(nice_fn):
        return False
    try:
        nice_fn(int(increment))
        return True
    except OSError:
        return False


def terminate_process_group(pid: Optional[int]) -> bool:
    """Terminate an entire POSIX process group by PID using os.killpg cleanly."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    getpgid_fn = getattr(os, "getpgid", None)
    killpg_fn = getattr(os, "killpg", None)
    if not callable(getpgid_fn) or not callable(killpg_fn):
        return False
    try:
        raw_pgid = getpgid_fn(pid)
        if not isinstance(raw_pgid, int) or isinstance(raw_pgid, bool) or raw_pgid <= 0:
            return False
        getpgrp_fn = getattr(os, "getpgrp", None)
        if callable(getpgrp_fn) and raw_pgid == getpgrp_fn():
            return False
        raw_sig = getattr(signal, "SIGKILL", getattr(signal, "SIGTERM", 9))
        sig = raw_sig if isinstance(raw_sig, int) and not isinstance(raw_sig, bool) else 9
        killpg_fn(raw_pgid, sig)
        return True
    except OSError:
        return False


def kill_process_tree(pid: Optional[int]) -> bool:
    """Terminate a process and all descendant children cleanly (psutil -> PGID/taskkill fallback)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False

    killed = False
    psutil_mod: Any = None
    try:
        import psutil as psutil_mod
    except ImportError as exc:
        logger.debug("psutil unavailable for Win32 process-tree kill: %s", exc)

    if psutil_mod is not None:
        try:
            parent = psutil_mod.Process(pid)
            children = parent.children(recursive=True)
            for child in children:
                try:
                    child.kill()
                except (psutil_mod.NoSuchProcess, psutil_mod.AccessDenied) as exc:
                    logger.debug("Child process kill skipped: %s", exc)
            parent.kill()
            psutil_mod.wait_procs(children + [parent], timeout=2)
            killed = True
        except psutil_mod.NoSuchProcess:
            killed = True
        except Exception as p_err:
            logger.debug(f"psutil process tree kill failed for PID {pid}: {p_err}")

    if not killed:
        try:
            if _IS_WINDOWS:
                cmd = ["taskkill", "/F", "/T", "/PID", str(pid)]
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                killed = True
            else:
                if terminate_process_group(pid):
                    killed = True
                else:
                    sig = int(getattr(signal, "SIGKILL", getattr(signal, "SIGTERM", 9)))
                    os.kill(pid, sig)
                    killed = True
        except Exception as exc:
            logger.debug(f"Fallback process tree kill failed for PID {pid}: {exc}")

    return killed


def snapshot_child_pids() -> set[int]:
    """Return current set of child PIDs of this Python process via psutil."""
    try:
        import psutil

        return {c.pid for c in psutil.Process(os.getpid()).children(recursive=True)}
    except Exception:
        return set()


def track_and_confine_new_children(before_pids: set[int]) -> tuple[Optional[int], list[int]]:
    """Bind newly launched child driver PIDs to Win32 Job Object (or lower priority on POSIX)."""
    after_pids = snapshot_child_pids()
    new_pids = sorted(after_pids - before_pids)
    if not new_pids:
        return None, []
    if _IS_WINDOWS:
        h_job = assign_existing_pid_with_priority(new_pids[0])
        return h_job, new_pids
    setprio = getattr(os, "setpriority", None)
    prio_proc = getattr(os, "PRIO_PROCESS", None)
    if callable(setprio) and prio_proc is not None:
        for cpid in new_pids:
            try:
                setprio(prio_proc, cpid, 10)
            except OSError as exc:
                logger.debug("SetProcessAffinity/Priority skipped for pid %s: %s", cpid, exc)
    return None, new_pids


def release_confined_processes(h_job: Optional[int], pids: Iterable[int]) -> None:
    """Terminate a confined Job Object and clean up any tracked driver/browser descendant PIDs."""
    if h_job is not None:
        terminate_and_close_job(h_job)
    for pid in pids:
        kill_process_tree(pid)


__all__ = [
    "BELOW_NORMAL_PRIORITY_CLASS",
    "DEFAULT_JOB_MEMORY_LIMIT_BYTES",
    "_apply_linux_nice",
    "assign_existing_pid_with_priority",
    "assign_process_to_job",
    "create_confined_job_object",
    "kill_process_tree",
    "release_confined_processes",
    "resume_process",
    "snapshot_child_pids",
    "spawn_in_confined_job",
    "terminate_and_close_job",
    "terminate_process_group",
    "track_and_confine_new_children",
]
