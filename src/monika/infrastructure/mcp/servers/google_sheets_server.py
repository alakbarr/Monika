# ==============================================================================
# File: infrastructure/mcp/servers/google_sheets_server.py
# Description: Built-in Google Sheets and Google Docs MCP Server
# Provides hardened access to Google Spreadsheets, Docs, and Slides via Service Account.
# ==============================================================================

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any, Dict, List, Optional
import uuid

import gspread
from gspread.utils import ValueInputOption
from google.auth.transport.requests import Request
from google.oauth2.service_account import Credentials
import requests

from monika.core.paths import get_repo_root
from monika.infrastructure.mcp.protocol import (
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    make_error_response,
    make_result_response,
    run_stdio_jsonrpc,
)

_GOOGLE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_REQUEST_TIMEOUT_SEC = 15.0
_MAX_ROWS_CAP = 1000
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _validate_google_id(raw_id: Any, field_name: str) -> str:
    cleaned = str(raw_id or "").strip()
    if not cleaned or not _GOOGLE_ID_PATTERN.fullmatch(cleaned):
        raise ValueError(f"Invalid Google API identifier for '{field_name}'.")
    return cleaned


def _escape_formula(val: Any) -> Any:
    if isinstance(val, str) and val.startswith(_FORMULA_PREFIXES):
        return f"'{val}"
    return val


