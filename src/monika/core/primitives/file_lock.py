# ==============================================================================
# File: core/primitives/file_lock.py
# ==============================================================================

"""Cross-platform advisory file lock guard (Windows msvcrt / POSIX OFD or flock)."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Optional


class FileLockGuard:
    """
    Cross-platform file locking guard for exclusive file/database operations.

    Supports Windows (``msvcrt.LK_NBLCK``), Linux Open File Description locks
    (``fcntl.F_OFD_SETLK``), and BSD/POSIX advisory locks (``fcntl.flock``).
    Never unlinks the lockfile on exit to avoid POSIX inode-split races.
    """

    def __init__(
        self,
        lock_path: Path | str,
        timeout: float = 5.0,
        cancel_event: Optional[threading.Event] = None,
    ):
        self.lock_path = Path(lock_path)
        self.timeout = float(timeout)
        self._cancel_event = cancel_event
        self._fd: Optional[int] = None

    def _close_fd(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None

    def __enter__(self) -> FileLockGuard:
        start_time = time.monotonic()
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR)

        while True:
            if self._cancel_event is not None and self._cancel_event.is_set():
                self._close_fd()
                raise InterruptedError(f"FileLockGuard acquisition cancelled for {self.lock_path}")
            try:
                if sys.platform == "win32":
                    import msvcrt

                    os.lseek(self._fd, 0, os.SEEK_SET)
                    msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    if hasattr(fcntl, "F_OFD_SETLK"):
                        import struct

                        lockdata = struct.pack("hhqqi", fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
                        fcntl.fcntl(self._fd, fcntl.F_OFD_SETLK, lockdata)
                    else:
                        fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (BlockingIOError, OSError) as exc:
                if self._cancel_event is not None and self._cancel_event.is_set():
                    self._close_fd()
                    raise InterruptedError(f"FileLockGuard acquisition cancelled for {self.lock_path}") from exc
                if time.monotonic() - start_time >= self.timeout:
                    self._close_fd()
                    raise TimeoutError(f"Could not acquire lock on {self.lock_path} within {self.timeout}s") from exc
                time.sleep(0.05)

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._fd is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    try:
                        os.lseek(self._fd, 0, os.SEEK_SET)
                        msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
                    except OSError as exc:
                        import logging as _logging

                        _logging.getLogger(__name__).debug("msvcrt unlock failed on release: %s", exc)
                else:
                    import fcntl

                    try:
                        if hasattr(fcntl, "F_OFD_SETLK"):
                            import struct

                            unlockdata = struct.pack("hhqqi", fcntl.F_UNLCK, os.SEEK_SET, 0, 0, 0)
                            fcntl.fcntl(self._fd, fcntl.F_OFD_SETLK, unlockdata)
                        else:
                            fcntl.flock(self._fd, fcntl.LOCK_UN)
                    except OSError as exc:
                        import logging as _logging

                        _logging.getLogger(__name__).debug("msvcrt unlock failed on release: %s", exc)
            finally:
                try:
                    os.close(self._fd)
                finally:
                    self._fd = None


__all__ = ["FileLockGuard"]
