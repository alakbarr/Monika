# ==============================================================================
# File: tests/mcp/test_builtin_mcp_servers.py
# Description: Comprehensive unit & security contract tests for built-in MCP
# servers (FetchMcpServer, SqliteMcpServer, ExcelMcpServer, GoogleSheetsMcpServer).
# ==============================================================================

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.security.ssrf_guard import SSRFViolationError
from monika.infrastructure.mcp.protocol import LATEST_PROTOCOL_VERSION, METHOD_NOT_FOUND
from monika.infrastructure.mcp.servers.excel_server import ExcelMcpServer
from monika.infrastructure.mcp.servers.fetch_server import FetchMcpServer, validate_safe_url
from monika.infrastructure.mcp.servers.google_sheets_server import (
    GoogleSheetsMcpServer,
    _escape_formula as gs_escape_formula,
    _validate_google_id,
)
from monika.infrastructure.mcp.servers.sqlite_server import SqliteMcpServer


# ---------------------------------------------------------------------------
# FetchMcpServer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_server_jsonrpc_lifecycle():
    srv = FetchMcpServer()

    init_resp = await srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None
    assert init_resp["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION
    assert init_resp["result"]["serverInfo"]["name"] == "web-fetch-server"

    assert await srv.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    ping_resp = await srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

    tools_resp = await srv.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert tools_resp is not None
    assert [t["name"] for t in tools_resp["result"]["tools"]] == ["fetch_url_text"]

    bad_params = await srv.handle_request(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": 123, "arguments": "bad"}}
    )
    assert bad_params is not None
    assert bad_params["error"]["code"] == -32602

    unknown_meth = await srv.handle_request({"jsonrpc": "2.0", "id": 5, "method": "unknown/op"})
    assert unknown_meth is not None
    assert unknown_meth["error"]["code"] == METHOD_NOT_FOUND


@pytest.mark.asyncio
async def test_fetch_server_blocks_ssrf_and_non_http_schemes():
    srv = FetchMcpServer()

    for bad_url in (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://example.com/file",
        "http://127.0.0.1:8080/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost/health",
    ):
        with pytest.raises((ValueError, SSRFViolationError)):
            await validate_safe_url(bad_url)

        resp = await srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": "fetch_url_text", "arguments": {"url": bad_url}},
            }
        )
        assert resp is not None
        assert resp["result"]["isError"] is True


@pytest.mark.asyncio
async def test_fetch_server_strips_html_and_rejects_binary_mime():
    srv = FetchMcpServer()

    fake_factory = MagicMock()
    fake_factory.fetch_public_url = AsyncMock(
        return_value=(
            200,
            "text/html; charset=utf-8",
            b"<html><head><script>alert(1)</script><style>.x{}</style></head><body><h1>Macro Brief</h1><p>USD yields rose.</p></body></html>",
        )
    )

    with (
        patch(
            "monika.infrastructure.mcp.servers.fetch_server.async_validate_request_url",
            new=AsyncMock(return_value="https://example.com/brief"),
        ),
        patch(
            "monika.infrastructure.mcp.servers.fetch_server.HttpClientFactory.get_instance",
            return_value=fake_factory,
        ),
    ):
        resp = await srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "fetch_url_text", "arguments": {"url": "https://example.com/brief"}},
            }
        )
    assert resp is not None
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert "Macro Brief" in payload["content"]
    assert "USD yields rose." in payload["content"]
    assert "<script>" not in payload["content"]
    assert "alert(1)" not in payload["content"]

    fake_factory.fetch_public_url = AsyncMock(return_value=(200, "image/png", b"\x89PNG\r\n"))
    with (
        patch(
            "monika.infrastructure.mcp.servers.fetch_server.async_validate_request_url",
            new=AsyncMock(return_value="https://example.com/img.png"),
        ),
        patch(
            "monika.infrastructure.mcp.servers.fetch_server.HttpClientFactory.get_instance",
            return_value=fake_factory,
        ),
    ):
        with pytest.raises(ValueError, match="Unsupported MIME"):
            await srv.handle_tool_call("fetch_url_text", {"url": "https://example.com/img.png"})


# ---------------------------------------------------------------------------
# SqliteMcpServer
# ---------------------------------------------------------------------------


