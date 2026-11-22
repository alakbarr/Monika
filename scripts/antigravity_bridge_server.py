# ==============================================================================
# File: scripts/antigravity_bridge_server.py
# ==============================================================================

"""
Hardened Local OpenAI-Compatible HTTP -> Official Antigravity ACP Bridge.

Transports requests strictly via the official `agy acp --include-default-customizations=false
--gemini-dir <isolated_dir> --sandbox --stdio` JSON-RPC 2.0 protocol with:
- Full process-environment allowlist scrubbing (zero trading/broker secret leakage)
- Isolated temp workspace (`AGENTS.md`/`GEMINI.md`) and permission-deny settings override
- Strict server-request permission rejection (`reject_always`/`reject_once`/`cancelled`)
- Dedicated stdout demultiplexer & stderr drainer threads with atomic `worker_epoch` guards
- Strictly stateless per-request ACP sessions (`session/new -> set_model -> prompt -> close`)
- Serial concurrency gate + anti-ban pacing + immediate HTTP 429 shedding for overflow
- Per-boot local bearer token auth (`Authorization: Bearer <token>`) and zero wildcard CORS
"""

from __future__ import annotations

import atexit
import collections
from dataclasses import dataclass, field
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import queue
import random
import re
import secrets
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_ROOT = REPO_ROOT / "src"
if _SRC_ROOT.is_dir() and str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

try:
    from monika.core.security.env_sanitizer import SAFE_SYSTEM_KEYS as _SHARED_SAFE_KEYS
    from monika.infrastructure.auth.antigravity_bridge import (
        BRIDGE_PROTOCOL_VERSION,
        find_agy_binary,
        get_antigravity_gemini_dir,
        get_antigravity_sandbox_dir,
    )
except ImportError:  # Standalone execution fallback without package root on PYTHONPATH
    BRIDGE_PROTOCOL_VERSION = "2.0.0"
    _SHARED_SAFE_KEYS = frozenset(
        {
            "PATH",
            "PATHEXT",
            "SYSTEMROOT",
            "COMSPEC",
            "TEMP",
            "TMP",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "LC_CTYPE",
            "TERM",
            "TZ",
            "WINDIR",
            "OS",
            "PROCESSOR_ARCHITECTURE",
            "NUMBER_OF_PROCESSORS",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "COMMONPROGRAMFILES",
        }
    )

    def find_agy_binary() -> Path | None:
        env_override = os.environ.get("ANTIGRAVITY_CLI_PATH", "").strip()
        if env_override and Path(env_override).is_file():
            return Path(env_override)
        for name in ("agy.exe", "agy") if sys.platform == "win32" else ("agy",):
            hit = shutil.which(name)
            if hit and Path(hit).is_file():
                return Path(hit)
        return None

    def get_antigravity_sandbox_dir() -> Path:
        return REPO_ROOT / "data" / "run" / "antigravity" / "sandbox"

    def get_antigravity_gemini_dir() -> Path:
        return REPO_ROOT / "data" / "run" / "antigravity" / "gemini"


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [AntigravityACPBridge] %(message)s",
)
logger = logging.getLogger("monika.antigravity_bridge")

PORT = int(os.environ.get("ANTIGRAVITY_PORT", 8877))
DEFAULT_TIMEOUT_SEC = max(10, int(os.environ.get("ANTIGRAVITY_TIMEOUT", 420)))
MAX_CONCURRENT_SESSIONS = max(1, min(4, int(os.environ.get("ANTIGRAVITY_MAX_CONCURRENT", 2))))
MAX_QUEUE_DEPTH = max(0, min(16, int(os.environ.get("ANTIGRAVITY_MAX_QUEUE", 4))))
BUSY_WAIT_SEC = max(0.5, min(240.0, float(os.environ.get("ANTIGRAVITY_BUSY_WAIT_SEC", 120.0))))
MIN_SPACING_SEC = max(0.0, float(os.environ.get("ANTIGRAVITY_MIN_SPACING_SEC", 1.5)))
SPACING_JITTER_SEC = max(0.0, float(os.environ.get("ANTIGRAVITY_SPACING_JITTER_SEC", 0.5)))
MAX_WORKER_REQUESTS = max(10, int(os.environ.get("ANTIGRAVITY_MAX_WORKER_REQUESTS", 100)))
MAX_BODY_BYTES = 16 * 1024 * 1024  # 16 MiB
ACP_CLIENT_NAME = os.environ.get("ANTIGRAVITY_ACP_CLIENT_NAME", "agy-acp").strip() or "agy-acp"
ACP_CLIENT_VERSION = os.environ.get("ANTIGRAVITY_ACP_CLIENT_VERSION", "1.0.0").strip() or "1.0.0"
MAX_REQUESTS_PER_HOUR = max(0, int(os.environ.get("ANTIGRAVITY_MAX_REQUESTS_PER_HOUR", 0)))

AVAILABLE_ACP_MODELS: tuple[str, ...] = (
    "gemini-4-argon-low",
    "gemini-4-argon-medium",
    "gemini-4-argon-high",
    "gemini-4-hydrogen-low",
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-xhigh",
    "gemini-4-neon-low",
    "gemini-4-neon-medium",
    "gemini-4-neon-high",
    "gemini-4-neon-xhigh",
    "gemini-pro-orchestrator-g1-pro",
    "gemini-pro-orchestrator-neon",
    "gemini-3.8-flash-low",
    "gemini-3.8-flash-medium",
    "gemini-3.8-flash-high",
    "claude-opus-5-5-low",
    "claude-opus-5-5-medium",
    "claude-opus-5-5-high",
    "claude-sonnet-5-5-low",
    "claude-sonnet-5-5-medium",
    "claude-sonnet-5-5-high",
    "gpt-oss-120b-medium",
)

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
_RESET_IN_RE = re.compile(r"resets\s+in\s+(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", re.IGNORECASE)

_BRIDGE_AUTH_TOKEN: str | None = None
_SERVER_START_TIME = time.monotonic()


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

    if raw_effort == "xhigh" and not any(k in base_name for k in ("hydrogen", "neon")):
        raw_effort = "high"

    return f"{base_name}-{raw_effort}", raw_effort