class GoogleSheetsMcpServer:
    """Stdio-based MCP Server for Google Sheets, Docs, and Slides."""

    def __init__(self, creds_path: Optional[str] = None):
        self.name = "google-sheets-server"
        self.version = "1.1.0"

        self.creds_path = (
            creds_path or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or "config/google_credentials.json"
        )
        if not os.path.isabs(self.creds_path):
            self.creds_path = str(get_repo_root() / self.creds_path)

        self.default_folder_id = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "")
        self.user_email = os.environ.get("GOOGLE_USER_EMAIL", "")
        self.scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
            "https://www.googleapis.com/auth/documents",
            "https://www.googleapis.com/auth/presentations",
        ]
        self._gc: Optional[gspread.Client] = None
        self._creds: Optional[Credentials] = None

    def _get_credentials(self) -> Credentials:
        if not os.path.exists(self.creds_path):
            raise FileNotFoundError(f"Google credentials file not found: {self.creds_path}")
        if self._creds is None or (hasattr(self._creds, "expired") and self._creds.expired):
            self._creds = Credentials.from_service_account_file(self.creds_path, scopes=self.scopes)
        return self._creds

    def _get_gspread_client(self) -> gspread.Client:
        if self._gc is None:
            creds = self._get_credentials()
            self._gc = gspread.authorize(creds)
        return self._gc

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "gsheets_list_files",
                "description": "List files (Google Sheets and Google Docs) inside a Google Drive folder.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "folder_id": {
                            "type": "string",
                            "description": "Google Drive Folder ID (alphanumeric/underscore/hyphen).",
                        }
                    },
                },
            },
            {
                "name": "gsheets_read_sheet",
                "description": "Read rows from a Google Sheet worksheet as structured JSON records.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "spreadsheet_id_or_name": {
                            "type": "string",
                            "description": "Google Spreadsheet ID or exact title name.",
                        },
                        "worksheet_name": {"type": "string", "description": "Worksheet tab name."},
                        "max_rows": {"type": "integer", "description": "Max rows (1..1000, default: 100)."},
                    },
                    "required": ["spreadsheet_id_or_name"],
                },
            },
            {
                "name": "gsheets_append_row",
                "description": "Append a sanitized data row (RAW mode) to a Google Sheet.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "spreadsheet_id_or_name": {
                            "type": "string",
                            "description": "Google Spreadsheet ID or exact title name.",
                        },
                        "row_data": {"type": "object", "description": "Row key-value dictionary."},
                        "worksheet_name": {"type": "string", "description": "Worksheet tab name."},
                    },
                    "required": ["spreadsheet_id_or_name", "row_data"],
                },
            },
            {
                "name": "gsheets_create_worksheet",
                "description": "Create a new tab / worksheet in an existing Google Spreadsheet.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "spreadsheet_id_or_name": {
                            "type": "string",
                            "description": "Google Spreadsheet ID or exact title name.",
                        },
                        "title": {"type": "string", "description": "Name for the new worksheet tab."},
                        "headers": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional header strings.",
                        },
                    },
                    "required": ["spreadsheet_id_or_name", "title"],
                },
            },
            {
                "name": "gdocs_read_doc",
                "description": "Read text content from a Google Document.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"document_id": {"type": "string", "description": "Google Document ID."}},
                    "required": ["document_id"],
                },
            },
            {
                "name": "gdocs_append_text",
                "description": "Append text content to an existing Google Document.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "document_id": {"type": "string", "description": "Google Document ID."},
                        "text": {"type": "string", "description": "Text to append to the document."},
                    },
                    "required": ["document_id", "text"],
                },
            },
            {
                "name": "gslides_read_presentation",
                "description": "Read slide texts and structure of a Google Slides presentation.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "presentation_id": {"type": "string", "description": "Google Slides Presentation ID."}
                    },
                    "required": ["presentation_id"],
                },
            },
            {
                "name": "gslides_append_slide",
                "description": "Create a new slide in a Google Slides presentation with a title and body text.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "presentation_id": {"type": "string", "description": "Google Slides Presentation ID."},
                        "title": {"type": "string", "description": "Title of the slide."},
                        "body_text": {"type": "string", "description": "Body text of the slide."},
                    },
                    "required": ["presentation_id", "title", "body_text"],
                },
            },
        ]

    def _open_spreadsheet(self, gc: gspread.Client, identifier: str) -> gspread.Spreadsheet:
        cleaned = str(identifier or "").strip()
        if not cleaned:
            raise ValueError("Missing 'spreadsheet_id_or_name'")
        if len(cleaned) > 30 and _GOOGLE_ID_PATTERN.fullmatch(cleaned):
            return gc.open_by_key(cleaned)
        if _GOOGLE_ID_PATTERN.fullmatch(cleaned):
            try:
                return gc.open_by_key(cleaned)
            except Exception:
                return gc.open(cleaned)
        return gc.open(cleaned)

    def handle_tool_call(self, tool_name: str, args: Dict[str, Any]) -> Any:
        gc = self._get_gspread_client()

        if tool_name == "gsheets_list_files":
            creds = self._get_credentials()
            creds.refresh(Request())
            folder_id = _validate_google_id(args.get("folder_id") or self.default_folder_id, "folder_id")

            url = "https://www.googleapis.com/drive/v3/files"
            params = {
                "q": f"'{folder_id}' in parents and trashed=false",
                "fields": "files(id, name, mimeType, webViewLink, modifiedTime)",
                "pageSize": 50,
            }
            resp = requests.get(
                url,
                headers={"Authorization": f"Bearer {creds.token}"},
                params=params,
                timeout=_REQUEST_TIMEOUT_SEC,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Drive API error HTTP {resp.status_code}")
            files = resp.json().get("files", [])
            return {"folder_id": folder_id, "count": len(files), "files": files}

        elif tool_name == "gsheets_read_sheet":
            s_id = args.get("spreadsheet_id_or_name")
            if not s_id:
                raise ValueError("Missing 'spreadsheet_id_or_name'")
            sh = self._open_spreadsheet(gc, str(s_id))
            w_name = args.get("worksheet_name")
            ws = sh.worksheet(w_name) if w_name else sh.sheet1

            records = ws.get_all_records()
            max_rows = max(1, min(int(args.get("max_rows", 100)), _MAX_ROWS_CAP))
            return {
                "spreadsheet_title": sh.title,
                "spreadsheet_id": sh.id,
                "worksheet": ws.title,
                "total_rows": len(records),
                "records": records[:max_rows],
            }

        elif tool_name == "gsheets_append_row":
            s_id = args.get("spreadsheet_id_or_name")
            row_data = args.get("row_data")
            if not s_id or row_data is None:
                raise ValueError("Missing 'spreadsheet_id_or_name' or 'row_data'")
            sh = self._open_spreadsheet(gc, str(s_id))
            w_name = args.get("worksheet_name")
            ws = sh.worksheet(w_name) if w_name else sh.sheet1

            if isinstance(row_data, dict):
                sanitized_dict = {str(k): _escape_formula(v) for k, v in row_data.items()}
                existing_headers = ws.row_values(1)
                if not existing_headers:
                    headers = [_escape_formula(k) for k in sanitized_dict.keys()]
                    values = list(sanitized_dict.values())
                    ws.append_row(headers, value_input_option=ValueInputOption.raw)
                    ws.append_row(values, value_input_option=ValueInputOption.raw)
                    return {"status": "initialized_and_appended", "headers": headers, "values": values}
                aligned_row = [sanitized_dict.get(h, "") for h in existing_headers]
                ws.append_row(aligned_row, value_input_option=ValueInputOption.raw)
                return {"status": "appended", "row": aligned_row}
            elif isinstance(row_data, list):
                sanitized_list = [_escape_formula(v) for v in row_data]
                ws.append_row(sanitized_list, value_input_option=ValueInputOption.raw)
                return {"status": "appended", "row": sanitized_list}
            else:
                raise ValueError("row_data must be a dict or list")

        elif tool_name == "gsheets_create_worksheet":
            s_id = args.get("spreadsheet_id_or_name")
            title = args.get("title")
            if not s_id or not title:
                raise ValueError("Missing 'spreadsheet_id_or_name' or 'title'")
            sh = self._open_spreadsheet(gc, str(s_id))
            ws = sh.add_worksheet(title=str(title), rows=100, cols=20)
            headers = args.get("headers")
            if headers and isinstance(headers, list):
                ws.append_row([_escape_formula(str(h)) for h in headers], value_input_option=ValueInputOption.raw)
            return {"status": "worksheet_created", "worksheet": str(title), "spreadsheet_id": sh.id}

        elif tool_name == "gdocs_read_doc":
            doc_id = _validate_google_id(args.get("document_id"), "document_id")
            creds = self._get_credentials()
            creds.refresh(Request())
            url = f"https://docs.googleapis.com/v1/documents/{doc_id}"
            resp = requests.get(url, headers={"Authorization": f"Bearer {creds.token}"}, timeout=_REQUEST_TIMEOUT_SEC)
            if resp.status_code != 200:
                raise RuntimeError(f"Docs API error HTTP {resp.status_code}")
            doc_data = resp.json()
            title = doc_data.get("title", "")
            body = doc_data.get("body", {}).get("content", [])
            text_chunks: List[str] = []
            for element in body:
                paragraph = element.get("paragraph")
                if paragraph:
                    for part in paragraph.get("elements", []):
                        text_run = part.get("textRun")
                        if text_run and "content" in text_run:
                            text_chunks.append(text_run["content"])
            return {"document_id": doc_id, "title": title, "content": "".join(text_chunks)}

        elif tool_name == "gdocs_append_text":
            doc_id = _validate_google_id(args.get("document_id"), "document_id")
            text = args.get("text")
            if text is None:
                raise ValueError("Missing 'text'")
            creds = self._get_credentials()
            creds.refresh(Request())

            get_url = f"https://docs.googleapis.com/v1/documents/{doc_id}"
            r_get = requests.get(
                get_url,
                headers={"Authorization": f"Bearer {creds.token}"},
                timeout=_REQUEST_TIMEOUT_SEC,
            )
            if r_get.status_code != 200:
                raise RuntimeError(f"Docs API error HTTP {r_get.status_code}")
            doc = r_get.json()
            body_content = doc.get("body", {}).get("content", [])
            end_index = body_content[-1].get("endIndex", 1) - 1 if body_content else 1
            if end_index < 1:
                end_index = 1

            batch_url = f"https://docs.googleapis.com/v1/documents/{doc_id}:batchUpdate"
            requests_body = {
                "requests": [
                    {
                        "insertText": {
                            "location": {"index": end_index},
                            "text": f"\n{text}\n",
                        }
                    }
                ]
            }
            resp = requests.post(
                batch_url,
                headers={"Authorization": f"Bearer {creds.token}"},
                json=requests_body,
                timeout=_REQUEST_TIMEOUT_SEC,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Docs API insert error HTTP {resp.status_code}")
            return {"status": "appended", "document_id": doc_id}

        elif tool_name == "gslides_read_presentation":
            p_id = _validate_google_id(args.get("presentation_id"), "presentation_id")
            creds = self._get_credentials()
            creds.refresh(Request())
            url = f"https://slides.googleapis.com/v1/presentations/{p_id}"
            resp = requests.get(url, headers={"Authorization": f"Bearer {creds.token}"}, timeout=_REQUEST_TIMEOUT_SEC)
            if resp.status_code != 200:
                raise RuntimeError(f"Slides API error HTTP {resp.status_code}")
            data = resp.json()
            title = data.get("title", "")
            slides = data.get("slides", [])
            slide_summaries = []
            for idx, s in enumerate(slides, start=1):
                texts = []
                for pe in s.get("pageElements", []):
                    shape = pe.get("shape", {})
                    text_data = shape.get("text", {})
                    for te in text_data.get("textElements", []):
                        auto_text = te.get("textRun", {}).get("content", "")
                        if auto_text.strip():
                            texts.append(auto_text.strip())
                slide_summaries.append({"slide_number": idx, "slide_id": s.get("objectId"), "texts": texts})
            return {"presentation_id": p_id, "title": title, "slide_count": len(slides), "slides": slide_summaries}

        elif tool_name == "gslides_append_slide":
            p_id = _validate_google_id(args.get("presentation_id"), "presentation_id")
            s_title = str(args.get("title", "") or "")
            s_body = str(args.get("body_text", "") or "")
            creds = self._get_credentials()
            creds.refresh(Request())

            slide_obj_id = f"slide_{uuid.uuid4().hex[:12]}"
            batch_url = f"https://slides.googleapis.com/v1/presentations/{p_id}:batchUpdate"
            create_req = {
                "requests": [
                    {
                        "createSlide": {
                            "objectId": slide_obj_id,
                            "slideLayoutReference": {"predefinedLayout": "TITLE_AND_BODY"},
                        }
                    }
                ]
            }
            r_c = requests.post(
                batch_url,
                headers={"Authorization": f"Bearer {creds.token}"},
                json=create_req,
                timeout=_REQUEST_TIMEOUT_SEC,
            )
            if r_c.status_code != 200:
                raise RuntimeError(f"Slides create error HTTP {r_c.status_code}")

            get_url = f"https://slides.googleapis.com/v1/presentations/{p_id}"
            r_g = requests.get(
                get_url,
                headers={"Authorization": f"Bearer {creds.token}"},
                timeout=_REQUEST_TIMEOUT_SEC,
            )
            if r_g.status_code != 200:
                raise RuntimeError(f"Slides read error HTTP {r_g.status_code}")

            p_data = r_g.json()
            title_elem_id = None
            body_elem_id = None
            for s in p_data.get("slides", []):
                if s.get("objectId") == slide_obj_id:
                    for pe in s.get("pageElements", []):
                        p_type = pe.get("shape", {}).get("placeholder", {}).get("type")
                        if p_type == "TITLE":
                            title_elem_id = pe.get("objectId")
                        elif p_type == "BODY":
                            body_elem_id = pe.get("objectId")

            insert_requests = []
            if title_elem_id and s_title:
                insert_requests.append({"insertText": {"objectId": title_elem_id, "text": s_title}})
            if body_elem_id and s_body:
                insert_requests.append({"insertText": {"objectId": body_elem_id, "text": s_body}})
            if insert_requests:
                r_ins = requests.post(
                    batch_url,
                    headers={"Authorization": f"Bearer {creds.token}"},
                    json={"requests": insert_requests},
                    timeout=_REQUEST_TIMEOUT_SEC,
                )
                if r_ins.status_code != 200:
                    raise RuntimeError(f"Slides insert error HTTP {r_ins.status_code}")

            return {"status": "slide_created", "presentation_id": p_id, "slide_id": slide_obj_id, "title": s_title}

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
    server = GoogleSheetsMcpServer()
    asyncio.run(server.run())
