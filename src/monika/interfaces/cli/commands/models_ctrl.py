# ==============================================================================
# File: interfaces/cli/commands/models_ctrl.py
# ==============================================================================

"""CLI Command Controllers for `monika models` and `monika providers` (online-first + offline fallback)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlencode

import aiohttp
from rich import box
from rich.markup import escape
from rich.table import Table

from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.services._model_catalog_ops import (
    CatalogConflictError,
    CatalogNotFoundError,
    CatalogValidationError,
)
from monika.application.services.model_catalog_service import ModelCatalogService
from monika.core.models.store import ModelCatalogStore
from monika.interfaces.cli.context import cli_main, resolve_api_headers, silence_cli_console_logs
from monika.interfaces.cli.theme import BRASS, BULL_PROFIT, BEAR_LOSS, MUTED, PAPER, PHOSPHOR_AMBER, stamp_err, stamp_ok


def _split_csv(val: Optional[str]) -> List[str]:
    if not val:
        return []
    return [part.strip() for part in val.split(",") if part.strip()]


def _emit_output(args: Any, payload: Any, *, table: Optional[Table] = None, summary: Optional[str] = None) -> None:
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps(payload, indent=2, default=str) + "\n")
        return
    console = cli_main.get_console()
    if table is not None:
        console.print(table)
    if summary:
        console.print(summary)


async def _try_api_request(
    args: Any,
    method: str,
    path: str,
    *,
    json_body: Optional[Dict[str, Any]] = None,
    timeout_s: float = 3.0,
) -> tuple[bool, int, Dict[str, Any]]:
    """Attempt live Dashboard API call; returns `(reached_daemon, status_code, data)`."""
    url = str(getattr(args, "url", cli_main.DEFAULT_API_URL) or cli_main.DEFAULT_API_URL).rstrip("/")
    token = getattr(args, "token", None)
    headers = resolve_api_headers(token=token, api_url=url)
    try:
        timeout = aiohttp.ClientTimeout(total=timeout_s)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as sess:
            async with sess.request(method, f"{url}{path}", json=json_body) as resp:
                try:
                    body = await resp.json()
                    data = body if isinstance(body, dict) else {"data": body}
                except Exception:
                    data = {"message": (await resp.text())[:300]}
                return True, int(resp.status), data
    except aiohttp.ClientError, asyncio.TimeoutError, OSError:
        return False, 0, {}


def _resolve_store_and_settings(args: Any) -> tuple[ModelCatalogStore, Path]:
    cfg_arg = getattr(args, "config", None)
    if cfg_arg:
        s_path = Path(cfg_arg).resolve()
    else:
        from monika.core.paths import get_config_dir

        s_path = get_config_dir() / "settings.yaml"
    global_store = ModelCatalogStore.get_instance()
    sibling_models = s_path.parent / "models.yaml"
    if sibling_models.resolve() == global_store.resolve_active_path().resolve():
        return global_store, s_path
    return ModelCatalogStore(models_path=sibling_models), s_path


def _build_model_upsert_payload(
    args: Any, *, model_id: str, existing: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    data: Dict[str, Any] = dict(existing) if existing is not None else {"id": model_id}
    if getattr(args, "provider", None):
        data["provider"] = str(args.provider).strip().lower()
    if getattr(args, "wire_model", None):
        data["wire_model"] = str(args.wire_model).strip()
    elif "wire_model" not in data:
        data["wire_model"] = model_id
    if getattr(args, "display_name", None) is not None:
        data["display_name"] = args.display_name
    if getattr(args, "cost_tier", None):
        data["cost_tier"] = args.cost_tier
    if getattr(args, "base_url", None) is not None:
        data["base_url"] = args.base_url or None
    if getattr(args, "api_key_env", None) is not None:
        data["api_key_env"] = args.api_key_env or None

    caps = dict(data.get("capabilities") or {})
    if getattr(args, "context_window", None) is not None:
        caps["context_window"] = int(args.context_window)
    if getattr(args, "max_output_tokens", None) is not None:
        caps["max_output_tokens"] = int(args.max_output_tokens)
    if caps:
        data["capabilities"] = caps

    pricing = dict(data.get("pricing") or {})
    if getattr(args, "input_per_1m", None) is not None:
        pricing["input_per_1m"] = float(args.input_per_1m)
    if getattr(args, "output_per_1m", None) is not None:
        pricing["output_per_1m"] = float(args.output_per_1m)
    if getattr(args, "free", False):
        pricing["is_free"] = True
        pricing["free_tier_eligible"] = True
        pricing["billing_mode"] = "free"
        data["cost_tier"] = "free"
    elif getattr(args, "paid", False):
        pricing["is_free"] = False
        pricing["billing_mode"] = "per_token"
    if pricing:
        data["pricing"] = pricing

    if getattr(args, "default_thinking", None) is not None:
        t_val = str(args.default_thinking).strip().lower()
        data["reasoning"] = {
            **dict(data.get("reasoning") or {}),
            "supported": t_val not in ("none", "off", "false", ""),
            "default_effort": t_val or "none",
        }
    if getattr(args, "tags", None) is not None:
        data["tags"] = _split_csv(args.tags)
    if getattr(args, "aliases", None) is not None:
        data["aliases"] = _split_csv(args.aliases)
    if getattr(args, "deprecated", False):
        data["status"] = "deprecated"
    elif getattr(args, "active", False):
        data["status"] = "active"
    return data


def _build_api_model_body(args: Any, *, model_id: Optional[str] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {}
    if model_id is not None:
        body["model_id"] = model_id
    for attr in ("provider", "wire_model", "display_name", "cost_tier", "base_url", "api_key_env", "default_thinking"):
        val = getattr(args, attr, None)
        if val is not None:
            body[attr] = val
    for num_attr in ("context_window", "max_output_tokens", "input_per_1m", "output_per_1m"):
        val = getattr(args, num_attr, None)
        if val is not None:
            body[num_attr] = val
    if getattr(args, "free", False):
        body["is_free"] = True
    elif getattr(args, "paid", False):
        body["is_free"] = False
    if getattr(args, "tags", None) is not None:
        body["tags"] = _split_csv(args.tags)
    if getattr(args, "aliases", None) is not None:
        body["aliases"] = _split_csv(args.aliases)
    if getattr(args, "deprecated", False):
        body["deprecated"] = True
    elif getattr(args, "active", False):
        body["deprecated"] = False
    return body


def _build_provider_payload(
    args: Any, *, provider_id: str, existing: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    data: Dict[str, Any] = dict(existing) if existing is not None else {"id": provider_id}
    if getattr(args, "display_name", None) is not None:
        data["display_name"] = args.display_name
    elif not data.get("display_name"):
        data["display_name"] = provider_id
    for attr in ("kind", "protocol", "auth_mode", "base_url", "api_key_env"):
        val = getattr(args, attr, None)
        if val is not None:
            data[attr] = val
    disc_url = getattr(args, "discovery_url", None)
    if disc_url is not None:
        data["discovery"] = {"models_endpoint": disc_url or None}
    allow_local = getattr(args, "allow_local", None)
    if allow_local is True:
        data["allow_local_endpoint"] = True
    if getattr(args, "disabled", False):
        data["enabled"] = False
    elif getattr(args, "enabled", False):
        data["enabled"] = True
    return data


async def _handle_models_list(args: Any) -> int:
    q_params: Dict[str, str] = {}
    for k, arg_k in (("provider", "provider"), ("tag", "tag"), ("status", "status"), ("q", "models_query")):
        v = getattr(args, arg_k, None)
        if v:
            q_params[k] = str(v)
    qs = f"?{urlencode(q_params)}" if q_params else ""
    reached, status, data = await _try_api_request(args, "GET", f"/api/v1/config/models{qs}")
    if reached and status == 200:
        rows = list(data.get("models") or [])
    else:
        store, _ = _resolve_store_and_settings(args)
        rows = ModelCatalogService.list_models(
            provider=q_params.get("provider"),
            tag=q_params.get("tag"),
            status=q_params.get("status"),
            q=q_params.get("q"),
            store=store,
        )
    table = Table(title=f"[bold {PHOSPHOR_AMBER}]MONIKA UNIFIED MODEL CATALOG ({len(rows)})[/]", box=box.SIMPLE)
    table.add_column("Model ID", style=f"bold {PAPER}")
    table.add_column("Provider", style=BRASS)
    table.add_column("Ctx", justify="right")
    table.add_column("Cost", style=MUTED)
    table.add_column("Status")
    for item in rows:
        pr = item.get("pricing") or {}
        cost = "FREE" if pr.get("is_free") else f"${pr.get('input_per_1m', 0)}/{pr.get('output_per_1m', 0)}"
        st = str(item.get("status") or ("deprecated" if item.get("deprecated") else "active"))
        color = BULL_PROFIT if st == "active" else BEAR_LOSS
        ctx = item.get("context_window") or (item.get("capabilities") or {}).get("context_window", "-")
        table.add_row(
            escape(str(item.get("model_id") or item.get("id") or "")),
            escape(str(item.get("provider") or "")),
            str(ctx),
            escape(cost),
            f"[{color}]{escape(st)}[/]",
        )
    _emit_output(args, {"count": len(rows), "models": rows}, table=table)
    return 0


async def _handle_models_show(args: Any) -> int:
    model_id = str(args.model_id).strip()
    store, _ = _resolve_store_and_settings(args)
    try:
        spec = ModelCatalogService.get_model(model_id, store=store)
    except CatalogNotFoundError as exc:
        cli_main.get_console().print(f"{stamp_err('NOT FOUND')} {escape(str(exc))}")
        return 1
    payload = spec.model_dump(mode="json", exclude_none=True)
    summary = (
        f"[bold {BRASS}]{escape(spec.id)}[/] ({escape(spec.provider)} -> wire={escape(spec.wire_model)})\n"
        f"  Status: {escape(spec.status)} | Class: {escape(spec.capabilities.model_class)} | "
        f"Ctx: {spec.capabilities.context_window} | MaxOut: {spec.capabilities.max_output_tokens}\n"
        f"  Tools: {spec.capabilities.supports_tool_calling} | Vision: {spec.capabilities.supports_vision} | "
        f"Free: {spec.pricing.is_free} (${spec.pricing.input_per_1m}/${spec.pricing.output_per_1m}/1M)"
    )
    _emit_output(args, payload, summary=summary)
    return 0


async def _handle_models_upsert(args: Any, *, is_edit: bool) -> int:
    model_id = str(args.model_id).strip()
    encoded = quote(model_id, safe="")
    method = "PUT" if is_edit else "POST"
    path = f"/api/v1/config/models/{encoded}" if is_edit else "/api/v1/config/models"
    api_body = _build_api_model_body(args, model_id=None if is_edit else model_id)
    reached, status, data = await _try_api_request(args, method, path, json_body=api_body, timeout_s=5.0)
    if reached:
        if status == 200:
            _emit_output(
                args, data, summary=f"{stamp_ok('SAVED')} Model '{escape(model_id)}' persisted & hot-reloaded."
            )
            return 0
        _emit_output(args, data, summary=f"{stamp_err('ERROR')} {escape(str(data.get('message') or data))}")
        return 1

    store, s_path = _resolve_store_and_settings(args)
    try:
        existing_dict: Optional[Dict[str, Any]] = None
        if is_edit:
            existing_dict = ModelCatalogService.get_model(model_id, store=store).model_dump(mode="python")
        spec_payload = _build_model_upsert_payload(args, model_id=model_id, existing=existing_dict)
        saved = await ModelCatalogService.upsert_model(spec_payload, store=store, settings_path=s_path)
    except (CatalogNotFoundError, CatalogValidationError, ValueError) as exc:
        _emit_output(args, {"status": "error", "message": str(exc)}, summary=f"{stamp_err('ERROR')} {escape(str(exc))}")
        return 1
    out = {"status": "success", "model": saved.model_dump(mode="json", exclude_none=True)}
    _emit_output(args, out, summary=f"{stamp_ok('SAVED')} Model '{escape(saved.id)}' saved offline to models.yaml.")
    return 0


async def _handle_models_remove(args: Any) -> int:
    model_id = str(args.model_id).strip()
    replace_with = getattr(args, "replace_with", None)
    qs = f"?{urlencode({'replace_with': replace_with})}" if replace_with else ""
    reached, status, data = await _try_api_request(
        args, "DELETE", f"/api/v1/config/models/{quote(model_id, safe='')}{qs}", timeout_s=5.0
    )
    if reached:
        if status == 200:
            _emit_output(args, data, summary=f"{stamp_ok('DELETED')} Removed model '{escape(model_id)}'.")
            return 0
        _emit_output(args, data, summary=f"{stamp_err('BLOCKED')} {escape(str(data.get('message') or data))}")
        return 1

    store, s_path = _resolve_store_and_settings(args)
    try:
        res = await ModelCatalogService.delete_model(
            model_id, replace_with=replace_with, store=store, settings_path=s_path
        )
    except (CatalogNotFoundError, CatalogConflictError, CatalogValidationError, ValueError) as exc:
        _emit_output(args, {"status": "error", "message": str(exc)}, summary=f"{stamp_err('ERROR')} {escape(str(exc))}")
        return 1
    _emit_output(
        args,
        {"status": "success", **res},
        summary=f"{stamp_ok('DELETED')} Removed '{escape(str(res.get('deleted') or model_id))}'.",
    )
    return 0


async def _handle_models_sync(args: Any) -> int:
    raw_providers = getattr(args, "providers", None) or []
    prov_list = [p.strip().lower() for item in raw_providers for p in item.split(",") if p.strip()] or None
    timeout_s = float(getattr(args, "timeout", 20.0))
    reached, status, data = await _try_api_request(
        args,
        "POST",
        "/api/v1/config/models/discover",
        json_body={"provider_ids": prov_list, "timeout_seconds": timeout_s},
        timeout_s=max(timeout_s + 2.0, 5.0),
    )
    if reached and status == 200:
        disc_map = data.get("providers") or {}
        tot = sum(len((v or {}).get("models") or []) for v in disc_map.values() if isinstance(v, dict))
        _emit_output(
            args,
            data,
            summary=f"{stamp_ok('SYNCED')} Discovery complete ({tot} models across {len(disc_map)} providers).",
        )
        return 0
    if reached:
        _emit_output(args, data, summary=f"{stamp_err('SYNC FAILED')} {escape(str(data.get('message') or data))}")
        return 1

    store, s_path = _resolve_store_and_settings(args)
    ensure_infra_ports_registered()
    diff = await ModelCatalogService.sync_providers(
        provider_ids=prov_list, timeout=timeout_s, store=store, settings_path=s_path
    )
    _emit_output(
        args, diff, summary=f"{stamp_ok('SYNCED')} Offline discovery synced (v{diff.get('discovery_version', 1)})."
    )
    return 0


async def _handle_models_test(args: Any) -> int:
    model_id = str(args.model_id).strip()
    timeout_s = float(getattr(args, "timeout", 15.0))
    reached, status, data = await _try_api_request(
        args,
        "POST",
        "/api/v1/config/models/test",
        json_body={"model_id": model_id, "timeout_seconds": timeout_s},
        timeout_s=max(timeout_s + 2.0, 5.0),
    )
    if reached:
        ok = bool(data.get("ok"))
        stamp = stamp_ok("PROBE OK") if ok else stamp_err("PROBE FAIL")
        _emit_output(args, data, summary=f"{stamp} {escape(model_id)} latency={data.get('latency_ms', 0)}ms")
        return 0 if ok else 1

    ensure_infra_ports_registered()
    res = await ModelCatalogService.probe_model_live(model_id, timeout=timeout_s)
    out = {
        "ok": res.ok,
        "model_id": res.model_id,
        "provider": res.provider_id,
        "latency_ms": res.latency_ms,
        "error": res.error,
    }
    stamp = stamp_ok("PROBE OK") if res.ok else stamp_err("PROBE FAIL")
    _emit_output(args, out, summary=f"{stamp} {escape(res.model_id)} ({escape(res.error or 'ok')})")
    return 0 if res.ok else 1


async def _handle_models_assign(args: Any) -> int:
    role = str(args.role).strip()
    model_id = str(args.model_id).strip()
    slot = str(getattr(args, "slot", "primary") or "primary").strip().lower()
    reached, status, data = await _try_api_request(
        args,
        "PATCH",
        f"/api/v1/config/task-roles/{quote(role, safe='')}",
        json_body={slot: model_id, "reason": "Assigned via CLI monika models assign"},
        timeout_s=5.0,
    )
    if reached:
        if status == 200:
            _emit_output(
                args, data, summary=f"{stamp_ok('ASSIGNED')} {escape(role)}.{escape(slot)} -> {escape(model_id)}"
            )
            return 0
        _emit_output(args, data, summary=f"{stamp_err('REJECTED')} {escape(str(data.get('message') or data))}")
        return 1

    store, s_path = _resolve_store_and_settings(args)
    try:
        res = await ModelCatalogService.assign_role_model(
            role, model_id=model_id, slot=slot, store=store, settings_path=s_path
        )
    except (CatalogNotFoundError, CatalogValidationError, ValueError) as exc:
        _emit_output(args, {"status": "error", "message": str(exc)}, summary=f"{stamp_err('ERROR')} {escape(str(exc))}")
        return 1
    _emit_output(
        args,
        {"status": "success", **res},
        summary=f"{stamp_ok('ASSIGNED')} {escape(role)}.{escape(slot)} -> {escape(res['model_id'])}",
    )
    return 0


async def _cmd_models(args: Any) -> int:
    """Execute `monika models <subcommand>` across online API or offline catalog service."""
    silence_cli_console_logs()
    action = str(getattr(args, "models_action", None) or "list").strip().lower()
    if action == "list":
        return await _handle_models_list(args)
    if action == "show":
        return await _handle_models_show(args)
    if action in ("add", "edit"):
        return await _handle_models_upsert(args, is_edit=(action == "edit"))
    if action == "remove":
        return await _handle_models_remove(args)
    if action == "sync":
        return await _handle_models_sync(args)
    if action == "test":
        return await _handle_models_test(args)
    if action == "assign":
        return await _handle_models_assign(args)
    cli_main.get_console().print(f"{stamp_err('USAGE')} Unknown models action '{escape(action)}'.")
    return 2


async def _cmd_providers(args: Any) -> int:
    """Execute `monika providers <subcommand>` across online API or offline catalog service."""
    silence_cli_console_logs()
    action = str(getattr(args, "providers_action", None) or "list").strip().lower()
    if action == "list":
        reached, status, data = await _try_api_request(args, "GET", "/api/v1/config/providers")
        if reached and status == 200:
            rows = list(data.get("providers") or [])
        else:
            store, _ = _resolve_store_and_settings(args)
            rows = ModelCatalogService.list_providers(include_disabled=True, store=store)
        table = Table(
            title=f"[bold {PHOSPHOR_AMBER}]MONIKA AI PROVIDERS, ROUTERS & HARNESSES ({len(rows)})[/]", box=box.SIMPLE
        )
        table.add_column("ID", style=f"bold {PAPER}")
        table.add_column("Kind", style=BRASS)
        table.add_column("Protocol", style=MUTED)
        table.add_column("Models", justify="right")
        table.add_column("Enabled")
        for p in rows:
            en = bool(p.get("enabled", True))
            badge = f"[{BULL_PROFIT}]ACTIVE[/]" if en else f"[{BEAR_LOSS}]DISABLED[/]"
            table.add_row(
                escape(str(p.get("id"))),
                escape(str(p.get("kind"))),
                escape(str(p.get("protocol"))),
                str(p.get("model_count", 0)),
                badge,
            )
        _emit_output(args, {"count": len(rows), "providers": rows}, table=table)
        return 0

    if action in ("add", "edit"):
        pid = str(args.provider_id).strip().lower()
        body = _build_provider_payload(args, provider_id=pid)
        if action == "add":
            body["id"] = pid
        method = "PUT" if action == "edit" else "POST"
        path = f"/api/v1/config/providers/{quote(pid, safe='')}" if action == "edit" else "/api/v1/config/providers"
        reached, status, data = await _try_api_request(args, method, path, json_body=body, timeout_s=5.0)
        if reached:
            if status == 200:
                _emit_output(
                    args, data, summary=f"{stamp_ok('SAVED')} Provider '{escape(pid)}' persisted & hot-reloaded."
                )
                return 0
            _emit_output(args, data, summary=f"{stamp_err('ERROR')} {escape(str(data.get('message') or data))}")
            return 1
        store, s_path = _resolve_store_and_settings(args)
        try:
            existing_dict = (
                ModelCatalogService.get_provider(pid, store=store).model_dump(mode="python")
                if action == "edit"
                else None
            )
            saved = await ModelCatalogService.upsert_provider(
                _build_provider_payload(args, provider_id=pid, existing=existing_dict),
                store=store,
                settings_path=s_path,
            )
        except (CatalogNotFoundError, CatalogValidationError, ValueError) as exc:
            _emit_output(
                args, {"status": "error", "message": str(exc)}, summary=f"{stamp_err('ERROR')} {escape(str(exc))}"
            )
            return 1
        _emit_output(
            args,
            {"status": "success", "provider": saved.model_dump(mode="json", exclude_none=True)},
            summary=f"{stamp_ok('SAVED')} Provider '{escape(saved.id)}' saved offline.",
        )
        return 0

    if action == "remove":
        pid = str(args.provider_id).strip().lower()
        cascade = bool(getattr(args, "force_cascade", False))
        qs = "?force_cascade=true" if cascade else ""
        reached, status, data = await _try_api_request(
            args, "DELETE", f"/api/v1/config/providers/{quote(pid, safe='')}{qs}", timeout_s=5.0
        )
        if reached:
            if status == 200:
                _emit_output(args, data, summary=f"{stamp_ok('DELETED')} Removed provider '{escape(pid)}'.")
                return 0
            _emit_output(args, data, summary=f"{stamp_err('BLOCKED')} {escape(str(data.get('message') or data))}")
            return 1
        store, s_path = _resolve_store_and_settings(args)
        try:
            res = await ModelCatalogService.delete_provider(
                pid, force_cascade=cascade, store=store, settings_path=s_path
            )
        except (CatalogNotFoundError, CatalogConflictError, CatalogValidationError, ValueError) as exc:
            _emit_output(
                args, {"status": "error", "message": str(exc)}, summary=f"{stamp_err('ERROR')} {escape(str(exc))}"
            )
            return 1
        _emit_output(
            args, {"status": "success", **res}, summary=f"{stamp_ok('DELETED')} Removed provider '{escape(pid)}'."
        )
        return 0

    if action == "test":
        pid = str(args.provider_id).strip().lower()
        timeout_s = float(getattr(args, "timeout", 15.0))
        reached, status, data = await _try_api_request(
            args,
            "POST",
            f"/api/v1/config/providers/{quote(pid, safe='')}/test",
            json_body={"timeout_seconds": timeout_s},
            timeout_s=max(timeout_s + 2.0, 5.0),
        )
        if reached:
            ok = status == 200 and bool(data.get("ok"))
            stamp = stamp_ok("PROBE OK") if ok else stamp_err("PROBE FAIL")
            _emit_output(args, data, summary=f"{stamp} {escape(pid)} status={data.get('probe_status')}")
            return 0 if ok else 1
        store, s_path = _resolve_store_and_settings(args)
        try:
            ModelCatalogService.get_provider(pid, store=store)
        except CatalogNotFoundError as exc:
            _emit_output(
                args,
                {"status": "not_found", "message": str(exc)},
                summary=f"{stamp_err('NOT FOUND')} {escape(str(exc))}",
            )
            return 1
        ensure_infra_ports_registered()
        await ModelCatalogService.sync_providers(
            provider_ids=[pid], timeout=timeout_s, store=store, settings_path=s_path
        )
        rec = store.get_snapshot().discovery.providers.get(pid)
        ok = rec is not None and rec.status == "ok"
        out = {
            "provider_id": pid,
            "ok": ok,
            "probe_status": rec.status if rec else "error",
            "error": rec.error if rec else None,
        }
        stamp = stamp_ok("PROBE OK") if ok else stamp_err("PROBE FAIL")
        _emit_output(args, out, summary=f"{stamp} {escape(pid)} ({escape(str(out['probe_status']))})")
        return 0 if ok else 1

    cli_main.get_console().print(f"{stamp_err('USAGE')} Unknown providers action '{escape(action)}'.")
    return 2