def build_clean_agy_env() -> dict[str, str]:
    """Construct a strict allowlist environment for `agy.exe` with zero Monika secrets."""
    allowed_keys = set(_SHARED_SAFE_KEYS) | set(_EXTRA_SAFE_AGY_ENV_KEYS)
    clean_env: dict[str, str] = {}
    for key in allowed_keys:
        value = os.environ.get(key)
        if value is not None and value != "":
            clean_env[key] = value
    return clean_env


def cleanup_ephemeral_session_artifacts(gemini_dir: Path, session_id: str | None = None) -> None:
    """Prune ephemeral ACP conversation DBs and brain directories under the isolated `--gemini-dir`."""
    cli_dir = gemini_dir / "antigravity-cli"
    conv_dir = cli_dir / "conversations"
    brain_dir = cli_dir / "brain"

    if session_id is not None:
        clean_sid = session_id.strip()
        if not clean_sid or "/" in clean_sid or "\\" in clean_sid or ".." in clean_sid:
            return
        for suffix in (".db", ".db-wal", ".db-shm"):
            try:
                (conv_dir / f"{clean_sid}{suffix}").unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(brain_dir / clean_sid, ignore_errors=True)
        return

    if conv_dir.is_dir():
        for db_path in conv_dir.glob("*.db*"):
            try:
                if db_path.is_file():
                    db_path.unlink(missing_ok=True)
            except OSError:
                pass
    if brain_dir.is_dir():
        for child in brain_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink(missing_ok=True)
                except OSError:
                    pass


def ensure_isolated_gemini_dir(base_dir: Path | None = None) -> Path:
    """Create isolated `--gemini-dir` overriding user settings with strict permission-deny defaults."""
    gemini_dir = base_dir or get_antigravity_gemini_dir()
    cli_dir = gemini_dir / "antigravity-cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    settings_path = cli_dir / "settings.json"
    isolated_settings = {
        "agentMode": "default",
        "toolPermission": "request-review",
        "enableTerminalSandbox": True,
        "allowNonWorkspaceAccess": False,
        "includeDefaultCustomizations": False,
        "notifications": False,
    }
    settings_path.write_text(json.dumps(isolated_settings, indent=2), encoding="utf-8")
    cleanup_ephemeral_session_artifacts(gemini_dir)
    return gemini_dir


def ensure_isolated_sandbox_dir(base_dir: Path | None = None) -> Path:
    """Create isolated sandbox working directory with no workspace rule files."""
    sandbox_dir = base_dir or get_antigravity_sandbox_dir()
    sandbox_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        for d in (sandbox_dir.parent, sandbox_dir):
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass
    for doc_name in ("AGENTS.md", "GEMINI.md"):
        (sandbox_dir / doc_name).unlink(missing_ok=True)
    return sandbox_dir