def _seed_sqlite_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE trades (id INTEGER PRIMARY KEY, symbol TEXT, pnl REAL)")
        conn.executemany(
            "INSERT INTO trades (symbol, pnl) VALUES (?, ?)",
            [("EURUSD", 125.5), ("XAUUSD", -40.0), ("USDJPY", 88.25)],
        )
        conn.commit()
    finally:
        conn.close()


def test_sqlite_server_readonly_and_kernel_authorizer_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    repo_root = tmp_path / "repo"
    data_dir.mkdir()
    repo_root.mkdir()
    db_file = data_dir / "metrics.db"
    _seed_sqlite_db(db_file)
    forbidden_db = data_dir / "approvals.db"
    _seed_sqlite_db(forbidden_db)
    outside_db = tmp_path / "outside.db"
    _seed_sqlite_db(outside_db)

    monkeypatch.setattr("monika.infrastructure.mcp.servers.sqlite_server.get_data_dir", lambda: data_dir)
    monkeypatch.setattr("monika.infrastructure.mcp.servers.sqlite_server.get_state_dir", lambda: data_dir)
    monkeypatch.setattr("monika.infrastructure.mcp.servers.sqlite_server.get_repo_root", lambda: repo_root)

    srv = SqliteMcpServer()

    tables = srv.handle_tool_call("sqlite_list_tables", {"db_path": "metrics.db"})
    assert tables["database"] == "metrics.db"
    assert tables["tables"]["trades"] == 3

    rows = srv.handle_tool_call(
        "sqlite_read_query",
        {"db_path": "metrics.db", "query": "SELECT symbol, pnl FROM trades ORDER BY id", "limit": 2},
    )
    assert rows["rows_returned"] == 2
    assert rows["records"][0]["symbol"] == "EURUSD"

    for bad_path in (
        "approvals.db",
        "webhook_nonces.db",
        "universal_cron.db",
        str(outside_db),
        "notes.txt",
        r"\\.\PhysicalDrive0",
    ):
        with pytest.raises(PermissionError):
            srv.handle_tool_call("sqlite_list_tables", {"db_path": bad_path})

    # Multiple SQL statements blocked
    with pytest.raises(PermissionError, match="Multiple SQL statements"):
        srv.handle_tool_call(
            "sqlite_read_query",
            {"db_path": "metrics.db", "query": "SELECT 1; DROP TABLE trades"},
        )

    # Mutations and unsafe built-in functions blocked by kernel authorizer
    for forbidden_sql in (
        "INSERT INTO trades (symbol, pnl) VALUES ('GBPUSD', 10.0)",
        "DELETE FROM trades",
        "DROP TABLE trades",
        "PRAGMA table_info(trades)",
        "SELECT zeroblob(1000000)",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            srv.handle_tool_call("sqlite_read_query", {"db_path": "metrics.db", "query": forbidden_sql})


# ---------------------------------------------------------------------------
# ExcelMcpServer
# ---------------------------------------------------------------------------


def test_excel_server_crud_readonly_formula_escape_and_path_guards(tmp_path: Path):
    rw_srv = ExcelMcpServer(root_dir=tmp_path, read_only=False)
    ro_srv = ExcelMcpServer(root_dir=tmp_path, read_only=True)

    # --read-only hides mutating tools and fails closed on calls
    assert [t["name"] for t in ro_srv.get_tool_definitions()] == ["excel_list_sheets", "excel_read_sheet"]
    with pytest.raises(PermissionError, match="--read-only"):
        ro_srv.handle_tool_call(
            "excel_append_row",
            {"file_path": "journal.xlsx", "row_data": {"Symbol": "XAUUSD"}},
        )
    with pytest.raises(PermissionError, match="--read-only"):
        ro_srv.handle_tool_call(
            "excel_create_sheet",
            {"file_path": "journal.xlsx", "sheet_name": "Trades", "headers": ["Symbol"]},
        )

    # Excel create + append with formula injection escaping
    created = rw_srv.handle_tool_call(
        "excel_create_sheet",
        {"file_path": "sub/journal.xlsx", "sheet_name": "Oct", "headers": ["Symbol", "=EvilHeader"]},
    )
    assert created["status"] == "created_workbook"
    assert created["headers"] == ["Symbol", "'=EvilHeader"]

    appended = rw_srv.handle_tool_call(
        "excel_append_row",
        {
            "file_path": "sub/journal.xlsx",
            "sheet_name": "Oct",
            "row_data": {"Symbol": "EURUSD", "=EvilHeader": "=CMD|'/C calc'!A0"},
        },
    )
    assert appended["status"] == "appended"
    assert appended["appended"]["=EvilHeader"] == "'=CMD|'/C calc'!A0"

    sheets = ro_srv.handle_tool_call("excel_list_sheets", {"file_path": "sub/journal.xlsx"})
    assert "Oct" in sheets["sheets"]

    read_back = ro_srv.handle_tool_call("excel_read_sheet", {"file_path": "sub/journal.xlsx", "sheet_name": "Oct"})
    assert read_back["row_count"] == 1
    assert read_back["data"][0]["Symbol"] == "EURUSD"

    # CSV path also works & escapes formulas
    csv_res = rw_srv.handle_tool_call(
        "excel_append_row",
        {"file_path": "feed.csv", "row_data": {"pair": "XAUUSD", "note": "+SUM(1,2)"}},
    )
    assert csv_res["status"] == "success"
    assert csv_res["appended"]["note"] == "'+SUM(1,2)"

    # Traversal, secret files, and non-spreadsheet extensions blocked
    for bad_file in ("../escape.xlsx", ".env", "credentials.json", "script.py"):
        with pytest.raises(PermissionError):
            ro_srv.handle_tool_call("excel_list_sheets", {"file_path": bad_file})


# ---------------------------------------------------------------------------
# GoogleSheetsMcpServer
# ---------------------------------------------------------------------------


def test_google_sheets_validation_formula_escape_and_drive_listing(tmp_path: Path):
    assert _validate_google_id("15PKGN6q0UUab-2dc8AcAXMTG8L5jMRnd", "folder_id") == "15PKGN6q0UUab-2dc8AcAXMTG8L5jMRnd"
    for bad_id in ("", "../evil", "id?fields=all", "abc def", "x" * 129):
        with pytest.raises(ValueError, match="Invalid Google API identifier"):
            _validate_google_id(bad_id, "folder_id")

    assert gs_escape_formula("=IMPORTXML()") == "'=IMPORTXML()"
    assert gs_escape_formula("@SUM(A1)") == "'@SUM(A1)"
    assert gs_escape_formula("safe_text") == "safe_text"

    creds_dummy = tmp_path / "creds.json"
    creds_dummy.write_text("{}", encoding="utf-8")
    srv = GoogleSheetsMcpServer(creds_path=str(creds_dummy))
    assert len(srv.get_tool_definitions()) == 8

    mock_creds = MagicMock(token="tok_test")
    mock_resp = SimpleNamespace(
        status_code=200,
        json=lambda: {"files": [{"id": "file1", "name": "Journal.xlsx"}]},
    )

    with (
        patch(
            "monika.infrastructure.mcp.servers.google_sheets_server.Credentials.from_service_account_file",
            return_value=mock_creds,
        ),
        patch("monika.infrastructure.mcp.servers.google_sheets_server.gspread.authorize", return_value=MagicMock()),
        patch("monika.infrastructure.mcp.servers.google_sheets_server.requests.get", return_value=mock_resp),
    ):
        listed = srv.handle_tool_call("gsheets_list_files", {"folder_id": "folder_123"})
    assert listed == {
        "folder_id": "folder_123",
        "count": 1,
        "files": [{"id": "file1", "name": "Journal.xlsx"}],
    }

    err_resp = SimpleNamespace(status_code=403, json=lambda: {})
    with (
        patch(
            "monika.infrastructure.mcp.servers.google_sheets_server.Credentials.from_service_account_file",
            return_value=mock_creds,
        ),
        patch("monika.infrastructure.mcp.servers.google_sheets_server.gspread.authorize", return_value=MagicMock()),
        patch("monika.infrastructure.mcp.servers.google_sheets_server.requests.get", return_value=err_resp),
    ):
        with pytest.raises(RuntimeError, match="HTTP 403"):
            srv.handle_tool_call("gsheets_list_files", {"folder_id": "folder_123"})
