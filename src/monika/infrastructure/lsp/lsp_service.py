# ==============================================================================
# Package: monika.infrastructure.lsp
# File: lsp_service.py
# ==============================================================================

"""
Language Server Protocol (LSP) Engine & Client Coordinator.
Provides background stdio language server process management and semantic code navigation:
  - Supports pyright (Python), rust-analyzer (Rust), and TypeScript language servers.
  - JSON-RPC 2.0 framing over standard I/O streams with request-response matching.
  - Operations: goToDefinition, findReferences, goToImplementation, hover.
  - Deterministic Python AST fallback when no language server binary is available.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import shutil
import sys
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger("TradingAgent.Infrastructure.LSP")

_MAX_CONTENT_LENGTH_BYTES = 16 * 1024 * 1024  # 16 MiB safety cap
_MAX_RESTART_BACKOFF_SECONDS = 30.0


@dataclass
class LspPosition:
    """Zero-based line and character position within a document."""

    line: int
    character: int


@dataclass
class LspRange:
    """Text range enclosed by start and end positions."""

    start: LspPosition
    end: LspPosition


@dataclass
class LspLocation:
    """Identifies a location in a resource file."""

    uri: str
    range: LspRange
    path: Optional[str] = None


@dataclass
class LspQueryResult:
    """Canonical result object returned by LSP queries."""

    status: str  # "ok" or "error"
    operation: str
    server: str
    locations: List[Dict[str, Any]] = field(default_factory=list)
    hover_text: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def path_to_uri(file_path: Union[str, Path]) -> str:
    """Converts a local filesystem path to a standard file:// URI."""
    return Path(file_path).resolve().as_uri()


def uri_to_path(uri: str) -> str:
    """Converts a file:// URI to a normalized local filesystem path."""
    parsed = urllib.parse.urlparse(uri)
    raw_path = urllib.parse.unquote(parsed.path)
    if sys.platform == "win32" and raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == ":":
        raw_path = raw_path[1:]
        raw_path = raw_path[0].upper() + raw_path[1:]
    return os.path.normpath(raw_path)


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
        self._opened_files: Dict[str, int] = {}  # uri -> version
        self._initialized: bool = False
        self.position_encoding: str = "utf-16"
        self._lock = asyncio.Lock()

    async def start(self) -> bool:
        """Launches the server subprocess and performs the initialize handshake."""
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
                )
                self._reader_task = asyncio.create_task(self._read_loop())

                # Step 1: Handshake initialize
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
                            "synchronization": {"didSave": True, "dynamicRegistration": True},
                        },
                    },
                    "workspaceFolders": [{"uri": root_uri, "name": self.root_dir.name}],
                }

                resp = await self._send_request("initialize", init_params, timeout_seconds=15.0)
                if not resp or "error" in resp:
                    logger.warning(f"[LSP:{self.name}] Initialize failed: {resp}")
                    await self.stop()
                    return False

                # Step 2: Negotiate positionEncoding and send initialized notification
                caps = (resp.get("result") or {}).get("capabilities") or {}
                enc = str(caps.get("positionEncoding") or "utf-16").lower()
                self.position_encoding = enc if enc in ("utf-16", "utf-8", "utf-32") else "utf-16"
                await self._send_notification("initialized", {})
                self._initialized = True
                logger.info(f"[LSP:{self.name}] Server initialized successfully (PID: {self.process.pid}).")
                return True

            except Exception as e:
                logger.warning(f"[LSP:{self.name}] Failed to start language server: {e}")
                await self.stop()
                return False

    async def _read_loop(self) -> None:
        """Reads JSON-RPC 2.0 messages from server stdout and fulfills pending futures."""
        if not self.process or not self.process.stdout:
            return

        reader = self.process.stdout
        try:
            while not reader.at_eof():
                # Parse headers
                content_length: Optional[int] = None
                while True:
                    line_bytes = await reader.readline()
                    if not line_bytes:
                        break
                    line = line_bytes.decode("latin1").strip()
                    if not line:
                        break  # Empty line marks end of headers
                    if line.lower().startswith("content-length:"):
                        parts = line.split(":", 1)
                        content_length = int(parts[1].strip())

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

                msg_id = msg.get("id")
                if msg_id is not None and msg_id in self._pending_requests:
                    fut = self._pending_requests.pop(msg_id)
                    if not fut.done():
                        fut.set_result(msg)
                else:
                    # Ignore unsolicited notifications / telemetry
                    pass
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"[LSP:{self.name}] Reader loop error: {e}")
        finally:
            self._initialized = False
            for req_id, fut in list(self._pending_requests.items()):
                self._pending_requests.pop(req_id, None)
                if not fut.done():
                    fut.set_exception(ConnectionError(f"LSP server '{self.name}' closed stream"))

    async def _send_request(self, method: str, params: Any, timeout_seconds: float = 10.0) -> Optional[Dict[str, Any]]:
        """Sends a JSON-RPC request and awaits the matching response."""
        if not self.process or not self.process.stdin or self.process.returncode is not None:
            raise RuntimeError(f"LSP server '{self.name}' is not running.")

        req_id = self._next_id
        self._next_id += 1

        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        body = json.dumps(payload).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending_requests[req_id] = fut

        try:
            self.process.stdin.write(header + body)
            await self.process.stdin.drain()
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
        """Sends a JSON-RPC notification (no response expected)."""
        if not self.process or not self.process.stdin or self.process.returncode is not None:
            return

        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        body = json.dumps(payload).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")

        try:
            self.process.stdin.write(header + body)
            await self.process.stdin.drain()
        except Exception as e:
            logger.debug(f"[LSP:{self.name}] Failed to send notification {method}: {e}")

    async def sync_file(self, file_path: Path) -> str:
        """Ensures the document is opened in the language server."""
        uri = path_to_uri(file_path)
        if not file_path.is_file():
            return uri

        text = file_path.read_text(encoding="utf-8", errors="replace")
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

    async def query(self, operation: str, file_path: Path, line: int, character: int) -> Optional[Dict[str, Any]]:
        """Executes an LSP query operation against the active document position."""
        uri = await self.sync_file(file_path)
        pos = {"line": max(0, line - 1), "character": max(0, character - 1)}  # LSP uses 0-based indexing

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

    async def stop(self) -> None:
        """Terminates the language server cleanly."""
        if self._reader_task:
            self._reader_task.cancel()
            self._reader_task = None

        if self.process:
            try:
                await self._send_notification("exit", {})
            except Exception:
                pass
            if self.process.stdin:
                try:
                    self.process.stdin.close()
                except Exception:
                    pass
            try:
                self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=1.5)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
            self.process = None

        self._initialized = False
        self._opened_files.clear()
        self._pending_requests.clear()