def write_bridge_token(sandbox_dir: Path) -> str:
    """Generate and persist a per-boot random bearer token in the isolated sandbox directory."""
    token = secrets.token_urlsafe(32)
    token_path = sandbox_dir / ".bridge_token"
    fd = os.open(str(token_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    if sys.platform != "win32":
        try:
            os.chmod(token_path, 0o600)
        except OSError:
            pass
    return token


def _write_pid_file(sandbox_dir: Path) -> Path:
    pid_path = sandbox_dir / ".bridge.pid"
    fd = os.open(str(pid_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, str(os.getpid()).encode("utf-8"))
    finally:
        os.close(fd)
    if sys.platform != "win32":
        try:
            os.chmod(pid_path, 0o600)
        except OSError:
            pass
    return pid_path


def _kill_process_tree(pid: int | None) -> None:
    if not pid or pid <= 0 or pid == os.getpid():
        return
    try:
        if sys.platform == "win32":
            taskkill_exe = shutil.which("taskkill") or r"C:\Windows\System32\taskkill.exe"
            subprocess.run(
                [taskkill_exe, "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        else:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass


def _parse_reset_seconds(text: str, default_sec: int = 120) -> int:
    match = _RESET_IN_RE.search(text or "")
    if not match:
        return default_sec
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    total = hours * 3600 + minutes * 60 + seconds
    return max(30, min(total, 1800))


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
            "Available function schemas (JSON):\n"
            f"{schema_summary}\n\n"
            "If calling a function, respond using ONLY fenced ```tool_call blocks containing "
            '{"name": "<function_name>", "arguments": {<json_args>}}.\n'
            "</tool_instructions>"
        )
    elif isinstance(response_format, dict) and response_format.get("type") in ("json_object", "json_schema"):
        text_sections.append(
            "<output_format>\n"
            "Return strictly valid raw JSON matching the schema. Do not wrap in commentary.\n"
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


@dataclass
class BridgeUpstreamError(Exception):
    """Normalized bridge failure mapped directly to fail-closed HTTP codes."""

    http_status: int
    message: str
    retry_after: int | None = None
    model_family: str | None = None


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
    available_models: list[str] = field(default_factory=lambda: list(AVAILABLE_ACP_MODELS))
    agy_path: str | None = None
    family_hourly_timestamps: dict[str, collections.deque[float]] = field(default_factory=dict)


class AntigravityACPWorker:
    """
    Persistent stdio JSON-RPC 2.0 ACP worker wrapping `agy acp --sandbox --stdio --process-per-session`.

    Supports bounded concurrent session turns (`N=2` default) with atomic `_active_turns` /
    `_recycle_pending` lifecycle gating, single per-turn FIFO event queues, `worker_epoch` kill-race
    guards, and strict permission refusal.
    """

    def __init__(self, state: BridgeState, max_requests: int = MAX_WORKER_REQUESTS) -> None:
        self._state = state
        self._max_requests = max_requests
        self._lifecycle_lock = threading.RLock()
        self._lifecycle_cond = threading.Condition(self._lifecycle_lock)
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._epoch: int = 0
        self._request_id: int = 0
        self._requests_served: int = 0
        self._active_turns: int = 0
        self._recycle_pending: bool = False
        self._initialized: bool = False
        self._pending_rpc: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._turn_queues: dict[str, queue.Queue[tuple[str, Any]]] = {}
        self._turn_rpc_to_sid: dict[int, str] = {}
        self._stderr_lines: collections.deque[str] = collections.deque(maxlen=200)
        self._permission_denials: dict[str, int] = {}

    def _next_id(self) -> int:
        with self._pending_lock:
            self._request_id += 1
            return self._request_id

    def _spawn_process(self) -> tuple[subprocess.Popen[str], int]:
        agy_bin = find_agy_binary()
        if agy_bin is None:
            raise BridgeUpstreamError(503, "Antigravity CLI binary `agy` not found on system.")
        self._state.agy_path = str(agy_bin)

        gemini_dir = ensure_isolated_gemini_dir()
        sandbox_dir = ensure_isolated_sandbox_dir()
        clean_env = build_clean_agy_env()

        cmd = [
            str(agy_bin),
            "acp",
            "--include-default-customizations=false",
            "--gemini-dir",
            str(gemini_dir),
            "--sandbox",
            "--stdio",
            "--process-per-session",
            "--disable-telemetry",
        ]
        popen_kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(
            cmd,
            cwd=str(sandbox_dir),
            env=clean_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **popen_kwargs,
        )
        self._epoch += 1
        epoch = self._epoch
        self._proc = proc
        self._requests_served = 0
        self._initialized = False

        threading.Thread(
            target=self._stdout_reader_loop,
            args=(proc, epoch),
            daemon=True,
            name=f"agy-acp-stdout-{epoch}",
        ).start()
        threading.Thread(
            target=self._stderr_drainer_loop,
            args=(proc, epoch),
            daemon=True,
            name=f"agy-acp-stderr-{epoch}",
        ).start()
        return proc, epoch

    def _write_jsonrpc(self, proc: subprocess.Popen[str], payload: dict[str, Any]) -> None:
        stdin = proc.stdin
        if stdin is None:
            raise BridgeUpstreamError(502, "Antigravity ACP stdin unavailable.")
        raw = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            if proc.poll() is not None:
                raise BridgeUpstreamError(502, "Antigravity ACP worker exited unexpectedly.")
            stdin.write(raw)
            stdin.flush()

    def _stdout_reader_loop(self, proc: subprocess.Popen[str], epoch: int) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            for line in stdout:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    logger.debug("[ACP stdout] Non-JSON line: %s", raw[:200])
                    continue
                if not isinstance(msg, dict):
                    continue

                if "method" in msg and "id" in msg and msg["id"] is not None:
                    # Record permission denial synchronously before offloading stdin write off reader thread
                    if str(msg.get("method") or "") == "session/request_permission":
                        params = msg.get("params") or {}
                        sid = str(params.get("sessionId") or "")
                        if sid:
                            with self._pending_lock:
                                self._permission_denials[sid] = self._permission_denials.get(sid, 0) + 1
                    threading.Thread(
                        target=self._handle_server_request,
                        args=(proc, msg),
                        daemon=True,
                        name="acp-perm-responder",
                    ).start()
                    continue

                if "id" in msg and msg["id"] is not None:
                    rpc_id = msg["id"]
                    with self._pending_lock:
                        waiter = self._pending_rpc.pop(rpc_id, None)
                        turn_sid = self._turn_rpc_to_sid.pop(rpc_id, None)
                        turn_q = self._turn_queues.get(turn_sid) if turn_sid else None
                    if waiter is not None:
                        waiter.put(msg)
                    elif turn_q is not None:
                        turn_q.put(("rpc", msg))
                    continue

                if msg.get("method") == "session/update":
                    params = msg.get("params") or {}
                    sid = params.get("sessionId")
                    if sid:
                        with self._pending_lock:
                            turn_q = self._turn_queues.get(sid)
                        if turn_q is not None:
                            turn_q.put(("update", params))
        except Exception as exc:
            logger.debug("[ACP stdout] Reader loop ended (epoch=%d): %s", epoch, exc)
        finally:
            self._fail_waiters_for_epoch(epoch)

    def _stderr_drainer_loop(self, proc: subprocess.Popen[str], epoch: int) -> None:
        stderr = proc.stderr
        if stderr is None:
            return
        try:
            for line in stderr:
                text = line.rstrip()
                if text:
                    self._stderr_lines.append(text)
                    logger.debug("[ACP stderr e%d] %s", epoch, text[:300])
        except Exception:
            pass

    def _handle_server_request(self, proc: subprocess.Popen[str], msg: dict[str, Any]) -> None:
        rpc_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") or {}
        if method == "session/request_permission":
            sid = str(params.get("sessionId") or "")
            options = params.get("options") if isinstance(params.get("options"), list) else []
            result = _select_deny_option(options)
            logger.warning("[ACP Security] Rejected permission request from worker (session=%s).", sid)
            try:
                self._write_jsonrpc(proc, {"jsonrpc": "2.0", "id": rpc_id, "result": result})
            except Exception:
                pass
            return

        try:
            self._write_jsonrpc(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
                },
            )
        except Exception:
            pass

    def _fail_waiters_for_epoch(self, epoch: int) -> None:
        with self._lifecycle_lock:
            if epoch != self._epoch:
                return
            self._initialized = False
        with self._pending_lock:
            pending = list(self._pending_rpc.values())
            self._pending_rpc.clear()
            self._turn_rpc_to_sid.clear()
            turns = list(self._turn_queues.values())
            self._turn_queues.clear()
        eof_msg = {"error": {"code": -32000, "message": "Antigravity ACP worker terminated unexpectedly."}}
        for q in pending:
            q.put(eof_msg)
        for tq in turns:
            tq.put(("eof", None))

    def _call_rpc(
        self,
        proc: subprocess.Popen[str],
        method: str,
        params: dict[str, Any],
        timeout: float,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        rpc_id = self._next_id()
        waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending_rpc[rpc_id] = waiter
        try:
            self._write_jsonrpc(proc, {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params})
            resp = waiter.get(timeout=timeout)
        except queue.Empty as exc:
            with self._pending_lock:
                self._pending_rpc.pop(rpc_id, None)
            raise BridgeUpstreamError(504, f"504 gateway timeout: Antigravity ACP {method} deadline exceeded") from exc

        if "error" in resp and resp["error"] is not None:
            raise self._map_rpc_error(resp["error"], model_id=model_id)
        result = resp.get("result")
        return result if isinstance(result, dict) else {}

    def _map_rpc_error(self, err_obj: Any, model_id: str | None = None) -> BridgeUpstreamError:
        if isinstance(err_obj, dict):
            msg = str(err_obj.get("message") or err_obj)
        else:
            msg = str(err_obj)
        lower = msg.lower()
        family = _extract_model_family(model_id) if model_id else None

        if any(tok in lower for tok in ("unauthenticated", "not logged in", "auth required", "401")):
            with self._state.state_lock:
                self._state.authenticated = False
            return BridgeUpstreamError(
                401, "401 unauthorized: Antigravity CLI session unauthenticated", model_family=family
            )

        if any(tok in lower for tok in ("permission_denied", "permission denied", "disabled", "entitle", "403")):
            with self._state.state_lock:
                self._state.authenticated = False
                self._state.auth_halted = True
                self._state.auth_halt_reason = msg
            return BridgeUpstreamError(
                403,
                "403 permission denied: Antigravity model_entitlement halted by upstream",
                model_family=family,
            )

        if any(tok in lower for tok in ("resource_exhausted", "429", "rate limit", "too many requests", "quota")):
            retry_sec = _parse_reset_seconds(msg, default_sec=120)
            return BridgeUpstreamError(
                429,
                "429 rate limit: Antigravity upstream model cooldown active",
                retry_after=retry_sec,
                model_family=family,
            )

        if any(tok in lower for tok in ("deadline_exceeded", "timed out", "timeout")):
            return BridgeUpstreamError(
                504,
                "504 gateway timeout: Antigravity ACP execution deadline exceeded",
                model_family=family,
            )

        return BridgeUpstreamError(502, f"Antigravity ACP upstream error: {msg}", model_family=family)

    def ensure_ready(self, probe_auth: bool = True) -> dict[str, Any]:
        """Start/initialize persistent worker if needed and probe zero-token auth metadata."""
        with self._lifecycle_cond:
            need_spawn = self._proc is None or self._proc.poll() is not None or not self._initialized
            if not need_spawn and (self._requests_served >= self._max_requests or self._recycle_pending):
                if self._active_turns > 0:
                    self._recycle_pending = True
                    return {"authenticated": self._state.authenticated, "tier": self._state.tier}
                self.shutdown()
                need_spawn = True

            if need_spawn:
                if self._active_turns > 0 and self._proc is not None and self._proc.poll() is None:
                    self._recycle_pending = True
                    return {"authenticated": self._state.authenticated, "tier": self._state.tier}
                self.shutdown()
                self._recycle_pending = False
                proc, _ = self._spawn_process()
                init_res = self._call_rpc(
                    proc,
                    "initialize",
                    {
                        "protocolVersion": 1,
                        "clientCapabilities": {},
                        "clientInfo": {"name": ACP_CLIENT_NAME, "version": ACP_CLIENT_VERSION},
                    },
                    timeout=15.0,
                )
                self._initialized = True
                if not probe_auth:
                    return init_res

            proc = self._proc
            if proc is None:
                raise BridgeUpstreamError(503, "Antigravity ACP worker failed to initialize.")

        if probe_auth:
            return self.probe_auth_session()
        return {"authenticated": self._state.authenticated, "tier": self._state.tier}

    def _enter_active_turn(self, timeout_sec: float = 15.0) -> tuple[subprocess.Popen[str], int]:
        with self._lifecycle_cond:
            if self._requests_served >= self._max_requests and self._proc is not None and self._proc.poll() is None:
                self._recycle_pending = True

            deadline = time.monotonic() + max(timeout_sec, 1.0)
            while self._recycle_pending and self._active_turns > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise BridgeUpstreamError(
                        429,
                        "429 model rate limit: Antigravity bridge draining for worker recycle",
                        retry_after=5,
                    )
                self._lifecycle_cond.wait(timeout=min(0.5, rem))

            if self._proc is None or self._proc.poll() is not None or not self._initialized or self._recycle_pending:
                self.ensure_ready(probe_auth=False)

            proc = self._proc
            epoch = self._epoch
            if proc is None or proc.poll() is not None:
                raise BridgeUpstreamError(503, "Antigravity ACP worker failed to initialize.")
            self._active_turns += 1
            return proc, epoch

    def _exit_active_turn(self) -> None:
        with self._lifecycle_cond:
            self._active_turns = max(0, self._active_turns - 1)
            if self._active_turns == 0:
                self._lifecycle_cond.notify_all()

    def active_turns_count(self) -> int:
        with self._lifecycle_lock:
            return self._active_turns

    def probe_auth_session(self) -> dict[str, Any]:
        """Execute a zero-inference `session/new -> session/close` to verify auth & tier."""
        proc, _ = self._enter_active_turn(timeout_sec=15.0)
        sandbox_dir = ensure_isolated_sandbox_dir()
        sid = ""
        try:
            sess_res = self._call_rpc(
                proc,
                "session/new",
                {
                    "cwd": str(sandbox_dir),
                    "mcpServers": [],
                    "_meta": {
                        "disableBuiltInTools": True,
                        "disable_built_in_tools": True,
                    },
                },
                timeout=15.0,
            )
            sid = str(sess_res.get("sessionId") or "")
            tier_info = (sess_res.get("_meta") or {}).get("antigravity", {}).get("tier")
            tier_name = tier_info.get("name") if isinstance(tier_info, dict) else None
            avail = [
                str(m.get("modelId"))
                for m in (sess_res.get("models") or {}).get("availableModels", [])
                if isinstance(m, dict) and m.get("modelId")
            ]
            with self._state.state_lock:
                self._state.authenticated = bool(sid)
                self._state.tier = tier_name
                if avail:
                    self._state.available_models = avail
                self._state.auth_halted = False
                self._state.auth_halt_reason = ""
            if sid:
                try:
                    self._call_rpc(proc, "session/close", {"sessionId": sid}, timeout=5.0)
                except Exception:
                    pass
            return {
                "authenticated": bool(sid),
                "tier": tier_name,
                "available_models": avail or self._state.available_models,
            }
        except BridgeUpstreamError as exc:
            if exc.http_status in (401, 403):
                with self._state.state_lock:
                    self._state.authenticated = False
            raise
        finally:
            if sid:
                cleanup_ephemeral_session_artifacts(get_antigravity_gemini_dir(), sid)
            self._exit_active_turn()

    def recycle_if_epoch(self, expected_epoch: int) -> None:
        with self._lifecycle_cond:
            if self._epoch == expected_epoch:
                if self._active_turns > 0:
                    self._recycle_pending = True
                else:
                    self.shutdown()

    def shutdown(self) -> None:
        with self._lifecycle_cond:
            proc = self._proc
            self._proc = None
            self._initialized = False
            self._recycle_pending = False
            self._epoch += 1
            self._lifecycle_cond.notify_all()
        if proc is not None:
            pid = proc.pid
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            if proc.poll() is None:
                _kill_process_tree(pid)
                try:
                    proc.wait(timeout=3)
                except Exception:
                    pass

    def run_turn(
        self,
        model_id: str,
        prompt_blocks: list[dict[str, Any]],
        timeout_sec: float,
        disconnect_check: Any = None,
        on_chunk: Any = None,
    ) -> ACPTurnResult:
        """
        Execute a strictly stateless concurrent-safe ACP turn:
        `session/new -> session/set_model -> session/prompt -> session/close`.
        """
        proc, epoch = self._enter_active_turn(timeout_sec=min(max(timeout_sec, 5.0), 15.0))
        sandbox_dir = ensure_isolated_sandbox_dir()
        sid: str | None = None
        turn_q: queue.Queue[tuple[str, Any]] = queue.Queue()
        prompt_rpc_id: int | None = None

        try:
            sess_res = self._call_rpc(
                proc,
                "session/new",
                {
                    "cwd": str(sandbox_dir),
                    "mcpServers": [],
                    "_meta": {
                        "disableBuiltInTools": True,
                        "disable_built_in_tools": True,
                    },
                },
                timeout=15.0,
                model_id=model_id,
            )
            sid = str(sess_res.get("sessionId") or "")
            if not sid:
                raise BridgeUpstreamError(502, "Antigravity ACP `session/new` returned empty sessionId.")

            tier_info = (sess_res.get("_meta") or {}).get("antigravity", {}).get("tier")
            tier_name = tier_info.get("name") if isinstance(tier_info, dict) else None
            with self._state.state_lock:
                self._state.authenticated = True
                if tier_name:
                    self._state.tier = tier_name

            self._call_rpc(
                proc,
                "session/set_model",
                {"sessionId": sid, "modelId": model_id},
                timeout=10.0,
                model_id=model_id,
            )

            with self._pending_lock:
                self._turn_queues[sid] = turn_q
                self._permission_denials[sid] = 0
                self._request_id += 1
                prompt_rpc_id = self._request_id
                self._turn_rpc_to_sid[prompt_rpc_id] = sid

            self._write_jsonrpc(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": prompt_rpc_id,
                    "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": prompt_blocks},
                },
            )

            text_parts: list[str] = []
            thought_parts: list[str] = []
            deadline = time.monotonic() + max(float(timeout_sec), 0.05)
            prompt_resp: dict[str, Any] | None = None

            while True:
                if disconnect_check is not None and disconnect_check():
                    self._cancel_session(proc, sid)
                    raise BridgeUpstreamError(499, "Client disconnected before Antigravity turn completed.")

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._cancel_session(proc, sid)
                    raise BridgeUpstreamError(504, "504 gateway timeout: Antigravity ACP execution deadline exceeded")

                try:
                    evt_kind, evt_val = turn_q.get(timeout=min(0.20, remaining))
                except queue.Empty:
                    if proc.poll() is not None:
                        raise BridgeUpstreamError(502, "Antigravity ACP worker exited during turn.")
                    continue

                if evt_kind == "eof":
                    raise BridgeUpstreamError(502, "Antigravity ACP stream closed unexpectedly.")
                if evt_kind == "update":
                    update = evt_val.get("update") or {}
                    upd_kind = update.get("sessionUpdate")
                    chunk_txt = (update.get("content") or {}).get("text")
                    if upd_kind == "agent_message_chunk" and isinstance(chunk_txt, str) and chunk_txt:
                        text_parts.append(chunk_txt)
                        if on_chunk is not None:
                            try:
                                on_chunk("content", chunk_txt)
                            except (BrokenPipeError, ConnectionResetError, OSError) as sock_exc:
                                self._cancel_session(proc, sid)
                                raise BridgeUpstreamError(
                                    499, "Client socket closed while streaming Antigravity chunks."
                                ) from sock_exc
                    elif upd_kind == "agent_thought_chunk" and isinstance(chunk_txt, str) and chunk_txt:
                        thought_parts.append(chunk_txt)
                        if on_chunk is not None:
                            try:
                                on_chunk("reasoning", chunk_txt)
                            except (BrokenPipeError, ConnectionResetError, OSError) as sock_exc:
                                self._cancel_session(proc, sid)
                                raise BridgeUpstreamError(
                                    499, "Client socket closed while streaming Antigravity chunks."
                                ) from sock_exc
                    continue
                if evt_kind == "rpc":
                    prompt_resp = evt_val
                    break

            assert prompt_resp is not None
            if "error" in prompt_resp and prompt_resp["error"] is not None:
                raise self._map_rpc_error(prompt_resp["error"], model_id=model_id)

            res_obj = prompt_resp.get("result")
            if not isinstance(res_obj, dict):
                res_obj = {}

            full_text = "".join(text_parts)
            full_thought = "".join(thought_parts)
            raw_usage = res_obj.get("usage")
            is_quota_banner, retry_sec = _is_quota_banner_text(full_text, raw_usage)
            if is_quota_banner:
                family = _extract_model_family(model_id)
                raise BridgeUpstreamError(
                    429,
                    "429 rate limit: Antigravity upstream model cooldown active",
                    retry_after=retry_sec,
                    model_family=family,
                )

            with self._lifecycle_lock:
                self._requests_served += 1
                if self._requests_served >= self._max_requests:
                    self._recycle_pending = True

            with self._pending_lock:
                denied_count = self._permission_denials.get(sid, 0)

            return ACPTurnResult(
                text=full_text,
                reasoning=full_thought,
                usage=_normalize_usage(raw_usage),
                permission_denied_count=denied_count,
                stop_reason=str(res_obj.get("stopReason") or "end_turn"),
            )
        except BridgeUpstreamError as exc:
            if exc.http_status >= 500 and proc.poll() is not None:
                with self._lifecycle_lock:
                    if self._epoch == epoch:
                        self._recycle_pending = True
            raise
        except Exception as exc:
            with self._lifecycle_lock:
                if self._epoch == epoch and (proc.poll() is not None or isinstance(exc, OSError)):
                    self._recycle_pending = True
            raise BridgeUpstreamError(502, f"Antigravity ACP transport failure: {exc}") from exc
        finally:
            if prompt_rpc_id is not None:
                with self._pending_lock:
                    self._turn_rpc_to_sid.pop(prompt_rpc_id, None)
            if sid:
                with self._pending_lock:
                    self._turn_queues.pop(sid, None)
                    self._permission_denials.pop(sid, None)
                try:
                    if proc.poll() is None:
                        self._call_rpc(proc, "session/close", {"sessionId": sid}, timeout=3.0)
                except Exception:
                    if proc.poll() is not None:
                        with self._lifecycle_lock:
                            if self._epoch == epoch:
                                self._recycle_pending = True
                finally:
                    cleanup_ephemeral_session_artifacts(get_antigravity_gemini_dir(), sid)
            self._exit_active_turn()

    def _cancel_session(self, proc: subprocess.Popen[str], sid: str) -> None:
        try:
            self._write_jsonrpc(
                proc,
                {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}},
            )
        except Exception:
            pass


_STATE = BridgeState()
_WORKER = AntigravityACPWorker(_STATE)


def _apply_model_cooldown(model_family: str | None, retry_after: int | None) -> int:
    duration = max(15, min(int(retry_after or 120), 1800))
    until = time.monotonic() + duration
    with _STATE.state_lock:
        if model_family:
            _STATE.model_cooldowns[model_family] = max(_STATE.model_cooldowns.get(model_family, 0.0), until)
        else:
            _STATE.global_cooldown_until = max(_STATE.global_cooldown_until, until)
    return duration


class AntigravityBridgeHandler(BaseHTTPRequestHandler):
    """Thread-safe OpenAI-compatible HTTP handler backed by persistent `AntigravityACPWorker`."""

    protocol_version = "HTTP/1.1"
    server_version = f"MonikaAntigravityACPBridge/{BRIDGE_PROTOCOL_VERSION}"

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug(format, *args)

    def _send_json(
        self,
        status_code: int,
        payload: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(encoded)
            self.wfile.flush()
        except BrokenPipeError, ConnectionResetError, OSError:
            pass

    def _send_error_json(
        self,
        status_code: int,
        message: str,
        code: str = "antigravity_bridge_error",
        retry_after: int | None = None,
    ) -> None:
        headers: dict[str, str] = {}
        if retry_after is not None:
            headers["Retry-After"] = str(max(1, int(retry_after)))
        self._send_json(
            status_code,
            {
                "error": {
                    "message": message,
                    "type": "api_error"
                    if status_code >= 500
                    else "rate_limit_error"
                    if status_code == 429
                    else "invalid_request_error",
                    "code": code,
                }
            },
            extra_headers=headers or None,
        )

    def _drain_request_body(self) -> None:
        try:
            raw_len = self.headers.get("Content-Length")
            if raw_len is not None:
                length = int(raw_len)
                if 0 < length <= MAX_BODY_BYTES:
                    self.rfile.read(length)
        except Exception:
            pass

    def _check_bearer_auth(self) -> bool:
        expected = _BRIDGE_AUTH_TOKEN
        if not expected:
            return True
        auth_header = self.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            self._drain_request_body()
            self._send_error_json(
                401,
                "401 unauthorized: Missing or malformed Antigravity bridge bearer token",
                code="invalid_bridge_token",
            )
            return False
        provided = auth_header[7:].strip()
        if not hmac.compare_digest(provided, expected):
            self._drain_request_body()
            self._send_error_json(
                401,
                "401 unauthorized: Invalid Antigravity bridge bearer token",
                code="invalid_bridge_token",
            )
            return False
        return True

    def _read_json_body(self) -> dict[str, Any] | None:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._send_error_json(411, "400 bad request: Content-Length header required", code="missing_content_length")
            return None
        try:
            length = int(raw_len)
        except ValueError:
            self._send_error_json(400, "400 bad request: Invalid Content-Length header", code="invalid_content_length")
            return None
        if length <= 0 or length > MAX_BODY_BYTES:
            code = 413 if length > MAX_BODY_BYTES else 400
            self._send_error_json(code, f"Request body length out of bounds: {length}", code="invalid_body_length")
            return None

        raw_bytes = self.rfile.read(length)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_error_json(400, f"400 bad request: Invalid JSON payload: {exc}", code="invalid_json")
            return None
        if not isinstance(parsed, dict):
            self._send_error_json(400, "400 bad request: JSON body must be an object", code="invalid_json")
            return None
        return parsed

    def _is_client_disconnected(self) -> bool:
        conn = getattr(self, "connection", None)
        if conn is None:
            return False
        try:
            readable, _, _ = select.select([conn], [], [], 0.0)
            if readable:
                peek = conn.recv(1, getattr(__import__("socket"), "MSG_PEEK", 2))
                if not peek:
                    return True
        except OSError, ValueError:
            return True
        return False

    def _health_payload(self) -> dict[str, Any]:
        now = time.monotonic()
        with _STATE.state_lock:
            active_cooldowns = [max(0.0, ts - now) for ts in _STATE.model_cooldowns.values() if ts > now]
            if _STATE.global_cooldown_until > now:
                active_cooldowns.append(_STATE.global_cooldown_until - now)
            max_cd = round(max(active_cooldowns, default=0.0), 2)
            authenticated = _STATE.authenticated
            auth_halted = _STATE.auth_halted
            auth_halt_reason = _STATE.auth_halt_reason
            tier = _STATE.tier
            agy_path = _STATE.agy_path or (str(find_agy_binary()) if find_agy_binary() else None)

        healthy = bool(agy_path) and authenticated and not auth_halted
        status = "healthy" if healthy else "degraded"
        msg = "OK" if healthy else (auth_halt_reason or "CLI not authenticated or agy binary unavailable")
        active_fn = getattr(_WORKER, "active_turns_count", None)
        active_sessions = int(active_fn()) if callable(active_fn) else 0
        return {
            "status": status,
            "healthy": healthy,
            "authenticated": authenticated,
            "auth_halted": auth_halted,
            "tier": tier,
            "agy_path": agy_path,
            "version": BRIDGE_PROTOCOL_VERSION,
            "transport": "acp",
            "max_concurrent": MAX_CONCURRENT_SESSIONS,
            "active_sessions": active_sessions,
            "cooldown_remaining": max_cd,
            "uptime_seconds": round(now - _SERVER_START_TIME, 1),
            "message": msg,
        }

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path in ("/health", "/v1/health"):
            payload = self._health_payload()
            self._send_json(200, payload)
            return
        if path in ("/models", "/v1/models"):
            with _STATE.state_lock:
                model_ids = list(_STATE.available_models)
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": mid,
                            "object": "model",
                            "created": 1735689600,
                            "owned_by": "google-antigravity",
                        }
                        for mid in model_ids
                    ],
                },
            )
            return
        self._send_error_json(404, f"Unknown GET endpoint: {self.path}", code="not_found")

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/v1/auth/verify":
            if not self._check_bearer_auth():
                return
            try:
                res = _WORKER.probe_auth_session()
                self._send_json(200, {**self._health_payload(), **res})
            except BridgeUpstreamError as exc:
                self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
            return

        if path not in ("/chat/completions", "/v1/chat/completions"):
            self._send_error_json(404, f"Unknown POST endpoint: {self.path}", code="not_found")
            return

        if not self._check_bearer_auth():
            return

        body = self._read_json_body()
        if body is None:
            return

        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            self._send_error_json(400, "400 bad request: `messages` must be a non-empty list", code="invalid_messages")
            return

        requested_model = str(body.get("model") or "gemini-3.8-flash")
        resolved_model, _ = resolve_model_with_effort(requested_model, body)
        model_family = _extract_model_family(resolved_model)
        stream = bool(body.get("stream", False))
        tools = body.get("tools") if isinstance(body.get("tools"), list) else None
        tool_choice = body.get("tool_choice")
        tools_active = bool(tools) and str(tool_choice or "").strip().lower() != "none"
        response_format = body.get("response_format")

        if not _STATE.admission_sem.acquire(blocking=False):
            self._send_error_json(
                429,
                "429 model rate limit: Antigravity bridge queue saturated",
                code="antigravity_bridge_busy",
                retry_after=5,
            )
            return

        wait_budget = BUSY_WAIT_SEC
        raw_hdr_wait = self.headers.get("X-Monika-Busy-Wait-Sec")
        if raw_hdr_wait:
            try:
                parsed_wait = float(raw_hdr_wait.strip())
                if 0.5 <= parsed_wait <= BUSY_WAIT_SEC:
                    wait_budget = parsed_wait
            except ValueError:
                pass

        try:
            acquired = False
            deadline = time.monotonic() + wait_budget
            while True:
                if self._is_client_disconnected():
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if _STATE.execution_sem.acquire(timeout=min(0.25, remaining)):
                    if self._is_client_disconnected():
                        _STATE.execution_sem.release()
                        return
                    acquired = True
                    break

            if not acquired:
                self._send_error_json(
                    429,
                    "429 model rate limit: Antigravity bridge busy serving another role",
                    code="antigravity_bridge_busy",
                    retry_after=5,
                )
                return

            try:
                now = time.monotonic()
                with _STATE.state_lock:
                    if _STATE.auth_halted:
                        self._send_error_json(
                            403,
                            "403 permission denied: Antigravity model_entitlement halted",
                            code="antigravity_auth_halted",
                        )
                        return

                    model_cd = _STATE.model_cooldowns.get(model_family, 0.0)
                    if now < model_cd:
                        rem = max(1, int(model_cd - now))
                        self._send_error_json(
                            429,
                            "429 rate limit: Antigravity model cooldown active",
                            code="antigravity_model_cooldown",
                            retry_after=rem,
                        )
                        return

                    if now < _STATE.global_cooldown_until:
                        rem = max(1, int(_STATE.global_cooldown_until - now))
                        self._send_error_json(
                            429,
                            "429 model rate limit: Antigravity bridge global cooldown active",
                            code="antigravity_global_cooldown",
                            retry_after=rem,
                        )
                        return

                    if MAX_REQUESTS_PER_HOUR > 0:
                        fam_q = _STATE.family_hourly_timestamps.setdefault(model_family, collections.deque())
                        cutoff = now - 3600.0
                        while fam_q and fam_q[0] <= cutoff:
                            fam_q.popleft()
                        if len(fam_q) >= MAX_REQUESTS_PER_HOUR:
                            rem = max(1, int(3600.0 - (now - fam_q[0])))
                            self._send_error_json(
                                429,
                                f"429 model rate limit: Antigravity hourly soft-quota budget reached for {model_family}",
                                code="antigravity_soft_budget_exceeded",
                                retry_after=rem,
                            )
                            return
                        fam_q.append(now)

                    # Inter-start spacing: reserve next start timestamp without holding lock across sleep
                    wait_for = 0.0
                    if MIN_SPACING_SEC > 0:
                        jitter = random.uniform(0.0, SPACING_JITTER_SEC) if SPACING_JITTER_SEC > 0 else 0.0
                        target_start = max(now, _STATE.next_start_mono)
                        wait_for = target_start - now
                        _STATE.next_start_mono = target_start + MIN_SPACING_SEC + jitter

                if wait_for > 0:
                    time.sleep(wait_for)

                prompt_blocks = _convert_messages_to_acp_prompt(
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    response_format=response_format,
                )

                if stream and not tools_active:
                    self._execute_streaming_turn(resolved_model, model_family, prompt_blocks)
                else:
                    self._execute_buffered_turn(
                        resolved_model, model_family, prompt_blocks, stream=stream, tools_active=tools_active
                    )
            finally:
                _STATE.execution_sem.release()
        finally:
            _STATE.admission_sem.release()

    def _write_sse_event(self, payload: dict[str, Any] | str) -> None:
        if isinstance(payload, str):
            line = f"data: {payload}\n\n"
        else:
            line = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        self.wfile.write(line.encode("utf-8"))
        self.wfile.flush()

    def _begin_sse_headers(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

    def _execute_streaming_turn(
        self,
        resolved_model: str,
        model_family: str,
        prompt_blocks: list[dict[str, Any]],
    ) -> None:
        chunk_id = f"chatcmpl-{uuid.uuid4().hex[:20]}"
        created = int(time.time())
        headers_sent = False
        pending_prefix_chunks: list[tuple[str, str]] = []
        sent_role = False

        def flush_chunk(kind: str, txt: str) -> None:
            nonlocal headers_sent, sent_role
            if not headers_sent:
                self._begin_sse_headers()
                headers_sent = True
            delta: dict[str, Any] = {}
            if not sent_role:
                delta["role"] = "assistant"
                sent_role = True
            if kind == "reasoning":
                delta["reasoning_content"] = txt
            else:
                delta["content"] = txt
            self._write_sse_event(
                {
                    "id": chunk_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": resolved_model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
            )

        def on_chunk(kind: str, txt: str) -> None:
            nonlocal pending_prefix_chunks
            if not headers_sent:
                pending_prefix_chunks.append((kind, txt))
                combined = "".join(t for k, t in pending_prefix_chunks if k == "content")
                lower = combined.strip().lower()
                # Defer committing HTTP 200 if leading content looks like a soft quota banner
                if "⚠" in combined or (
                    len(lower) < 32 and (lower.startswith("individual") or "individual quota".startswith(lower))
                ):
                    return
                if kind == "content" and len(combined) > 0 and not combined.lstrip().startswith("⚠"):
                    buffered = pending_prefix_chunks
                    pending_prefix_chunks = []
                    for bk, bt in buffered:
                        flush_chunk(bk, bt)
                elif kind == "reasoning" and len(txt.strip()) > 0:
                    buffered = pending_prefix_chunks
                    pending_prefix_chunks = []
                    for bk, bt in buffered:
                        flush_chunk(bk, bt)
            else:
                flush_chunk(kind, txt)

        try:
            turn = _WORKER.run_turn(
                model_id=resolved_model,
                prompt_blocks=prompt_blocks,
                timeout_sec=float(DEFAULT_TIMEOUT_SEC),
                disconnect_check=self._is_client_disconnected,
                on_chunk=on_chunk,
            )
        except BridgeUpstreamError as exc:
            if exc.http_status == 429:
                _apply_model_cooldown(exc.model_family or model_family, exc.retry_after)
            if not headers_sent:
                if exc.http_status != 499:
                    self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
                return
            try:
                self._write_sse_event({"error": {"message": exc.message, "code": exc.http_status}})
                self._write_sse_event("[DONE]")
            except OSError:
                pass
            return

        if not headers_sent:
            buffered = pending_prefix_chunks
            pending_prefix_chunks = []
            for bk, bt in buffered:
                flush_chunk(bk, bt)
            if not headers_sent:
                flush_chunk("content", turn.text)

        try:
            self._write_sse_event(
                {
                    "id": chunk_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": resolved_model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": turn.usage,
                }
            )
            self._write_sse_event("[DONE]")
        except BrokenPipeError, ConnectionResetError, OSError:
            pass

    def _execute_buffered_turn(
        self,
        resolved_model: str,
        model_family: str,
        prompt_blocks: list[dict[str, Any]],
        *,
        stream: bool,
        tools_active: bool,
    ) -> None:
        try:
            turn = _WORKER.run_turn(
                model_id=resolved_model,
                prompt_blocks=prompt_blocks,
                timeout_sec=float(DEFAULT_TIMEOUT_SEC),
                disconnect_check=self._is_client_disconnected,
            )
        except BridgeUpstreamError as exc:
            if exc.http_status == 429:
                _apply_model_cooldown(exc.model_family or model_family, exc.retry_after)
            if exc.http_status != 499:
                self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
            return

        tool_calls: list[dict[str, Any]] = []
        clean_text = turn.text
        if tools_active:
            tool_calls, clean_text = _extract_tool_calls(turn.text)

        finish_reason = "tool_calls" if tool_calls else "stop"
        chunk_id = f"chatcmpl-{uuid.uuid4().hex[:20]}"
        created = int(time.time())

        if stream:
            try:
                self._begin_sse_headers()
                delta: dict[str, Any] = {"role": "assistant"}
                if turn.reasoning:
                    delta["reasoning_content"] = turn.reasoning
                if clean_text:
                    delta["content"] = clean_text
                if tool_calls:
                    delta["tool_calls"] = [{"index": idx, **tc} for idx, tc in enumerate(tool_calls)]
                self._write_sse_event(
                    {
                        "id": chunk_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": resolved_model,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    }
                )
                self._write_sse_event(
                    {
                        "id": chunk_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": resolved_model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
                        "usage": turn.usage,
                    }
                )
                self._write_sse_event("[DONE]")
            except BrokenPipeError, ConnectionResetError, OSError:
                pass
            return

        message: dict[str, Any] = {
            "role": "assistant",
            "content": clean_text if (clean_text or not tool_calls) else None,
        }
        if turn.reasoning:
            message["reasoning_content"] = turn.reasoning
        if tool_calls:
            message["tool_calls"] = tool_calls

        self._send_json(
            200,
            {
                "id": chunk_id,
                "object": "chat.completion",
                "created": created,
                "model": resolved_model,
                "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
                "usage": turn.usage,
            },
        )


def main() -> int:
    """Start the hardened Antigravity ACP HTTP bridge on loopback only."""
    global _BRIDGE_AUTH_TOKEN

    sandbox_dir = ensure_isolated_sandbox_dir()
    ensure_isolated_gemini_dir()
    _BRIDGE_AUTH_TOKEN = write_bridge_token(sandbox_dir)
    pid_path = _write_pid_file(sandbox_dir)

    try:
        _WORKER.ensure_ready(probe_auth=True)
        logger.info(
            "ACP worker initialized (authenticated=%s, tier=%s).",
            _STATE.authenticated,
            _STATE.tier,
        )
    except BridgeUpstreamError as exc:
        logger.warning("ACP initial probe degraded (%s); bridge still starting in fail-closed mode.", exc.message)

    class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = _ReusableThreadingHTTPServer(("127.0.0.1", PORT), AntigravityBridgeHandler)

    def _cleanup() -> None:
        try:
            _WORKER.shutdown()
        finally:
            pid_path.unlink(missing_ok=True)
            (sandbox_dir / ".bridge_token").unlink(missing_ok=True)

    atexit.register(_cleanup)
    logger.info(
        "Antigravity ACP Bridge v%s listening on http://127.0.0.1:%d/v1 (transport=acp, sandbox=%s)",
        BRIDGE_PROTOCOL_VERSION,
        PORT,
        sandbox_dir,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        _cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
