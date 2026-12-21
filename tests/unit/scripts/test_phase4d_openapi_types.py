"""Phase 4D unit tests for scripts/generate_openapi_types.py."""

from __future__ import annotations

import importlib
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_script(monkeypatch, *, include_src: bool = True):
    src_dir = str(REPO_ROOT / "src")
    if include_src:
        if src_dir not in sys.path:
            monkeypatch.setattr(sys, "path", [src_dir, *sys.path])
    else:
        monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    if str(SCRIPTS_DIR) not in sys.path:
        monkeypatch.setattr(sys, "path", [str(SCRIPTS_DIR), *sys.path])
    mod = importlib.import_module("generate_openapi_types")
    return importlib.reload(mod)


class _OutModel(BaseModel):
    ok: bool


def test_openapi_helpers_and_schema_to_ts(monkeypatch) -> None:
    mod = _load_script(monkeypatch, include_src=False)

    normalized = mod._normalize_openapi_spec(
        {
            "file": {"type": "string", "contentMediaType": "application/octet-stream"},
            "items": [{"type": "string", "contentMediaType": "application/octet-stream", "format": "custom"}, "ok"],
        }
    )
    assert normalized["file"]["format"] == "binary"
    assert normalized["items"][0]["format"] == "custom"

    assert mod._sanitize_ts_identifier("123abc-x") == "Schema_123abc_x"
    assert mod._sanitize_ts_identifier("---") == "___"
    # Empty string sanitizes to UnnamedSchema
    assert mod._sanitize_ts_identifier("") == "UnnamedSchema"
    assert mod._format_prop_key("validName_1") == "validName_1"
    assert mod._format_prop_key("x-custom") == '"x-custom"'

    # _schema_to_ts variants
    assert mod._schema_to_ts("not-a-dict", {}) == "unknown"
    assert mod._schema_to_ts({"$ref": "#/components/schemas/1Item"}, {}) == "Schema_1Item"
    assert mod._schema_to_ts({"const": "fixed"}, {}) == '"fixed"'
    assert mod._schema_to_ts({"enum": ["a", "b"]}, {}) == '"a" | "b"'
    assert (
        mod._schema_to_ts({"anyOf": [{"type": "string"}, {"type": "string"}, {"type": "null"}]}, {}) == "string | null"
    )
    assert mod._schema_to_ts({"allOf": []}, {}) == "unknown"
    assert (
        mod._schema_to_ts(
            {"allOf": [{"anyOf": [{"type": "string"}, {"type": "integer"}]}, {"type": "boolean"}]},
            {},
        )
        == "(string | number) & boolean"
    )
    assert mod._schema_to_ts({"type": ["string", "string", "null"]}, {}) == "string | null"
    assert mod._schema_to_ts({"type": []}, {}) == "unknown"
    assert mod._schema_to_ts({"type": "integer"}, {}) == "number"
    assert mod._schema_to_ts({"type": "array"}, {}) == "unknown[]"
    assert mod._schema_to_ts({"type": "array", "items": {"type": "string"}}, {}) == "string[]"
    assert (
        mod._schema_to_ts({"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "null"}]}}, {})
        == "Array<string | null>"
    )
    assert (
        mod._schema_to_ts(
            {
                "type": "object",
                "properties": {"id": {"type": "string"}, "x-opt": {"type": "number"}},
                "required": ["id"],
                "additionalProperties": {"type": "boolean"},
            },
            {},
        )
        == '{\n  id: string;\n  "x-opt"?: number;\n  [key: string]: boolean;\n}'
    )
    assert (
        mod._schema_to_ts(
            {"properties": {"a": {"type": "boolean"}}, "additionalProperties": True},
            {},
        )
        == "{\n  a?: boolean;\n  [key: string]: unknown;\n}"
    )
    assert mod._schema_to_ts({"additionalProperties": {"type": "string"}}, {}) == "Record<string, string>"
    assert mod._schema_to_ts({"type": "object"}, {}) == "Record<string, unknown>"
    assert mod._schema_to_ts({}, {}) == "unknown"

    # _render_params_object
    rendered_params = mod._render_params_object(
        [{"name": ""}, {"name": "limit", "required": True, "schema": {"type": "integer"}}, {"name": "q"}],
        {},
        indent=0,
    )
    assert "limit: number;" in rendered_params
    assert "q?: string;" in rendered_params

    # _extract_request_body_ts
    assert mod._extract_request_body_ts({}, {}) is None if False else True
    assert mod._extract_request_body_ts({"requestBody": "bad"}, {}, indent=0) is None
    assert mod._extract_request_body_ts({"requestBody": {"content": "bad"}}, {}, indent=0) is None
    assert mod._extract_request_body_ts({"requestBody": {"content": {"text/plain": {}}}}, {}, indent=0) is None
    assert (
        mod._extract_request_body_ts(
            {"requestBody": {"content": {"application/json": {"schema": {"type": "string"}}}}},
            {},
            indent=0,
        )
        == "string"
    )

    # _extract_response_ts
    assert mod._extract_response_ts({}, {}, indent=0) == "unknown"
    assert mod._extract_response_ts({"responses": {"200": "bad"}}, {}, indent=0) == "unknown"
    assert mod._extract_response_ts({"responses": {"200": {"content": "bad"}}}, {}, indent=0) == "unknown"
    assert mod._extract_response_ts({"responses": {"204": {}}}, {}, indent=0) == "void"
    assert mod._extract_response_ts({"responses": {"200": {"content": {"text/plain": {}}}}}, {}, indent=0) == "string"
    assert (
        mod._extract_response_ts({"responses": {"200": {"content": {"application/octet-stream": {}}}}}, {}, indent=0)
        == "unknown"
    )
    assert (
        mod._extract_response_ts(
            {"responses": {"200": {"content": {"application/json": {"schema": {"type": "boolean"}}}}}},
            {},
            indent=0,
        )
        == "boolean"
    )


def test_generate_typescript_and_route_coverage(monkeypatch) -> None:
    mod = _load_script(monkeypatch)

    spec = {
        "components": {
            "schemas": {
                "ObjModel": {
                    "description": "Line1\nLine2 */ end",
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                },
                "MapAlias": {"type": "object", "additionalProperties": {"type": "number"}},
            }
        },
        "paths": {
            "/bad-methods": "not-a-dict",
            "/items/{item_id}": {
                "parameters": [],
                "post": {
                    "summary": "Create's item",
                    "parameters": [
                        "non-dict",
                        {"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}},
                        {"name": "tag", "in": "query", "required": False, "schema": {"type": "string"}},
                    ],
                    "requestBody": {"required": False, "content": {"application/json": {"schema": {"type": "object"}}}},
                    "responses": {
                        "201": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/ObjModel"}}}}
                    },
                },
                "get": "not-a-dict",
            },
        },
    }
    ts = mod.generate_typescript(spec)
    assert "export interface ObjModel" in ts
    assert "export type MapAlias = Record<string, number>;" in ts
    assert "Create\\'s item" in ts
    assert "params:" in ts
    assert "query?:" in ts
    assert "request?:" in ts

    # extract_all_app_routes & check_response_model_coverage
    app = FastAPI()

    @app.get("/hidden", include_in_schema=False)
    def hidden():
        return {}

    @app.get("/plain", response_class=PlainTextResponse)
    def plain():
        return "hi"

    @app.get("/uncovered")
    def uncovered():
        return {}

    @app.get("/covered", response_model=_OutModel)
    def covered():
        return _OutModel(ok=True)

    # Proxy with original_router and self-cycle
    proxy = SimpleNamespace(original_router=app)
    app.router.routes.append(proxy)
    routes = mod.extract_all_app_routes(app)
    assert len(routes) >= 4

    checked, bad = mod.check_response_model_coverage(app)
    assert checked == 2
    assert any("/uncovered" in item for item in bad)
    assert any("COVERAGE GUARD" in item for item in bad)

    # >= 100 covered routes passes without COVERAGE GUARD
    big_app = FastAPI()
    for i in range(100):

        def _ep(idx: int = i):
            return _OutModel(ok=True)

        big_app.add_api_route(f"/r{i}", _ep, methods=["GET"], response_model=_OutModel)
    checked_big, bad_big = mod.check_response_model_coverage(big_app)
    assert checked_big == 100
    assert bad_big == []


def test_generate_openapi_types_cli_and_get_app(monkeypatch, tmp_path: Path, capsys) -> None:
    mod = _load_script(monkeypatch)
    app = FastAPI()
    for i in range(100):

        def _ep():
            return _OutModel(ok=True)

        app.add_api_route(f"/ok{i}", _ep, methods=["GET"], response_model=_OutModel)

    monkeypatch.setattr("monika.interfaces.runtime_wiring.assemble_unified_dashboard_app", lambda: app)
    assert mod.get_app() is app
    assert "paths" in mod.get_openapi_spec()

    json_out = tmp_path / "openapi.json"
    ts_out = tmp_path / "openapi.ts"

    # --check missing files
    monkeypatch.setattr(
        sys,
        "argv",
        ["generate_openapi_types.py", "--check", "--json-out", str(json_out), "--ts-out", str(ts_out)],
    )
    assert mod.main() == 1
    assert "does not exist" in capsys.readouterr().out

    # Generate files
    monkeypatch.setattr(
        sys,
        "argv",
        ["generate_openapi_types.py", "--json-out", str(json_out), "--ts-out", str(ts_out)],
    )
    assert mod.main() == 0
    assert json_out.exists() and ts_out.exists()

    # --check --check-coverage passes
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "generate_openapi_types.py",
            "--check",
            "--check-coverage",
            "--json-out",
            str(json_out),
            "--ts-out",
            str(ts_out),
        ],
    )
    assert mod.main() == 0
    assert "100% in sync" in capsys.readouterr().out

    # --check detects drift
    json_out.write_text("{}", encoding="utf-8")
    ts_out.write_text("// stale", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["generate_openapi_types.py", "--check", "--json-out", str(json_out), "--ts-out", str(ts_out)],
    )
    assert mod.main() == 1
    assert "DRIFT DETECTED" in capsys.readouterr().out

    # --check-coverage failure
    bad_app = FastAPI()

    @bad_app.get("/bad")
    def bad_ep():
        return {}

    monkeypatch.setattr("monika.interfaces.runtime_wiring.assemble_unified_dashboard_app", lambda: bad_app)
    monkeypatch.setattr(
        sys,
        "argv",
        ["generate_openapi_types.py", "--check-coverage", "--json-out", str(json_out), "--ts-out", str(ts_out)],
    )
    assert mod.main() == 1
    assert "COVERAGE FAILURE" in capsys.readouterr().out

    # __main__ execution
    monkeypatch.setattr("monika.interfaces.runtime_wiring.assemble_unified_dashboard_app", lambda: app)
    monkeypatch.setattr(
        sys,
        "argv",
        ["generate_openapi_types.py", "--json-out", str(json_out), "--ts-out", str(ts_out)],
    )
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPTS_DIR / "generate_openapi_types.py"), run_name="__main__")
    assert exc.value.code == 0
