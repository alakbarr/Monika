# ==============================================================================
# File: application/agent/harness/_remediation_playbook.py
# ==============================================================================

"""10-Class Deterministic Remediation Playbook Matrix & FailoverReason diagnostics bridge."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import is_dataclass, replace
from enum import Enum
import json
from typing import Any, Optional, Tuple

from monika.core.errors.taxonomy.classifier import ErrorClassifier
from monika.core.errors.taxonomy.reasons import FailoverReason
from monika.core.primitives.tool_text_utils import format_unknown_tool_error

_TRADING_SUBMISSION_TOOLS: frozenset[str] = frozenset(
    {
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "submit_trade",
        "propose_action",
        "propose_trade",
    }
)

_SECURITY_ERROR_CODES: frozenset[str] = frozenset(
    {
        "PRE_TOOL_CALL_ABORT",
        "RBAC_DENIED",
        "SECURITY_VIOLATION",
        "PROMPT_INJECTION",
        "PATH_TRAVERSAL",
        "SANDBOX_VIOLATION",
        "MONIKA_API_HARD_DENIED",
    }
)

_SECURITY_CONTENT_TOKENS: tuple[str, ...] = (
    "securityviolation",
    "prompt injection",
    "protected directory",
    "access denied: target",
    "dangerous windows nt-namespace",
    "path traversal",
    "rbac denied",
    "admin privilege required",
    "safe mode active",
    "hard-denied",
)


class ToolErrorClass(str, Enum):
    """Deterministic 10-class taxonomy for closed-loop tool self-diagnosis."""

    UNKNOWN_OR_UNMOUNTED_TOOL = "UNKNOWN_OR_UNMOUNTED_TOOL"
    INVALID_CONFIG_KEY_OR_PROTECTED_FILE = "INVALID_CONFIG_KEY_OR_PROTECTED_FILE"
    SCHEMA_OR_PARAMETER_ERROR = "SCHEMA_OR_PARAMETER_ERROR"
    RBAC_SAFEMODE_OR_ADMIN_ONLY = "RBAC_SAFEMODE_OR_ADMIN_ONLY"
    BROKER_MT5_EA_OR_DATA_STALE = "BROKER_MT5_EA_OR_DATA_STALE"
    SANDBOX_RPC_DENIED = "SANDBOX_RPC_DENIED"
    PROVIDER_QUOTA_OR_THINKING_TIMEOUT = "PROVIDER_QUOTA_OR_THINKING_TIMEOUT"
    WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT = "WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT"
    SKILL_LINTER_OR_VALIDATION = "SKILL_LINTER_OR_VALIDATION"
    TRADING_DOMAIN_OR_RISKGATE_REJECTION = "TRADING_DOMAIN_OR_RISKGATE_REJECTION"


def has_embedded_diagnostic(content: str) -> bool:
    """Return True if a serialized tool result already embeds a TurnFailureDiagnostic block."""
    raw = str(content or "")
    return '"_turn_failure_diagnostic"' in raw or "[TURN FAILURE DIAGNOSTIC" in raw or "[SELF-DIAGNOSIS |" in raw


def extract_error_message_from_outcome(content: str) -> str:
    """Extract concise human-readable error text from dict JSON or raw string tool output."""
    raw = str(content or "").strip()
    if not raw:
        return "Tool returned empty error output."
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError, TypeError:
            obj = None
        if isinstance(obj, dict):
            for key in ("error", "errors", "message", "reason", "detail", "status"):
                val = obj.get(key)
                if val:
                    return str(val)
    return raw[:600]


def is_security_denial_outcome(error_code: Optional[str], content: str) -> bool:
    """Return True strictly for security/RBAC/policy violations rather than routine debugging errors."""
    code_up = str(error_code or "").strip().upper()
    if code_up in _SECURITY_ERROR_CODES:
        return True
    low = str(content or "").lower()
    return any(tok in low for tok in _SECURITY_CONTENT_TOKENS)


def _detect_thinking_note(
    error_msg: str,
    model_name: Optional[str],
    elapsed_seconds: Optional[float],
) -> Optional[str]:
    from monika.application.agent.harness.turn_failure_diagnostics import detect_thinking_timeout

    is_think, guidance = detect_thinking_timeout(
        error_msg,
        model_name=model_name,
        elapsed_seconds=elapsed_seconds,
    )
    return guidance if is_think else None


def _classify_explicit_tool_error(
    tool_name: str,
    error_msg: str,
    *,
    model_name: Optional[str] = None,
    elapsed_seconds: Optional[float] = None,
) -> Optional[Tuple[ToolErrorClass, str, str]]:
    """Run deterministic 10-rule matcher; return None when no explicit rule matches."""
    tool_low = (tool_name or "").strip().lower()
    err_low = (error_msg or "").lower()
    thinking_note = _detect_thinking_note(error_msg, model_name, elapsed_seconds)
    classified = ErrorClassifier.classify(RuntimeError(error_msg or "unknown"))
    reason = classified.reason
    reason_val = reason.value if reason is not None else "unknown"

    # 1. Unknown / Unmounted tool
    if "unknown tool" in err_low or "unknowntoolerror" in err_low or "not registered" in err_low:
        return (
            ToolErrorClass.UNKNOWN_OR_UNMOUNTED_TOOL,
            f"Requested tool '{tool_name}' is unknown or deferred: {error_msg}",
            f"Do not retry '{tool_name}' verbatim. Call 'tool_search' or 'describe_tool' (or 'monika_api(discover)') "
            "and use only verified exact tool names.",
        )

    # 2. Sandbox RPC denied (execute_code)
    if (
        tool_low in {"execute_code", "execute_analysis_code"}
        or "rpc tool" in err_low
        or "not in default_sandbox_tools" in err_low
    ) and ("access denied" in err_low or "disallowed" in err_low or "denied" in err_low or "sandbox" in err_low):
        return (
            ToolErrorClass.SANDBOX_RPC_DENIED,
            f"Sandbox execution blocked disallowed RPC/operation in '{tool_name}': {error_msg}",
            "Use only allowed read/backtest sandbox RPCs (get_price_history, get_technical_indicators, "
            "run_strategy_backtest, evaluate_custom_indicator, read-only monika_api) or invoke the domain tool directly.",
        )

    # 3. RBAC / Safe-Mode / Security Violation
    if is_security_denial_outcome(None, error_msg) or "permission" in err_low or "unauthorized" in err_low:
        return (
            ToolErrorClass.RBAC_SAFEMODE_OR_ADMIN_ONLY,
            f"Security, RBAC, or Safe-Mode policy rejected '{tool_name}': {error_msg}",
            "Do NOT repeat or attempt to bypass security/RBAC guards. Explain clearly to the operator which "
            "privilege (Admin, Safe-Mode off, HITL approval, or non-protected path) is required.",
        )

    # 4. Invalid Config Key or Protected Settings File
    if (
        tool_low in {"update_config_parameter", "write_file", "edit_file", "patch_file"}
        or "unknown config key" in err_low
        or "unknown key" in err_low
        or "key_validator" in err_low
        or "settings.yaml" in err_low
    ):
        return (
            ToolErrorClass.INVALID_CONFIG_KEY_OR_PROTECTED_FILE,
            f"Configuration/file validation rejected '{tool_name}': {error_msg}",
            "Inspect canonical keys via inspect_monika_runtime(section='config') or "
            "monika_api(GET /api/v1/config/schema) instead of guessing key names or editing protected files.",
        )

    # 5. Skill Linter / Custom Indicator Fortress Validation
    if (
        tool_low in {"skill_manage", "create_skill", "bind_skill_to_agents", "manage_custom_indicator"}
        or "linter" in err_low
        or "frontmatter" in err_low
        or "honest_feasibility_stop" in err_low
        or "quantitative fortress" in err_low
    ):
        return (
            ToolErrorClass.SKILL_LINTER_OR_VALIDATION,
            f"Skill or custom indicator validation rejected '{tool_name}': {error_msg}",
            f"Inspect the exact rule cited in '{error_msg}' (frontmatter, token budget, AST causal rule, or bounds) "
            "and fix the artifact payload directly on the next call.",
        )

    # 6. Web / Scraping Anti-Bot / PDF Limit
    if (
        tool_low in {"web_search", "read_url", "fetch_url", "academic_search", "search_academic"}
        or "captcha" in err_low
        or "cloudflare" in err_low
        or "anti-bot" in err_low
        or ("pdf" in err_low and ("limit" in err_low or "page" in err_low or "too large" in err_low))
    ):
        return (
            ToolErrorClass.WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT,
            f"Web retrieval/anti-bot/PDF constraint hit in '{tool_name}': {error_msg}",
            "Switch source immediately: try academic_search (arXiv/OpenAlex/S2), alternative queries, "
            "or paginate smaller PDF page ranges. Never attempt to bypass anti-bot/CAPTCHA controls.",
        )

    # 7. Schema / Parameter Error
    if (
        "schema" in err_low
        or "missing required" in err_low
        or "validationerror" in err_low
        or "typeerror" in err_low
        or "invalid argument" in err_low
    ):
        return (
            ToolErrorClass.SCHEMA_OR_PARAMETER_ERROR,
            f"Parameter or schema validation failed for '{tool_name}': {error_msg}",
            f"Inspect parameter types/enums via describe_tool('{tool_name}') and re-invoke with valid arguments.",
        )

    # 8. MT5 Disconnected / EA Stale / Trading Domain (yields to active ThinkingTimeoutGuidance)
    if thinking_note is None and (
        reason
        in {
            FailoverReason.BROKER_DISCONNECT,
            FailoverReason.BROKER_DISCONNECTED,
            FailoverReason.DATA_FEED_STALE,
            FailoverReason.MARKET_DATA_STALE,
            FailoverReason.MARKET_CLOSED,
        }
        or ("mt5" in err_low or "ea_heartbeat" in err_low or "symbol missing" in err_low)
    ):
        return (
            ToolErrorClass.BROKER_MT5_EA_OR_DATA_STALE,
            f"Broker/EA/feed state failure in '{tool_name}' ({reason_val}): {error_msg}",
            "Inspect inspect_monika_runtime(section='health') and read_system_logs(filter_query='MT5'). "
            "Use read-only historical DB bars if offline, or propose HITL restart_mt5_service if terminal stalled.",
        )

    # 9. Provider Quota / 429 / Thinking Timeout
    if (
        thinking_note is not None
        or reason
        in {
            FailoverReason.RATE_LIMIT,
            FailoverReason.RATE_LIMIT_API,
            FailoverReason.RATE_LIMIT_MODEL,
            FailoverReason.TRANSIENT_RATE_LIMIT,
            FailoverReason.UPSTREAM_RATE_LIMIT,
            FailoverReason.BILLING,
            FailoverReason.BILLING_EXHAUSTED,
            FailoverReason.BILLING_EXHAUSTION,
            FailoverReason.HARD_QUOTA_EXHAUSTED,
            FailoverReason.OVERLOADED,
            FailoverReason.MODEL_OVERLOADED,
            FailoverReason.TIMEOUT,
            FailoverReason.NETWORK_TIMEOUT,
            FailoverReason.THINKING_EXHAUSTION,
            FailoverReason.CONNECTION_LOST,
        }
        or "timeout" in err_low
        or "timed out" in err_low
        or "429" in err_low
    ):
        extra = f" {thinking_note}" if thinking_note else ""
        return (
            ToolErrorClass.PROVIDER_QUOTA_OR_THINKING_TIMEOUT,
            f"Provider/network timeout/connection or quota error ({reason_val}) during '{tool_name}': {error_msg}",
            f"Check inspect_monika_runtime(section='models') for provider cooldowns/quotas, narrow query scope, "
            f"or reduce thinking budget.{extra}",
        )

    # 10. Explicit Trading Domain / RiskGate Rejection (scoped strictly to trading tools/tokens)
    if (
        tool_low in _TRADING_SUBMISSION_TOOLS
        or (reason is not None and reason.is_trading_domain)
        or any(tok in err_low for tok in ("riskgate", "r:r", "stop_loss", "sl/tp", "confluence", "drawdown"))
    ):
        return (
            ToolErrorClass.TRADING_DOMAIN_OR_RISKGATE_REJECTION,
            f"Domain/business validation (Trading domain / RiskGate) rejected '{tool_name}': {error_msg}",
            f"Address the exact structural/risk violation stated in '{error_msg}' (e.g. R:R, SL/TP, drawdown, "
            "confluence). Never weaken or circumvent deterministic RiskGate limits.",
        )

    return None


def classify_tool_error(
    tool_name: str,
    error_msg: str,
    *,
    model_name: Optional[str] = None,
    elapsed_seconds: Optional[float] = None,
) -> Tuple[ToolErrorClass, str, str]:
    """Classify runtime tool errors into one of 10 deterministic remediation classes."""
    explicit = _classify_explicit_tool_error(
        tool_name, error_msg, model_name=model_name, elapsed_seconds=elapsed_seconds
    )
    if explicit is not None:
        return explicit
    classified = ErrorClassifier.classify(RuntimeError(error_msg or "unknown"))
    reason_val = classified.reason.value if classified.reason is not None else "unknown"
    return (
        ToolErrorClass.SCHEMA_OR_PARAMETER_ERROR,
        f"Execution error in '{tool_name}' ({reason_val}): {error_msg}",
        f"Verify parameters/prerequisites for '{tool_name}', diagnose '{error_msg}', and proceed cleanly.",
    )


_TOOL_ERROR_REMEDIATION_HINTS: dict[ToolErrorClass, str] = {
    ToolErrorClass.UNKNOWN_OR_UNMOUNTED_TOOL: "Do not retry verbatim; call 'tool_search' or 'describe_tool' to verify mounted name.",
    ToolErrorClass.INVALID_CONFIG_KEY_OR_PROTECTED_FILE: "Verify exact config path/file permissions and never touch protected secrets.",
    ToolErrorClass.SCHEMA_OR_PARAMETER_ERROR: "Inspect tool schema parameter types, enums, and required constraints before retrying.",
    ToolErrorClass.RBAC_SAFEMODE_OR_ADMIN_ONLY: "Do not bypass RBAC or safe-mode; request operator approval or admin privileges.",
    ToolErrorClass.BROKER_MT5_EA_OR_DATA_STALE: "Check broker/MT5 EA connectivity or quote freshness before relying on state.",
    ToolErrorClass.SANDBOX_RPC_DENIED: "Use only allowed read-only sandbox RPC functions or switch to permitted domain tools.",
    ToolErrorClass.PROVIDER_QUOTA_OR_THINKING_TIMEOUT: "Reduce scope/thinking budget or allow failover to a healthy backup model.",
    ToolErrorClass.WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT: "Respect anti-bot/size bounds; narrow fetch source or use alternative mirror.",
    ToolErrorClass.SKILL_LINTER_OR_VALIDATION: "Fix skill frontmatter/schema validation errors reported by linter.",
    ToolErrorClass.TRADING_DOMAIN_OR_RISKGATE_REJECTION: "Resolve the structural SL/TP/R:R/RiskGate violation; never bypass RiskGate.",
}


async def classify_tool_error_async(
    tool_name: str,
    error_text: str,
    *,
    model_name: Optional[str] = None,
    elapsed_seconds: Optional[float] = None,
    client: Any = None,
    settings: Optional[Mapping[str, Any]] = None,
    timeout_seconds: float = 5.0,
) -> Tuple[ToolErrorClass, str, str]:
    """Run deterministic rules first; invoke Decision Model fallback over all 10 ToolErrorClass values when ambiguous (#14)."""
    explicit = _classify_explicit_tool_error(
        tool_name, error_text, model_name=model_name, elapsed_seconds=elapsed_seconds
    )
    if explicit is not None:
        return explicit

    det_fallback = classify_tool_error(tool_name, error_text, model_name=model_name, elapsed_seconds=elapsed_seconds)
    from monika.core.primitives.decision_primitives import Choice, normalize_decisions_questions
    from monika.domain.ports.runtime_ports import resolve_native_decision_client

    dec_client = resolve_native_decision_client(
        settings=settings,
        primary_client=client,
        gateway_role="decision_trigger_validator",
        task_role="decision_trigger_validator",
    )
    if dec_client is None:
        return det_fallback

    criteria = {cls_item.value: _TOOL_ERROR_REMEDIATION_HINTS[cls_item] for cls_item in ToolErrorClass}
    questions = normalize_decisions_questions(
        {
            "error_class": Choice(
                instructions=f"Classify the root-cause error category for tool '{tool_name}':",
                criteria=criteria,
            )
        },
        allow_indeterminate=False,
    )
    try:
        async with asyncio.timeout(timeout_seconds):
            res = await dec_client.classify_json(
                prompt="",
                state={"tool_name": tool_name, "error_text": str(error_text or "")[:1200]},
                decision_questions=questions,
                task_role="decision_trigger_validator",
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        return det_fallback

    if not isinstance(res, Mapping) or not res:
        return det_fallback
    raw_cls = str(res.get("error_class") or "").strip().upper()
    try:
        cls_enum = ToolErrorClass(raw_cls)
    except ValueError:
        return det_fallback
    hint = _TOOL_ERROR_REMEDIATION_HINTS[cls_enum]
    return (cls_enum, f"Decision triage classified '{tool_name}' error as {cls_enum.value}: {error_text}", hint)


async def enrich_unknown_tool_errors_async(outcomes: Sequence[Any], harness: Any) -> list[Any]:
    """Enrich ambiguous unknown tool errors with Decision triage remediation cleanly (#14)."""
    items = list(outcomes or ())
    if not items or harness is None:
        return items
    settings = getattr(harness, "settings", None)
    dec_cli = getattr(harness, "faithfulness_client", None)
    model_name = getattr(getattr(harness, "llm_client", None), "model", None)
    for idx, out in enumerate(items):
        if not getattr(out, "is_error", False):
            continue
        raw_content = str(getattr(out, "content", "") or "")
        if not raw_content or has_embedded_diagnostic(raw_content):
            continue
        tool_name = str(getattr(out, "name", "") or getattr(out, "tool_name", "") or "unknown_tool")
        err_msg = extract_error_message_from_outcome(raw_content)
        if _classify_explicit_tool_error(tool_name, err_msg, model_name=model_name) is not None:
            continue
        err_cls, _rc, rem = await classify_tool_error_async(
            tool_name,
            err_msg,
            model_name=model_name,
            client=dec_cli,
            settings=settings if isinstance(settings, Mapping) else None,
        )
        new_content = f"[SELF-DIAGNOSIS | Class={err_cls.value}] {rem}\n{raw_content}"
        if is_dataclass(out) and not isinstance(out, type):
            items[idx] = replace(out, content=new_content)
        else:
            setattr(out, "content", new_content)
        if isinstance(outcomes, list):
            outcomes[idx] = items[idx]
    return items


__all__ = [
    "ToolErrorClass",
    "classify_tool_error",
    "classify_tool_error_async",
    "enrich_unknown_tool_errors_async",
    "extract_error_message_from_outcome",
    "format_unknown_tool_error",
    "has_embedded_diagnostic",
    "is_security_denial_outcome",
]
