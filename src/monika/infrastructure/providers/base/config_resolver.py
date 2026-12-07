"""Shared runtime provider config, wire-model, API key, and stream config resolution over UDMC."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
import os
from typing import Any, Optional

from monika.core.config.antigravity_spec import base_provider_name
from monika.core.models.resolver import resolve_effective_base_url, resolve_model_entry, resolve_wire_model
from monika.core.models.schema import ModelSpec, ProviderSpec
from monika.core.models.store import ModelCatalogStore
from monika.core.security.credential_vault import vault
from monika.infrastructure.llm.rate_limiting.streaming import StreamConfig

logger = logging.getLogger(__name__)

_PROVIDER_ID_ALIASES: dict[str, str] = {
    "9router": "ninerouter",
    "nine_router": "ninerouter",
    "nine-router": "ninerouter",
    "claude-agent": "claude_agent",
    "openai-compatible": "openai_compatible",
    "openai-codex": "codex",
    "opencode-go": "opencode_go",
    "z-ai": "zai",
    "zhipu": "zai",
}
_PENDING_CLOSE_TASKS: set[asyncio.Task[Any]] = set()


def _provider_candidates(provider_id: str, fallback_ids: tuple[str, ...]) -> list[str]:
    ordered: list[str] = []
    for raw in (provider_id, *fallback_ids):
        cleaned = str(raw or "").strip().lower()
        if not cleaned:
            continue
        for variant in (cleaned, _PROVIDER_ID_ALIASES.get(cleaned, ""), base_provider_name(cleaned)):
            norm = str(variant or "").strip().lower()
            if norm and norm not in ordered:
                ordered.append(norm)
    return ordered


def _provider_spec_to_dict(spec: ProviderSpec) -> dict[str, Any]:
    return {
        "enabled": spec.enabled,
        "kind": spec.kind,
        "protocol": spec.protocol,
        "api_style": spec.api_style,
        "base_url": resolve_effective_base_url(spec),
        "base_url_env": spec.base_url_env,
        "allow_local_endpoint": spec.allow_local_endpoint,
        "auth_mode": spec.auth_mode,
        "api_key_env": spec.api_key_env,
        "fallback_api_key_envs": list(spec.fallback_api_key_envs),
        "api_key_rotation": spec.api_key_rotation,
        "model_aliases": dict(spec.model_aliases),
        "default_headers": dict(spec.default_headers),
        "timeout_seconds": spec.timeout_seconds,
        "max_retries": spec.max_retries,
        "max_concurrent": spec.max_concurrent,
        "default_context_window": spec.default_context_window,
        "default_max_output_tokens": spec.default_max_output_tokens,
        "streaming": spec.streaming.model_dump(exclude_none=True),
        "features": dict(spec.features),
        "plan": spec.plan,
        "transport": spec.transport,
        "cli_path": spec.cli_path,
        "zdr_only": spec.zdr_only,
    }


def _merge_override_dict(base: dict[str, Any], override: Mapping[str, Any]) -> None:
    for key, val in override.items():
        if isinstance(val, Mapping) and isinstance(base.get(key), dict):
            merged = dict(base[key])
            merged.update(val)
            base[key] = merged
        elif isinstance(val, Mapping):
            base[key] = dict(val)
        else:
            base[key] = val


def resolve_provider_runtime_config(
    settings: Optional[Mapping[str, Any]],
    provider_id: str,
    *fallback_ids: str,
) -> dict[str, Any]:
    """Resolve effective runtime config for a provider from UDMC ProviderSpec + settings overrides."""
    candidates = _provider_candidates(provider_id, fallback_ids)
    merged: dict[str, Any] = {}

    snap = ModelCatalogStore.get_instance().get_snapshot()
    for cid in candidates:
        pspec = snap.provider_index.get(cid)
        if pspec is not None:
            merged = _provider_spec_to_dict(pspec)
            break

    if isinstance(settings, Mapping):
        llm_cfg = settings.get("llm")
        if isinstance(llm_cfg, Mapping):
            providers_map = llm_cfg.get("providers")
            if isinstance(providers_map, Mapping):
                for cid in reversed(candidates):
                    raw_cfg = providers_map.get(cid)
                    if isinstance(raw_cfg, Mapping):
                        _merge_override_dict(merged, raw_cfg)
            direct_cfg = llm_cfg.get(str(provider_id or "").strip().lower())
            if isinstance(direct_cfg, Mapping):
                _merge_override_dict(merged, direct_cfg)

    return merged


def resolve_catalog_api_key(
    provider_id: str,
    *,
    explicit_key: Optional[str] = None,
    settings: Optional[Mapping[str, Any]] = None,
    fallback_envs: tuple[str, ...] = (),
) -> Optional[str]:
    """Resolve a provider API key from explicit arg -> vault/env names -> runtime config."""
    if explicit_key and str(explicit_key).strip():
        return str(explicit_key).strip()

    cfg = resolve_provider_runtime_config(settings, provider_id)
    env_candidates: list[str] = []
    for candidate in (cfg.get("api_key_env"), *(cfg.get("fallback_api_key_envs") or ()), *fallback_envs):
        cleaned = str(candidate or "").strip()
        if cleaned and cleaned not in env_candidates:
            env_candidates.append(cleaned)

    for env_name in env_candidates:
        secret_val = vault.get_secret(env_name) or os.getenv(env_name)
        if secret_val and str(secret_val).strip():
            return str(secret_val).strip()

    cfg_key = cfg.get("api_key")
    if isinstance(cfg_key, str) and cfg_key.strip():
        return cfg_key.strip()
    return None


def resolve_catalog_model_spec(
    model_name: str,
    *,
    provider_hint: Optional[str] = None,
) -> Optional[ModelSpec]:
    """Resolve a live UDMC ModelSpec from ModelCatalogStore using `resolve_model_entry`."""
    cleaned = str(model_name or "").strip()
    if not cleaned:
        return None
    snap = ModelCatalogStore.get_instance().get_snapshot()
    _, spec = resolve_model_entry(cleaned, snap, provider_hint=provider_hint)
    return spec


def resolve_catalog_wire_model(provider_id: str, model: str, *, default_model: str = "") -> str:
    """Resolve upstream wire model ID for `provider_id` using the live UDMC snapshot."""
    snap = ModelCatalogStore.get_instance().get_snapshot()
    resolved = resolve_wire_model(provider_id, model, snap)
    return resolved or default_model


def resolve_provider_stream_config(
    settings: Optional[Mapping[str, Any]],
    provider_id: str,
    *,
    default_idle: float = 120.0,
    default_first: float = 300.0,
    default_safety: float = 1200.0,
) -> StreamConfig:
    """Build a StreamConfig using UDMC ProviderSpec streaming defaults plus settings overrides."""
    provider_cfg = resolve_provider_runtime_config(settings, provider_id)
    raw_stream = provider_cfg.get("streaming")
    stream_cfg: Mapping[str, Any] = raw_stream if isinstance(raw_stream, Mapping) else {}
    idle_val = stream_cfg.get("idle_timeout_seconds")
    safety_val = stream_cfg.get("safety_timeout_seconds")
    first_val = stream_cfg.get("first_chunk_timeout_seconds")
    return StreamConfig(
        idle_timeout=float(idle_val if idle_val is not None else default_idle),
        safety_timeout=float(safety_val if safety_val is not None else default_safety),
        first_chunk_timeout=float(first_val if first_val is not None else default_first),
    )


def resolve_streaming_enabled(settings: Optional[Mapping[str, Any]], provider_id: str) -> bool:
    """Resolve whether SSE streaming is enabled for `provider_id`, failing closed to False when unconfigured."""
    candidates = _provider_candidates(provider_id, ())
    if isinstance(settings, Mapping):
        llm_cfg = settings.get("llm")
        if isinstance(llm_cfg, Mapping):
            providers_map = llm_cfg.get("providers")
            if isinstance(providers_map, Mapping):
                for cid in candidates:
                    raw_cfg = providers_map.get(cid)
                    raw_stream = raw_cfg.get("streaming") if isinstance(raw_cfg, Mapping) else None
                    if isinstance(raw_stream, Mapping) and "enabled" in raw_stream:
                        return bool(raw_stream["enabled"])
            direct_cfg = llm_cfg.get(str(provider_id or "").strip().lower())
            direct_stream = direct_cfg.get("streaming") if isinstance(direct_cfg, Mapping) else None
            if isinstance(direct_stream, Mapping) and "enabled" in direct_stream:
                return bool(direct_stream["enabled"])
    if not settings:
        return False
    cfg = resolve_provider_runtime_config(settings, provider_id)
    stream_cfg = cfg.get("streaming")
    return bool(stream_cfg.get("enabled", True)) if isinstance(stream_cfg, Mapping) else True


def schedule_async_client_close(client: Any) -> None:
    """Schedule best-effort async `client.close()` with strong task retention until completion."""
    if client is None:
        return
    closer = getattr(client, "close", None)
    if not callable(closer):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    try:
        coro_or_res = closer()
        if not asyncio.iscoroutine(coro_or_res):
            return
        task = loop.create_task(coro_or_res)
    except Exception as exc:
        logger.debug("Failed scheduling async client close: %s", exc)
        return
    _PENDING_CLOSE_TASKS.add(task)

    def _on_done(done_task: asyncio.Task[Any]) -> None:
        _PENDING_CLOSE_TASKS.discard(done_task)
        if not done_task.cancelled():
            exc = done_task.exception()
            if exc is not None:
                logger.debug("Async client close error ignored: %s", exc)

    task.add_done_callback(_on_done)


__all__ = [
    "resolve_catalog_api_key",
    "resolve_catalog_model_spec",
    "resolve_catalog_wire_model",
    "resolve_provider_runtime_config",
    "resolve_provider_stream_config",
    "resolve_streaming_enabled",
    "schedule_async_client_close",
]
