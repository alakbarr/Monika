# ==============================================================================
# File: application/analysis/tools/handlers/model_catalog_tools.py
# ==============================================================================

"""AI Chat Tool Handlers for Unified Dynamic Model & Provider Catalog (UDMC).

Exposes read/grounding/discovery tools (`inspect_ai_catalog`, `ground_ai_model`,
`sync_provider_models`) and HITL + RBAC gated mutating tools (`register_ai_model`,
`remove_ai_model`, `manage_ai_provider`) with strict server-side SSRF and
Tier-1 free-billing anti-spoofing enforcement.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.handlers.model_config_tools import (
    _read_yaml_dict_sync,
    _resolve_settings_yaml_path,
    _resolve_target_roles_arg,
    _sync_executor_and_runtime,
    handle_switch_agent_model,
)
from monika.application.analysis.tools.registry import register_tool
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.services._model_catalog_ops import find_model_role_references
from monika.application.services.model_catalog_service import (
    CatalogConflictError,
    CatalogNotFoundError,
    CatalogValidationError,
    ModelCatalogService,
)
from monika.core.models.resolver import build_router_matrix
from monika.core.models.schema import (
    CapabilitiesSpec,
    DiscoveryConfigSpec,
    ModelSpec,
    PricingSpec,
    ProviderSpec,
    ProviderTransportRateLimits,
    RateLimitSpec,
    ReasoningSpec,
    validate_provider_url_syntax,
)
from monika.core.models.store import ModelCatalogStore
from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("TradingAgent.ModelCatalogTools")

_FORBIDDEN_LLM_FLAGS = frozenset({"allow_uncorroborated_free", "tier1_corroborated", "allow_local_endpoint"})


def _require_admin(executor: Optional[Any]) -> Optional[Dict[str, Any]]:
    if executor is not None and getattr(executor, "is_admin", True) is False:
        return {
            "status": "REJECTED",
            "reason_code": "rbac_denied",
            "error": "Akses Ditolak: Hanya Admin yang berwenang memodifikasi katalog model/provider.",
        }
    return None


def _find_forbidden_escalation_keys(payload: Any) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    for k in payload:
        if str(k).strip() in _FORBIDDEN_LLM_FLAGS:
            return str(k)
        sub = payload[k]
        if isinstance(sub, dict):
            nested = _find_forbidden_escalation_keys(sub)
            if nested:
                return nested
    return None


def _validate_public_urls(urls: Any) -> tuple[List[str], Optional[str]]:
    if urls is None:
        return [], None
    raw_list = urls if isinstance(urls, list) else [urls]
    cleaned: List[str] = []
    for item in raw_list:
        s = str(item or "").strip()
        if not s:
            continue
        try:
            safe_u = validate_provider_url_syntax(s, allow_local_endpoint=False)
        except ValueError as exc:
            return [], f"URL dokumentasi/endpoint '{redact_sensitive_text(s)}' ditolak oleh SSRF guard: {exc}"
        cleaned.append(safe_u)
    return cleaned, None


async def handle_inspect_ai_catalog(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Read-only inspection of live providers, models, discovery state, and task-role matrix."""
    ensure_infra_ports_registered()
    section = str(args.get("section") or "all").strip().lower()
    if section not in ("all", "providers", "models", "discovery", "role_matrix"):
        return {"status": "ERROR", "error": f"Section '{section}' tidak valid."}

    provider_f = str(args.get("provider") or "").strip().lower() or None
    query_f = str(args.get("query") or "").strip() or None
    status_f = str(args.get("status") or "all").strip().lower()
    effective_status = None if status_f in ("", "all") else status_f
    only_enabled = bool(args.get("only_enabled", False))
    try:
        limit = max(1, min(int(args.get("limit") or 50), 200))
    except TypeError, ValueError:
        limit = 50

    store = ModelCatalogStore.get_instance()
    snap = store.get_snapshot()

    out: Dict[str, Any] = {
        "status": "SUCCESS",
        "section": section,
        "catalog_version": snap.active_version,
        "discovery_version": snap.discovery_version,
    }
    if section in ("all", "providers"):
        providers = ModelCatalogService.list_providers(include_disabled=not only_enabled, store=store)
        if provider_f:
            providers = [p for p in providers if str(p.get("id", "")).lower() == provider_f]
        out["providers"] = providers

    if section in ("all", "models"):
        models = ModelCatalogService.list_models(
            provider=provider_f,
            status=effective_status,
            q=query_f,
            only_enabled=only_enabled,
            store=store,
        )
        out["total_models"] = len(models)
        out["models"] = models[:limit]

    if section in ("all", "role_matrix"):
        settings_path = _resolve_settings_yaml_path(executor)
        disk_cfg = _read_yaml_dict_sync(settings_path)
        raw_llm = disk_cfg.get("llm")
        llm_cfg = raw_llm if isinstance(raw_llm, dict) else {}
        out["task_roles"] = llm_cfg.get("task_roles") or {}
        out["router_matrix"] = build_router_matrix(snap)

    if section in ("all", "discovery"):
        disc_summary: Dict[str, Any] = {}
        for pid, rec in sorted(snap.discovery.providers.items()):
            if provider_f and pid.lower() != provider_f:
                continue
            disc_summary[pid] = {
                "status": rec.status,
                "fetched_at": rec.fetched_at,
                "model_count": len(rec.models),
                "sample_models": [m.id for m in rec.models[:10]],
                "error": redact_sensitive_text(rec.error) if rec.error else None,
            }
        out["discovery"] = disc_summary

    return out


