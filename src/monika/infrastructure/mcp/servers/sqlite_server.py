# ==============================================================================
# File: infrastructure/mcp/servers/sqlite_server.py
# Description: Free Built-in SQLite Metrics MCP Server (Strictly Read-only)
# Exposes kernel-authorizer-guarded SELECT inspection over stdio JSON-RPC.
# ==============================================================================

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Dict, List, Optional

from monika.core.paths import get_data_dir, get_repo_root, get_state_dir
from monika.core.security.nt_guard import is_dangerous_nt_namespace
from monika.infrastructure.database.sql_identifiers import quote_sql_identifier
from monika.infrastructure.mcp.protocol import (
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    make_error_response,
    make_result_response,
    run_stdio_jsonrpc,
)

_MAX_LIMIT_ROWS = 100
_MAX_QUERY_TIMEOUT_SEC = 3.0
_MAX_OUTPUT_BYTES = 512 * 1024  # 512 KiB

# Sensitive internal security/auth/cron SQLite DBs must never be exposed over generic SQLite MCP
_FORBIDDEN_DB_NAMES = frozenset({"approvals.db", "webhook_nonces.db", "universal_cron.db"})

# Allowlisted read-only SQLite scalar & aggregate functions (excludes zeroblob/randomblob/printf/load_extension)
_SAFE_SQLITE_FUNCTIONS = frozenset(
    {
        "abs",
        "avg",
        "coalesce",
        "count",
        "date",
        "datetime",
        "group_concat",
        "ifnull",
        "iif",
        "instr",
        "json",
        "json_array_length",
        "json_extract",
        "json_type",
        "julianday",
        "length",
        "lower",
        "ltrim",
        "max",
        "min",
        "nullif",
        "replace",
        "round",
        "rtrim",
        "strftime",
        "substr",
        "substring",
        "sum",
        "time",
        "total",
        "trim",
        "typeof",
        "unicode",
        "unixepoch",
        "upper",
    }
)


def _readonly_authorizer(
    action: int,
    arg1: Optional[str],
    arg2: Optional[str],
    db_name: Optional[str],
    trigger_name: Optional[str],
) -> int:
    """Strict SQLite kernel authorizer: SELECT + READ + allowlisted pure functions only."""
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and arg2 and arg2.strip().lower() in _SAFE_SQLITE_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class SqliteMcpServer:
    """Strictly read-only SQLite MCP Server protected by PRAGMA query_only + set_authorizer."""

    def __init__(self) -> None:
        self.name = "sqlite-metrics-server"
        self.version = "1.1.0"

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "sqlite_list_tables",
                "description": "List all tables and row counts in an allowed local SQLite database.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "db_path": {
                            "type": "string",
                            "description": "Optional path to an allowed SQLite db under DATA_DIR or workspace.",
                        }
                    },
                    "required": [],
                },
            },
            {
                "name": "sqlite_read_query",
                "description": "Execute a strictly read-only SELECT query against an allowed local SQLite database.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Read-only SQL SELECT query (no PRAGMA, ATTACH, or mutating statements).",
                        },
                        "db_path": {
                            "type": "string",
                            "description": "Optional path to an allowed SQLite db.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum rows to return (1..100, default 50).",
                        },
                    },
                    "required": ["query"],
                },
            },
        ]

    def _get_default_db(self) -> Path:
        data_dir = get_data_dir().resolve()
        state_dir = get_state_dir().resolve()
        repo_root = get_repo_root().resolve()

        candidates = [
            state_dir / "harness_state.db",
            state_dir / "session_db.sqlite",
            data_dir / "monika.db",
            repo_root / "checkpoints.db",
        ]
        for cand in candidates:
            if cand.exists() and cand.name.lower() not in _FORBIDDEN_DB_NAMES:
                return cand
        for base in (state_dir, data_dir):
            for db_file in sorted(base.glob("*.db")) + sorted(base.glob("*.sqlite")):
                if db_file.name.lower() not in _FORBIDDEN_DB_NAMES:
                    return db_file
        return data_dir / "monika.db"

    def _resolve_db_path(self, raw_db_path: Optional[str]) -> Path:
        data_root = get_data_dir().resolve()
        repo_root = get_repo_root().resolve()
        if not raw_db_path:
            p = self._get_default_db().resolve()
        else:
            cleaned = str(raw_db_path).strip()
            if not cleaned or is_dangerous_nt_namespace(cleaned):
                raise PermissionError("Access denied: invalid SQLite db_path.")
            cand = Path(cleaned)
            p = (data_root / cand).resolve() if not cand.is_absolute() else cand.resolve()

        if not (p.is_relative_to(data_root) or p.is_relative_to(repo_root)):
            raise PermissionError("Access denied: db_path is outside allowed DATA_DIR and workspace roots.")
        if p.name.lower() in _FORBIDDEN_DB_NAMES:
            raise PermissionError(f"Access denied: security-sensitive database '{p.name}' is forbidden.")
        if p.suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
            raise PermissionError("Access denied: target must be a .db/.sqlite file.")
        return p

    def _open_readonly_connection(self, db_path: Path) -> sqlite3.Connection:
        db_uri = db_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(db_uri, uri=True, timeout=2.0)
        # Apply PRAGMA query_only BEFORE installing the strict authorizer (which blocks PRAGMAs)
        conn.execute("PRAGMA query_only = ON;")
        deadline = time.monotonic() + _MAX_QUERY_TIMEOUT_SEC

        def _progress() -> int:
            return 1 if time.monotonic() > deadline else 0

        conn.set_progress_handler(_progress, 50_000)
        conn.set_authorizer(_readonly_authorizer)
        return conn

    def handle_tool_call(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        db_path = self._resolve_db_path(arguments.get("db_path"))
        if not db_path.exists():
            raise FileNotFoundError(f"SQLite database not found: {db_path.name}")

        if tool_name == "sqlite_list_tables":
            conn = self._open_readonly_connection(db_path)
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
                tables = [str(r[0]) for r in cursor.fetchall()]
                results: Dict[str, int] = {}
                for t in tables:
                    quoted_t = quote_sql_identifier(t)
                    cursor.execute(f"SELECT count(*) FROM {quoted_t}")
                    results[t] = int(cursor.fetchone()[0])
                return {"database": db_path.name, "tables": results}
            finally:
                conn.close()

        elif tool_name == "sqlite_read_query":
            query = str(arguments.get("query", "") or "").strip()
            if not query:
                raise ValueError("'query' is required")
            if ";" in query.rstrip(";"):
                raise PermissionError("Multiple SQL statements are not permitted.")
            limit = max(1, min(int(arguments.get("limit", 50)), _MAX_LIMIT_ROWS))

            conn = self._open_readonly_connection(db_path)
            try:
                cursor = conn.cursor()
                cursor.execute(query)
                cols = [desc[0] for desc in cursor.description] if cursor.description else []
                rows = cursor.fetchmany(limit)
                records = [dict(zip(cols, r)) for r in rows]
                payload = {"rows_returned": len(records), "records": records}
                serialized = json.dumps(payload, default=str)
                if len(serialized.encode("utf-8")) > _MAX_OUTPUT_BYTES:
                    raise ValueError(f"Query output exceeds maximum {_MAX_OUTPUT_BYTES} byte limit.")
                return payload
            finally:
                conn.close()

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


if __name__ == "__main__":
    server = SqliteMcpServer()
    asyncio.run(server.run())
