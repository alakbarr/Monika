# ==============================================================================
# File: infrastructure/mcp/servers/excel_server.py
# Description: Built-in Excel and CSV Tabular MCP Server
# Provides safe inspection, querying, reading, and appending to spreadsheet files.
# ==============================================================================

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

try:
    import openpyxl
except ImportError:
    openpyxl = None

from monika.core.paths import get_repo_root
from monika.core.security.nt_guard import is_dangerous_nt_namespace
from monika.core.security.terminal_guard import PROTECTED_TARGETS, is_secret_credential_file
from monika.infrastructure.mcp.protocol import (
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    make_error_response,
    make_result_response,
    run_stdio_jsonrpc,
)

_ALLOWED_SPREADSHEET_EXTS = frozenset({".xlsx", ".xls", ".csv"})
_MAX_SPREADSHEET_BYTES = 25 * 1024 * 1024  # 25 MiB
_MAX_START_ROW = 1_000_000
_MAX_ROWS_CAP = 200
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PROTECTED_NAMES = frozenset({p.lower() for p in PROTECTED_TARGETS})


def _require_openpyxl() -> Any:
    """Guard optional openpyxl so lean bundles without [doc] extras still import cleanly."""
    if openpyxl is None:
        raise RuntimeError(
            "Excel workbook support requires optional dependency 'openpyxl'. Install with: pip install openpyxl"
        )
    return openpyxl


def _escape_formula(val: Any) -> Any:
    """Neutralize CSV/Excel formula injection payloads by prefixing leading formula characters."""
    if isinstance(val, str) and val.startswith(_FORMULA_PREFIXES):
        return f"'{val}"
    return val


