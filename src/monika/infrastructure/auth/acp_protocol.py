# ==============================================================================
# Package: monika.infrastructure.auth
# File: acp_protocol.py
# ==============================================================================

"""
Protocol constants, model normalization, sandbox helpers, and payload codecs for Antigravity ACP Bridge.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sys as sys
import threading
from typing import Any, Callable
import uuid

from monika.core.llm.upstream_banner_guard import (
    classify_acp_system_banner,
    is_potential_banner_prefix,
    parse_reset_seconds as _parse_reset_seconds,
)
from monika.core.security.env_sanitizer import SAFE_SYSTEM_KEYS as _SHARED_SAFE_KEYS
from monika.infrastructure.auth.antigravity_bridge_launcher import (
    cleanup_ephemeral_session_artifacts,
    ensure_isolated_gemini_dir as _shared_ensure_isolated_gemini_dir,
    ensure_isolated_sandbox_dir as _shared_ensure_isolated_sandbox_dir,
)
from monika.infrastructure.auth.antigravity_bridge import (
    BRIDGE_PROTOCOL_VERSION,
    _build_agy_clean_env,
    find_agy_binary,
    get_antigravity_gemini_dir,
    get_antigravity_sandbox_dir,
    terminate_pid_tree,
)

logger = logging.getLogger(__name__)

PORT = int(os.environ.get("ANTIGRAVITY_PORT", 8877))
DEFAULT_TIMEOUT_SEC = max(10, int(os.environ.get("ANTIGRAVITY_TIMEOUT", 450)))
MAX_CONCURRENT_SESSIONS = max(1, min(4, int(os.environ.get("ANTIGRAVITY_MAX_CONCURRENT", 2))))
MAX_QUEUE_DEPTH = max(0, min(32, int(os.environ.get("ANTIGRAVITY_MAX_QUEUE", 12))))
BUSY_WAIT_SEC = max(0.5, min(600.0, float(os.environ.get("ANTIGRAVITY_BUSY_WAIT_SEC", 300.0))))
MIN_SPACING_SEC = max(0.0, float(os.environ.get("ANTIGRAVITY_MIN_SPACING_SEC", 1.5)))
SPACING_JITTER_SEC = max(0.0, float(os.environ.get("ANTIGRAVITY_SPACING_JITTER_SEC", 0.5)))
MAX_WORKER_REQUESTS = max(10, int(os.environ.get("ANTIGRAVITY_MAX_WORKER_REQUESTS", 100)))
MAX_BODY_BYTES = 16 * 1024 * 1024  # 16 MiB
ACP_CLIENT_NAME = os.environ.get("ANTIGRAVITY_ACP_CLIENT_NAME", "agy-acp").strip() or "agy-acp"
ACP_CLIENT_VERSION = os.environ.get("ANTIGRAVITY_ACP_CLIENT_VERSION", "1.0.0").strip() or "1.0.0"
MAX_REQUESTS_PER_HOUR = max(0, int(os.environ.get("ANTIGRAVITY_MAX_REQUESTS_PER_HOUR", 0)))
ANTIGRAVITY_AUTH_STDOUT_PREFIX = "Open the following link to authenticate the ACP server: "
PROFILE_HEADER = "X-Monika-Antigravity-Profile"
BRIDGE_VERSION_HEADER = "X-Monika-Bridge-Version"

_FALLBACK_ACP_MODELS: tuple[str, ...] = (
    "gemini-4-argon-low",
    "gemini-4-argon-medium",
    "gemini-4-argon-high",
    "gemini-4-carbon-low",
    "gemini-4-carbon-medium",
    "gemini-4-carbon-high",
    "gemini-4-hydrogen-low",
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-xhigh",
    "gemini-4-neon-low",
    "gemini-4-neon-medium",
    "gemini-4-neon-high",
    "gemini-4-neon-xhigh",
    "gemini-helium-low",
    "gemini-helium-medium",
    "gemini-helium-high",
    "gemini-helium-xhigh",
    "gemini-3.8-flash-low",
    "gemini-3.8-flash-medium",
    "gemini-3.8-flash-high",
)


def get_available_acp_models() -> list[str]:
    """Return live Antigravity ACP model IDs from UDMC ModelCatalogStore."""
    try:
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        ordered: list[str] = []
        seen: set[str] = set()
        for mid, spec in snap.document.models.items():
            if spec.status != "active" or spec.capabilities.model_class == "embedding":
                continue
            if spec.provider != "antigravity" and "antigravity" not in spec.provider_wire_models:
                continue
            candidate = (spec.provider_wire_models.get("antigravity") or spec.wire_model or mid).strip()
            if candidate and candidate not in seen:
                seen.add(candidate)
                ordered.append(candidate)
        if ordered:
            return ordered
    except Exception as exc:
        logger.debug("Dynamic ACP model catalog lookup skipped: %s", exc)
    return list(_FALLBACK_ACP_MODELS)


_EFFORT_LEVELS: frozenset[str] = frozenset({"low", "medium", "high", "xhigh"})

_EXTRA_SAFE_AGY_ENV_KEYS: frozenset[str] = frozenset(
    {
        "HOME",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
    }
)

_DATA_IMAGE_URL_RE = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:tool_call|json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


def _extract_model_family(model_id: str) -> str:
    """Collapse effort suffixes into the upstream quota family name."""
    lower = model_id.strip().lower()
    for suffix in ("-xhigh", "-high", "-medium", "-low"):
        if lower.endswith(suffix):
            return lower[: -len(suffix)]
    return lower


def resolve_model_with_effort(model: str, body: dict[str, Any] | None = None) -> tuple[str, str]:
    """
    Resolve client model identifier + reasoning_effort into a valid `agy` ACP modelId.

    Returns `(resolved_model_id, resolved_effort)`.
    """
    payload = body or {}
    clean = str(model or "gemini-3.8-flash").strip()
    for prefix in ("antigravity/", "antigravity:", "agy/", "agy:", "google/"):
        if clean.lower().startswith(prefix):
            clean = clean[len(prefix) :]
            break

    clean = re.sub(r"^(claude-(?:opus|sonnet)-5)\.5\b", r"\1-5", clean, flags=re.IGNORECASE)
    try:
        from monika.core.models.resolver import resolve_wire_model
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        wired = resolve_wire_model("antigravity", clean, snap)
        if wired:
            clean = wired
    except Exception as exc:
        logger.debug("Wire model resolution skipped for %s: %s", clean, exc)

    if clean.lower().endswith("-antigravity"):
        clean = clean[: -len("-antigravity")]
    lower = clean.lower()

    if lower in ("gemini-pro-orchestrator-g1-pro", "gemini-pro-orchestrator-neon"):
        return lower, "high"
    if lower in ("gpt-oss-120b", "gpt-oss-120b-medium"):
        return "gpt-oss-120b-medium", "medium"

    embedded_effort: str | None = None
    base_name = lower
    for suffix in ("-xhigh", "-high", "-medium", "-low"):
        if lower.endswith(suffix):
            embedded_effort = suffix[1:]
            base_name = lower[: -len(suffix)]
            break
    if base_name.endswith("-antigravity"):
        base_name = base_name[: -len("-antigravity")]
    if base_name == "gemini-4-helium":
        base_name = "gemini-helium"

    requested_effort = payload.get("reasoning_effort") or payload.get("effort")
    if not requested_effort and isinstance(payload.get("thinking"), dict):
        requested_effort = payload["thinking"].get("effort")

    raw_effort = str(requested_effort).strip().lower() if requested_effort else (embedded_effort or "medium")
    if raw_effort == "max":
        raw_effort = "xhigh"
    if raw_effort in ("minimal", "none", "off", "disabled"):
        raw_effort = "low"
    if raw_effort not in _EFFORT_LEVELS:
        raw_effort = embedded_effort or "medium"

    if raw_effort == "xhigh" and not any(k in base_name for k in ("hydrogen", "neon", "helium")):
        raw_effort = "high"

    return f"{base_name}-{raw_effort}", raw_effort


def resolve_model_family_and_effort(model: str, body: dict[str, Any] | None = None) -> tuple[str, str, str]:
    """Return `(base_family, resolved_effort, legacy_model_id)` for ACP `set_config_option` / `set_model`."""
    legacy_model_id, resolved_effort = resolve_model_with_effort(model, body)
    return _extract_model_family(legacy_model_id), resolved_effort, legacy_model_id


def build_clean_agy_env() -> dict[str, str]:
    """Construct a strict allowlist environment for `agy.exe` with zero Monika secrets."""
    return _build_agy_clean_env(extra_keys=_SHARED_SAFE_KEYS | _EXTRA_SAFE_AGY_ENV_KEYS)


def ensure_isolated_gemini_dir(base_dir: Path | None = None) -> Path:
    """Create isolated `--gemini-dir` overriding user settings with strict permission-deny defaults."""
    return _shared_ensure_isolated_gemini_dir(base_dir or get_antigravity_gemini_dir(), prune_existing=True)


def ensure_isolated_sandbox_dir(base_dir: Path | None = None) -> Path:
    """Create isolated sandbox working directory with no workspace rule files."""
    return _shared_ensure_isolated_sandbox_dir(base_dir or get_antigravity_sandbox_dir())


def write_bridge_token(target_dir: Path) -> str:
    """Generate and persist a per-boot random bearer token in the bridge runtime directory."""
    from monika.infrastructure.auth.antigravity_profiles import harden_private_path

    token = secrets.token_urlsafe(32)
    token_path = target_dir / ".bridge_token"
    fd = os.open(str(token_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    harden_private_path(token_path, is_dir=False)
    return token


def _write_pid_file(target_dir: Path) -> Path:
    from monika.infrastructure.auth.antigravity_profiles import harden_private_path

    pid_path = target_dir / ".bridge.pid"
    fd = os.open(str(pid_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, str(os.getpid()).encode("utf-8"))
    finally:
        os.close(fd)
    harden_private_path(pid_path, is_dir=False)
    return pid_path


def _kill_process_tree(pid: int | None) -> None:
    terminate_pid_tree(pid, kill_process_group=True)


def _is_quota_banner_text(text: str, usage: dict[str, Any] | None) -> tuple[bool, int]:
    """Detect upstream soft quota warning banners emitted by `agy` as assistant text."""
    stripped = (text or "").strip()
    if not stripped:
        return False, 0
    lower = stripped.lower()
    if "individual quota reached" in lower or (
        "upgrade your subscription" in lower and ("resets in" in lower or "quota" in lower)
    ):
        if usage is None or int(usage.get("outputTokens") or usage.get("output_tokens") or 0) == 0:
            return True, _parse_reset_seconds(stripped, default_sec=180)
    return False, 0


def _convert_messages_to_acp_prompt(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
    response_format: Any = None,
) -> list[dict[str, Any]]:
    """Transform OpenAI chat messages (including base64 images and tools) into ACP prompt blocks."""
    prompt_blocks: list[dict[str, Any]] = []
    text_sections: list[str] = []

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").strip().lower()
        content = msg.get("content")
        extracted_text_parts: list[str] = []

        if isinstance(content, str):
            extracted_text_parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                part_type = str(part.get("type") or "").lower()
                if part_type == "text":
                    txt = part.get("text")
                    if isinstance(txt, str) and txt:
                        extracted_text_parts.append(txt)
                elif part_type == "image_url":
                    img_obj = part.get("image_url")
                    url = img_obj.get("url", "") if isinstance(img_obj, dict) else str(img_obj or "")
                    data_match = _DATA_IMAGE_URL_RE.match(url.strip())
                    if data_match:
                        mime_type = data_match.group(1).lower()
                        b64_data = re.sub(r"\s+", "", data_match.group(2))
                        prompt_blocks.append({"type": "image", "mimeType": mime_type, "data": b64_data})
                    else:
                        extracted_text_parts.append("[Non-inline image omitted for SSRF safety]")

        if role == "assistant" and isinstance(msg.get("tool_calls"), list):
            for tc in msg["tool_calls"]:
                if isinstance(tc, dict):
                    fn = tc.get("function") or {}
                    extracted_text_parts.append(
                        f"```tool_call\n{json.dumps({'name': fn.get('name'), 'arguments': fn.get('arguments')})}\n```"
                    )

        body_text = "\n".join(p for p in extracted_text_parts if p).strip()
        if not body_text:
            continue

        if role in ("system", "developer"):
            text_sections.append(f"<system>\n{body_text}\n</system>")
        elif role == "assistant":
            text_sections.append(f"<assistant>\n{body_text}\n</assistant>")
        elif role == "tool":
            tool_name = msg.get("name") or msg.get("tool_call_id") or "tool"
            text_sections.append(f'<tool_result name="{tool_name}">\n{body_text}\n</tool_result>')
        else:
            text_sections.append(f"<user>\n{body_text}\n</user>")

    tools_active = bool(tools) and str(tool_choice or "").strip().lower() != "none"
    if tools_active and tools:
        schema_summary = json.dumps(tools, ensure_ascii=False)
        text_sections.append(
            "<tool_instructions>\n"
            "You are running inside a stateless trading sandbox with ZERO native IDE/CLI/OS tools.\n"
            "NEVER invoke native host tools (read_file, write_file, edit_file, run_command, terminal, browser, web_search).\n"
            "Available function schemas (JSON):\n"
            f"{schema_summary}\n\n"
            "If calling a function, respond using ONLY fenced ```tool_call blocks containing "
            '{"name": "<function_name>", "arguments": {<json_args>}}.\n'
            "</tool_instructions>"
        )
    elif isinstance(response_format, dict) and response_format.get("type") in ("json_object", "json_schema"):
        text_sections.append(
            "<output_format>\n"
            "You are running inside a stateless trading sandbox with ZERO native IDE/CLI/OS tools.\n"
            "NEVER invoke native host tools. Return strictly valid raw JSON matching the schema. Do not wrap in commentary.\n"
            "</output_format>"
        )

    combined_text = "\n\n".join(text_sections)
    return [{"type": "text", "text": combined_text}, *prompt_blocks]


def _extract_tool_calls(text: str) -> tuple[list[dict[str, Any]], str]:
    """Extract pseudo tool calls formatted in ```tool_call or JSON blocks."""
    if not text:
        return [], ""

    tool_calls: list[dict[str, Any]] = []
    spans_to_strip: list[tuple[int, int]] = []

    for match in _FENCE_RE.finditer(text):
        raw_inner = match.group(1).strip()
        if not raw_inner:
            continue
        try:
            parsed = json.loads(raw_inner)
        except json.JSONDecodeError:
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        matched_any = False
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("name"), str) and "arguments" in item:
                args_val = item["arguments"]
                args_str = args_val if isinstance(args_val, str) else json.dumps(args_val, ensure_ascii=False)
                tool_calls.append(
                    {
                        "id": f"call_{uuid.uuid4().hex[:16]}",
                        "type": "function",
                        "function": {"name": item["name"], "arguments": args_str},
                    }
                )
                matched_any = True
        if matched_any:
            spans_to_strip.append(match.span())

    if not spans_to_strip:
        return [], text

    pieces: list[str] = []
    cursor = 0
    for start, end in spans_to_strip:
        pieces.append(text[cursor:start])
        cursor = end
    pieces.append(text[cursor:])
    clean_text = re.sub(r"\n{3,}", "\n\n", "".join(pieces)).strip()
    return tool_calls, clean_text


def _normalize_usage(raw_usage: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize both camelCase ACP and snake_case usage dictionaries to OpenAI usage format."""
    if not isinstance(raw_usage, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    prompt_tokens = int(raw_usage.get("inputTokens") or raw_usage.get("input_tokens") or 0)
    completion_tokens = int(raw_usage.get("outputTokens") or raw_usage.get("output_tokens") or 0)
    cached_tokens = int(raw_usage.get("cachedReadTokens") or raw_usage.get("cache_read_tokens") or 0)
    thinking_tokens = int(raw_usage.get("thoughtTokens") or raw_usage.get("thinking_tokens") or 0)
    total_tokens = int(
        raw_usage.get("totalTokens") or raw_usage.get("total_tokens") or (prompt_tokens + completion_tokens)
    )
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "prompt_tokens_details": {"cached_tokens": cached_tokens},
        "completion_tokens_details": {"reasoning_tokens": thinking_tokens},
    }


def _select_deny_option(options: list[dict[str, Any]]) -> dict[str, Any]:
    """Fail-closed permission responder choosing reject_always -> reject_once -> cancelled."""
    for target_kind in ("reject_always", "reject_once"):
        for opt in options:
            if isinstance(opt, dict) and opt.get("kind") == target_kind and opt.get("optionId"):
                return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}


def format_blocked_tool_error(update: dict[str, Any]) -> str:
    """Build a concise fail-closed 502 error message identifying any attempted native ACP tool."""
    base = "Unexpected tool invocation blocked in stateless trading sandbox"
    title = update.get("title") or update.get("toolName") or update.get("name")
    kind = update.get("kind") or update.get("toolCallId")
    details = [f"{k}={v.strip()}" for k, v in (("tool", title), ("kind", kind)) if isinstance(v, str) and v.strip()]
    return f"{base} ({', '.join(details)})" if details else base


@dataclass
class BridgeUpstreamError(Exception):
    """Normalized bridge failure mapped directly to fail-closed HTTP codes."""

    http_status: int
    message: str
    retry_after: int | None = None
    model_family: str | None = None
    rpc_code: int | None = None


def map_acp_rpc_error(err_obj: Any, model_id: str | None = None) -> tuple[BridgeUpstreamError, bool, bool]:
    """Classify an ACP JSON-RPC error object into `(error, mark_unauthenticated, trip_auth_halt)`."""
    msg = str(err_obj.get("message") or err_obj) if isinstance(err_obj, dict) else str(err_obj)
    rpc_code = err_obj.get("code") if isinstance(err_obj, dict) and isinstance(err_obj.get("code"), int) else None
    lower = msg.lower()
    family = _extract_model_family(model_id) if model_id else None

    if any(tok in lower for tok in ("validation_required", "verification required", "account verification")):
        return (
            BridgeUpstreamError(
                403,
                "403 unauthorized: Antigravity account VALIDATION_REQUIRED — complete verification in Antigravity CLI/browser",
                model_family=family,
                rpc_code=rpc_code,
            ),
            True,
            True,
        )
    if any(tok in lower for tok in ("unauthenticated", "not logged in", "auth required", "401")) or (
        rpc_code == -32000 and "terminated unexpectedly" not in lower
    ):
        return (
            BridgeUpstreamError(
                401,
                "401 unauthorized: Antigravity CLI session unauthenticated",
                model_family=family,
                rpc_code=rpc_code,
            ),
            True,
            False,
        )
    if any(tok in lower for tok in ("permission_denied", "permission denied", "disabled", "entitle", "403")):
        return (
            BridgeUpstreamError(
                403,
                "403 permission denied: Antigravity model_entitlement halted by upstream",
                model_family=family,
                rpc_code=rpc_code,
            ),
            True,
            True,
        )
    if any(tok in lower for tok in ("resource_exhausted", "429", "rate limit", "too many requests", "quota")):
        retry_sec = _parse_reset_seconds(msg, default_sec=120)
        return (
            BridgeUpstreamError(
                429,
                "429 rate limit: Antigravity upstream model cooldown active",
                retry_after=retry_sec,
                model_family=family,
                rpc_code=rpc_code,
            ),
            False,
            False,
        )
    if any(tok in lower for tok in ("deadline_exceeded", "timed out", "timeout")):
        return (
            BridgeUpstreamError(
                504,
                "504 gateway timeout: Antigravity ACP execution deadline exceeded",
                model_family=family,
                rpc_code=rpc_code,
            ),
            False,
            False,
        )
    if any(tok in lower for tok in ("unknown model", "model not found", "invalid model", "unsupported model")):
        return (
            BridgeUpstreamError(
                404,
                f"404 model not found: Antigravity ACP upstream error: {msg}",
                model_family=family,
                rpc_code=rpc_code,
            ),
            False,
            False,
        )
    return (
        BridgeUpstreamError(502, f"Antigravity ACP upstream error: {msg}", model_family=family, rpc_code=rpc_code),
        False,
        False,
    )


def map_and_record_rpc_error(
    state: BridgeState,
    err_obj: Any,
    model_id: str | None = None,
    *,
    mapper: Callable[..., tuple[BridgeUpstreamError, bool, bool]] | None = None,
) -> BridgeUpstreamError:
    """Map an ACP JSON-RPC error object and latch auth/halt flags on BridgeState."""
    err, mark_unauth, trip_halt = (mapper or map_acp_rpc_error)(err_obj, model_id=model_id)
    if mark_unauth or trip_halt:
        with state.state_lock:
            if mark_unauth:
                state.authenticated = False
            if trip_halt:
                state.auth_halted = True
                state.auth_halt_reason = str(
                    err_obj.get("message") or err_obj if isinstance(err_obj, dict) else err_obj
                )
    return err


def raise_for_upstream_turn_outcome(
    *,
    state: BridgeState,
    model_id: str,
    full_text: str,
    raw_usage: Any,
    stop_reason: str,
    inspect_db_error: Callable[[], tuple[int, str, int | None] | None],
) -> None:
    """Detect upstream banners, quota messages, or SQLite 403 halts and raise BridgeUpstreamError."""
    family = _extract_model_family(model_id)
    is_quota_banner, retry_sec = _is_quota_banner_text(full_text, raw_usage)
    system_banner = classify_acp_system_banner(full_text, raw_usage)
    if (
        stop_reason == "refusal"
        or not full_text.strip()
        or full_text.lstrip().startswith("\u26a0")
        or is_quota_banner
        or system_banner is not None
    ):
        db_err = inspect_db_error()
        if db_err is not None:
            db_status, db_msg, db_retry = db_err
            if db_status == 403:
                with state.state_lock:
                    state.authenticated = False
                    state.auth_halted = True
                    state.auth_halt_reason = db_msg
            raise BridgeUpstreamError(db_status, db_msg, retry_after=db_retry, model_family=family)
    if system_banner is not None:
        b_status, b_msg, b_retry, b_unauth, b_halt = system_banner
        if b_unauth:
            with state.state_lock:
                state.authenticated = False
                if b_halt:
                    state.auth_halted = True
                    state.auth_halt_reason = b_msg
        raise BridgeUpstreamError(b_status, b_msg, retry_after=b_retry, model_family=family)
    if is_quota_banner:
        raise BridgeUpstreamError(
            429,
            "429 rate limit: Antigravity upstream model cooldown active",
            retry_after=retry_sec,
            model_family=family,
        )


@dataclass
class ACPTurnResult:
    """Completed ACP turn result."""

    text: str
    reasoning: str
    usage: dict[str, Any]
    permission_denied_count: int = 0
    stop_reason: str = "end_turn"


@dataclass
class BridgeState:
    """Mutable coordinator state for bounded concurrency, pacing, cooldowns, and health latch."""

    execution_sem: threading.BoundedSemaphore = field(
        default_factory=lambda: threading.BoundedSemaphore(MAX_CONCURRENT_SESSIONS)
    )
    admission_sem: threading.BoundedSemaphore = field(
        default_factory=lambda: threading.BoundedSemaphore(MAX_CONCURRENT_SESSIONS + MAX_QUEUE_DEPTH)
    )
    state_lock: threading.Lock = field(default_factory=threading.Lock)
    auth_halted: bool = False
    auth_halt_reason: str = ""
    global_cooldown_until: float = 0.0
    model_cooldowns: dict[str, float] = field(default_factory=dict)
    next_start_mono: float = 0.0
    authenticated: bool = False
    tier: str | None = None
    available_models: list[str] = field(default_factory=get_available_acp_models)
    agy_path: str | None = None
    family_hourly_timestamps: dict[str, collections.deque[float]] = field(default_factory=dict)
    profile_id: str = "default"
    auth_method: str = "oauth-personal"
    storage_mode: str = "isolated_file"


__all__ = [
    "ACP_CLIENT_NAME",
    "ACP_CLIENT_VERSION",
    "ACPTurnResult",
    "ANTIGRAVITY_AUTH_STDOUT_PREFIX",
    "BRIDGE_PROTOCOL_VERSION",
    "BRIDGE_VERSION_HEADER",
    "BUSY_WAIT_SEC",
    "BridgeState",
    "BridgeUpstreamError",
    "DEFAULT_TIMEOUT_SEC",
    "MAX_BODY_BYTES",
    "MAX_CONCURRENT_SESSIONS",
    "MAX_QUEUE_DEPTH",
    "MAX_REQUESTS_PER_HOUR",
    "MAX_WORKER_REQUESTS",
    "MIN_SPACING_SEC",
    "PORT",
    "PROFILE_HEADER",
    "SPACING_JITTER_SEC",
    "_convert_messages_to_acp_prompt",
    "_extract_model_family",
    "_extract_tool_calls",
    "_is_quota_banner_text",
    "_kill_process_tree",
    "_normalize_usage",
    "_parse_reset_seconds",
    "_select_deny_option",
    "_write_pid_file",
    "build_clean_agy_env",
    "classify_acp_system_banner",
    "cleanup_ephemeral_session_artifacts",
    "ensure_isolated_gemini_dir",
    "ensure_isolated_sandbox_dir",
    "find_agy_binary",
    "format_blocked_tool_error",
    "get_antigravity_gemini_dir",
    "get_antigravity_sandbox_dir",
    "get_available_acp_models",
    "is_potential_banner_prefix",
    "map_acp_rpc_error",
    "map_and_record_rpc_error",
    "raise_for_upstream_turn_outcome",
    "resolve_model_family_and_effort",
    "resolve_model_with_effort",
    "write_bridge_token",
]
