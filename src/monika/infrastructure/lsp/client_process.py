# ==============================================================================
# File: infrastructure/lsp/client_process.py
# ==============================================================================

"""Stdio JSON-RPC 2.0 language server subprocess transport and LRU document sync."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.infrastructure.lsp.models import (
    _MAX_CONTENT_LENGTH_BYTES,
    _MAX_HEADER_LINES,
    _MAX_OPENED_FILES,
    path_to_uri,
    read_bounded_text,
    to_lsp_position,
)

logger = logging.getLogger("TradingAgent.Infrastructure.LSP")


class LspClientProcess:
    """Manages an individual language server subprocess and its JSON-RPC loop."""

    def __init__(self, name: str, command: List[str], root_dir: Path):
        self.name = name
        self.command = command
        self.root_dir = root_dir
        self.process: Optional[asyncio.subprocess.Process] = None
        self._next_id: int = 1
        self._pending_requests: Dict[int, asyncio.Future[Any]] = {}
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._stderr_task: Optional[asyncio.Task[None]] = None
        self._opened_files: OrderedDict[str, int] = OrderedDict()
        self._diagnostics_by_uri: Dict[str, List[Dict[str, Any]]] = {}
        self._initialized: bool = False
        self.position_encoding: str = "utf-16"
        self._lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()

    async def start(self) -> bool:
        """Launch the server subprocess and perform the initialize handshake."""
        async with self._lock:
            if self.process and self.process.returncode is None and self._initialized:
                return True

            try:
                self.process = await asyncio.create_subprocess_exec(
                    *self.command,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(self.root_dir),
                    env=get_sanitized_environment(),
                )
                self._reader_task = asyncio.create_task(self._read_loop())
                self._stderr_task = asyncio.create_task(self._drain_stderr())

                root_uri = path_to_uri(self.root_dir)
                init_params = {
                    "processId": os.getpid(),
                    "rootUri": root_uri,
                    "rootPath": str(self.root_dir),
                    "capabilities": {
                        "general": {
                            "positionEncodings": ["utf-16", "utf-8", "utf-32"],
                        },
                        "textDocument": {
                            "definition": {"dynamicRegistration": True},
                            "references": {"dynamicRegistration": True},
                            "implementation": {"dynamicRegistration": True},
                            "hover": {"contentFormat": ["markdown", "plaintext"]},
                            "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                            "diagnostic": {"dynamicRegistration": True},
                            "synchronization": {"didSave": True, "dynamicRegistration": True},
                        },
                        "workspace": {
                            "symbol": {"dynamicRegistration": True},
                        },
                    },
                    "workspaceFolders": [{"uri": root_uri, "name": self.root_dir.name}],
                }

                resp = await self._send_request("initialize", init_params, timeout_seconds=15.0)
                if not resp or "error" in resp:
                    logger.warning(f"[LSP:{self.name}] Initialize failed: {resp}")
                    await self._stop_unlocked()
                    return False

                caps = (resp.get("result") or {}).get("capabilities") or {}
                enc = str(caps.get("positionEncoding") or "utf-16").lower()
                self.position_encoding = enc if enc in ("utf-16", "utf-8", "utf-32") else "utf-16"
                await self._send_notification("initialized", {})
                self._initialized = True
                logger.info(f"[LSP:{self.name}] Server initialized successfully (PID: {self.process.pid}).")
                return True

            except Exception as e:
                logger.warning(f"[LSP:{self.name}] Failed to start language server: {e}")
                await self._stop_unlocked()
                return False

    async def _drain_stderr(self) -> None:
        """Continuously drain server stderr so pipe buffers never deadlock child output."""
        if not self.process or not self.process.stderr:
            return
        stderr_reader = self.process.stderr
        try:
            while not stderr_reader.at_eof():
                chunk = await stderr_reader.read(4096)
                if not chunk:
                    break
                logger.debug(f"[LSP:{self.name} stderr] {chunk.decode('utf-8', errors='replace').rstrip()[:400]}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(f"[LSP:{self.name}] stderr drain ended: {exc}")

    async def _read_loop(self) -> None:
        """Read JSON-RPC 2.0 messages from server stdout and fulfill pending futures."""
        if not self.process or not self.process.stdout:
            return

        reader = self.process.stdout
        try:
            while not reader.at_eof():
                content_length: Optional[int] = None
                header_count = 0
                eof_reached = False
                while True:
                    line_bytes = await reader.readline()
                    if not line_bytes:
                        eof_reached = True
                        break
                    line = line_bytes.decode("latin1").strip()
                    if not line:
                        break
                    header_count += 1
                    if header_count > _MAX_HEADER_LINES:
                        logger.warning(f"[LSP:{self.name}] Excessive JSON-RPC headers; closing stream.")
                        eof_reached = True
                        break
                    if line.lower().startswith("content-length:"):
                        parts = line.split(":", 1)
                        try:
                            content_length = int(parts[1].strip())
                        except ValueError:
                            logger.warning(f"[LSP:{self.name}] Malformed Content-Length header; closing stream.")
                            eof_reached = True
                            break

                if eof_reached:
                    break
                if content_length is None:
                    continue
                if content_length <= 0 or content_length > _MAX_CONTENT_LENGTH_BYTES:
                    logger.warning(
                        f"[LSP:{self.name}] Invalid/oversized Content-Length={content_length}; closing stream."
                    )
                    break

                body_bytes = await reader.readexactly(content_length)
                try:
                    msg = json.loads(body_bytes.decode("utf-8"))
                except Exception as parse_err:
                    logger.debug(f"[LSP:{self.name}] JSON parse error: {parse_err}")
                    continue

                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id")
                if msg_id is not None and msg_id in self._pending_requests:
                    fut = self._pending_requests.pop(msg_id)
                    if not fut.done():
                        fut.set_result(msg)
                elif msg_id is None and msg.get("method") == "textDocument/publishDiagnostics":
                    params = msg.get("params")
                    if isinstance(params, dict) and isinstance(params.get("uri"), str):
                        diags = params.get("diagnostics")
                        if isinstance(diags, list):
                            self._diagnostics_by_uri[params["uri"]] = [d for d in diags if isinstance(d, dict)]
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"[LSP:{self.name}] Reader loop error: {e}")
        finally:
            self._initialized = False
            for req_id, fut in list(self._pending_requests.items()):
                self._pending_requests.pop(req_id, None)
                if not fut.done():
                    fut.set_exception(ConnectionError(f"LSP server '{self.name}' closed stream"))

    async def _write_frame(self, payload: Dict[str, Any]) -> None:
        """Serialize writes to server stdin to prevent interleaved JSON-RPC frames."""
        body = json.dumps(payload).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        async with self._write_lock:
            if not self.process or not self.process.stdin or self.process.returncode is not None:
                raise RuntimeError(f"LSP server '{self.name}' is not running.")
            async with asyncio.timeout(5.0):
                self.process.stdin.write(header + body)
                await self.process.stdin.drain()

    async def _send_request(self, method: str, params: Any, timeout_seconds: float = 10.0) -> Optional[Dict[str, Any]]:
        """Send a JSON-RPC request and await the matching response."""
        if not self.process or not self.process.stdin or self.process.returncode is not None:
            raise RuntimeError(f"LSP server '{self.name}' is not running.")

        req_id = self._next_id
        self._next_id += 1

        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending_requests[req_id] = fut

        try:
            await self._write_frame(payload)
            return await asyncio.wait_for(fut, timeout=timeout_seconds)
        except asyncio.TimeoutError:
            self._pending_requests.pop(req_id, None)
            logger.warning(f"[LSP:{self.name}] Request {method} (id={req_id}) timed out after {timeout_seconds}s.")
            return None
        except Exception as e:
            self._pending_requests.pop(req_id, None)
            logger.warning(f"[LSP:{self.name}] Failed to send request {method}: {e}")
            return None

    async def _send_notification(self, method: str, params: Any) -> None:
        """Send a JSON-RPC notification (no response expected)."""
        if not self.process or not self.process.stdin or self.process.returncode is not None:
            return
        try:
            await self._write_frame({"jsonrpc": "2.0", "method": method, "params": params})
        except Exception as e:
            logger.debug(f"[LSP:{self.name}] Failed to send notification {method}: {e}")

    async def sync_file(self, file_path: Path, text: Optional[str] = None) -> str:
        """Ensure the document is opened in the language server with bounded LRU eviction."""
        uri = path_to_uri(file_path)
        is_regular = await asyncio.to_thread(file_path.is_file)
        if not is_regular:
            return uri

        if text is None:
            text = await asyncio.to_thread(read_bounded_text, file_path)

        ext = file_path.suffix.lower()
        lang_map = {
            ".py": "python",
            ".pyi": "python",
            ".rs": "rust",
            ".ts": "typescript",
            ".tsx": "typescriptreact",
            ".js": "javascript",
            ".jsx": "javascriptreact",
        }
        language_id = lang_map.get(ext, "plaintext")

        if uri not in self._opened_files:
            while len(self._opened_files) >= _MAX_OPENED_FILES:
                evicted_uri, _ = self._opened_files.popitem(last=False)
                await self._send_notification("textDocument/didClose", {"textDocument": {"uri": evicted_uri}})
            self._opened_files[uri] = 1
            await self._send_notification(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": language_id,
                        "version": 1,
                        "text": text,
                    }
                },
            )
        else:
            self._opened_files.move_to_end(uri)
            ver = self._opened_files[uri] + 1
            self._opened_files[uri] = ver
            await self._send_notification(
                "textDocument/didChange",
                {
                    "textDocument": {"uri": uri, "version": ver},
                    "contentChanges": [{"text": text}],
                },
            )
        return uri

    async def close_file(self, file_path: Path) -> None:
        """Send textDocument/didClose and release server document tracking."""
        uri = path_to_uri(file_path)
        if uri in self._opened_files:
            self._opened_files.pop(uri, None)
            await self._send_notification("textDocument/didClose", {"textDocument": {"uri": uri}})

    async def query(
        self,
        operation: str,
        file_path: Path,
        line: int = 1,
        character: int = 1,
        *,
        query_symbol: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Execute an LSP query operation against the active document or workspace."""
        text = await asyncio.to_thread(read_bounded_text, file_path)
        uri = await self.sync_file(file_path, text=text)

        if operation == "diagnostics":
            try:
                pull_resp = await self._send_request("textDocument/diagnostic", {"textDocument": {"uri": uri}})
                if pull_resp and "result" in pull_resp:
                    return pull_resp
            except Exception as exc:
                logger.debug(f"[LSP:{self.name}] Pull diagnostic fell back to cached notifications: {exc}")
            cached = list(self._diagnostics_by_uri.get(uri, []))
            return {"jsonrpc": "2.0", "result": {"items": cached}}

        if operation == "documentSymbol":
            return await self._send_request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})

        if operation == "workspaceSymbol":
            return await self._send_request("workspace/symbol", {"query": query_symbol})

        pos = to_lsp_position(text, line, character, self.position_encoding)

        method_map = {
            "goToDefinition": "textDocument/definition",
            "findReferences": "textDocument/references",
            "goToImplementation": "textDocument/implementation",
            "hover": "textDocument/hover",
        }
        method = method_map.get(operation)
        if not method:
            raise ValueError(f"Unsupported LSP operation: {operation}")

        params: Dict[str, Any] = {"textDocument": {"uri": uri}, "position": pos}
        if operation == "findReferences":
            params["context"] = {"includeDeclaration": True}

        return await self._send_request(method, params)

    async def _stop_unlocked(self) -> None:
        """Terminate server and cancel background stream tasks without re-acquiring _lock."""
        tasks: List[asyncio.Task[None]] = []
        if self._reader_task:
            self._reader_task.cancel()
            tasks.append(self._reader_task)
            self._reader_task = None
        if self._stderr_task:
            self._stderr_task.cancel()
            tasks.append(self._stderr_task)
            self._stderr_task = None

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        if self.process:
            await self._send_notification("exit", {})
            if self.process.stdin:
                try:
                    self.process.stdin.close()
                except Exception as exc:
                    logger.debug("[LSP] Closing server stdin skipped: %s", exc)
            try:
                self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=1.5)
            except Exception:
                try:
                    self.process.kill()
                except Exception as exc:
                    logger.debug("[LSP] Force killing server skipped: %s", exc)
            self.process = None

        self._initialized = False
        self._opened_files.clear()
        for req_id, fut in list(self._pending_requests.items()):
            self._pending_requests.pop(req_id, None)
            if not fut.done():
                fut.set_exception(ConnectionError(f"LSP server '{self.name}' stopped"))

    async def stop(self) -> None:
        """Terminate the language server cleanly under lifecycle lock."""
        async with self._lock:
            await self._stop_unlocked()


__all__ = ["LspClientProcess"]