class ExcelMcpServer:
    """Stdio-based MCP Server for Excel (.xlsx, .xls) and CSV spreadsheet files."""

    def __init__(self, root_dir: Optional[Path] = None, *, read_only: bool = False):
        self.name = "excel-tabular-server"
        self.version = "1.1.0"
        self.root_dir = (root_dir or get_repo_root()).resolve()
        self.read_only = bool(read_only)

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = [
            {
                "name": "excel_list_sheets",
                "description": "List all sheet/tab names in an Excel file (.xlsx, .xls) or verify CSV file.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Workspace path to the .xlsx, .xls, or .csv file.",
                        }
                    },
                    "required": ["file_path"],
                },
            },
            {
                "name": "excel_read_sheet",
                "description": "Read rows from an Excel sheet or CSV file with pagination and column filtering.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {"type": "string", "description": "Path to the spreadsheet file."},
                        "sheet_name": {"type": "string", "description": "Optional sheet name."},
                        "start_row": {"type": "integer", "description": "1-based row offset (1..1000000, default: 1)."},
                        "max_rows": {"type": "integer", "description": "Maximum rows to return (1..200, default: 50)."},
                        "columns": {"type": "array", "items": {"type": "string"}, "description": "Columns to select."},
                    },
                    "required": ["file_path"],
                },
            },
        ]
        if not self.read_only:
            tools.extend(
                [
                    {
                        "name": "excel_append_row",
                        "description": "Append a sanitized row of data to an existing Excel sheet or CSV file.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "file_path": {"type": "string", "description": "Path to the spreadsheet file."},
                                "sheet_name": {"type": "string", "description": "Sheet name for Excel."},
                                "row_data": {"type": "object", "description": "Key-value dict of columns to values."},
                            },
                            "required": ["file_path", "row_data"],
                        },
                    },
                    {
                        "name": "excel_create_sheet",
                        "description": "Create a new Excel file or add a new sheet with specified header columns.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "file_path": {"type": "string", "description": "Path to the .xlsx file."},
                                "sheet_name": {"type": "string", "description": "Name for the new sheet."},
                                "headers": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "Column names.",
                                },
                            },
                            "required": ["file_path", "sheet_name", "headers"],
                        },
                    },
                ]
            )
        return tools

    def _resolve_path(self, file_path: str) -> Path:
        cleaned = (file_path or "").strip()
        if not cleaned or is_dangerous_nt_namespace(cleaned):
            raise PermissionError("Access denied: invalid or unsafe spreadsheet path.")
        candidate = Path(cleaned)
        if not candidate.is_absolute():
            p = (self.root_dir / candidate).resolve()
        else:
            p = candidate.resolve()
        if not p.is_relative_to(self.root_dir):
            raise PermissionError("Access denied: spreadsheet path resolves outside workspace root.")

        name_lower = p.name.lower()
        if is_secret_credential_file(name_lower) or name_lower in _PROTECTED_NAMES:
            raise PermissionError(f"Access denied: target '{p.name}' is protected.")
        if p.suffix.lower() not in _ALLOWED_SPREADSHEET_EXTS:
            raise PermissionError(f"Access denied: extension '{p.suffix}' not in {sorted(_ALLOWED_SPREADSHEET_EXTS)}.")
        return p

    def _assert_file_size(self, path: Path) -> None:
        if path.stat().st_size > _MAX_SPREADSHEET_BYTES:
            raise ValueError(f"Spreadsheet exceeds maximum allowed size ({_MAX_SPREADSHEET_BYTES} bytes).")

    def handle_tool_call(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        raw_path = str(arguments.get("file_path", "") or "").strip()
        if not raw_path:
            raise ValueError("'file_path' is required")
        path = self._resolve_path(raw_path)

        if tool_name == "excel_list_sheets":
            if not path.exists():
                raise FileNotFoundError(f"File not found: {path.name}")
            self._assert_file_size(path)
            if path.suffix.lower() == ".csv":
                return {"file_type": "csv", "sheets": ["default"], "path": str(path.relative_to(self.root_dir))}
            openpyxl = _require_openpyxl()
            wb = openpyxl.load_workbook(path, read_only=True)
            try:
                sheets = list(wb.sheetnames)
            finally:
                wb.close()
            return {"file_type": "excel", "sheets": sheets, "path": str(path.relative_to(self.root_dir))}

        elif tool_name == "excel_read_sheet":
            if not path.exists():
                raise FileNotFoundError(f"File not found: {path.name}")
            self._assert_file_size(path)

            sheet_name = arguments.get("sheet_name")
            start_row = max(1, min(int(arguments.get("start_row", 1)), _MAX_START_ROW))
            max_rows = max(1, min(int(arguments.get("max_rows", 50)), _MAX_ROWS_CAP))
            columns = arguments.get("columns")

            # O(1) memory skiprows callable (row 0 is header; rows 1..start_row-1 skipped)
            skip_fn = (lambda idx: 0 < idx < start_row) if start_row > 1 else None

            if path.suffix.lower() == ".csv":
                df = pd.read_csv(path, skiprows=skip_fn, nrows=max_rows)
            else:
                target_sheet = sheet_name if sheet_name else 0
                df = pd.read_excel(path, sheet_name=target_sheet, skiprows=skip_fn, nrows=max_rows)

            if columns and isinstance(columns, list):
                valid_cols = [c for c in columns if c in df.columns]
                if valid_cols:
                    df = df[valid_cols]

            clean_df = df.where(pd.notnull(df), None)
            records = clean_df.to_dict(orient="records") if isinstance(clean_df, pd.DataFrame) else []

            return {
                "file_path": str(path.relative_to(self.root_dir)),
                "sheet": sheet_name or "Sheet1",
                "row_count": len(records),
                "columns": list(df.columns),
                "data": records,
            }

        elif tool_name == "excel_append_row":
            if self.read_only:
                raise PermissionError("Excel MCP server is running in --read-only mode.")
            row_data = arguments.get("row_data", {})
            if not isinstance(row_data, dict):
                raise ValueError("'row_data' must be a JSON dictionary mapping column names to values")

            sanitized_row = {str(k): _escape_formula(v) for k, v in row_data.items()}
            sheet_name = str(arguments.get("sheet_name") or "Sheet1")

            if path.suffix.lower() == ".csv":
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists():
                    df = pd.DataFrame([sanitized_row])
                    df.to_csv(path, index=False)
                else:
                    self._assert_file_size(path)
                    existing_cols = pd.read_csv(path, nrows=0).columns.tolist()
                    if existing_cols:
                        aligned = {col: sanitized_row.get(col, "") for col in existing_cols}
                        df = pd.DataFrame([aligned], columns=existing_cols)
                        df.to_csv(path, mode="a", header=False, index=False)
                    else:
                        df = pd.DataFrame([sanitized_row])
                        df.to_csv(path, index=False)
                return {
                    "status": "success",
                    "file_path": str(path.relative_to(self.root_dir)),
                    "appended": sanitized_row,
                }

            path.parent.mkdir(parents=True, exist_ok=True)
            openpyxl = _require_openpyxl()
            if not path.exists():
                wb = openpyxl.Workbook()
                try:
                    ws = wb.active
                    if ws is None:
                        ws = wb.create_sheet(title=sheet_name)
                    else:
                        ws.title = sheet_name
                    headers = [_escape_formula(h) for h in sanitized_row.keys()]
                    ws.append(headers)
                    ws.append([sanitized_row.get(k) for k in sanitized_row.keys()])
                    wb.save(path)
                finally:
                    wb.close()
                return {
                    "status": "created_and_appended",
                    "file_path": str(path.relative_to(self.root_dir)),
                    "sheet": sheet_name,
                    "appended": sanitized_row,
                }

            self._assert_file_size(path)
            wb = openpyxl.load_workbook(path)
            try:
                if sheet_name not in wb.sheetnames:
                    ws = wb.create_sheet(title=sheet_name)
                    headers = [_escape_formula(h) for h in sanitized_row.keys()]
                    ws.append(headers)
                    ws.append([sanitized_row.get(k) for k in sanitized_row.keys()])
                else:
                    ws = wb[sheet_name]
                    header_row = [cell.value for cell in ws[1]]
                    if not any(header_row):
                        headers = [_escape_formula(h) for h in sanitized_row.keys()]
                        ws.append(headers)
                        header_row = list(sanitized_row.keys())
                    row_values = [sanitized_row.get(str(h), "") for h in header_row]
                    ws.append(row_values)
                wb.save(path)
            finally:
                wb.close()
            return {
                "status": "appended",
                "file_path": str(path.relative_to(self.root_dir)),
                "sheet": sheet_name,
                "appended": sanitized_row,
            }

        elif tool_name == "excel_create_sheet":
            if self.read_only:
                raise PermissionError("Excel MCP server is running in --read-only mode.")
            if path.suffix.lower() == ".csv":
                raise ValueError("excel_create_sheet requires an Excel (.xlsx/.xls) path.")
            sheet_name = str(arguments.get("sheet_name", "Sheet1") or "Sheet1").strip()
            headers = arguments.get("headers", [])
            if not isinstance(headers, list):
                raise ValueError("'headers' must be a list of strings")
            escaped_headers = [_escape_formula(str(h)) for h in headers]

            path.parent.mkdir(parents=True, exist_ok=True)
            openpyxl = _require_openpyxl()
            if not path.exists():
                wb = openpyxl.Workbook()
                try:
                    ws = wb.active
                    if ws is None:
                        ws = wb.create_sheet(title=sheet_name)
                    else:
                        ws.title = sheet_name
                    ws.append(escaped_headers)
                    wb.save(path)
                finally:
                    wb.close()
                return {
                    "status": "created_workbook",
                    "file_path": str(path.relative_to(self.root_dir)),
                    "sheet": sheet_name,
                    "headers": escaped_headers,
                }

            self._assert_file_size(path)
            wb = openpyxl.load_workbook(path)
            try:
                if sheet_name in wb.sheetnames:
                    return {
                        "status": "exists",
                        "file_path": str(path.relative_to(self.root_dir)),
                        "sheet": sheet_name,
                        "message": "Sheet already exists",
                    }
                ws = wb.create_sheet(title=sheet_name)
                ws.append(escaped_headers)
                wb.save(path)
            finally:
                wb.close()
            return {
                "status": "created_sheet",
                "file_path": str(path.relative_to(self.root_dir)),
                "sheet": sheet_name,
                "headers": escaped_headers,
            }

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
    parser = argparse.ArgumentParser(description="Monika Excel/CSV MCP Server")
    parser.add_argument("--read-only", action="store_true", help="Disable all spreadsheet mutations.")
    return parser.parse_args(argv)


if __name__ == "__main__":
    cli_args = _parse_cli_args()
    server = ExcelMcpServer(read_only=bool(cli_args.read_only))
    asyncio.run(server.run())
