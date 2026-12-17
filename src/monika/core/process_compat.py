# ==============================================================================
# File: core/process_compat.py
# ==============================================================================

"""
Cross-platform subprocess stdio compatibility helpers for Windows SelectorEventLoopPolicy.
Extracted into core to avoid cross-package private imports between mcp and sandboxes.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from typing import Any, Dict, List, Optional

logger = logging.getLogger("monika.core.process_compat")

DEFAULT_MAX_LINE_BYTES = 16 * 1024 * 1024


class _PopenStdin:
    """Async-compatible stdin wrapper around subprocess.Popen stdin pipe."""

    def __init__(self, pipe: Any, loop: asyncio.AbstractEventLoop):
        self._pipe = pipe
        self._loop = loop
        self._buffer = bytearray()
        self._lock = asyncio.Lock()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)

    def close(self) -> None:
        if self._pipe is not None:
            try:
                self._pipe.close()
            except OSError as exc:
                logger.debug("Pipe stream close skipped: %s", exc)

    async def drain(self) -> None:
        async with self._lock:
            if not self._buffer:
                return
            data = bytes(self._buffer)
            self._buffer.clear()

            def _do_write() -> None:
                self._pipe.write(data)
                self._pipe.flush()

            await asyncio.to_thread(_do_write)


class _PopenStreamReader:
    """Async-compatible stream reader wrapping a synchronous pipe with bounded line sizes."""

    def __init__(
        self,
        pipe: Any,
        loop: asyncio.AbstractEventLoop,
        *,
        max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
    ):
        self._pipe = pipe
        self._loop = loop
        self._max_line_bytes = max(1024, int(max_line_bytes))
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1000)
        self._eof = False
        self._remainder = b""
        self._dropped_chunks = 0
        self._thread = __import__("threading").Thread(target=self._reader_thread, daemon=True)
        self._thread.start()

    def _safe_put(self, data: bytes) -> None:
        try:
            self._queue.put_nowait(data)
        except asyncio.QueueFull:
            self._dropped_chunks += 1
            if self._dropped_chunks in (1, 10, 100) or self._dropped_chunks % 500 == 0:
                logger.warning(f"[ProcessCompat] Stdio reader queue saturated; dropped {self._dropped_chunks} chunk(s)")

    def _reader_thread(self) -> None:
        try:
            while True:
                line = self._pipe.readline(self._max_line_bytes + 1)
                if not line:
                    self._loop.call_soon_threadsafe(self._safe_put, b"")
                    break
                if len(line) > self._max_line_bytes:
                    logger.warning(f"[ProcessCompat] Truncating oversized stdio line (>{self._max_line_bytes} bytes)")
                    while line and not line.endswith(b"\n"):
                        line = self._pipe.readline(65536)
                    continue
                self._loop.call_soon_threadsafe(self._safe_put, line)
        except Exception:
            try:
                self._loop.call_soon_threadsafe(self._safe_put, b"")
            except RuntimeError as exc:
                logger.debug("Event loop closed while signaling line EOF: %s", exc)

    async def read(self, n: int = -1) -> bytes:
        if self._remainder:
            if n == -1 or len(self._remainder) <= n:
                res = self._remainder
                self._remainder = b""
                return res
            res = self._remainder[:n]
            self._remainder = self._remainder[n:]
            return res

        if self._eof:
            return b""
        item = await self._queue.get()
        if not item:
            self._eof = True
            return b""
        if n == -1 or len(item) <= n:
            return item
        self._remainder = item[n:]
        return item[:n]

    async def readline(self) -> bytes:
        if self._remainder:
            if b"\n" in self._remainder:
                line, self._remainder = self._remainder.split(b"\n", 1)
                return line + b"\n"
            line = self._remainder
            self._remainder = b""
            return line
        if self._eof:
            return b""
        item = await self._queue.get()
        if not item:
            self._eof = True
        return item


class _PopenStdioProcess:
    """Cross-platform fallback process wrapping subprocess.Popen for SelectorEventLoopPolicy."""

    def __init__(
        self,
        cmd: List[str],
        env: Dict[str, str],
        loop: asyncio.AbstractEventLoop,
        cwd: Optional[str] = None,
    ):
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=cwd,
        )
        self.stdin = _PopenStdin(self._proc.stdin, loop)
        self.stdout = _PopenStreamReader(self._proc.stdout, loop)
        self.stderr = _PopenStreamReader(self._proc.stderr, loop)

    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def returncode(self) -> Optional[int]:
        return self._proc.poll()

    def terminate(self) -> None:
        self._proc.terminate()

    def kill(self) -> None:
        self._proc.kill()

    async def wait(self) -> int:
        return await asyncio.to_thread(self._proc.wait)


__all__ = [
    "DEFAULT_MAX_LINE_BYTES",
    "_PopenStdin",
    "_PopenStreamReader",
    "_PopenStdioProcess",
]