class LspService:
    """
    Central Language Server Protocol Coordinator.
    Directs code navigation queries to pyright, rust-analyzer, or AST fallback.
    """

    def __init__(self, workspace_root: Optional[Path] = None):
        self.workspace_root = workspace_root or Path(os.getcwd()).resolve()
        self._servers: Dict[str, LspClientProcess] = {}
        self._restart_failures: Dict[str, int] = {}
        self._restart_backoff_until: Dict[str, float] = {}
        self._lock = asyncio.Lock()

    def _find_local_bin(self, name: str) -> Optional[str]:
        """Resolve binary strictly from local node_modules/.bin, venv Scripts/bin, or OS PATH (NEVER npx)."""
        candidates = [name, f"{name}.cmd", f"{name}.exe"] if sys.platform == "win32" else [name]
        for sub in ("node_modules/.bin", "frontend/node_modules/.bin", "venv/Scripts", ".venv/Scripts", "venv/bin"):
            base = self.workspace_root / sub
            if base.is_dir():
                for c in candidates:
                    p = base / c
                    if p.is_file():
                        return str(p)
        for c in candidates:
            found = shutil.which(c)
            if found:
                return found
        return None

    def _resolve_server_command(self, ext: str) -> Optional[Tuple[str, List[str]]]:
        """Resolves the executable command for the language server corresponding to file extension."""
        if ext in (".py", ".pyi"):
            pyright_cmd = self._find_local_bin("pyright-langserver")
            if pyright_cmd:
                if sys.platform == "win32" and pyright_cmd.lower().endswith((".cmd", ".bat")):
                    comspec = os.environ.get("COMSPEC", "cmd.exe")
                    return "pyright", [comspec, "/c", pyright_cmd, "--stdio"]
                return "pyright", [pyright_cmd, "--stdio"]

        elif ext == ".rs":
            rust_cmd = self._find_local_bin("rust-analyzer")
            if rust_cmd:
                return "rust-analyzer", [rust_cmd]

        elif ext in (".ts", ".tsx", ".js", ".jsx"):
            ts_cmd = self._find_local_bin("typescript-language-server")
            if ts_cmd:
                if sys.platform == "win32" and ts_cmd.lower().endswith((".cmd", ".bat")):
                    comspec = os.environ.get("COMSPEC", "cmd.exe")
                    return "typescript", [comspec, "/c", ts_cmd, "--stdio"]
                return "typescript", [ts_cmd, "--stdio"]

        return None

    async def _get_or_create_server(self, ext: str) -> Optional[LspClientProcess]:
        """Retrieves or launches the language server process with bounded restart backoff."""
        import time

        spec = self._resolve_server_command(ext)
        if not spec:
            return None

        server_name, command = spec
        async with self._lock:
            existing = self._servers.get(server_name)
            if existing and existing.process and existing.process.returncode is None:
                return existing

            now = time.monotonic()
            backoff_until = self._restart_backoff_until.get(server_name, 0.0)
            if now < backoff_until:
                return None

            client = LspClientProcess(name=server_name, command=command, root_dir=self.workspace_root)
            started = await client.start()
            if started:
                self._servers[server_name] = client
                self._restart_failures[server_name] = 0
                self._restart_backoff_until.pop(server_name, None)
                return client
            fails = self._restart_failures.get(server_name, 0) + 1
            self._restart_failures[server_name] = fails
            delay = min(_MAX_RESTART_BACKOFF_SECONDS, 1.0 * (2 ** (fails - 1)))
            self._restart_backoff_until[server_name] = now + delay
            return None

    async def query(
        self,
        operation: str,
        file_path: Union[str, Path],
        line: int,
        character: int,
    ) -> LspQueryResult:
        """
        Queries code intelligence for definition, references, implementation, or hover.
        Falls back to local Python AST parser if the language server is not available.
        """
        p = Path(file_path)
        if not p.is_absolute():
            p = (self.workspace_root / p).resolve()

        if not p.exists():
            return LspQueryResult(
                status="error",
                operation=operation,
                server="none",
                error=f"Target file not found: {p}",
            )

        ext = p.suffix.lower()
        server = await self._get_or_create_server(ext)

        if server:
            try:
                resp = await server.query(operation, p, line, character)
                if resp and "result" in resp:
                    raw_result = resp["result"]
                    return self._format_lsp_result(operation, server.name, raw_result)
                elif resp and "error" in resp:
                    logger.debug(f"[LspService] Server error: {resp['error']}")
            except Exception as e:
                logger.warning(f"[LspService] Server query failed ({server.name}): {e}")

        # If language server is unavailable or fails for Python, perform AST fallback
        if ext in (".py", ".pyi"):
            return self._query_python_ast_fallback(operation, p, line, character)

        return LspQueryResult(
            status="error",
            operation=operation,
            server="none",
            error=f"No active language server available for '{ext}' files and no AST fallback applicable.",
        )

    def _format_lsp_result(self, operation: str, server_name: str, raw_result: Any) -> LspQueryResult:
        """Transforms raw LSP JSON-RPC results into standard LspQueryResult."""
        if raw_result is None:
            return LspQueryResult(
                status="ok",
                operation=operation,
                server=server_name,
                locations=[],
                hover_text=None,
                details={"found": 0},
            )

        if operation == "hover":
            contents = raw_result.get("contents")
            text = ""
            if isinstance(contents, str):
                text = contents
            elif isinstance(contents, dict):
                text = contents.get("value", "")
            elif isinstance(contents, list):
                text = "\n\n".join(c.get("value", str(c)) if isinstance(c, dict) else str(c) for c in contents)
            return LspQueryResult(
                status="ok",
                operation=operation,
                server=server_name,
                hover_text=text.strip(),
                details={"raw_range": raw_result.get("range")},
            )

        # Definition, references, implementation return locations
        locs: List[Dict[str, Any]] = []
        items = raw_result if isinstance(raw_result, list) else [raw_result]
        for it in items:
            if not isinstance(it, dict):
                continue
            uri = it.get("uri") or it.get("targetUri", "")
            rg = it.get("range") or it.get("targetSelectionRange") or it.get("targetRange", {})
            if uri:
                locs.append(
                    {
                        "uri": uri,
                        "path": uri_to_path(uri),
                        "start_line": rg.get("start", {}).get("line", 0) + 1,  # Return 1-based lines
                        "start_character": rg.get("start", {}).get("character", 0) + 1,
                        "end_line": rg.get("end", {}).get("line", 0) + 1,
                        "end_character": rg.get("end", {}).get("character", 0) + 1,
                    }
                )

        return LspQueryResult(
            status="ok",
            operation=operation,
            server=server_name,
            locations=locs,
            details={"found": len(locs)},
        )

    def _query_python_ast_fallback(
        self,
        operation: str,
        file_path: Path,
        line: int,
        character: int,
    ) -> LspQueryResult:
        """
        Pure Python AST fallback for code intelligence.
        Parses source with Python standard library `ast` to find classes, functions, and symbols.
        """
        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(content, filename=str(file_path))
            lines = content.splitlines()
        except Exception as e:
            return LspQueryResult(
                status="error",
                operation=operation,
                server="python-ast-fallback",
                error=f"Failed to parse Python AST: {e}",
            )

        # Extract symbol identifier at (line, character)
        target_symbol = ""
        if 1 <= line <= len(lines):
            line_str = lines[line - 1]
            col = max(0, min(character - 1, len(line_str)))
            # Expand identifier boundaries around col
            start = col
            while start > 0 and (line_str[start - 1].isalnum() or line_str[start - 1] == "_"):
                start -= 1
            end = col
            while end < len(line_str) and (line_str[end].isalnum() or line_str[end] == "_"):
                end += 1
            target_symbol = line_str[start:end]

        if operation == "hover":
            hover_info = []
            # Find definition enclosing or matching target_symbol
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if node.name == target_symbol or getattr(node, "lineno", 0) == line:
                        doc = ast.get_docstring(node) or "No docstring provided."
                        kind = (
                            "class"
                            if isinstance(node, ast.ClassDef)
                            else ("async def" if isinstance(node, ast.AsyncFunctionDef) else "def")
                        )
                        sig = f"{kind} {node.name}(...)"
                        hover_info.append(f"```python\n{sig}\n```\n{doc}")

            text = "\n\n---\n\n".join(hover_info) if hover_info else f"Symbol: `{target_symbol}`"
            return LspQueryResult(
                status="ok",
                operation=operation,
                server="python-ast-fallback",
                hover_text=text,
                details={"symbol": target_symbol, "mode": "ast"},
            )

        if operation in ("goToDefinition", "goToImplementation"):
            locations = []
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if node.name == target_symbol:
                        locations.append(
                            {
                                "uri": path_to_uri(file_path),
                                "path": str(file_path),
                                "start_line": node.lineno,
                                "start_character": node.col_offset + 1,
                                "end_line": getattr(node, "end_lineno", node.lineno),
                                "end_character": getattr(node, "end_col_offset", node.col_offset) + 1,
                            }
                        )

            # If not found locally in current file, search workspace files for def
            if not locations and target_symbol:
                locations.extend(self._search_workspace_for_symbol(target_symbol))

            return LspQueryResult(
                status="ok",
                operation=operation,
                server="python-ast-fallback",
                locations=locations,
                details={"symbol": target_symbol, "found": len(locations)},
            )

        if operation == "findReferences":
            locations = []
            if target_symbol:
                for idx, l in enumerate(lines, start=1):
                    col_idx = 0
                    while True:
                        found_col = l.find(target_symbol, col_idx)
                        if found_col == -1:
                            break
                        # Verify word boundary
                        before_ok = found_col == 0 or not (l[found_col - 1].isalnum() or l[found_col - 1] == "_")
                        after_idx = found_col + len(target_symbol)
                        after_ok = after_idx == len(l) or not (l[after_idx].isalnum() or l[after_idx] == "_")
                        if before_ok and after_ok:
                            locations.append(
                                {
                                    "uri": path_to_uri(file_path),
                                    "path": str(file_path),
                                    "start_line": idx,
                                    "start_character": found_col + 1,
                                    "end_line": idx,
                                    "end_character": after_idx + 1,
                                }
                            )
                        col_idx = after_idx

            return LspQueryResult(
                status="ok",
                operation=operation,
                server="python-ast-fallback",
                locations=locations,
                details={"symbol": target_symbol, "found": len(locations)},
            )

        return LspQueryResult(
            status="error",
            operation=operation,
            server="python-ast-fallback",
            error=f"Operation '{operation}' not supported by AST fallback.",
        )

    def _search_workspace_for_symbol(self, symbol_name: str, max_results: int = 5) -> List[Dict[str, Any]]:
        """Fast file search across workspace src/ for symbol definition."""
        results = []
        src_dir = self.workspace_root / "src"
        if not src_dir.is_dir():
            return results

        pattern_fn = f"def {symbol_name}("
        pattern_cls = f"class {symbol_name}"

        for root, _, files in os.walk(src_dir):
            for f in files:
                if not f.endswith(".py"):
                    continue
                file_p = Path(root) / f
                try:
                    txt = file_p.read_text(encoding="utf-8", errors="replace")
                    if pattern_fn in txt or pattern_cls in txt:
                        for l_num, line_str in enumerate(txt.splitlines(), start=1):
                            if pattern_fn in line_str or pattern_cls in line_str:
                                results.append(
                                    {
                                        "uri": path_to_uri(file_p),
                                        "path": str(file_p),
                                        "start_line": l_num,
                                        "start_character": 1,
                                        "end_line": l_num,
                                        "end_character": len(line_str),
                                    }
                                )
                                if len(results) >= max_results:
                                    return results
                except Exception:
                    continue
        return results

    async def close(self) -> None:
        """Shuts down all active language server processes."""
        async with self._lock:
            for s in self._servers.values():
                await s.stop()
            self._servers.clear()


_GLOBAL_LSP_SERVICE = LspService()


def get_lsp_service() -> LspService:
    """Return process singleton LspService."""
    return _GLOBAL_LSP_SERVICE