async def handle_ground_ai_model(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Ground a model candidate using official provider discovery endpoints & optional HTTPS refs."""
    query = str(args.get("model_id") or args.get("query") or "").strip()
    if not query:
        return {"status": "ERROR", "error": "Parameter 'model_id' wajib diisi untuk grounding."}

    provider_hint = str(args.get("provider") or "").strip().lower() or None
    live_probe = bool(args.get("live_probe", True))
    safe_urls, url_err = _validate_public_urls(args.get("grounding_urls"))
    if url_err:
        return {"status": "REJECTED", "reason_code": "ssrf_blocked", "error": url_err}

    ensure_infra_ports_registered()
    settings_path = _resolve_settings_yaml_path(executor)
    try:
        res = await ModelCatalogService.ground_model_candidate(
            query,
            provider_hint=provider_hint,
            live_probe=live_probe,
            settings_path=settings_path,
        )
    except Exception as exc:
        logger.warning("ground_model_candidate failed for %s: %s", query, exc)
        return {"status": "ERROR", "error": redact_sensitive_text(str(exc))}

    probe_info: Optional[Dict[str, Any]] = None
    matched_id = res.get("matched_catalog_id")
    if live_probe and matched_id:
        try:
            probe_res = await ModelCatalogService.probe_model_live(
                str(matched_id),
                provider_id=provider_hint,
                timeout=10.0,
            )
            probe_info = {
                "ok": probe_res.ok,
                "latency_ms": probe_res.latency_ms,
                "error": redact_sensitive_text(probe_res.error) if probe_res.error else None,
            }
        except Exception as exc:
            probe_info = {"ok": False, "error": redact_sensitive_text(str(exc))}

    missing = list(res.get("missing_fields") or [])
    guidance = (
        "Spesifikasi belum lengkap dari endpoint resmi. Gunakan `web_search` dan `read_url` untuk memeriksa "
        "dokumentasi resmi provider (context_window, max_output_tokens, tool_calling, vision, pricing) sebelum "
        "memanggil `register_ai_model`. Billing gratis (`cost_tier='free'`) hanya diizinkan bila terverifikasi Tier-1."
        if (missing or res.get("discovered_entry") is None)
        else "Model terverifikasi pada katalog/discovery. Anda siap mengusulkan `register_ai_model` (memerlukan approval HITL admin)."
    )
    return {
        "status": "SUCCESS",
        **res,
        "grounding_urls": safe_urls,
        "live_probe": probe_info,
        "guidance": guidance,
    }


async def handle_sync_provider_models(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Synchronize live model discovery across Direct Providers, Routers, and Harnesses."""
    ensure_infra_ports_registered()
    raw_providers = args.get("providers") or args.get("provider")
    provider_ids: Optional[List[str]] = None
    if isinstance(raw_providers, list):
        provider_ids = [str(p).strip().lower() for p in raw_providers if str(p).strip()]
    elif isinstance(raw_providers, str) and raw_providers.strip():
        provider_ids = [p.strip().lower() for p in raw_providers.split(",") if p.strip()]

    include_cli = bool(args.get("include_cli", True))
    try:
        timeout = max(1.0, min(float(args.get("timeout_seconds") or 15.0), 30.0))
    except TypeError, ValueError:
        timeout = 15.0

    settings_path = _resolve_settings_yaml_path(executor)
    try:
        report = await ModelCatalogService.sync_providers(
            provider_ids=provider_ids,
            include_cli=include_cli,
            timeout=timeout,
            settings_path=settings_path,
        )
    except Exception as exc:
        logger.warning("sync_providers failed: %s", exc)
        return {"status": "ERROR", "error": redact_sensitive_text(str(exc))}
    return {"status": "SUCCESS", **report}


async def handle_register_ai_model(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """HITL-gated registration/update of an AI model with fail-closed Tier-1 billing & SSRF checks."""
    denied = _require_admin(executor)
    if denied:
        return denied

    bad_flag = _find_forbidden_escalation_keys(args)
    if bad_flag:
        return {
            "status": "REJECTED",
            "reason_code": "security_policy_violation",
            "error": f"Parameter keamanan terlarang '{bad_flag}' tidak boleh disuplai oleh AI.",
        }

    model_id = str(args.get("model_id") or args.get("id") or "").strip()
    provider_id = str(args.get("provider") or "").strip().lower()
    if not model_id or not provider_id:
        return {"status": "ERROR", "error": "Parameter 'model_id' dan 'provider' wajib diisi."}

    assign_roles_raw = args.get("assign_roles")
    resolved_roles: List[str] = []
    if assign_roles_raw is not None:
        resolved_roles = _resolve_target_roles_arg(assign_roles_raw)
        if not resolved_roles:
            return {
                "status": "REJECTED",
                "reason_code": "unknown_role",
                "error": f"Role target '{assign_roles_raw}' tidak dikenali sebagai task role kanonis.",
            }

    safe_urls, url_err = _validate_public_urls(args.get("grounding_urls"))
    if url_err:
        return {"status": "REJECTED", "reason_code": "ssrf_blocked", "error": url_err}

    raw_base_url = str(args.get("base_url") or "").strip() or None
    if raw_base_url:
        try:
            raw_base_url = validate_provider_url_syntax(raw_base_url, allow_local_endpoint=False)
        except ValueError as exc:
            return {
                "status": "REJECTED",
                "reason_code": "ssrf_blocked",
                "error": f"Model base_url ditolak oleh SSRF guard: {exc}",
            }

    try:
        cap_obj = CapabilitiesSpec.model_validate(args.get("capabilities") or {})
        reason_obj = ReasoningSpec.model_validate(args.get("reasoning") or {})
        price_obj = PricingSpec.model_validate(args.get("pricing") or {})
        rl_obj = RateLimitSpec.model_validate(args.get("rate_limits") or {})
        spec = ModelSpec(
            id=model_id,
            provider=provider_id,
            wire_model=str(args.get("wire_model") or model_id).strip(),
            display_name=(str(args.get("display_name")).strip() if args.get("display_name") else None),
            aliases=[str(a).strip() for a in (args.get("aliases") or []) if str(a).strip()],
            base_url=raw_base_url,
            protocol=args.get("protocol"),
            cost_tier=args.get("cost_tier") or "balanced",
            capabilities=cap_obj,
            reasoning=reason_obj,
            pricing=price_obj,
            rate_limits=rl_obj,
            status=args.get("status") or "active",
            source="ai_grounded",
            tier1_corroborated=False,
            tags=[str(t).strip() for t in (args.get("tags") or []) if str(t).strip()],
            grounding_urls=safe_urls,
        )
    except ValidationError as exc:
        return {"status": "REJECTED", "reason_code": "schema_validation_error", "error": str(exc)}

    ensure_infra_ports_registered()
    settings_path = _resolve_settings_yaml_path(executor)
    try:
        saved = await ModelCatalogService.upsert_model(
            spec,
            caller_is_llm=True,
            settings_path=settings_path,
        )
    except (CatalogNotFoundError, CatalogValidationError) as exc:
        return {"status": "REJECTED", "reason_code": "catalog_validation_error", "error": str(exc)}
    except Exception as exc:
        logger.exception("register_ai_model failed")
        return {"status": "ERROR", "error": redact_sensitive_text(str(exc))}

    role_result: Optional[Dict[str, Any]] = None
    if resolved_roles:
        role_result = await handle_switch_agent_model(
            {
                "model_id": saved.id,
                "target_roles": resolved_roles,
                "slot": args.get("slot") or "primary",
                "thinking": args.get("thinking"),
                "reason": args.get("reason") or f"Assigned {saved.id} after register_ai_model",
            },
            session=session,
            executor=executor,
        )
        if role_result.get("status") != "SUCCESS":
            return {
                "status": "REJECTED",
                "reason_code": role_result.get("reason_code") or "role_assignment_failed",
                "error": role_result.get("error") or "Registrasi model berhasil tetapi assignment role ditolak.",
                "registered_model": saved.model_dump(mode="json"),
                "role_result": role_result,
            }

    return {
        "status": "SUCCESS",
        "model": saved.model_dump(mode="json"),
        "role_assignment": role_result,
        "message": f"Model '{saved.id}' (provider '{saved.provider}') berhasil didaftarkan ke katalog.",
    }


async def handle_remove_ai_model(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """HITL-gated removal of an obsolete model, requiring `replace_with` when bound to roles."""
    denied = _require_admin(executor)
    if denied:
        return denied

    model_id = str(args.get("model_id") or "").strip()
    if not model_id:
        return {"status": "ERROR", "error": "Parameter 'model_id' wajib diisi."}
    replace_with = str(args.get("replace_with") or "").strip() or None
    reason = str(args.get("reason") or f"Removed model {model_id} via remove_ai_model")

    ensure_infra_ports_registered()
    settings_path = _resolve_settings_yaml_path(executor)
    store = ModelCatalogStore.get_instance()
    try:
        res = await ModelCatalogService.delete_model(
            model_id,
            replace_with=replace_with,
            store=store,
            settings_path=settings_path,
        )
    except CatalogNotFoundError as exc:
        return {"status": "REJECTED", "reason_code": "not_found", "error": str(exc)}
    except CatalogConflictError as exc:
        disk_cfg = _read_yaml_dict_sync(settings_path)
        refs = find_model_role_references(model_id, disk_cfg, store.get_snapshot())
        return {
            "status": "REJECTED",
            "reason_code": "model_in_use",
            "error": str(exc),
            "referencing_roles": refs,
        }
    except CatalogValidationError as exc:
        return {"status": "REJECTED", "reason_code": "catalog_validation_error", "error": str(exc)}

    sync_res: Optional[Dict[str, Any]] = None
    if res.get("updated_references"):
        updated_roles = sorted({str(ref.get("role")) for ref in res["updated_references"] if ref.get("role")})
        sync_res = await _sync_executor_and_runtime(
            executor,
            settings_path,
            reason=reason,
            model_id=replace_with,
            updated_roles=updated_roles,
        )

    return {
        "status": "SUCCESS",
        **res,
        "reloaded": sync_res["reloaded"] if sync_res else False,
        "message": f"Model '{res['deleted']}' berhasil dihapus dari katalog.",
    }


async def handle_manage_ai_provider(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """HITL-gated provider/router/harness management (`upsert`, `enable`, `disable`, `delete`)."""
    denied = _require_admin(executor)
    if denied:
        return denied

    bad_flag = _find_forbidden_escalation_keys(args)
    if bad_flag:
        return {
            "status": "REJECTED",
            "reason_code": "security_policy_violation",
            "error": f"Parameter keamanan terlarang '{bad_flag}' tidak boleh disuplai oleh AI.",
        }

    action = str(args.get("action") or "").strip().lower()
    provider_id = str(args.get("provider_id") or "").strip().lower()
    if action not in ("upsert", "enable", "disable", "delete") or not provider_id:
        return {
            "status": "ERROR",
            "error": "Parameter 'action' ('upsert'|'enable'|'disable'|'delete') dan 'provider_id' wajib diisi.",
        }

    ensure_infra_ports_registered()
    settings_path = _resolve_settings_yaml_path(executor)
    store = ModelCatalogStore.get_instance()

    if action == "delete":
        try:
            del_res = await ModelCatalogService.delete_provider(
                provider_id,
                force_cascade=bool(args.get("force_cascade", False)),
                store=store,
                settings_path=settings_path,
            )
            return {
                "status": "SUCCESS",
                "action": "delete",
                **del_res,
                "message": f"Provider '{provider_id}' berhasil dihapus.",
            }
        except CatalogNotFoundError as exc:
            return {"status": "REJECTED", "reason_code": "not_found", "error": str(exc)}
        except CatalogConflictError as exc:
            return {"status": "REJECTED", "reason_code": "provider_conflict", "error": str(exc)}

    if action in ("enable", "disable"):
        try:
            ModelCatalogService.get_provider(provider_id, store=store)
            rl_res = await ModelCatalogService.update_provider_rate_limits(
                {provider_id: {"enabled": action == "enable"}},
                store=store,
                settings_path=settings_path,
            )
            return {
                "status": "SUCCESS",
                "action": action,
                "provider": rl_res.get(provider_id),
                "message": f"Provider '{provider_id}' berhasil di-{action}.",
            }
        except CatalogNotFoundError as exc:
            return {"status": "REJECTED", "reason_code": "not_found", "error": str(exc)}

    raw_base_url = str(args.get("base_url") or "").strip() or None
    if raw_base_url:
        try:
            raw_base_url = validate_provider_url_syntax(raw_base_url, allow_local_endpoint=False)
        except ValueError as exc:
            return {
                "status": "REJECTED",
                "reason_code": "ssrf_blocked",
                "error": f"Provider base_url ditolak oleh SSRF guard: {exc}",
            }

    disc_raw = args.get("discovery")
    try:
        disc_spec = DiscoveryConfigSpec.model_validate(disc_raw or {})
        if disc_spec.models_endpoint:
            disc_spec.models_endpoint = validate_provider_url_syntax(
                disc_spec.models_endpoint,
                allow_local_endpoint=False,
            )
        rl_spec = (
            ProviderTransportRateLimits.model_validate(args["rate_limits"])
            if isinstance(args.get("rate_limits"), dict)
            else None
        )
        p_spec = ProviderSpec(
            id=provider_id,
            display_name=str(args.get("display_name") or provider_id).strip(),
            kind=args.get("kind") or "direct",
            protocol=args.get("protocol") or "openai_chat",
            api_style=str(args.get("api_style") or "openai_compatible").strip(),
            enabled=True,
            base_url=raw_base_url,
            allow_local_endpoint=False,
            auth_mode=args.get("auth_mode") or "api_key",
            api_key_env=(str(args.get("api_key_env")).strip() if args.get("api_key_env") else None),
            fallback_api_key_envs=[str(k).strip() for k in (args.get("fallback_api_key_envs") or []) if str(k).strip()],
            prefixes=[str(p).strip() for p in (args.get("prefixes") or []) if str(p).strip()],
            probe_model=(str(args.get("probe_model")).strip() if args.get("probe_model") else None),
            discovery=disc_spec,
            rate_limits=rl_spec,
        )
    except (ValidationError, ValueError) as exc:
        return {"status": "REJECTED", "reason_code": "schema_validation_error", "error": str(exc)}

    try:
        saved = await ModelCatalogService.upsert_provider(
            p_spec,
            caller_is_llm=True,
            store=store,
            settings_path=settings_path,
        )
    except (CatalogNotFoundError, CatalogValidationError) as exc:
        return {"status": "REJECTED", "reason_code": "catalog_validation_error", "error": str(exc)}

    return {
        "status": "SUCCESS",
        "action": "upsert",
        "provider": saved.model_dump(mode="json"),
        "message": f"Provider '{saved.id}' ({saved.kind}/{saved.protocol}) berhasil disimpan.",
    }


@register_tool(
    "inspect_ai_catalog", aliases=["list_ai_models", "list_ai_providers"], category="SYSTEM", parallel_safe=True
)
class InspectAiCatalogHandler(ToolHandler):
    name = "inspect_ai_catalog"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_inspect_ai_catalog(args, session=session, executor=executor, **kwargs)


@register_tool("ground_ai_model", aliases=["verify_ai_model"], category="SYSTEM", parallel_safe=False)
class GroundAiModelHandler(ToolHandler):
    name = "ground_ai_model"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_ground_ai_model(args, session=session, executor=executor, **kwargs)


@register_tool("sync_provider_models", aliases=["discover_ai_models"], category="SYSTEM", parallel_safe=False)
class SyncProviderModelsHandler(ToolHandler):
    name = "sync_provider_models"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_sync_provider_models(args, session=session, executor=executor, **kwargs)


@register_tool("register_ai_model", aliases=["upsert_ai_model", "add_ai_model"], category="SYSTEM", parallel_safe=False)
class RegisterAiModelHandler(ToolHandler):
    name = "register_ai_model"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_register_ai_model(args, session=session, executor=executor, **kwargs)


@register_tool("remove_ai_model", aliases=["delete_ai_model"], category="SYSTEM", parallel_safe=False)
class RemoveAiModelHandler(ToolHandler):
    name = "remove_ai_model"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_remove_ai_model(args, session=session, executor=executor, **kwargs)


@register_tool(
    "manage_ai_provider", aliases=["upsert_ai_provider", "delete_ai_provider"], category="SYSTEM", parallel_safe=False
)
class ManageAiProviderHandler(ToolHandler):
    name = "manage_ai_provider"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_manage_ai_provider(args, session=session, executor=executor, **kwargs)


__all__ = [
    "GroundAiModelHandler",
    "InspectAiCatalogHandler",
    "ManageAiProviderHandler",
    "RegisterAiModelHandler",
    "RemoveAiModelHandler",
    "SyncProviderModelsHandler",
    "handle_ground_ai_model",
    "handle_inspect_ai_catalog",
    "handle_manage_ai_provider",
    "handle_register_ai_model",
    "handle_remove_ai_model",
    "handle_sync_provider_models",
]
