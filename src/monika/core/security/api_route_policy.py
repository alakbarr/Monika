"""
Exhaustive 3-Class Default-Deny Security Policy for `monika_api` Gateway.

Classes:
  - READ_SAFE: Safe read-only GET endpoints directly callable inside chat & PTC sandbox.
  - MUTATE_HITL_ALLOW: Reversible non-capital mutations gated by HITL + Admin RBAC + SSOT guards.
  - HARD_DENIED: Security, credentials, auth, broker writes, kill/resume switches, uploads,
    human-approval gates, and unknown/unclassified routes (fail-closed).
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping, Optional
import unicodedata
from urllib.parse import unquote, urlsplit

API_CLASS_READ_SAFE = "READ_SAFE"
API_CLASS_MUTATE_HITL = "MUTATE_HITL_ALLOW"
API_CLASS_HARD_DENIED = "HARD_DENIED"
API_CLASS_UNCLASSIFIED = "UNCLASSIFIED"

FORBIDDEN_OVERRIDE_HEADERS: frozenset[str] = frozenset(
    {
        "x-http-method-override",
        "x-method-override",
        "x-http-method",
        "x-original-url",
        "x-rewrite-url",
        "forwarded",
        "x-forwarded-for",
        "x-real-ip",
    }
)

FORBIDDEN_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "token",
        "api_key",
        "apikey",
        "secret",
        "password",
        "passwd",
        "authorization",
    }
)

DANGEROUS_SEGMENTS: frozenset[str] = frozenset(
    {
        "credentials",
        "auth",
        "ws",
        "setup",
        "kill",
        "kill-symbol",
        "emergency-kill",
        "resume",
        "resume-trading",
        "pause-trading",
        "shutdown",
        "actions",
        "uploads",
        "webhooks",
        "approve-profile",
        "reject-profile",
        "approve-trade",
        "install",
        "uninstall",
        "onboarding",
        "remote",
    }
)

_FORBIDDEN_SETTING_KEYS: frozenset[str] = frozenset(
    {
        "paper_trading.enabled",
        "trading.paper_trading.enabled",
        "trading.force_live_override",
        "execution.force_live_override",
        "execution.ibkr.allow_live_ports",
    }
)


@dataclass(frozen=True)
class RoutePolicyDecision:
    """Deterministic 3-class classification result for an HTTP method + path."""

    policy_class: str
    allowed: bool
    requires_hitl: bool
    requires_admin: bool
    canonical_path: str
    reason: str
    matched_template: Optional[str] = None


def _compile_template(template: str) -> re.Pattern[str]:
    clean = template.rstrip("/") if template != "/" else "/"
    escaped = re.escape(clean)
    # Replace escaped `{param}` placeholders with single-segment non-empty regex
    pattern = re.sub(r"\\\{[a-zA-Z0-9_]+\\\}", r"[^/]+", escaped)
    if clean == "/api/v1/config/models/{model_id}":
        pattern = r"/api/v1/config/models/(?!test$|discover$|import$|discovery$|probe$).+"
    return re.compile(rf"^{pattern}$")


READ_SAFE_GET_TEMPLATES: tuple[str, ...] = (
    "/health",
    "/v1/models",
    "/v1/status",
    "/api/v1/ping",
    "/api/v1/overview",
    "/api/v1/activity",
    "/api/v1/analysis",
    "/api/v1/analysis-quality-realtime",
    "/api/v1/analysis/decision-dossier/{analysis_id}",
    "/api/v1/antigravity/profiles",
    "/api/v1/agents/hierarchy",
    "/api/v1/agents/groups/{group_id}/messages",
    "/api/v1/agents/groups/{group_id}/reports",
    "/api/v1/backtest/indicators",
    "/api/v1/backtest/runs",
    "/api/v1/backtest/runs/{run_id}",
    "/api/v1/backtest/runs/{run_id}/analytics",
    "/api/v1/backtest/strategies",
    "/api/v1/backtest/strategies/{strategy_id}",
    "/api/v1/benchmark/compare",
    "/api/v1/benchmark/leaderboard",
    "/api/v1/benchmark/models",
    "/api/v1/benchmark/quadrant/{run_id}",
    "/api/v1/benchmark/runs",
    "/api/v1/benchmark/runs/{run_id}",
    "/api/v1/benchmark/tasks",
    "/api/v1/brief",
    "/api/v1/briefs",
    "/api/v1/calendar/events",
    "/api/v1/calendar/upcoming",
    "/api/v1/config/budget-and-limits",
    "/api/v1/config/models",
    "/api/v1/config/models/discovery",
    "/api/v1/config/plugins/schemas",
    "/api/v1/config/plugins/{plugin_id}/schema",
    "/api/v1/config/providers",
    "/api/v1/config/providers/{provider_id}",
    "/api/v1/config/schema",
    "/api/v1/config/settings",
    "/api/v1/config/strategy-profiles",
    "/api/v1/config/ui-preferences",
    "/api/v1/debate-outcomes",
    "/api/v1/decision-distribution",
    "/api/v1/edge-metrics",
    "/api/v1/factor-analysis",
    "/api/v1/harness/library",
    "/api/v1/harness/tree",
    "/api/v1/health",
    "/api/v1/health/diagnostics",
    "/api/v1/llm-quota",
    "/api/v1/market/candles/{symbol}",
    "/api/v1/market/chart-config",
    "/api/v1/market/chart-workspace/{symbol}",
    "/api/v1/market/cot",
    "/api/v1/market/custom-indicators",
    "/api/v1/market/custom-indicators/{indicator_id}",
    "/api/v1/market/custom-indicators/{indicator_id}/export-mql5",
    "/api/v1/market/drawings/{symbol}",
    "/api/v1/market/fear-greed",
    "/api/v1/market/fedwatch",
    "/api/v1/market/indicators/{symbol}",
    "/api/v1/market/sentiment-composite",
    "/api/v1/market/structure/{symbol}",
    "/api/v1/market/yields",
    "/api/v1/mcp/clients",
    "/api/v1/mcp/tools",
    "/api/v1/memory/agents/{agent_id}",
    "/api/v1/memory/core-layers",
    "/api/v1/memory/lessons",
    "/api/v1/memory/playbooks",
    "/api/v1/memory/playbooks/{name}/history",
    "/api/v1/memory/reflections",
    "/api/v1/metrics",
    "/api/v1/missions",
    "/api/v1/missions/{mission_id}",
    "/api/v1/missions/{mission_id}/deliverables",
    "/api/v1/news/classified",
    "/api/v1/news/feed",
    "/api/v1/news/sentiment",
    "/api/v1/observability/cycles/{cycle_id}/feedback",
    "/api/v1/observability/cycles/{cycle_id}/lineage",
    "/api/v1/observability/decision-quality",
    "/api/v1/observability/graph-state",
    "/api/v1/observability/playbook-tree",
    "/api/v1/observability/prompt-cache-metrics",
    "/api/v1/observability/tool-latencies",
    "/api/v1/observability/trajectories",
    "/api/v1/orchestration/directives",
    "/api/v1/orchestration/feedback",
    "/api/v1/orchestration/incidents",
    "/api/v1/orchestration/proposals",
    "/api/v1/orchestration/status",
    "/api/v1/orders",
    "/api/v1/orders/pending",
    "/api/v1/paper-trading",
    "/api/v1/plugins",
    "/api/v1/plugins/catalog",
    "/api/v1/positions",
    "/api/v1/reports/tearsheet/latest",
    "/api/v1/risk",
    "/api/v1/risk/correlation-matrix",
    "/api/v1/risk/scorecard",
    "/api/v1/sessions",
    "/api/v1/sessions/{session_id}/messages",
    "/api/v1/signals/mt5",
    "/api/v1/signals/unified",
    "/api/v1/skills",
    "/api/v1/skills/crystallized",
    "/api/v1/skills/{name}/stats",
    "/api/v1/skills/{slug}",
    "/api/v1/ssvp-health",
    "/api/v1/system/logs",
    "/api/v1/tokens/context-tracker",
    "/api/v1/tokens/cycles",
    "/api/v1/tokens/per-turn-cost",
    "/api/v1/tokens/recent",
    "/api/v1/tokens/roles",
    "/api/v1/tokens/subsystems",
    "/api/v1/tokens/summary",
    "/api/v1/tokens/symbols",
    "/api/v1/traces",
    "/api/v1/traces/cycle/{cycle_id}",
    "/api/v1/traces/search",
    "/api/v1/traces/slow-llm",
    "/api/v1/traces/{trace_id}",
    "/api/v1/trades/history",
    "/api/v1/trades/history/export",
    "/api/v1/triggers",
    "/api/v1/twitter/feed",
    "/api/v1/vix",
)

MUTATE_HITL_ALLOW_RULES: tuple[tuple[str, str], ...] = (
    ("POST", "/api/v1/agents/groups/{group_id}/chat"),
    ("POST", "/api/v1/agents/groups/{group_id}/interrupt"),
    ("DELETE", "/api/v1/agents/groups/{group_id}/interrupt"),
    ("POST", "/api/v1/backtest/run"),
    ("POST", "/api/v1/backtest/strategies"),
    ("PUT", "/api/v1/backtest/strategies/{strategy_id}"),
    ("DELETE", "/api/v1/backtest/strategies/{strategy_id}"),
    ("POST", "/api/v1/backtest/strategies/ai-draft"),
    ("POST", "/api/v1/backtest/strategies/validate"),
    ("POST", "/api/v1/backtest/strategies/{strategy_id}/export-python"),
    ("POST", "/api/v1/benchmark/apply-winner"),
    ("POST", "/api/v1/benchmark/run"),
    ("POST", "/api/v1/brief/refresh"),
    ("POST", "/api/v1/config/models"),
    ("POST", "/api/v1/config/models/discover"),
    ("POST", "/api/v1/config/models/import"),
    ("PUT", "/api/v1/config/models/{model_id}"),
    ("DELETE", "/api/v1/config/models/{model_id}"),
    ("PUT", "/api/v1/config/settings"),
    ("POST", "/api/v1/config/strategy-profile"),
    ("POST", "/api/v1/config/strategy-profile/rollback"),
    ("POST", "/api/v1/config/strategy-toggle"),
    ("PATCH", "/api/v1/config/task-roles/{role}"),
    ("PUT", "/api/v1/config/ui-preferences"),
    ("POST", "/api/v1/harness/cycle"),
    ("PUT", "/api/v1/market/chart-config"),
    ("DELETE", "/api/v1/market/chart-config/{symbol}"),
    ("POST", "/api/v1/market/custom-indicators"),
    ("PUT", "/api/v1/market/custom-indicators/{indicator_id}"),
    ("DELETE", "/api/v1/market/custom-indicators/{indicator_id}"),
    ("POST", "/api/v1/market/custom-indicators/validate"),
    ("POST", "/api/v1/market/drawings/{symbol}"),
    ("PUT", "/api/v1/market/drawings/{drawing_id}"),
    ("DELETE", "/api/v1/market/drawings/{drawing_id}"),
    ("POST", "/api/v1/memory/agents/{agent_id}"),
    ("PUT", "/api/v1/memory/agents/{agent_id}/{memory_id}"),
    ("DELETE", "/api/v1/memory/agents/{agent_id}/{memory_id}"),
    ("POST", "/api/v1/memory/playbooks/{name}/rollback"),
    ("POST", "/api/v1/memory/search"),
    ("POST", "/api/v1/missions/{mission_id}/cancel"),
    ("POST", "/api/v1/missions/{mission_id}/extend"),
    ("POST", "/api/v1/missions/{mission_id}/pause"),
    ("POST", "/api/v1/missions/{mission_id}/steer"),
    ("POST", "/api/v1/news/{news_id}/fetch-full"),
    ("POST", "/api/v1/observability/cycles/{cycle_id}/feedback"),
    ("POST", "/api/v1/orchestration/digest/trigger"),
    ("POST", "/api/v1/orchestration/directives"),
    ("POST", "/api/v1/orchestration/proposals/{proposal_id}/decide"),
    ("PATCH", "/api/v1/sessions/{session_id}"),
    ("DELETE", "/api/v1/sessions/{session_id}"),
    ("POST", "/api/v1/skills"),
    ("PUT", "/api/v1/skills/{slug}"),
    ("DELETE", "/api/v1/skills/{slug}"),
    ("PUT", "/api/v1/skills/{slug}/consumers"),
    ("POST", "/api/v1/skills/crystallize"),
    ("POST", "/api/v1/skills/curate"),
    ("POST", "/api/v1/skills/{name}/deprecate"),
)

HARD_DENIED_RULES: tuple[tuple[str, str], ...] = (
    ("POST", "/v1/chat/completions"),
    ("GET", "/api/v1/mcp/sse"),
    ("POST", "/api/v1/mcp/clients"),
    ("PUT", "/api/v1/mcp/clients/{name}"),
    ("DELETE", "/api/v1/mcp/clients/{name}"),
    ("POST", "/api/v1/mcp/clients/{name}/test"),
    ("POST", "/api/v1/mcp/messages"),
    ("POST", "/api/v1/plugins/toggle"),
    ("PUT", "/api/v1/orders/pending/{ticket}"),
    ("DELETE", "/api/v1/orders/pending/{ticket}"),
    ("POST", "/api/v1/orders/preview"),
    ("POST", "/api/v1/orders/submit"),
    ("POST", "/api/v1/positions/{ticket}/breakeven"),
    ("POST", "/api/v1/positions/{ticket}/modify"),
    ("POST", "/api/v1/positions/{ticket}/trailing"),
    ("PUT", "/api/v1/config/budget-and-limits"),
    ("POST", "/api/v1/config/budget/clear-pause"),
    ("POST", "/api/v1/config/models/test"),
    ("POST", "/api/v1/config/providers"),
    ("PUT", "/api/v1/config/providers/{provider_id}"),
    ("DELETE", "/api/v1/config/providers/{provider_id}"),
    ("POST", "/api/v1/config/providers/{provider_id}/test"),
)

_COMPILED_READ_SAFE: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (t, _compile_template(t)) for t in READ_SAFE_GET_TEMPLATES
)
_COMPILED_MUTATE_HITL: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (m, t, _compile_template(t)) for m, t in MUTATE_HITL_ALLOW_RULES
)
_COMPILED_HARD_DENIED: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (m, t, _compile_template(t)) for m, t in HARD_DENIED_RULES
)


def canonicalize_api_request_path(
    raw_path: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
    query: Optional[Mapping[str, Any]] = None,
) -> tuple[bool, str, str]:
    """NFKC + single-% decode canonicalizer rejecting obfuscation, traversal, and override headers."""
    if headers is not None:
        for hdr_key in headers:
            if str(hdr_key).strip().lower() in FORBIDDEN_OVERRIDE_HEADERS:
                return False, "", f"Forbidden request header '{hdr_key}' rejected (fail-closed)."

    if query is not None:
        for qk, qv in query.items():
            qk_low = str(qk).strip().lower()
            if qk_low in FORBIDDEN_QUERY_PARAMS:
                return False, "", f"Forbidden query parameter '{qk}' rejected (fail-closed)."
            qv_str = str(qv)
            if "\x00" in qv_str or "%00" in qv_str.lower() or ".." in qv_str:
                return False, "", f"Unsafe value in query parameter '{qk}' rejected."

    if not isinstance(raw_path, str) or not raw_path.strip():
        return False, "", "API path must be a non-empty string."

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        return False, "", "Control characters rejected in API path."

    pre_nfkc = unicodedata.normalize("NFKC", raw_path.strip())
    low_pre = pre_nfkc.lower()
    if pre_nfkc.startswith(("http://", "https://", "//")):
        return False, "", "Absolute URLs or protocol-relative paths rejected; pass relative path."
    if any(tok in low_pre for tok in ("\\", "%5c", "%25", "%00", ";")):
        return False, "", "Encoded backslash, double-encoding, null-byte, or path parameter delimiter rejected."

    split_res = urlsplit(pre_nfkc)
    if split_res.query:
        for pair in split_res.query.split("&"):
            k_part = pair.split("=", 1)[0].strip().lower()
            if k_part in FORBIDDEN_QUERY_PARAMS or ".." in pair:
                return False, "", "Forbidden inline query string rejected."
    if split_res.fragment:
        return False, "", "URL fragment rejected."

    decoded = unicodedata.normalize("NFKC", unquote(split_res.path))
    if any(ch in decoded for ch in ("\\", ";", "\x00", "?", "#")) or "%" in decoded:
        return False, "", "Post-decode unsafe character or nested encoding detected."
    if "//" in decoded:
        return False, "", "Repeated slashes '//' rejected in API path."
    if not decoded.startswith("/"):
        decoded = "/" + decoded

    raw_segments = [s for s in decoded.split("/") if s]
    for seg in raw_segments:
        if seg in (".", "..") or seg.endswith("."):
            return False, "", f"Path traversal or trailing dot segment '{seg}' rejected."

    canonical = "/" + "/".join(raw_segments) if raw_segments else "/"
    return True, canonical, ""


def _segments_lower(canonical_path: str) -> list[str]:
    return [seg.lower() for seg in canonical_path.strip("/").split("/") if seg]


def _matches_dangerous_segment(segments: list[str]) -> Optional[str]:
    for seg in segments:
        if seg in DANGEROUS_SEGMENTS:
            return seg
    return None


def classify_api_route(method: str, canonical_path: str) -> RoutePolicyDecision:
    """Classify `(method, canonical_path)` strictly via Exhaustive 3-Class Policy (Default-Deny)."""
    norm_method = (method or "GET").strip().upper()
    clean_path = canonical_path.rstrip("/") if canonical_path != "/" else "/"
    segments = _segments_lower(clean_path)

    bad_seg = _matches_dangerous_segment(segments)
    if bad_seg is not None:
        return RoutePolicyDecision(
            policy_class=API_CLASS_HARD_DENIED,
            allowed=False,
            requires_hitl=False,
            requires_admin=False,
            canonical_path=clean_path,
            reason=f"Route segment '{bad_seg}' is hard-denied for monika_api.",
        )

    for rule_method, template, pattern in _COMPILED_HARD_DENIED:
        if norm_method == rule_method and pattern.fullmatch(clean_path):
            return RoutePolicyDecision(
                policy_class=API_CLASS_HARD_DENIED,
                allowed=False,
                requires_hitl=False,
                requires_admin=False,
                canonical_path=clean_path,
                reason=f"Endpoint '{norm_method} {template}' is hard-denied.",
                matched_template=template,
            )

    if norm_method == "GET":
        for template, pattern in _COMPILED_READ_SAFE:
            if pattern.fullmatch(clean_path):
                return RoutePolicyDecision(
                    policy_class=API_CLASS_READ_SAFE,
                    allowed=True,
                    requires_hitl=False,
                    requires_admin=False,
                    canonical_path=clean_path,
                    reason="Read-only safe GET endpoint.",
                    matched_template=template,
                )

    for rule_method, template, pattern in _COMPILED_MUTATE_HITL:
        if norm_method == rule_method and pattern.fullmatch(clean_path):
            return RoutePolicyDecision(
                policy_class=API_CLASS_MUTATE_HITL,
                allowed=True,
                requires_hitl=True,
                requires_admin=True,
                canonical_path=clean_path,
                reason="Mutating endpoint permitted only under Admin RBAC + HITL confirmation.",
                matched_template=template,
            )

    return RoutePolicyDecision(
        policy_class=API_CLASS_UNCLASSIFIED,
        allowed=False,
        requires_hitl=False,
        requires_admin=False,
        canonical_path=clean_path,
        reason=f"Route '{norm_method} {clean_path}' is unclassified (fail-closed default-deny).",
    )


def validate_api_mutation_body(canonical_path: str, body: Any) -> Optional[str]:
    """Extra fail-closed body guard preventing safety-flag weakening via generic settings PUT."""
    if canonical_path == "/api/v1/config/settings" and isinstance(body, Mapping):
        raw_settings = body.get("settings")
        root_cfg: Mapping[Any, Any] = raw_settings if isinstance(raw_settings, Mapping) else body
        paper = root_cfg.get("paper_trading")
        if isinstance(paper, Mapping) and paper.get("enabled") is False:
            return "Disabling paper_trading.enabled via monika_api is blocked (fail-closed)."
        trading = root_cfg.get("trading")
        if isinstance(trading, Mapping):
            tr_paper = trading.get("paper_trading")
            if isinstance(tr_paper, Mapping) and tr_paper.get("enabled") is False:
                return "Disabling trading.paper_trading.enabled via monika_api is blocked (fail-closed)."
            if trading.get("force_live_override") is True:
                return "Setting trading.force_live_override via monika_api is blocked (fail-closed)."
        execution = root_cfg.get("execution")
        if isinstance(execution, Mapping):
            if execution.get("force_live_override") is True:
                return "Setting execution.force_live_override via monika_api is blocked."
            ibkr = execution.get("ibkr")
            if isinstance(ibkr, Mapping) and ibkr.get("allow_live_ports") is True:
                return "Setting execution.ibkr.allow_live_ports via monika_api is blocked."
        if "security" in root_cfg:
            return "Mutating top-level 'security' section via monika_api is blocked."
    return None


__all__ = [
    "API_CLASS_HARD_DENIED",
    "API_CLASS_MUTATE_HITL",
    "API_CLASS_READ_SAFE",
    "API_CLASS_UNCLASSIFIED",
    "DANGEROUS_SEGMENTS",
    "FORBIDDEN_OVERRIDE_HEADERS",
    "FORBIDDEN_QUERY_PARAMS",
    "HARD_DENIED_RULES",
    "MUTATE_HITL_ALLOW_RULES",
    "READ_SAFE_GET_TEMPLATES",
    "RoutePolicyDecision",
    "canonicalize_api_request_path",
    "classify_api_route",
    "validate_api_mutation_body",
]
