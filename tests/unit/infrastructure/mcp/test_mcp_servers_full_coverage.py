"""Comprehensive unit tests achieving 100% statement+branch coverage across monika.infrastructure.mcp.servers."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import runpy
import sqlite3
import types
from typing import Any, Dict, List

import openpyxl
import pytest

import monika.infrastructure.mcp.protocol as mcp_proto
import monika.infrastructure.mcp.servers.excel_server as excel_srv
import monika.infrastructure.mcp.servers.fetch_server as fetch_srv
import monika.infrastructure.mcp.servers.filesystem_server as fs_srv
import monika.infrastructure.mcp.servers.google_sheets_server as gs_srv
import monika.infrastructure.mcp.servers.sqlite_server as sqlite_srv


def _patch_asyncio_run_noop(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    ran: list[bool] = []

    def _fake_run(coro: Any) -> None:
        coro.close()
        ran.append(True)

    monkeypatch.setattr(asyncio, "run", _fake_run)
    return ran


# ---------------------------------------------------------------------------
# fetch_server.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_server_remaining_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    srv = fetch_srv.FetchMcpServer()
    with pytest.raises(ValueError, match="valid hostname"):
        await fetch_srv.validate_safe_url("http://")

    async def _ok_url(u: str) -> str:
        return u

    monkeypatch.setattr(fetch_srv, "async_validate_request_url", _ok_url)

    class _ErrHttp:
        async def fetch_public_url(self, *_a: Any, **_kw: Any) -> tuple[int, str, bytes]:
            return 404, "text/html", b"missing"

    monkeypatch.setattr(fetch_srv.HttpClientFactory, "get_instance", classmethod(lambda cls: _ErrHttp()))
    with pytest.raises(RuntimeError, match="HTTP error 404"):
        await srv.handle_tool_call("fetch_url_text", {"url": "https://example.com/404"})

    with pytest.raises(ValueError, match="Unknown tool"):
        await srv.handle_tool_call("unknown_tool", {})

    ran_stdio: list[bool] = []
    monkeypatch.setattr(fetch_srv, "run_stdio_jsonrpc", lambda _h: asyncio.sleep(0, result=ran_stdio.append(True)))
    await srv.run()
    assert ran_stdio == [True]

    ran_main = _patch_asyncio_run_noop(monkeypatch)
    runpy.run_path(fetch_srv.__file__, run_name="__main__")
    assert ran_main == [True]


# ---------------------------------------------------------------------------
# sqlite_server.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sqlite_server_full_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.paths as paths_mod

    data_dir = tmp_path / "data"
    state_dir = data_dir / "state"
    repo_dir = tmp_path / "repo"
    data_dir.mkdir()
    state_dir.mkdir()
    repo_dir.mkdir()

    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: data_dir)
    monkeypatch.setattr(paths_mod, "get_state_dir", lambda: state_dir)
    monkeypatch.setattr(paths_mod, "get_repo_root", lambda: repo_dir)
    monkeypatch.setattr(sqlite_srv, "get_data_dir", lambda: data_dir)
    monkeypatch.setattr(sqlite_srv, "get_state_dir", lambda: state_dir)
    monkeypatch.setattr(sqlite_srv, "get_repo_root", lambda: repo_dir)

    srv = sqlite_srv.SqliteMcpServer()
    assert [t["name"] for t in srv.get_tool_definitions()] == ["sqlite_list_tables", "sqlite_read_query"]

    # _get_default_db: empty fallback -> glob skipping forbidden -> preferred candidate
    assert srv._get_default_db() == data_dir / "monika.db"
    (data_dir / "approvals.db").write_bytes(b"")
    (data_dir / "custom.sqlite").write_bytes(b"")
    assert srv._get_default_db() == data_dir / "custom.sqlite"
    (state_dir / "harness_state.db").write_bytes(b"")
    assert srv._get_default_db() == state_dir / "harness_state.db"

    # Populate real sqlite db
    db_file = data_dir / "metrics.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE trades (id INTEGER PRIMARY KEY, sym TEXT);")
    conn.execute("INSERT INTO trades (sym) VALUES ('EURUSD'), ('GBPUSD');")
    conn.commit()
    conn.close()

    # _resolve_db_path(None) uses default db
    assert srv._resolve_db_path(None) == (state_dir / "harness_state.db").resolve()
    with pytest.raises(FileNotFoundError):
        srv.handle_tool_call("sqlite_list_tables", {"db_path": "missing.db"})

    # Relative path listing & query
    listed = srv.handle_tool_call("sqlite_list_tables", {"db_path": "metrics.db"})
    assert listed["tables"]["trades"] == 2

    with pytest.raises(ValueError, match="'query' is required"):
        srv.handle_tool_call("sqlite_read_query", {"db_path": "metrics.db", "query": ""})

    # Output byte cap exceeded
    monkeypatch.setattr(sqlite_srv, "_MAX_OUTPUT_BYTES", 5)
    with pytest.raises(ValueError, match="exceeds maximum"):
        srv.handle_tool_call("sqlite_read_query", {"db_path": "metrics.db", "query": "SELECT * FROM trades"})
    monkeypatch.setattr(sqlite_srv, "_MAX_OUTPUT_BYTES", 512 * 1024)

    # Populate extra rows so progress handler (every 5000 VM ops) fires when deadline < now
    conn_big = sqlite3.connect(str(db_file))
    conn_big.executemany("INSERT INTO trades (sym) VALUES (?)", [("USDJPY",)] * 200)
    conn_big.commit()
    conn_big.close()

    monkeypatch.setattr(sqlite_srv, "_MAX_QUERY_TIMEOUT_SEC", -1.0)
    with pytest.raises(sqlite3.OperationalError):
        srv.handle_tool_call(
            "sqlite_read_query",
            {
                "db_path": "metrics.db",
                "query": "SELECT count(*) FROM trades a, trades b, trades c",
            },
        )
    monkeypatch.setattr(sqlite_srv, "_MAX_QUERY_TIMEOUT_SEC", 3.0)

    # Unknown tool
    with pytest.raises(ValueError, match="Unknown tool"):
        srv.handle_tool_call("unknown", {"db_path": "metrics.db"})

    # handle_request lifecycle & errors
    assert (await srv.handle_request({"id": 1, "method": "initialize"}))["result"]["serverInfo"][
        "name"
    ] == "sqlite-metrics-server"  # type: ignore[index]
    assert await srv.handle_request({"method": "notifications/initialized"}) is None
    assert (await srv.handle_request({"id": 2, "method": "ping"}))["result"] == {}  # type: ignore[index]
    assert len((await srv.handle_request({"id": 3, "method": "tools/list"}))["result"]["tools"]) == 2  # type: ignore[index]
    assert (await srv.handle_request({"id": 4, "method": "tools/call", "params": {"name": 1}}))["error"][
        "code"
    ] == -32602  # type: ignore[index]
    ok_call = await srv.handle_request(
        {
            "id": 5,
            "method": "tools/call",
            "params": {"name": "sqlite_list_tables", "arguments": {"db_path": "metrics.db"}},
        }
    )
    assert "trades" in ok_call["result"]["content"][0]["text"]  # type: ignore[index]
    err_call = await srv.handle_request(
        {"id": 6, "method": "tools/call", "params": {"name": "unknown", "arguments": {"db_path": "metrics.db"}}}
    )
    assert err_call["result"]["isError"] is True  # type: ignore[index]
    assert (await srv.handle_request({"id": 7, "method": "bad"}))["error"]["code"] == mcp_proto.METHOD_NOT_FOUND  # type: ignore[index]

    ran_stdio: list[bool] = []
    monkeypatch.setattr(sqlite_srv, "run_stdio_jsonrpc", lambda _h: asyncio.sleep(0, result=ran_stdio.append(True)))
    await srv.run()
    assert ran_stdio == [True]

    ran_main = _patch_asyncio_run_noop(monkeypatch)
    runpy.run_path(sqlite_srv.__file__, run_name="__main__")
    assert ran_main == [True]


# ---------------------------------------------------------------------------
# excel_server.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_excel_server_full_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srv_ro = excel_srv.ExcelMcpServer(root_dir=tmp_path, read_only=True)
    assert len(srv_ro.get_tool_definitions()) == 2

    srv = excel_srv.ExcelMcpServer(root_dir=tmp_path, read_only=False)
    assert len(srv.get_tool_definitions()) == 4

    # Path validation & missing file/arg guards
    with pytest.raises(PermissionError):
        srv._resolve_path("")
    abs_csv = (tmp_path / "abs.csv").resolve()
    assert srv._resolve_path(str(abs_csv)) == abs_csv
    with pytest.raises(ValueError, match="'file_path' is required"):
        srv.handle_tool_call("excel_list_sheets", {"file_path": ""})
    with pytest.raises(FileNotFoundError):
        srv.handle_tool_call("excel_list_sheets", {"file_path": "missing.xlsx"})
    with pytest.raises(FileNotFoundError):
        srv.handle_tool_call("excel_read_sheet", {"file_path": "missing.xlsx"})

    # Oversized file check
    big_csv = tmp_path / "big.csv"
    big_csv.write_text("a,b\n1,2\n", encoding="utf-8")
    monkeypatch.setattr(excel_srv, "_MAX_SPREADSHEET_BYTES", 2)
    with pytest.raises(ValueError, match="exceeds maximum"):
        srv.handle_tool_call("excel_list_sheets", {"file_path": "big.csv"})
    monkeypatch.setattr(excel_srv, "_MAX_SPREADSHEET_BYTES", 25 * 1024 * 1024)

    # Fail-closed lazy guard when openpyxl is absent in lean bundles (preserve top-level importability)
    import importlib as _importlib
    import sys as _sys

    try:
        with monkeypatch.context() as mp:
            mp.setitem(_sys.modules, "openpyxl", None)
            _importlib.reload(excel_srv)
            assert excel_srv.openpyxl is None
            with pytest.raises(RuntimeError, match="openpyxl"):
                excel_srv._require_openpyxl()
    finally:
        _importlib.reload(excel_srv)

    # CSV list, read (with start_row > 1, columns filter matching and non-matching), append (existing with cols & empty headerless)
    assert srv.handle_tool_call("excel_list_sheets", {"file_path": "big.csv"})["file_type"] == "csv"
    csv_multi = tmp_path / "multi.csv"
    csv_multi.write_text("col1,col2\n1,a\n2,b\n3,c\n", encoding="utf-8")
    read_filtered = srv.handle_tool_call(
        "excel_read_sheet", {"file_path": "multi.csv", "start_row": 2, "columns": ["col2"]}
    )
    assert read_filtered["columns"] == ["col2"] and read_filtered["row_count"] == 2
    read_nomatch = srv.handle_tool_call("excel_read_sheet", {"file_path": "multi.csv", "columns": ["nonexistent"]})
    assert read_nomatch["columns"] == ["col1", "col2"]

    app_csv = srv.handle_tool_call("excel_append_row", {"file_path": "multi.csv", "row_data": {"col1": 4, "col2": "d"}})
    assert app_csv["status"] == "success"

    # Empty CSV (no existing_cols -> fallback rewrite)
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")
    monkeypatch.setattr(excel_srv.pd, "read_csv", lambda *_a, **_kw: excel_srv.pd.DataFrame())
    app_empty = srv.handle_tool_call("excel_append_row", {"file_path": "empty.csv", "row_data": {"x": 1}})
    assert app_empty["status"] == "success"
    monkeypatch.undo()

    # Read-only blocks & validation errors
    with pytest.raises(PermissionError):
        srv_ro.handle_tool_call("excel_append_row", {"file_path": "multi.csv", "row_data": {"x": 1}})
    with pytest.raises(PermissionError):
        srv_ro.handle_tool_call("excel_create_sheet", {"file_path": "book.xlsx", "sheet_name": "S1", "headers": ["a"]})
    with pytest.raises(ValueError, match="JSON dictionary"):
        srv.handle_tool_call("excel_append_row", {"file_path": "multi.csv", "row_data": "bad"})
    with pytest.raises(ValueError, match="requires an Excel"):
        srv.handle_tool_call("excel_create_sheet", {"file_path": "multi.csv", "sheet_name": "S1", "headers": []})
    with pytest.raises(ValueError, match="list of strings"):
        srv.handle_tool_call("excel_create_sheet", {"file_path": "book.xlsx", "sheet_name": "S1", "headers": "bad"})

    # XLSX append creating new workbook, appending new sheet, appending to headerless sheet
    created_app = srv.handle_tool_call(
        "excel_append_row", {"file_path": "new_book.xlsx", "sheet_name": "Trades", "row_data": {"sym": "EURUSD"}}
    )
    assert created_app["status"] == "created_and_appended"
    new_sheet_app = srv.handle_tool_call(
        "excel_append_row", {"file_path": "new_book.xlsx", "sheet_name": "Notes", "row_data": {"note": "ok"}}
    )
    assert new_sheet_app["status"] == "appended"

    # Headerless existing sheet
    hdrless_path = tmp_path / "hdrless.xlsx"
    wb_hl = openpyxl.Workbook()
    wb_hl.save(hdrless_path)
    wb_hl.close()
    assert (
        srv.handle_tool_call(
            "excel_append_row", {"file_path": "hdrless.xlsx", "sheet_name": "Sheet", "row_data": {"a": 1}}
        )["status"]
        == "appended"
    )

    # wb.active is None branch in excel_append_row and excel_create_sheet
    class _NoActiveWb:
        active = None
        sheetnames: List[str] = []

        def create_sheet(self, title: str = "Sheet1") -> Any:
            return types.SimpleNamespace(title=title, append=lambda _r: None)

        def save(self, _p: Any) -> None:
            return None

        def close(self) -> None:
            return None

    monkeypatch.setattr(excel_srv.openpyxl, "Workbook", lambda: _NoActiveWb())
    assert (
        srv.handle_tool_call("excel_append_row", {"file_path": "noactive1.xlsx", "row_data": {"a": 1}})["status"]
        == "created_and_appended"
    )
    assert (
        srv.handle_tool_call(
            "excel_create_sheet", {"file_path": "noactive2.xlsx", "sheet_name": "S1", "headers": ["a"]}
        )["status"]
        == "created_workbook"
    )
    monkeypatch.undo()

    # excel_create_sheet on real workbook: create new workbook -> existing sheet -> new sheet
    assert (
        srv.handle_tool_call("excel_create_sheet", {"file_path": "cs.xlsx", "sheet_name": "S1", "headers": ["h1"]})[
            "status"
        ]
        == "created_workbook"
    )
    assert (
        srv.handle_tool_call("excel_create_sheet", {"file_path": "cs.xlsx", "sheet_name": "S1", "headers": ["h1"]})[
            "status"
        ]
        == "exists"
    )
    assert (
        srv.handle_tool_call("excel_create_sheet", {"file_path": "cs.xlsx", "sheet_name": "S2", "headers": ["h2"]})[
            "status"
        ]
        == "created_sheet"
    )

    # Unknown tool
    with pytest.raises(ValueError, match="Unknown tool"):
        srv.handle_tool_call("unknown", {"file_path": "cs.xlsx"})

    # handle_request & run & _parse_cli_args & __main__
    assert (await srv.handle_request({"id": 1, "method": "initialize"}))["result"]["serverInfo"][
        "name"
    ] == "excel-tabular-server"  # type: ignore[index]
    assert await srv.handle_request({"method": "notifications/initialized"}) is None
    assert (await srv.handle_request({"id": 2, "method": "ping"}))["result"] == {}  # type: ignore[index]
    assert len((await srv.handle_request({"id": 3, "method": "tools/list"}))["result"]["tools"]) == 4  # type: ignore[index]
    assert (await srv.handle_request({"id": 4, "method": "tools/call", "params": {"name": 1}}))["error"][
        "code"
    ] == -32602  # type: ignore[index]
    ok_call = await srv.handle_request(
        {
            "id": 5,
            "method": "tools/call",
            "params": {"name": "excel_list_sheets", "arguments": {"file_path": "cs.xlsx"}},
        }
    )
    assert "S1" in ok_call["result"]["content"][0]["text"]  # type: ignore[index]
    err_call = await srv.handle_request(
        {"id": 6, "method": "tools/call", "params": {"name": "unknown", "arguments": {"file_path": "cs.xlsx"}}}
    )
    assert err_call["result"]["isError"] is True  # type: ignore[index]
    assert (await srv.handle_request({"id": 7, "method": "bad"}))["error"]["code"] == mcp_proto.METHOD_NOT_FOUND  # type: ignore[index]

    ran_stdio: list[bool] = []
    monkeypatch.setattr(excel_srv, "run_stdio_jsonrpc", lambda _h: asyncio.sleep(0, result=ran_stdio.append(True)))
    await srv.run()
    assert ran_stdio == [True]

    ns = excel_srv._parse_cli_args(["--read-only"])
    assert ns.read_only is True
    import sys as _sys

    monkeypatch.setattr(_sys, "argv", ["excel_server.py", "--read-only"])
    ran_main = _patch_asyncio_run_noop(monkeypatch)
    runpy.run_path(excel_srv.__file__, run_name="__main__")
    assert ran_main == [True]


# ---------------------------------------------------------------------------
# google_sheets_server.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_google_sheets_server_full_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_repo_root", lambda: tmp_path)
    monkeypatch.setattr(gs_srv, "get_repo_root", lambda: tmp_path)

    # Relative path resolved under repo_root + missing creds raises FileNotFoundError
    srv_rel = gs_srv.GoogleSheetsMcpServer(creds_path="config/missing.json")
    assert Path(srv_rel.creds_path) == tmp_path / "config" / "missing.json"
    with pytest.raises(FileNotFoundError):
        srv_rel._get_credentials()

    creds_file = tmp_path / "creds.json"
    creds_file.write_text("{}", encoding="utf-8")
    srv = gs_srv.GoogleSheetsMcpServer(creds_path=str(creds_file))

    class _FakeCreds:
        def __init__(self) -> None:
            self.expired = False
            self.token = "tok123"

        def refresh(self, _req: Any) -> None:
            return None

    fake_creds = _FakeCreds()
    monkeypatch.setattr(gs_srv.Credentials, "from_service_account_file", lambda *_a, **_kw: fake_creds)

    class _FakeWs:
        title = "Sheet1"

        def get_all_records(self) -> list[dict[str, Any]]:
            return [{"a": 1}, {"a": 2}]

        def row_values(self, _r: int) -> list[str]:
            return ["a", "b"]

        def append_row(self, *_a: Any, **_kw: Any) -> None:
            return None

    class _FakeSh:
        id = "sh_123"
        title = "MySheet"
        sheet1 = _FakeWs()

        def worksheet(self, _name: str) -> _FakeWs:
            return self.sheet1

        def add_worksheet(self, title: str, rows: int = 100, cols: int = 20) -> _FakeWs:
            return self.sheet1

    class _FakeGc:
        def open_by_key(self, key: str) -> _FakeSh:
            if key == "fallback_id":
                raise RuntimeError("not key")
            return _FakeSh()

        def open(self, _title: str) -> _FakeSh:
            return _FakeSh()

    fake_gc = _FakeGc()
    monkeypatch.setattr(gs_srv.gspread, "authorize", lambda _c: fake_gc)

    # Cached credentials branch (expired=False) + _open_spreadsheet branches
    assert srv._get_credentials() is fake_creds
    assert srv._get_credentials() is fake_creds
    with pytest.raises(ValueError, match="Missing"):
        srv._open_spreadsheet(fake_gc, "")  # type: ignore[arg-type]
    assert srv._open_spreadsheet(fake_gc, "a" * 35).id == "sh_123"  # type: ignore[arg-type]
    assert srv._open_spreadsheet(fake_gc, "fallback_id").id == "sh_123"  # type: ignore[arg-type]
    assert srv._open_spreadsheet(fake_gc, "My Sheet Title!").id == "sh_123"  # type: ignore[arg-type]

    # HTTP mocking for requests.get / requests.post
    class _HttpResp:
        def __init__(self, status_code: int, data: Any = None) -> None:
            self.status_code = status_code
            self._data = data or {}

        def json(self) -> Any:
            return self._data

    # 1. gsheets_list_files error & ok
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(500))
    with pytest.raises(RuntimeError, match="Drive API error"):
        srv.handle_tool_call("gsheets_list_files", {"folder_id": "folder_1"})
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(200, {"files": [{"id": "f1"}]}))
    assert srv.handle_tool_call("gsheets_list_files", {"folder_id": "folder_1"})["count"] == 1

    # 2. gsheets_read_sheet missing arg & ok
    with pytest.raises(ValueError, match="Missing"):
        srv.handle_tool_call("gsheets_read_sheet", {})
    assert (
        srv.handle_tool_call(
            "gsheets_read_sheet", {"spreadsheet_id_or_name": "sh1", "worksheet_name": "Sheet1", "max_rows": 1}
        )["total_rows"]
        == 2
    )

    # 3. gsheets_append_row missing, dict with existing headers, dict with empty headers, list, invalid
    with pytest.raises(ValueError, match="Missing"):
        srv.handle_tool_call("gsheets_append_row", {})
    assert (
        srv.handle_tool_call("gsheets_append_row", {"spreadsheet_id_or_name": "sh1", "row_data": {"a": "=1"}})["status"]
        == "appended"
    )
    monkeypatch.setattr(_FakeWs, "row_values", lambda self, _r: [])
    assert (
        srv.handle_tool_call("gsheets_append_row", {"spreadsheet_id_or_name": "sh1", "row_data": {"a": 1}})["status"]
        == "initialized_and_appended"
    )
    assert (
        srv.handle_tool_call("gsheets_append_row", {"spreadsheet_id_or_name": "sh1", "row_data": ["=cmd", "x"]})[
            "status"
        ]
        == "appended"
    )
    with pytest.raises(ValueError, match="dict or list"):
        srv.handle_tool_call("gsheets_append_row", {"spreadsheet_id_or_name": "sh1", "row_data": "bad"})

    # 4. gsheets_create_worksheet missing, with headers, without headers
    with pytest.raises(ValueError, match="Missing"):
        srv.handle_tool_call("gsheets_create_worksheet", {"spreadsheet_id_or_name": "sh1"})
    assert (
        srv.handle_tool_call(
            "gsheets_create_worksheet", {"spreadsheet_id_or_name": "sh1", "title": "T1", "headers": ["h"]}
        )["status"]
        == "worksheet_created"
    )
    assert (
        srv.handle_tool_call("gsheets_create_worksheet", {"spreadsheet_id_or_name": "sh1", "title": "T2"})["status"]
        == "worksheet_created"
    )

    # 5. gdocs_read_doc error & ok (with paragraph and non-paragraph elements)
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(403))
    with pytest.raises(RuntimeError, match="Docs API error"):
        srv.handle_tool_call("gdocs_read_doc", {"document_id": "doc_1"})
    doc_payload = {
        "title": "Doc1",
        "body": {
            "content": [
                {"sectionBreak": {}},
                {"paragraph": {"elements": [{"other": {}}, {"textRun": {"content": "Hello"}}]}},
            ]
        },
    }
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(200, doc_payload))
    assert srv.handle_tool_call("gdocs_read_doc", {"document_id": "doc_1"})["content"] == "Hello"

    # 6. gdocs_append_text missing text, get error, post error, ok (endIndex <= 1 clamp & normal)
    with pytest.raises(ValueError, match="Missing 'text'"):
        srv.handle_tool_call("gdocs_append_text", {"document_id": "doc_1"})
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(404))
    with pytest.raises(RuntimeError, match="Docs API error"):
        srv.handle_tool_call("gdocs_append_text", {"document_id": "doc_1", "text": "hi"})
    monkeypatch.setattr(
        gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(200, {"body": {"content": [{"endIndex": 1}]}})
    )
    monkeypatch.setattr(gs_srv.requests, "post", lambda *_a, **_kw: _HttpResp(500))
    with pytest.raises(RuntimeError, match="Docs API insert error"):
        srv.handle_tool_call("gdocs_append_text", {"document_id": "doc_1", "text": "hi"})
    monkeypatch.setattr(gs_srv.requests, "post", lambda *_a, **_kw: _HttpResp(200))
    assert srv.handle_tool_call("gdocs_append_text", {"document_id": "doc_1", "text": "hi"})["status"] == "appended"
    monkeypatch.setattr(
        gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(200, {"body": {"content": [{"endIndex": 5}]}})
    )
    assert srv.handle_tool_call("gdocs_append_text", {"document_id": "doc_1", "text": "hi"})["status"] == "appended"

    # 7. gslides_read_presentation error & ok
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(500))
    with pytest.raises(RuntimeError, match="Slides API error"):
        srv.handle_tool_call("gslides_read_presentation", {"presentation_id": "p_1"})
    slides_payload = {
        "title": "Deck",
        "slides": [
            {
                "objectId": "s1",
                "pageElements": [
                    {
                        "shape": {
                            "text": {
                                "textElements": [{"textRun": {"content": "  "}}, {"textRun": {"content": "Slide 1"}}]
                            }
                        }
                    }
                ],
            }
        ],
    }
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(200, slides_payload))
    assert srv.handle_tool_call("gslides_read_presentation", {"presentation_id": "p_1"})["slides"][0]["texts"] == [
        "Slide 1"
    ]

    # 8. gslides_append_slide create error, get error, insert error, ok (with & without matching placeholders)
    monkeypatch.setattr(gs_srv.requests, "post", lambda *_a, **_kw: _HttpResp(500))
    with pytest.raises(RuntimeError, match="Slides create error"):
        srv.handle_tool_call("gslides_append_slide", {"presentation_id": "p_1", "title": "T", "body_text": "B"})

    monkeypatch.setattr(gs_srv.requests, "post", lambda *_a, **_kw: _HttpResp(200))
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: _HttpResp(500))
    with pytest.raises(RuntimeError, match="Slides read error"):
        srv.handle_tool_call("gslides_append_slide", {"presentation_id": "p_1", "title": "T", "body_text": "B"})

    monkeypatch.setattr(gs_srv.uuid, "uuid4", lambda: types.SimpleNamespace(hex="abcdef1234567890"))
    slide_get_ok = _HttpResp(
        200,
        {
            "slides": [
                {"objectId": "other_slide", "pageElements": []},
                {
                    "objectId": "slide_abcdef123456",
                    "pageElements": [
                        {"objectId": "t_id", "shape": {"placeholder": {"type": "TITLE"}}},
                        {"objectId": "b_id", "shape": {"placeholder": {"type": "BODY"}}},
                        {"objectId": "x_id", "shape": {"placeholder": {"type": "OTHER"}}},
                    ],
                },
            ]
        },
    )
    monkeypatch.setattr(gs_srv.requests, "get", lambda *_a, **_kw: slide_get_ok)
    post_seq = iter([_HttpResp(200), _HttpResp(500)])
    monkeypatch.setattr(gs_srv.requests, "post", lambda *_a, **_kw: next(post_seq))
    with pytest.raises(RuntimeError, match="Slides insert error"):
        srv.handle_tool_call("gslides_append_slide", {"presentation_id": "p_1", "title": "T", "body_text": "B"})

    monkeypatch.setattr(gs_srv.requests, "post", lambda *_a, **_kw: _HttpResp(200))
    assert (
        srv.handle_tool_call("gslides_append_slide", {"presentation_id": "p_1", "title": "T", "body_text": "B"})[
            "status"
        ]
        == "slide_created"
    )
    assert (
        srv.handle_tool_call("gslides_append_slide", {"presentation_id": "p_1", "title": "", "body_text": ""})["status"]
        == "slide_created"
    )

    # Unknown tool
    with pytest.raises(ValueError, match="Unknown tool"):
        srv.handle_tool_call("unknown", {})

    # handle_request & run & __main__
    assert (await srv.handle_request({"id": 1, "method": "initialize"}))["result"]["serverInfo"][
        "name"
    ] == "google-sheets-server"  # type: ignore[index]
    assert await srv.handle_request({"method": "notifications/initialized"}) is None
    assert (await srv.handle_request({"id": 2, "method": "ping"}))["result"] == {}  # type: ignore[index]
    assert len((await srv.handle_request({"id": 3, "method": "tools/list"}))["result"]["tools"]) == 8  # type: ignore[index]
    assert (await srv.handle_request({"id": 4, "method": "tools/call", "params": {"name": 1}}))["error"][
        "code"
    ] == -32602  # type: ignore[index]
    ok_call = await srv.handle_request(
        {"id": 5, "method": "tools/call", "params": {"name": "gsheets_list_files", "arguments": {"folder_id": "f1"}}}
    )
    assert "folder_1" in ok_call["result"]["content"][0]["text"] or "f1" in ok_call["result"]["content"][0]["text"]  # type: ignore[index]
    err_call = await srv.handle_request(
        {"id": 6, "method": "tools/call", "params": {"name": "unknown", "arguments": {}}}
    )
    assert err_call["result"]["isError"] is True  # type: ignore[index]
    assert (await srv.handle_request({"id": 7, "method": "bad"}))["error"]["code"] == mcp_proto.METHOD_NOT_FOUND  # type: ignore[index]

    ran_stdio: list[bool] = []
    monkeypatch.setattr(gs_srv, "run_stdio_jsonrpc", lambda _h: asyncio.sleep(0, result=ran_stdio.append(True)))
    await srv.run()
    assert ran_stdio == [True]

    ran_main = _patch_asyncio_run_noop(monkeypatch)
    runpy.run_path(gs_srv.__file__, run_name="__main__")
    assert ran_main == [True]


# ---------------------------------------------------------------------------
# filesystem_server.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_filesystem_server_full_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srv_ro = fs_srv.FilesystemMcpServer(root_dir=tmp_path, read_only=True)
    assert all(t["name"] != "fs_write_file" for t in srv_ro.get_tool_definitions())

    srv = fs_srv.FilesystemMcpServer(root_dir=tmp_path, read_only=False)
    assert any(t["name"] == "fs_write_file" for t in srv.get_tool_definitions())

    # _resolve_path security guards
    with pytest.raises(PermissionError):
        srv._resolve_path("")
    with pytest.raises(PermissionError):
        srv._resolve_path(str((tmp_path.parent / "outside.txt").resolve()))
    with pytest.raises(PermissionError):
        srv._resolve_path("my_secret.txt")
    with pytest.raises(PermissionError):
        srv._resolve_path("cert.pem")
    with pytest.raises(PermissionError):
        srv._resolve_path(".git/config")
    with pytest.raises(PermissionError):
        srv._resolve_path("src/core/security/guard.py")

    # Playbooks structure + fs_list_playbooks + fs_read_playbook
    skills_tr = tmp_path / "skills" / "trading"
    (skills_tr / "macro").mkdir(parents=True)
    (skills_tr / "macro" / "SKILL.md").write_text("# Macro", encoding="utf-8")
    (skills_tr / "SKILL.md").write_text("# Root Skill", encoding="utf-8")
    (skills_tr / "notes.md").write_text("# Notes", encoding="utf-8")
    (skills_tr / "playbooks" / "fx").mkdir(parents=True)
    (skills_tr / "playbooks" / "fx" / "SKILL.md").write_text("# FX", encoding="utf-8")
    (skills_tr / "playbooks" / "SKILL.md").write_text("# PB Root", encoding="utf-8")
    (skills_tr / "playbooks" / "guide.md").write_text("# Guide", encoding="utf-8")

    pb_list = srv.handle_tool_call("fs_list_playbooks", {})
    assert "macro/SKILL.md" in pb_list["files"] and "notes.md" in pb_list["files"]
    assert "playbooks/fx/SKILL.md" in pb_list["files"] and "playbooks/guide.md" in pb_list["files"]

    with pytest.raises(PermissionError):
        srv.handle_tool_call("fs_read_playbook", {"filename": "../bad.md"})
    with pytest.raises(FileNotFoundError):
        srv.handle_tool_call("fs_read_playbook", {"filename": "missing.md"})
    assert srv.handle_tool_call("fs_read_playbook", {"filename": "notes.md"})["filename"] == "notes.md"
    assert srv.handle_tool_call("fs_read_playbook", {"filename": "macro.md"})["filename"] == "SKILL.md"

    monkeypatch.setattr(fs_srv, "_MAX_READ_FILE_BYTES", 2)
    with pytest.raises(ValueError, match="Playbook exceeds"):
        srv.handle_tool_call("fs_read_playbook", {"filename": "notes.md"})
    monkeypatch.setattr(fs_srv, "_MAX_READ_FILE_BYTES", 5 * 1024 * 1024)

    # fs_write_file & fs_read_file
    with pytest.raises(PermissionError):
        srv_ro.handle_tool_call("fs_write_file", {"path": "a.txt", "content": "hi"})
    with pytest.raises(ValueError, match="'path' is required"):
        srv.handle_tool_call("fs_write_file", {"path": "", "content": "hi"})
    assert srv.handle_tool_call("fs_write_file", {"path": "docs/a.txt", "content": "hello"})["mode"] == "written"
    assert (
        srv.handle_tool_call("fs_write_file", {"path": "docs/a.txt", "content": " world", "append": True})["mode"]
        == "appended"
    )

    with pytest.raises(ValueError, match="'path' is required"):
        srv.handle_tool_call("fs_read_file", {"path": ""})
    with pytest.raises(FileNotFoundError):
        srv.handle_tool_call("fs_read_file", {"path": "docs/missing.txt"})
    with pytest.raises(IsADirectoryError):
        srv.handle_tool_call("fs_read_file", {"path": "docs"})
    r_ok = srv.handle_tool_call("fs_read_file", {"path": "docs/a.txt", "max_chars": 5})
    assert r_ok["truncated"] is True and r_ok["content"] == "hello"

    monkeypatch.setattr(fs_srv, "_MAX_READ_FILE_BYTES", 2)
    with pytest.raises(ValueError, match="exceeds maximum"):
        srv.handle_tool_call("fs_read_file", {"path": "docs/a.txt"})
    monkeypatch.setattr(fs_srv, "_MAX_READ_FILE_BYTES", 5 * 1024 * 1024)

    # fs_list_directory & _iter_safe_children (non-recursive, recursive, pruned dirs, pattern, OSError, max_items, _MAX_WALK_ENTRIES)
    (tmp_path / "docs" / "__pycache__").mkdir()
    (tmp_path / "docs" / "secret.txt").write_text("hidden", encoding="utf-8")
    (tmp_path / "docs" / "sub").mkdir()
    (tmp_path / "docs" / "sub" / "b.md").write_text("target needle", encoding="utf-8")

    with pytest.raises(ValueError, match="'path' is required"):
        srv.handle_tool_call("fs_list_directory", {"path": ""})
    with pytest.raises(FileNotFoundError):
        srv.handle_tool_call("fs_list_directory", {"path": "nope"})
    with pytest.raises(NotADirectoryError):
        srv.handle_tool_call("fs_list_directory", {"path": "docs/a.txt"})

    listed_nr = srv.handle_tool_call("fs_list_directory", {"path": "docs", "recursive": False, "max_items": 1})
    assert listed_nr["count"] == 1
    listed_rec = srv.handle_tool_call("fs_list_directory", {"path": "docs", "recursive": True})
    assert any(it["name"] == "b.md" for it in listed_rec["items"])

    # OSError inside list_directory stat
    orig_stat = Path.stat

    def _stat_err(self: Path, *a: Any, **kw: Any) -> Any:
        if self.name == "a.txt":
            raise OSError("stat err")
        return orig_stat(self, *a, **kw)

    monkeypatch.setattr(Path, "stat", _stat_err)
    listed_err = srv.handle_tool_call("fs_list_directory", {"path": "docs", "recursive": False})
    assert listed_err["count"] >= 1
    monkeypatch.setattr(Path, "stat", orig_stat)

    # _MAX_WALK_ENTRIES cap
    monkeypatch.setattr(fs_srv, "_MAX_WALK_ENTRIES", 1)
    assert len(srv._iter_safe_children(tmp_path / "docs", recursive=False, pattern="*.md")) <= 1
    assert len(srv._iter_safe_children(tmp_path / "docs", recursive=True, pattern="*.md")) <= 1
    monkeypatch.setattr(fs_srv, "_MAX_WALK_ENTRIES", 10_000)

    # fs_search_files
    with pytest.raises(ValueError, match="'directory' is required"):
        srv.handle_tool_call("fs_search_files", {"directory": ""})
    with pytest.raises(NotADirectoryError):
        srv.handle_tool_call("fs_search_files", {"directory": "docs/a.txt"})

    srch = srv.handle_tool_call(
        "fs_search_files", {"directory": "docs", "pattern": "*.md", "containing_text": "needle", "max_results": 1}
    )
    assert srch["match_count"] == 1
    srch_miss = srv.handle_tool_call(
        "fs_search_files", {"directory": "docs", "pattern": "*.md", "containing_text": "absent_token"}
    )
    assert srch_miss["match_count"] == 0

    # OSError & size cap inside fs_search_files
    monkeypatch.setattr(fs_srv, "_MAX_READ_FILE_BYTES", 2)
    assert (
        srv.handle_tool_call("fs_search_files", {"directory": "docs", "containing_text": "needle"})["match_count"] == 0
    )
    monkeypatch.setattr(fs_srv, "_MAX_READ_FILE_BYTES", 5 * 1024 * 1024)

    monkeypatch.setattr(Path, "stat", _stat_err)
    assert srv.handle_tool_call("fs_search_files", {"directory": "docs", "pattern": "*.txt"})["match_count"] == 0
    monkeypatch.setattr(Path, "stat", orig_stat)

    orig_read_text = Path.read_text

    def _read_err(self: Path, *a: Any, **kw: Any) -> str:
        if self.name == "b.md":
            raise OSError("unreadable")
        return orig_read_text(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", _read_err)
    assert (
        srv.handle_tool_call("fs_search_files", {"directory": "docs", "pattern": "*.md", "containing_text": "x"})[
            "match_count"
        ]
        == 0
    )
    monkeypatch.setattr(Path, "read_text", orig_read_text)

    srch_all = srv.handle_tool_call("fs_search_files", {"directory": "docs", "pattern": "*", "max_results": 10})
    assert srch_all["match_count"] >= 2

    # fs_list_playbooks without playbooks subdir
    import shutil as _shutil

    _shutil.rmtree(skills_tr / "playbooks")
    assert "notes.md" in srv.handle_tool_call("fs_list_playbooks", {})["files"]

    # Unknown tool
    with pytest.raises(ValueError, match="Unknown tool"):
        srv.handle_tool_call("unknown", {})

    # handle_request & run & _parse_cli_args & __main__
    assert (await srv.handle_request({"id": 1, "method": "initialize"}))["result"]["serverInfo"][
        "name"
    ] == "workspace-filesystem-server"  # type: ignore[index]
    assert await srv.handle_request({"method": "notifications/initialized"}) is None
    assert (await srv.handle_request({"id": 2, "method": "ping"}))["result"] == {}  # type: ignore[index]
    assert len((await srv.handle_request({"id": 3, "method": "tools/list"}))["result"]["tools"]) == 6  # type: ignore[index]
    assert (await srv.handle_request({"id": 4, "method": "tools/call", "params": {"name": 1}}))["error"][
        "code"
    ] == -32602  # type: ignore[index]
    ok_call = await srv.handle_request(
        {"id": 5, "method": "tools/call", "params": {"name": "fs_list_playbooks", "arguments": {}}}
    )
    assert "files" in ok_call["result"]["content"][0]["text"]  # type: ignore[index]
    err_call = await srv.handle_request(
        {"id": 6, "method": "tools/call", "params": {"name": "unknown", "arguments": {}}}
    )
    assert err_call["result"]["isError"] is True  # type: ignore[index]
    assert (await srv.handle_request({"id": 7, "method": "bad"}))["error"]["code"] == mcp_proto.METHOD_NOT_FOUND  # type: ignore[index]

    ran_stdio: list[bool] = []
    monkeypatch.setattr(fs_srv, "run_stdio_jsonrpc", lambda _h: asyncio.sleep(0, result=ran_stdio.append(True)))
    await srv.run()
    assert ran_stdio == [True]

    ns = fs_srv._parse_cli_args(["--read-only", "--root", str(tmp_path)])
    assert ns.read_only is True and ns.root == str(tmp_path)
    import sys as _sys

    monkeypatch.setattr(_sys, "argv", ["filesystem_server.py", "--read-only", "--root", str(tmp_path)])
    ran_main = _patch_asyncio_run_noop(monkeypatch)
    runpy.run_path(fs_srv.__file__, run_name="__main__")
    assert ran_main == [True]
