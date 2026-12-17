# ==============================================================================
# File: infrastructure/discovery/harness_probes.py
# ==============================================================================

"""
Harness Discovery Probes for OpenCode (Cloud HTTP + Local CLI + ACP Options)
and Antigravity (Offline-Safe Local Bridge HTTP without Subprocess Spawning).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
import json
import logging
import re
import subprocess
from typing import Optional

from monika.core.models.resolver import infer_opencode_dialect, resolve_effective_base_url
from monika.core.models.schema import ProviderSpec
from monika.core.security.log_redactor import redact_sensitive_text
from monika.domain.ports.model_discovery_port import DiscoveredModelRecord, ProviderDiscoveryResult
from monika.infrastructure.auth import antigravity_bridge as _antigravity_bridge
from monika.infrastructure.discovery.base import (
    HttpFetcher,
    now_utc_iso,
    resolve_credential,
    safe_http_get_json,
)
from monika.infrastructure.providers.opencode.acp_sandbox import build_clean_opencode_env, find_opencode_binary

logger = logging.getLogger("TradingAgent.Discovery.Harness")

CliRunner = Callable[[list[str], dict[str, str], float], Awaitable[tuple[int, str, str]]]
AcpLister = Callable[[ProviderSpec, float], Awaitable[Sequence[str | dict[str, object]]]]

_CLI_MODEL_LINE_RE = re.compile(r"^(?:opencode/)?([a-z0-9][a-z0-9._:/-]{1,120})\b", re.IGNORECASE)
_CLI_CTX_RE = re.compile(r"(?:context|ctx)\s*[:=]\s*(\d+)", re.IGNORECASE)
_CLI_OUT_RE = re.compile(r"(?:output|max_output)\s*[:=]\s*(\d+)", re.IGNORECASE)


async def _default_cli_runner(cmd: list[str], env: dict[str, str], timeout: float) -> tuple[int, str, str]:
    def _run_sync() -> tuple[int, str, str]:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    return await asyncio.to_thread(_run_sync)


def _clamp_limit(raw: object, default: int, *, minimum: int, maximum: int) -> int:
    if isinstance(raw, bool) or raw is None:
        return default
    if isinstance(raw, (int, float, str)):
        try:
            val = int(float(raw))
        except ValueError, OverflowError:
            return default
        if val <= 0:
            return default
        return max(minimum, min(maximum, val))
    return default


def _build_opencode_entry(
    provider: ProviderSpec,
    wire_model: str,
    *,
    source_kind: str,
    display_name: Optional[str] = None,
    context_window: Optional[int] = None,
    max_output_tokens: Optional[int] = None,
    reasoning_supported: Optional[bool] = None,
    vision: Optional[bool] = None,
    is_free_override: Optional[bool] = None,
    zdr: Optional[bool] = None,
) -> DiscoveredModelRecord:
    clean_wire = wire_model.removeprefix("opencode/").removeprefix("opencode_go/").strip()
    low = clean_wire.lower()
    dialect = infer_opencode_dialect(clean_wire)
    if is_free_override is not None:
        is_free = is_free_override
    else:
        is_free = low.endswith("-free") or provider.plan == "free"

    billing = "subscription" if provider.plan == "go" else ("free" if is_free else "per_token")
    inferred_reason = (
        reasoning_supported
        if reasoning_supported is not None
        else any(tok in low for tok in ("thinking", "reason", "opus", "sonnet", "gemini", "gpt-5", "r1", "kimi"))
    )
    return DiscoveredModelRecord(
        id=f"{provider.id}/{clean_wire}",
        provider=provider.id,
        wire_model=clean_wire,
        display_name=display_name or clean_wire,
        context_window=_clamp_limit(context_window, provider.default_context_window, minimum=1024, maximum=10_000_000),
        max_output_tokens=_clamp_limit(
            max_output_tokens, provider.default_max_output_tokens, minimum=64, maximum=2_000_000
        ),
        supports_vision=bool(vision) if vision is not None else dialect in ("generate-content", "messages"),
        supports_reasoning=bool(inferred_reason),
        reasoning_style="effort" if inferred_reason else "none",
        default_effort="medium" if inferred_reason else "none",
        wire_dialect=dialect,
        is_free=is_free,
        free_tier_eligible=is_free,
        billing_mode=billing,
        zdr=bool(zdr) if zdr is not None else bool(provider.zdr_only),
        source_kind=source_kind,
    )


def _extract_opencode_http_entries(provider: ProviderSpec, payload: object) -> list[DiscoveredModelRecord]:
    rows: list[dict[str, object]] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            rows = [r for r in payload["data"] if isinstance(r, dict)]
        elif isinstance(payload.get("models"), dict):
            for k, val in payload["models"].items():
                if isinstance(val, dict):
                    rows.append({"id": k, **val})
        elif isinstance(payload.get("models"), list):
            rows = [r for r in payload["models"] if isinstance(r, dict)]
    elif isinstance(payload, list):
        rows = [r for r in payload if isinstance(r, dict)]

    out: list[DiscoveredModelRecord] = []
    for row in rows:
        raw_id = str(row.get("id") or row.get("name") or "").strip()
        if not raw_id:
            continue
        raw_limit = row.get("limit")
        limit_obj: dict[str, object] = raw_limit if isinstance(raw_limit, dict) else {}
        raw_cost = row.get("cost")
        cost_obj: dict[str, object] = raw_cost if isinstance(raw_cost, dict) else {}
        is_free_flag: Optional[bool] = None
        if isinstance(row.get("is_free"), bool):
            is_free_flag = bool(row["is_free"])
        elif cost_obj and cost_obj.get("input") == 0 and cost_obj.get("output") == 0:
            is_free_flag = True
        out.append(
            _build_opencode_entry(
                provider,
                raw_id,
                source_kind="opencode_http",
                display_name=str(row.get("name") or raw_id),
                context_window=_clamp_limit(
                    row.get("context_length") or limit_obj.get("context"),
                    provider.default_context_window,
                    minimum=1024,
                    maximum=10_000_000,
                ),
                max_output_tokens=_clamp_limit(
                    row.get("max_output_tokens") or limit_obj.get("output"),
                    provider.default_max_output_tokens,
                    minimum=64,
                    maximum=2_000_000,
                ),
                reasoning_supported=bool(row["reasoning"]) if isinstance(row.get("reasoning"), bool) else None,
                vision=bool(row.get("attachment")) if isinstance(row.get("attachment"), bool) else None,
                is_free_override=is_free_flag,
                zdr=bool(row["zdr"]) if isinstance(row.get("zdr"), bool) else None,
            )
        )
    return out


def _parse_opencode_cli_output(provider: ProviderSpec, stdout_text: str) -> list[DiscoveredModelRecord]:
    stripped = stdout_text.strip()
    if not stripped:
        return []
    if stripped.startswith(("{", "[")):
        try:
            decoded = json.loads(stripped)
            return [
                DiscoveredModelRecord(
                    id=e.id,
                    provider=e.provider,
                    wire_model=e.wire_model,
                    display_name=e.display_name,
                    context_window=e.context_window,
                    max_output_tokens=e.max_output_tokens,
                    supports_vision=e.supports_vision,
                    supports_reasoning=e.supports_reasoning,
                    reasoning_style=e.reasoning_style,
                    default_effort=e.default_effort,
                    wire_dialect=e.wire_dialect,
                    is_free=e.is_free,
                    free_tier_eligible=e.free_tier_eligible,
                    billing_mode=e.billing_mode,
                    zdr=e.zdr,
                    source_kind="opencode_cli",
                )
                for e in _extract_opencode_http_entries(provider, decoded)
            ]
        except json.JSONDecodeError:
            logger.debug("OpenCode CLI output was not valid JSON; using structured line parser")

    entries: list[DiscoveredModelRecord] = []
    current_wire: Optional[str] = None
    current_ctx: Optional[int] = None
    current_out: Optional[int] = None

    def _flush() -> None:
        if current_wire:
            entries.append(
                _build_opencode_entry(
                    provider,
                    current_wire,
                    source_kind="opencode_cli",
                    context_window=current_ctx,
                    max_output_tokens=current_out,
                )
            )

    for line in stripped.splitlines():
        raw_line = line.rstrip()
        if not raw_line.strip():
            continue
        if not raw_line[0].isspace():
            match = _CLI_MODEL_LINE_RE.match(raw_line.strip())
            if match:
                _flush()
                current_wire = match.group(1)
                current_ctx = None
                current_out = None
                continue
        if current_wire:
            m_ctx = _CLI_CTX_RE.search(raw_line)
            if m_ctx:
                current_ctx = int(m_ctx.group(1))
            m_out = _CLI_OUT_RE.search(raw_line)
            if m_out:
                current_out = int(m_out.group(1))
    _flush()
    return entries


async def probe_opencode_models(
    provider: ProviderSpec,
    *,
    fetcher: HttpFetcher = safe_http_get_json,
    cli_runner: Optional[CliRunner] = None,
    acp_lister: Optional[AcpLister] = None,
    include_cli: bool = True,
    timeout: float = 15.0,
) -> ProviderDiscoveryResult:
    """Merge OpenCode models from Cloud HTTP -> Local CLI `--verbose` -> ACP `configOptions`."""
    merged: dict[str, DiscoveredModelRecord] = {}
    sources_used: list[str] = []
    errors: list[str] = []
    api_key = resolve_credential(provider.api_key_env, provider.fallback_api_key_envs)

    # 1. Cloud HTTP Console/OpenAI models endpoint (highest metadata richness)
    http_url = provider.discovery.models_endpoint or "https://opencode.ai/console/api/v1/models"
    http_headers = dict(provider.default_headers)
    if api_key:
        http_headers["Authorization"] = f"Bearer {api_key}"
    resp = await fetcher(http_url, http_headers, provider.allow_local_endpoint, timeout)
    if not resp.error and resp.payload is not None:
        http_entries = _extract_opencode_http_entries(provider, resp.payload)
        if http_entries:
            sources_used.append("opencode_http")
        for entry in http_entries:
            merged[entry.wire_model.lower()] = entry
    elif resp.error:
        errors.append(f"http:{redact_sensitive_text(resp.error)}")

    # 2. Local OpenCode CLI (`opencode models --verbose`) under sanitized isolated env
    if include_cli:
        binary = find_opencode_binary(provider.cli_path)
        if binary:
            runner = cli_runner or _default_cli_runner
            clean_env = build_clean_opencode_env(in_memory_db=True, api_key=api_key)
            try:
                rc, stdout_text, stderr_text = await runner(
                    [binary, "models", "--verbose"], clean_env, min(float(timeout), 15.0)
                )
                if rc == 0:
                    cli_entries = _parse_opencode_cli_output(provider, stdout_text)
                    if cli_entries:
                        sources_used.append("opencode_cli")
                    for entry in cli_entries:
                        merged.setdefault(entry.wire_model.lower(), entry)
                else:
                    errors.append(f"cli_exit_{rc}:{redact_sensitive_text(stderr_text[:120])}")
            except asyncio.CancelledError:
                raise
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                errors.append(f"cli:{redact_sensitive_text(str(exc))}")

    # 3. Optional ACP session configOptions model list
    if acp_lister is not None:
        try:
            raw_acp = await acp_lister(provider, timeout)
            acp_added = False
            for item in raw_acp:
                wid = str(item.get("value") or item.get("id") or "") if isinstance(item, dict) else str(item)
                wid = wid.strip()
                if wid:
                    entry = _build_opencode_entry(provider, wid, source_kind="opencode_acp")
                    merged.setdefault(entry.wire_model.lower(), entry)
                    acp_added = True
            if acp_added:
                sources_used.append("opencode_acp")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors.append(f"acp:{redact_sensitive_text(str(exc))}")

    ordered = tuple(merged[k] for k in sorted(merged))
    if sources_used:
        return ProviderDiscoveryResult(
            provider_id=provider.id,
            status="ok",
            models=ordered,
            fetched_at=now_utc_iso(),
            error="; ".join(errors) if errors else None,
            sources_used=tuple(sources_used),
        )

    status = "offline" if not errors or all("http:" in e for e in errors) else "error"
    return ProviderDiscoveryResult(
        provider_id=provider.id,
        status=status,
        models=(),
        fetched_at=now_utc_iso(),
        error="; ".join(errors) if errors else "opencode_sources_unavailable",
    )


async def probe_antigravity_models(
    provider: ProviderSpec,
    *,
    fetcher: HttpFetcher = safe_http_get_json,
    timeout: float = 10.0,
) -> ProviderDiscoveryResult:
    """
    Offline-safe Antigravity discovery against running localhost bridge HTTP API.

    NEVER spawns `agy` CLI subprocesses; returns `status='offline'` cleanly when
    the bridge is stopped or uninitialized so active catalog entries stay untouched.
    """
    explicit_ep = provider.discovery.models_endpoint
    eff_base = (resolve_effective_base_url(provider) or "http://127.0.0.1:8877/v1").rstrip("/")
    token = _antigravity_bridge.get_antigravity_bridge_token() or resolve_credential(
        provider.api_key_env, provider.fallback_api_key_envs
    )
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    profile_targets: list[tuple[str, bool]] = []
    enabled_profiles = {pid: prof for pid, prof in provider.profiles.items() if prof.enabled}
    if enabled_profiles:
        for pid in sorted(enabled_profiles):
            prof = enabled_profiles[pid]
            free_tier = prof.auth_method in ("oauth-personal", "oauth-business")
            profile_targets.append((pid, free_tier))
    else:
        profile_targets.append(("default", True))

    merged: dict[str, DiscoveredModelRecord] = {}
    sources_used: list[str] = []
    errors: list[str] = []

    for prof_id, is_oauth_free in profile_targets:
        if explicit_ep:
            target_url = explicit_ep
        else:
            base_models = f"{eff_base}/models"
            target_url = base_models if prof_id == "default" else f"{base_models}?profile={prof_id}"
        resp = await fetcher(target_url, headers, provider.allow_local_endpoint, timeout)
        if resp.error or not isinstance(resp.payload, dict):
            errors.append(f"{prof_id}:{redact_sensitive_text(resp.error or f'HTTP {resp.status}')}")
            continue
        raw_data = resp.payload.get("data")
        if not isinstance(raw_data, list):
            errors.append(f"{prof_id}:missing_data_list")
            continue
        sources_used.append(f"antigravity_bridge:{prof_id}")
        for row in raw_data:
            if not isinstance(row, dict):
                continue
            mid = str(row.get("id") or "").strip()
            if not mid:
                continue
            low = mid.lower()
            thinking = (
                "thinking" in low or "gemini-2.5" in low or "gemini-3" in low or "gemini-4" in low or "claude" in low
            )
            merged.setdefault(
                mid.lower(),
                DiscoveredModelRecord(
                    id=mid,
                    provider=provider.id,
                    wire_model=mid,
                    display_name=mid,
                    context_window=1_048_576 if "gemini" in low else 200_000,
                    max_output_tokens=65536 if "gemini" in low else 16384,
                    supports_vision=True,
                    supports_reasoning=thinking,
                    reasoning_style="budget" if thinking else "none",
                    default_effort="high" if "thinking" in low else ("medium" if thinking else "none"),
                    is_free=is_oauth_free,
                    free_tier_eligible=is_oauth_free,
                    billing_mode="subscription" if is_oauth_free else "per_token",
                    source_kind="antigravity_bridge",
                ),
            )

    if sources_used and merged:
        return ProviderDiscoveryResult(
            provider_id=provider.id,
            status="ok",
            models=tuple(merged[k] for k in sorted(merged)),
            fetched_at=now_utc_iso(),
            error="; ".join(errors) if errors else None,
            sources_used=tuple(sources_used),
        )

    return ProviderDiscoveryResult(
        provider_id=provider.id,
        status="offline",
        models=(),
        fetched_at=now_utc_iso(),
        error="; ".join(errors) if errors else "antigravity_bridge_offline",
    )


__all__ = [
    "AcpLister",
    "CliRunner",
    "probe_antigravity_models",
    "probe_opencode_models",
]
