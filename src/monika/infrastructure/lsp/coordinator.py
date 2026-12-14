# ==============================================================================
# File: infrastructure/lsp/coordinator.py
# ==============================================================================

"""Central Language Server Protocol Coordinator and process singleton."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import shutil
import sys
from typing import Any, Dict, List, Optional, Tuple, Union

from monika.core.paths import get_repo_root
from monika.core.security.nt_guard import SecurityViolationError
from monika.infrastructure.lsp.ast_fallback import (
    query_python_ast_fallback,
    search_workspace_for_symbol,
)
from monika.infrastructure.lsp.client_process import LspClientProcess
from monika.infrastructure.lsp.models import (
    LspQueryResult,
    _MAX_FILE_BYTES,
    _MAX_RESTART_BACKOFF_SECONDS,
    uri_to_path,
    validate_workspace_file,
)

logger = logging.getLogger("TradingAgent.Infrastructure.LSP")


class LspService:
    """
    Central Language Server Protocol Coordinator.
    Directs code navigation queries to pyright, rust-analyzer, or AST fallback.
    """

    def __init__(self, workspace_root: Optional[Union[str, Path]] = None):
        self._allow_temp_dir = workspace_root is None
        self.workspace_root = (Path(workspace_root) if workspace_root is not None else get_repo_root()).resolve()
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
        """Resolve the executable command for the language server corresponding to file extension."""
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
        """Retrieve or launch the language server process with bounded restart backoff."""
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

    def has_active_server(self, ext: str) -> bool:
        """Return True if a live language server process is already warm for ext."""
        ext_map = {".py": "pyright", ".pyi": "pyright", ".ts": "tsserver", ".tsx": "tsserver", ".js": "tsserver"}
        srv_name = ext_map.get(ext.lower())
        if not srv_name:
            return False
        client = self._servers.get(srv_name)
        return bool(client and getattr(client, "_initialized", False))

    async def query(
        self,
        operation: str,
        file_path: Union[str, Path],
        line: int = 1,
        character: int = 1,
        *,
        query_symbol: str = "",
    ) -> LspQueryResult:
        """
        Query code intelligence for definitions, references, implementations, hover, diagnostics, or symbols.
        Falls back to local Python AST parser if the language server is not available.
        """
        try:
            p = validate_workspace_file(file_path, self.workspace_root, allow_temp_dir=self._allow_temp_dir)
        except (SecurityViolationError, ValueError) as exc:
            return LspQueryResult(
                status="error",
                operation=operation,
                server="none",
                error=str(exc),
            )

        def _check_file_stat() -> Tuple[bool, Optional[str]]:
            if not p.is_file():
                return False, f"Target file not found: {p}"
            size = p.stat().st_size
            if size > _MAX_FILE_BYTES:
                return False, f"File exceeds {_MAX_FILE_BYTES} byte LSP size cap ({size} bytes): {p}"
            return True, None

        exists_ok, err_msg = await asyncio.to_thread(_check_file_stat)
        if not exists_ok:
            return LspQueryResult(
                status="error",
                operation=operation,
                server="none",
                error=err_msg,
            )

        ext = p.suffix.lower()
        server = await self._get_or_create_server(ext)

        if server:
            try:
                if query_symbol:
                    resp = await server.query(operation, p, line, character, query_symbol=query_symbol)
                else:
                    resp = await server.query(operation, p, line, character)
                if resp and "result" in resp:
                    raw_result = resp["result"]
                    return self._format_lsp_result(operation, server.name, raw_result)
                elif resp and "error" in resp:
                    logger.debug(f"[LspService] Server error: {resp['error']}")
            except Exception as e:
                logger.warning(f"[LspService] Server query failed ({server.name}): {e}")

        if ext in (".py", ".pyi"):
            return await asyncio.to_thread(self._query_python_ast_fallback, operation, p, line, character, query_symbol)

        return LspQueryResult(
            status="error",
            operation=operation,
            server="none",
            error=f"No active language server available for '{ext}' files and no AST fallback applicable.",
        )

    def _format_lsp_result(self, operation: str, server_name: str, raw_result: Any) -> LspQueryResult:
        """Transform raw LSP JSON-RPC results into standard LspQueryResult."""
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

        if operation == "diagnostics":
            diag_items = raw_result.get("items", []) if isinstance(raw_result, dict) else raw_result
            diag_locs: List[Dict[str, Any]] = []
            for d in diag_items if isinstance(diag_items, list) else []:
                if not isinstance(d, dict):
                    continue
                rg = d.get("range", {})
                diag_locs.append(
                    {
                        "start_line": rg.get("start", {}).get("line", 0) + 1,
                        "start_character": rg.get("start", {}).get("character", 0) + 1,
                        "end_line": rg.get("end", {}).get("line", 0) + 1,
                        "end_character": rg.get("end", {}).get("character", 0) + 1,
                        "message": str(d.get("message", "")),
                        "severity": d.get("severity", "error"),
                        "code": d.get("code"),
                    }
                )
            return LspQueryResult(
                status="ok",
                operation=operation,
                server=server_name,
                locations=diag_locs,
                details={"diagnostics_count": len(diag_locs)},
            )

        if operation in ("documentSymbol", "workspaceSymbol"):
            sym_locs: List[Dict[str, Any]] = []

            def _collect_lsp_symbols(entries: Any) -> None:
                for it in entries if isinstance(entries, list) else []:
                    if not isinstance(it, dict):
                        continue
                    raw_loc = it.get("location")
                    loc: Dict[str, Any] = raw_loc if isinstance(raw_loc, dict) else {}
                    uri = str(loc.get("uri") or it.get("uri") or "")
                    rg_cand = loc.get("range") or it.get("selectionRange") or it.get("range")
                    rg: Dict[str, Any] = rg_cand if isinstance(rg_cand, dict) else {}
                    sym_locs.append(
                        {
                            "name": str(it.get("name", "")),
                            "kind": it.get("kind"),
                            "uri": uri,
                            "path": uri_to_path(uri) if uri else "",
                            "start_line": rg.get("start", {}).get("line", 0) + 1,
                            "start_character": rg.get("start", {}).get("character", 0) + 1,
                            "end_line": rg.get("end", {}).get("line", 0) + 1,
                            "end_character": rg.get("end", {}).get("character", 0) + 1,
                        }
                    )
                    if isinstance(it.get("children"), list):
                        _collect_lsp_symbols(it["children"])

            _collect_lsp_symbols(raw_result)
            return LspQueryResult(
                status="ok",
                operation=operation,
                server=server_name,
                locations=sym_locs,
                details={"found": len(sym_locs)},
            )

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
                        "start_line": rg.get("start", {}).get("line", 0) + 1,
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
        query_symbol: str = "",
    ) -> LspQueryResult:
        return query_python_ast_fallback(
            self.workspace_root,
            self._allow_temp_dir,
            operation,
            file_path,
            line,
            character,
            query_symbol=query_symbol,
        )

    def _search_workspace_for_symbol(self, symbol_name: str, max_results: int = 5) -> List[Dict[str, Any]]:
        return search_workspace_for_symbol(self.workspace_root, symbol_name, max_results=max_results)

    async def close(self) -> None:
        """Shut down all active language server processes."""
        async with self._lock:
            for s in self._servers.values():
                await s.stop()
            self._servers.clear()


_GLOBAL_LSP_SERVICE: Optional[LspService] = None


def get_lsp_service() -> LspService:
    """Return lazily initialized process singleton LspService."""
    global _GLOBAL_LSP_SERVICE
    if _GLOBAL_LSP_SERVICE is None:
        _GLOBAL_LSP_SERVICE = LspService()
    return _GLOBAL_LSP_SERVICE


__all__ = ["LspService", "get_lsp_service"]
