#!/usr/bin/env python3
# ==============================================================================
# File: scripts/generate_openapi_types.py
# Description: OpenAPI 3.1 SSOT TypeScript & Contract Sync Generator (ADR-005)
# ==============================================================================
"""Generate `openapi.json` and strict `openapi.ts` (schemas + full Request/Query/Response operation contracts).

Supports:
  --check           Verify openapi.json & openapi.ts have zero drift against FastAPI OpenAPI schema
  --check-coverage  Verify 100% of HTTP routes (excluding SSE/plain-text/file/redirect) declare response_model
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

from fastapi import FastAPI
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.routing import APIRoute

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "src"))

_NON_JSON_RESPONSE_CLASSES = (
    StreamingResponse,
    PlainTextResponse,
    FileResponse,
    HTMLResponse,
    RedirectResponse,
)


def get_app() -> FastAPI:
    """Import FastAPI app via unified composition root."""
    os.environ["FASTAPI_DOCS_DISABLE"] = "false"
    from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app

    return assemble_unified_dashboard_app()


def _normalize_openapi_spec(node: Any) -> Any:
    """Normalize FastAPI minor-version schema skew (e.g. binary file format tag)."""
    if isinstance(node, dict):
        if node.get("type") == "string" and node.get("contentMediaType") == "application/octet-stream":
            node.setdefault("format", "binary")
        for val in node.values():
            _normalize_openapi_spec(val)
    elif isinstance(node, list):
        for item in node:
            _normalize_openapi_spec(item)
    return node


def get_openapi_spec() -> Dict[str, Any]:
    """Generate deterministic OpenAPI 3.1 dictionary from unified FastAPI app."""
    return _normalize_openapi_spec(get_app().openapi())


def extract_all_app_routes(app_or_router: Any) -> List[APIRoute]:
    """Recursively collect all APIRoute entries across mounted routers and lazy proxies."""
    collected: List[APIRoute] = []
    visited: Set[int] = set()

    def _recurse(item: Any) -> None:
        if id(item) in visited:
            return
        visited.add(id(item))
        if isinstance(item, APIRoute) or type(item).__name__ == "APIRoute":
            collected.append(item)
            return
        if hasattr(item, "original_router"):
            _recurse(item.original_router)
        if hasattr(item, "routes"):
            for sub in item.routes:
                _recurse(sub)

    _recurse(app_or_router)
    return collected


def check_response_model_coverage(app: FastAPI) -> Tuple[int, List[str]]:
    """Verify every JSON HTTP route in schema declares an explicit non-generic response_model."""
    routes = extract_all_app_routes(app)
    checked = 0
    uncovered: List[str] = []

    for route in routes:
        if not getattr(route, "include_in_schema", True):
            continue
        response_cls = getattr(route, "response_class", None)
        if isinstance(response_cls, type) and issubclass(response_cls, _NON_JSON_RESPONSE_CLASSES):
            continue

        checked += 1
        rm = getattr(route, "response_model", None)
        if rm is None or rm is dict:
            methods = ",".join(sorted(m for m in (route.methods or set()) if m != "HEAD"))
            endpoint_name = f"{route.endpoint.__module__}:{route.endpoint.__name__}"
            uncovered.append(f"{methods:6s} {route.path} ({endpoint_name}) -> {rm!r}")

    if checked < 100:
        uncovered.append(f"COVERAGE GUARD: expected >= 100 JSON routes, inspected only {checked}")

    return checked, sorted(set(uncovered))


def _sanitize_ts_identifier(raw: str) -> str:
    """Convert an OpenAPI schema name into a safe TypeScript identifier."""
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", raw)
    if cleaned and cleaned[0].isdigit():
        cleaned = f"Schema_{cleaned}"
    return cleaned or "UnnamedSchema"


def _format_prop_key(name: str) -> str:
    """Quote property key only when needed for valid TypeScript syntax."""
    if re.match(r"^[a-zA-Z_$][a-zA-Z0-9_$]*$", name):
        return name
    return json.dumps(name)


def _schema_to_ts(
    schema: Any,
    components: Dict[str, Any],
    *,
    indent: int = 0,
    seen_refs: Set[str] | None = None,
) -> str:
    """Convert an OpenAPI 3.1 JSON Schema node into strict TypeScript (never emitting `any`)."""
    if not isinstance(schema, dict):
        return "unknown"

    if "$ref" in schema:
        ref = str(schema["$ref"])
        ref_name = _sanitize_ts_identifier(ref.split("/")[-1])
        return ref_name

    if "const" in schema:
        return json.dumps(schema["const"])

    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        return " | ".join(json.dumps(v) for v in schema["enum"])

    for composite_key, sep in (("anyOf", " | "), ("oneOf", " | "), ("allOf", " & ")):
        if composite_key in schema and isinstance(schema[composite_key], list):
            parts: List[str] = []
            for sub in schema[composite_key]:
                ts_sub = _schema_to_ts(sub, components, indent=indent, seen_refs=seen_refs)
                if composite_key == "allOf" and (" | " in ts_sub or "\n" in ts_sub):
                    ts_sub = f"({ts_sub})"
                if ts_sub not in parts:
                    parts.append(ts_sub)
            return sep.join(parts) if parts else "unknown"

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        parts = []
        for t in schema_type:
            sub_schema = dict(schema)
            sub_schema["type"] = t
            ts_sub = _schema_to_ts(sub_schema, components, indent=indent, seen_refs=seen_refs)
            if ts_sub not in parts:
                parts.append(ts_sub)
        return " | ".join(parts) if parts else "unknown"

    if schema_type == "null":
        return "null"
    if schema_type == "string":
        return "string"
    if schema_type in ("integer", "number"):
        return "number"
    if schema_type == "boolean":
        return "boolean"
    if schema_type == "array":
        items = schema.get("items")
        if items is None:
            return "unknown[]"
        item_ts = _schema_to_ts(items, components, indent=indent, seen_refs=seen_refs)
        if " | " in item_ts or " & " in item_ts or "\n" in item_ts:
            return f"Array<{item_ts}>"
        return f"{item_ts}[]"

    if schema_type == "object" or "properties" in schema or "additionalProperties" in schema:
        props = schema.get("properties")
        add_props = schema.get("additionalProperties")
        required = set(schema.get("required") or [])

        if isinstance(props, dict) and props:
            pad = "  " * (indent + 1)
            close_pad = "  " * indent
            lines = ["{"]
            for prop_name in sorted(props.keys()):
                prop_schema = props[prop_name]
                prop_ts = _schema_to_ts(prop_schema, components, indent=indent + 1, seen_refs=seen_refs)
                opt = "" if prop_name in required else "?"
                lines.append(f"{pad}{_format_prop_key(prop_name)}{opt}: {prop_ts};")
            if isinstance(add_props, dict):
                val_ts = _schema_to_ts(add_props, components, indent=indent + 1, seen_refs=seen_refs)
                lines.append(f"{pad}[key: string]: {val_ts};")
            elif add_props is True:
                lines.append(f"{pad}[key: string]: unknown;")
            lines.append(f"{close_pad}}}")
            return "\n".join(lines)

        if isinstance(add_props, dict):
            val_ts = _schema_to_ts(add_props, components, indent=indent, seen_refs=seen_refs)
            return f"Record<string, {val_ts}>"
        return "Record<string, unknown>"

    return "unknown"


def _render_params_object(
    params: List[Dict[str, Any]],
    components: Dict[str, Any],
    *,
    indent: int,
) -> str:
    """Render an inline TypeScript interface block for OpenAPI query/path parameters."""
    pad = "  " * (indent + 1)
    close_pad = "  " * indent
    lines = ["{"]
    for param in sorted(params, key=lambda p: str(p.get("name", ""))):
        name = str(param.get("name", ""))
        if not name:
            continue
        p_schema = param.get("schema") or {"type": "string"}
        ts_type = _schema_to_ts(p_schema, components, indent=indent + 1)
        opt = "" if param.get("required", False) else "?"
        lines.append(f"{pad}{_format_prop_key(name)}{opt}: {ts_type};")
    lines.append(f"{close_pad}}}")
    return "\n".join(lines)


def _extract_request_body_ts(operation: Dict[str, Any], components: Dict[str, Any], *, indent: int) -> str | None:
    """Extract TypeScript type for JSON or multipart requestBody if declared."""
    req_body = operation.get("requestBody")
    if not isinstance(req_body, dict):
        return None
    content = req_body.get("content")
    if not isinstance(content, dict):
        return None
    for media_type in ("application/json", "multipart/form-data", "application/x-www-form-urlencoded"):
        media_obj = content.get(media_type)
        if isinstance(media_obj, dict) and "schema" in media_obj:
            return _schema_to_ts(media_obj["schema"], components, indent=indent)
    return None


def _extract_response_ts(operation: Dict[str, Any], components: Dict[str, Any], *, indent: int) -> str:
    """Extract TypeScript type for primary 2xx OpenAPI response."""
    responses = operation.get("responses")
    if not isinstance(responses, dict):
        return "unknown"

    for status_code in ("200", "201", "202", "204"):
        resp_obj = responses.get(status_code)
        if not isinstance(resp_obj, dict):
            continue
        if status_code == "204":
            return "void"
        content = resp_obj.get("content")
        if not isinstance(content, dict):
            continue
        json_media = content.get("application/json")
        if isinstance(json_media, dict) and "schema" in json_media:
            return _schema_to_ts(json_media["schema"], components, indent=indent)
        if "text/plain" in content or "text/event-stream" in content:
            return "string"
    return "unknown"


def generate_typescript(spec: Dict[str, Any]) -> str:
    """Render complete strict TypeScript definitions for schemas and all HTTP operations."""
    components = spec.get("components", {}).get("schemas", {})
    lines: List[str] = [
        "/*",
        " * =============================================================================",
        " * AUTO-GENERATED FILE — DO NOT EDIT MANUALLY",
        " * Generated from FastAPI OpenAPI schema via scripts/generate_openapi_types.py",
        " * Strictly typed (ADR-005 SSOT — zero `any` types).",
        " * =============================================================================",
        " */",
        "",
    ]

    for schema_name in sorted(components.keys()):
        ts_name = _sanitize_ts_identifier(schema_name)
        schema = components[schema_name]
        desc = schema.get("description") if isinstance(schema, dict) else None
        if isinstance(desc, str) and desc.strip():
            safe_desc = desc.strip().replace("*/", "* /").replace("\n", " ")
            lines.append(f"/** {safe_desc} */")

        ts_body = _schema_to_ts(schema, components, indent=0)
        if ts_body.startswith("{") and not isinstance(schema.get("additionalProperties"), dict):
            lines.append(f"export interface {ts_name} {ts_body}")
        else:
            lines.append(f"export type {ts_name} = {ts_body};")
        lines.append("")

    paths = spec.get("paths", {})
    operations: List[Tuple[str, str, Dict[str, Any]]] = []
    for path_str in sorted(paths.keys()):
        methods = paths[path_str]
        if not isinstance(methods, dict):
            continue
        for method in sorted(methods.keys()):
            if method.lower() not in ("get", "post", "put", "delete", "patch"):
                continue
            op = methods[method]
            if isinstance(op, dict):
                operations.append((method.upper(), path_str, op))

    lines.append("/** Complete Operation Contracts (Request, Query, Path Params, Response) */")
    lines.append("export interface ApiOperations {")
    for method_upper, path_str, op in operations:
        op_key = f"{method_upper} {path_str}"
        params = [p for p in (op.get("parameters") or []) if isinstance(p, dict)]
        query_params = [p for p in params if p.get("in") == "query"]
        path_params = [p for p in params if p.get("in") == "path"]
        req_ts = _extract_request_body_ts(op, components, indent=2)
        res_ts = _extract_response_ts(op, components, indent=2)

        lines.append(f"  '{op_key}': {{")
        if path_params:
            lines.append(f"    params: {_render_params_object(path_params, components, indent=2)};")
        if query_params:
            has_req_q = any(p.get("required", False) for p in query_params)
            q_opt = "" if has_req_q else "?"
            lines.append(f"    query{q_opt}: {_render_params_object(query_params, components, indent=2)};")
        if req_ts is not None:
            req_body_required = bool((op.get("requestBody") or {}).get("required", True))
            r_opt = "" if req_body_required else "?"
            lines.append(f"    request{r_opt}: {req_ts};")
        lines.append(f"    response: {res_ts};")
        lines.append("  };")
    lines.append("}")
    lines.append("")

    lines.extend(
        [
            "export type ApiOperationKey = keyof ApiOperations;",
            "export type ApiRequest<K extends ApiOperationKey> = ApiOperations[K] extends { request: infer R }",
            "  ? R",
            "  : ApiOperations[K] extends { request?: infer R }",
            "    ? R | undefined",
            "    : never;",
            "export type ApiQuery<K extends ApiOperationKey> = ApiOperations[K] extends { query: infer Q }",
            "  ? Q",
            "  : ApiOperations[K] extends { query?: infer Q }",
            "    ? Q | undefined",
            "    : never;",
            "export type ApiPathParams<K extends ApiOperationKey> = ApiOperations[K] extends { params: infer P }",
            "  ? P",
            "  : never;",
            "export type ApiResponse<K extends ApiOperationKey> = ApiOperations[K]['response'];",
            "",
        ]
    )

    lines.append("/** Registered API Routes and Methods (ADR-005 Compatibility Map) */")
    lines.append("export interface ApiEndpoints {")
    for method_upper, path_str, op in operations:
        summary = str(op.get("summary") or "").replace("'", "\\'")
        res_ts = _extract_response_ts(op, components, indent=2)
        lines.append(f"  '{method_upper} {path_str}': {{")
        lines.append(f"    summary: '{summary}';")
        lines.append(f"    response: {res_ts};")
        lines.append("  };")
    lines.append("}")
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate OpenAPI JSON & strict TypeScript definitions.")
    parser.add_argument("--check", action="store_true", help="Check for drift without writing files.")
    parser.add_argument(
        "--check-coverage",
        action="store_true",
        help="Verify all JSON HTTP routes declare explicit non-generic response_model.",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=ROOT_DIR / "frontend" / "src" / "types" / "openapi.json",
        help="Path to output openapi.json",
    )
    parser.add_argument(
        "--ts-out",
        type=Path,
        default=ROOT_DIR / "frontend" / "src" / "types" / "openapi.ts",
        help="Path to output openapi.ts",
    )
    args = parser.parse_args()

    app = get_app()

    if args.check_coverage:
        checked, uncovered = check_response_model_coverage(app)
        if uncovered:
            print(f"[COVERAGE FAILURE] {len(uncovered)} routes missing explicit response_model:")
            for item in uncovered:
                print(f"  - {item}")
            return 1
        print(f"[OK] 100% HTTP route response_model coverage verified ({checked} JSON routes).")

    spec = _normalize_openapi_spec(app.openapi())
    spec_json = json.dumps(spec, indent=2, sort_keys=True) + "\n"
    ts_code = generate_typescript(spec)

    if args.check:
        drift = False
        if args.json_out.exists():
            current_json = args.json_out.read_text(encoding="utf-8")
            if current_json != spec_json:
                import difflib

                print(f"[DRIFT DETECTED] {args.json_out} is out of sync with FastAPI schema.")
                diff_lines = list(
                    difflib.unified_diff(
                        current_json.splitlines(),
                        spec_json.splitlines(),
                        fromfile="openapi.json (disk)",
                        tofile="openapi.json (generated)",
                        lineterm="",
                    )
                )
                for dline in diff_lines[:60]:
                    print(f"  {dline}")
                drift = True
        else:
            print(f"[DRIFT DETECTED] {args.json_out} does not exist.")
            drift = True

        if args.ts_out.exists():
            current_ts = args.ts_out.read_text(encoding="utf-8")
            if current_ts != ts_code:
                print(f"[DRIFT DETECTED] {args.ts_out} is out of sync with FastAPI schema.")
                drift = True
        else:
            print(f"[DRIFT DETECTED] {args.ts_out} does not exist.")
            drift = True

        if drift:
            print("Run `python scripts/generate_openapi_types.py` to synchronize contracts.")
            return 1
        print("[OK] OpenAPI TypeScript contracts are 100% in sync.")
        return 0

    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(spec_json, encoding="utf-8", newline="\n")
    print(f"Generated: {args.json_out}")

    args.ts_out.parent.mkdir(parents=True, exist_ok=True)
    args.ts_out.write_text(ts_code, encoding="utf-8", newline="\n")
    print(f"Generated: {args.ts_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
