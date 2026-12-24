# ==============================================================================
# File: infrastructure/mcp/servers/filesystem_server.py
# Description: Global Workspace & Playbook Filesystem MCP Server
# Provides hardened workspace access for markdown docs, notes, and playbooks.
# ==============================================================================

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from monika.core.paths import get_repo_root
from monika.core.security.nt_guard import is_dangerous_nt_namespace
from monika.core.security.terminal_guard import (
    PROTECTED_DIRECTORIES,
    PROTECTED_TARGETS,
    is_secret_credential_file,
)
from monika.infrastructure.mcp.protocol import (
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    make_error_response,
    make_result_response,
    run_stdio_jsonrpc,
)

_MAX_READ_FILE_BYTES = 5 * 1024 * 1024  # 5 MiB per file cap
_MAX_CHARS_CAP = 200_000
_MAX_ITEMS_CAP = 500
_MAX_SEARCH_RESULTS_CAP = 100
_MAX_WALK_ENTRIES = 10_000

_PRUNED_WALK_DIRS = frozenset({".git", "venv", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache"})
_PROTECTED_TARGET_NAMES = frozenset({p.lower() for p in PROTECTED_TARGETS})
_PROTECTED_DIR_NAMES = frozenset({d.strip("/\\").lower() for d in PROTECTED_DIRECTORIES} | {".git"})
_PROTECTED_WRITE_SEGMENTS = (
    "/core/security/",
    "/domain/risk/",
    "/application/execution/",
    "/infrastructure/brokers/",
    "/infrastructure/mcp/",
    "/scripts/",
    "/config/settings.yaml",
)
_SENSITIVE_EXTS = frozenset({".pem", ".key", ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".enc"})


class FilesystemMcpServer:
    """Zero-trust MCP Server for playbooks, workspace docs, and optional read-only inspection."""

    def __init__(self, root_dir: Optional[Path] = None, *, read_only: bool = False):
        self.name = "workspace-filesystem-server"
        self.version = "2.1.0"
        self.root_dir = (root_dir or get_repo_root()).resolve()
        self.read_only = bool(read_only)

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = [
            {
                "name": "fs_read_file",
                "description": "Read the text content of a non-sensitive workspace file.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative or workspace-scoped path to the file.",
                        },
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum characters to read (1..200000, default: 50000).",
                        },
                    },
                    "required": ["path"],
                },
            },
            {
                "name": "fs_list_directory",
                "description": "List non-sensitive files and subdirectories in a workspace folder.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Path to the directory."},
                        "recursive": {"type": "boolean", "description": "Scan subdirectories (default: false)."},
                        "max_items": {
                            "type": "integer",
                            "description": "Maximum items to return (1..500, default: 100).",
                        },
                    },
                    "required": ["path"],
                },
            },
            {
                "name": "fs_search_files",
                "description": "Search non-sensitive files by name pattern or text content within a directory.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "directory": {"type": "string", "description": "Directory path to search in."},
                        "pattern": {"type": "string", "description": "Filename pattern (e.g. '*.md')."},
                        "containing_text": {"type": "string", "description": "Optional text to match inside files."},
                        "max_results": {"type": "integer", "description": "Maximum matches (1..100, default: 30)."},
                    },
                    "required": ["directory"],
                },
            },
            {
                "name": "fs_list_playbooks",
                "description": "List all markdown playbook files in skills/trading directory.",
                "inputSchema": {"type": "object", "properties": {}, "required": []},
            },
            {
                "name": "fs_read_playbook",
                "description": "Read the text of a specific playbook or markdown document safely.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "filename": {
                            "type": "string",
                            "description": "Name of the markdown file (e.g. 'central_banks_framework.md').",
                        }
                    },
                    "required": ["filename"],
                },
            },
        ]
        if not self.read_only:
            tools.insert(
                1,
                {
                    "name": "fs_write_file",
                    "description": "Create, overwrite, or append text content to a non-protected workspace file.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Path to the target file."},
                            "content": {"type": "string", "description": "Text content to write or append."},
                            "append": {
                                "type": "boolean",
                                "description": "Append instead of overwriting (default: false).",
                            },
                        },
                        "required": ["path", "content"],
                    },
                },
            )
        return tools

    def _resolve_path(self, raw_path: str, *, for_write: bool = False) -> Path:
        cleaned = (raw_path or "").strip()
        if not cleaned or is_dangerous_nt_namespace(cleaned):
            raise PermissionError("Access denied: invalid or unsafe filesystem path.")

        resolved_root = self.root_dir.resolve()
        candidate = Path(cleaned)
        if not candidate.is_absolute():
            p = (resolved_root / candidate).resolve()
        else:
            p = candidate.resolve()

        if not p.is_relative_to(resolved_root):
            raise PermissionError("Access denied: target path resolves outside allowed workspace root.")

        name_lower = p.name.lower()
        posix_lower = p.as_posix().lower()

        if (
            is_secret_credential_file(name_lower)
            or name_lower in _PROTECTED_TARGET_NAMES
            or "credential" in name_lower
            or "secret" in name_lower
            or p.suffix.lower() in _SENSITIVE_EXTS
            or any(part.lower() in _PROTECTED_DIR_NAMES for part in p.parts)
            or any(seg in posix_lower for seg in _PROTECTED_WRITE_SEGMENTS)
        ):
            raise PermissionError(f"Access denied: target '{p.name}' is protected.")

        return p

    def _resolve_safe_playbook_path(self, filename: str) -> Path:
        raw_name = (filename or "").strip()
        if not raw_name or "/" in raw_name or "\\" in raw_name or ".." in raw_name:
            raise PermissionError("Access denied: playbook filename must not contain path separators or traversal.")
        clean = Path(raw_name).name
        clean_stem = Path(clean).stem
        variants = [clean_stem, clean_stem.replace("_", "-"), clean_stem.replace("-", "_")]

        candidates = [
            self.root_dir / "skills" / "trading" / clean,
            *(self.root_dir / "skills" / "trading" / v / "SKILL.md" for v in variants),
            self.root_dir / "skills" / "trading" / "playbooks" / clean,
            *(self.root_dir / "skills" / "trading" / "playbooks" / v / "SKILL.md" for v in variants),
            self.root_dir / "skills" / "crystallized" / clean,
            *(self.root_dir / "skills" / "crystallized" / v / "SKILL.md" for v in variants),
        ]
        for cand in candidates:
            if cand.exists():
                return self._resolve_path(str(cand))
        raise FileNotFoundError(f"File '{clean}' not found in skills directory.")

    def _iter_safe_children(self, root_dir: Path, *, recursive: bool, pattern: str = "*") -> List[Path]:
        collected: List[Path] = []
        visited = 0
        if not recursive:
            for child in root_dir.iterdir():
                visited += 1
                if visited > _MAX_WALK_ENTRIES:
                    break
                if child.name in _PRUNED_WALK_DIRS:
                    continue
                if pattern != "*" and not child.match(pattern):
                    continue
                try:
                    self._resolve_path(str(child))
                except PermissionError:
                    continue
                collected.append(child)
            return collected

        for cur_root, dirnames, filenames in os.walk(root_dir, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in _PRUNED_WALK_DIRS and d.lower() not in _PROTECTED_DIR_NAMES]
            cur_path = Path(cur_root)
            for name in [*dirnames, *filenames]:
                visited += 1
                if visited > _MAX_WALK_ENTRIES:
                    return collected
                child = cur_path / name
                if pattern != "*" and not child.match(pattern):
                    continue
                try:
                    self._resolve_path(str(child))
                except PermissionError:
                    continue
                collected.append(child)
        return collected

    def handle_tool_call(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        if tool_name == "fs_read_file":
            raw_path = str(arguments.get("path", "") or "").strip()
            if not raw_path:
                raise ValueError("'path' is required")
            p = self._resolve_path(raw_path)
            if not p.exists():
                raise FileNotFoundError(f"File not found: {p.name}")
            if p.is_dir():
                raise IsADirectoryError(f"Target is a directory: {p.name}")
            size_bytes = p.stat().st_size
            if size_bytes > _MAX_READ_FILE_BYTES:
                raise ValueError(f"File exceeds maximum allowed read size ({_MAX_READ_FILE_BYTES} bytes).")
            max_chars = max(1, min(int(arguments.get("max_chars", 50000)), _MAX_CHARS_CAP))
            content = p.read_text(encoding="utf-8", errors="replace")
            return {
                "path": str(p.relative_to(self.root_dir)),
                "total_chars": len(content),
                "content": content[:max_chars],
                "truncated": len(content) > max_chars,
            }

        elif tool_name == "fs_write_file":
            if self.read_only:
                raise PermissionError("Filesystem MCP server is running in --read-only mode.")
            raw_path = str(arguments.get("path", "") or "").strip()
            if not raw_path:
                raise ValueError("'path' is required")
            content = str(arguments.get("content", "") or "")
            append = bool(arguments.get("append", False))
            p = self._resolve_path(raw_path, for_write=True)
            p.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if append else "w"
            with open(p, mode, encoding="utf-8") as f:
                f.write(content)
            return {
                "status": "success",
                "path": str(p.relative_to(self.root_dir)),
                "mode": "appended" if append else "written",
                "bytes_written": len(content.encode("utf-8")),
            }

        elif tool_name == "fs_list_directory":
            raw_path = str(arguments.get("path", "") or "").strip()
            if not raw_path:
                raise ValueError("'path' is required")
            p = self._resolve_path(raw_path)
            if not p.exists():
                raise FileNotFoundError(f"Directory not found: {p.name}")
            if not p.is_dir():
                raise NotADirectoryError(f"Target is not a directory: {p.name}")
            recursive = bool(arguments.get("recursive", False))
            max_items = max(1, min(int(arguments.get("max_items", 100)), _MAX_ITEMS_CAP))
            items = []
            for child in self._iter_safe_children(p, recursive=recursive):
                try:
                    is_dir = child.is_dir()
                    items.append(
                        {
                            "name": child.name,
                            "path": str(child.relative_to(self.root_dir)),
                            "type": "directory" if is_dir else "file",
                            "size": child.stat().st_size if not is_dir else 0,
                        }
                    )
                    if len(items) >= max_items:
                        break
                except OSError:
                    continue
            return {"directory": str(p.relative_to(self.root_dir)), "count": len(items), "items": items}

        elif tool_name == "fs_search_files":
            raw_dir = str(arguments.get("directory", "") or "").strip()
            if not raw_dir:
                raise ValueError("'directory' is required")
            p = self._resolve_path(raw_dir)
            if not p.exists() or not p.is_dir():
                raise NotADirectoryError(f"Invalid directory: {p.name}")
            pattern = str(arguments.get("pattern", "*") or "*")
            containing = str(arguments.get("containing_text", "") or "")
            max_results = max(1, min(int(arguments.get("max_results", 30)), _MAX_SEARCH_RESULTS_CAP))
            matches = []
            for child in self._iter_safe_children(p, recursive=True, pattern=pattern):
                if not child.is_file():
                    continue
                try:
                    fsize = child.stat().st_size
                except OSError:
                    continue
                if containing:
                    if fsize > _MAX_READ_FILE_BYTES:
                        continue
                    try:
                        text = child.read_text(encoding="utf-8", errors="ignore")
                        if containing.lower() not in text.lower():
                            continue
                    except OSError:
                        continue
                matches.append(
                    {
                        "name": child.name,
                        "path": str(child.relative_to(self.root_dir)),
                        "size": fsize,
                    }
                )
                if len(matches) >= max_results:
                    break
            return {"directory": str(p.relative_to(self.root_dir)), "match_count": len(matches), "matches": matches}

        elif tool_name == "fs_list_playbooks":
            skills_dir = self.root_dir / "skills" / "trading"
            files: List[str] = []
            for d in skills_dir.glob("*/SKILL.md"):
                files.append(f"{d.parent.name}/SKILL.md")
            for f in skills_dir.glob("*.md"):
                if f.name != "SKILL.md":
                    files.append(f.name)
            cryst_dir = self.root_dir / "skills" / "crystallized"
            if cryst_dir.exists():
                for d in cryst_dir.glob("*/SKILL.md"):
                    files.append(f"crystallized/{d.parent.name}/SKILL.md")
                for f in cryst_dir.glob("*.md"):
                    if f.name != "SKILL.md":
                        files.append(f"crystallized/{f.name}")
            pb_dir = skills_dir / "playbooks"
            if pb_dir.exists():
                for d in pb_dir.glob("*/SKILL.md"):
                    files.append(f"playbooks/{d.parent.name}/SKILL.md")
                for f in pb_dir.glob("*.md"):
                    if f.name != "SKILL.md":
                        files.append(f"playbooks/{f.name}")
            return {"files": sorted(files)}

        elif tool_name == "fs_read_playbook":
            fname = str(arguments.get("filename", "") or "")
            safe_path = self._resolve_safe_playbook_path(fname)
            if safe_path.stat().st_size > _MAX_READ_FILE_BYTES:
                raise ValueError("Playbook exceeds maximum allowed read size.")
            content = safe_path.read_text(encoding="utf-8")
            return {"filename": safe_path.name, "content": content}

        raise ValueError(f"Unknown tool: '{tool_name}'")

    async def handle_request(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {}) or {}

        if method == "initialize":
            return make_result_response(
                req_id,
                {
                    "protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            )
        elif method == "notifications/initialized":
            return None
        elif method == "ping":
            return make_result_response(req_id, {})
        elif method == "tools/list":
            return make_result_response(req_id, {"tools": self.get_tool_definitions()})
        elif method == "tools/call":
            t_name = params.get("name")
            args = params.get("arguments", {}) or {}
            if not isinstance(t_name, str) or not isinstance(args, dict):
                return make_error_response(
                    req_id, -32602, "Invalid params: expected string 'name' and object 'arguments'"
                )
            try:
                res = await asyncio.to_thread(self.handle_tool_call, t_name, args)
                return make_result_response(
                    req_id,
                    {"content": [{"type": "text", "text": json.dumps(res, indent=2, default=str)}]},
                )
            except Exception as e:
                return make_result_response(
                    req_id,
                    {"isError": True, "content": [{"type": "text", "text": f"Error: {e}"}]},
                )
        return make_error_response(req_id, METHOD_NOT_FOUND, f"Unknown method: '{method}'")

    async def run(self) -> None:
        await run_stdio_jsonrpc(self.handle_request)


def _parse_cli_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Monika Filesystem MCP Server")
    parser.add_argument("--read-only", action="store_true", help="Disable all filesystem write operations.")
    parser.add_argument("--root", type=str, default=None, help="Optional workspace root override.")
    return parser.parse_args(argv)


if __name__ == "__main__":
    cli_args = _parse_cli_args()
    server = FilesystemMcpServer(
        root_dir=Path(cli_args.root) if cli_args.root else None,
        read_only=bool(cli_args.read_only),
    )
    asyncio.run(server.run())
