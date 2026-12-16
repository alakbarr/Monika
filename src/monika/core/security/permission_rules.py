"""Declarative Workspace Permission Rules Loader and Evaluator (.monika/permissions.yaml)."""

from __future__ import annotations

import fnmatch
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, Tuple

import yaml

logger = logging.getLogger("TradingAgent.Security.PermissionRules")

RuleDecisionKind = Literal["allow", "ask_approval", "deny"]

_PERM_FILENAMES: Tuple[str, ...] = (".monika/permissions.yaml", ".monika/permissions.yml")
_PRIMARY_ARG_KEYS: Tuple[str, ...] = (
    "command",
    "cmd",
    "path",
    "file_path",
    "target_path",
    "filepath",
    "filename",
    "url",
    "tool_name",
    "query",
    "code",
)


@dataclass(frozen=True, slots=True)
class PermissionRuleMatch:
    """Result of matching a tool call against declarative workspace permission rules."""

    decision: RuleDecisionKind
    rule: str
    reason: str
    detail: str


@dataclass(frozen=True, slots=True)
class _ParsedRule:
    raw: str
    tool_pattern: str
    arg_pattern: Optional[str]


@dataclass(frozen=True, slots=True)
class _CachedRuleset:
    mtime_ns: int
    allow: Tuple[_ParsedRule, ...]
    ask: Tuple[_ParsedRule, ...]
    deny: Tuple[_ParsedRule, ...]
    invalid_reason: Optional[str] = None


_RULESET_CACHE: dict[str, _CachedRuleset] = {}


def clear_permission_rules_cache() -> None:
    """Clear cached parsed workspace permission rulesets (for test isolation)."""
    _RULESET_CACHE.clear()


def _parse_single_rule(raw_rule: Any) -> _ParsedRule:
    text = str(raw_rule or "").strip()
    if not text:
        raise ValueError("Permission rule entry cannot be empty.")
    if "(" in text and text.endswith(")"):
        idx = text.index("(")
        tool_pat = text[:idx].strip().lower()
        arg_pat = text[idx + 1 : -1].strip()
        if not tool_pat or not arg_pat:
            raise ValueError(f"Malformed scoped permission rule '{text}'.")
        return _ParsedRule(raw=text, tool_pattern=tool_pat, arg_pattern=arg_pat)
    return _ParsedRule(raw=text, tool_pattern=text.lower(), arg_pattern=None)


def _parse_rule_list(raw_list: Any, section: str) -> Tuple[_ParsedRule, ...]:
    if raw_list is None:
        return ()
    if not isinstance(raw_list, list):
        raise ValueError(f"Section '{section}' in .monika/permissions.yaml must be a YAML list.")
    return tuple(_parse_single_rule(item) for item in raw_list)


def _resolve_permissions_file(workspace_cwd: Optional[str]) -> Optional[Path]:
    base = Path(workspace_cwd) if workspace_cwd else Path.cwd()
    for rel in _PERM_FILENAMES:
        candidate = base / rel
        if candidate.is_file():
            return candidate
    return None


def _load_ruleset(perm_file: Path) -> _CachedRuleset:
    resolved = str(os.path.realpath(str(perm_file)))
    mtime_ns = perm_file.stat().st_mtime_ns
    cached = _RULESET_CACHE.get(resolved)
    if cached is not None and cached.mtime_ns == mtime_ns:
        return cached
    try:
        raw = yaml.safe_load(perm_file.read_text(encoding="utf-8"))
        if raw is None:
            raw = {}
        if not isinstance(raw, Mapping):
            raise ValueError("Root of .monika/permissions.yaml must be a YAML mapping.")
        parsed = _CachedRuleset(
            mtime_ns=mtime_ns,
            allow=_parse_rule_list(raw.get("allow"), "allow"),
            ask=_parse_rule_list(raw.get("ask"), "ask"),
            deny=_parse_rule_list(raw.get("deny"), "deny"),
        )
    except Exception as exc:
        logger.warning("[PermissionRules] Failed closed on malformed '%s': %s", perm_file, exc)
        parsed = _CachedRuleset(
            mtime_ns=mtime_ns,
            allow=(),
            ask=(),
            deny=(),
            invalid_reason=f"Invalid .monika/permissions.yaml ({exc})",
        )
    if len(_RULESET_CACHE) >= 64:
        _RULESET_CACHE.clear()
    _RULESET_CACHE[resolved] = parsed
    return parsed


def _extract_primary_arg(arguments: Optional[Mapping[str, Any]]) -> str:
    if not isinstance(arguments, Mapping):
        return ""
    for key in _PRIMARY_ARG_KEYS:
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().replace("\\", "/")
    return ""


def _rule_matches(rule: _ParsedRule, tool_lower: str, primary_arg: str) -> bool:
    if not fnmatch.fnmatchcase(tool_lower, rule.tool_pattern):
        return False
    if rule.arg_pattern is None:
        return True
    if not primary_arg:
        return False
    return fnmatch.fnmatchcase(primary_arg.lower(), rule.arg_pattern.lower())


def evaluate_permission_rules(
    tool_name: str,
    arguments: Optional[Mapping[str, Any]] = None,
    *,
    workspace_cwd: Optional[str] = None,
) -> Optional[PermissionRuleMatch]:
    """Evaluate tool invocation against `.monika/permissions.yaml` (`deny` > `ask` > `allow`)."""
    perm_file = _resolve_permissions_file(workspace_cwd)
    if perm_file is None:
        return None
    ruleset = _load_ruleset(perm_file)
    if ruleset.invalid_reason is not None:
        return PermissionRuleMatch(
            decision="deny",
            rule="<invalid>",
            reason="INVALID_PERMISSION_RULES",
            detail=ruleset.invalid_reason,
        )

    tool_lower = (tool_name or "").strip().lower()
    primary_arg = _extract_primary_arg(arguments)

    for section_decision, reason_code, detail_prefix, rules in (
        ("deny", "PERMISSION_RULE_DENY", "Blocked by .monika/permissions.yaml deny rule", ruleset.deny),
        ("ask_approval", "PERMISSION_RULE_ASK", "Approval required by .monika/permissions.yaml ask rule", ruleset.ask),
        ("allow", "PERMISSION_RULE_ALLOW", "Permitted by .monika/permissions.yaml allow rule", ruleset.allow),
    ):
        for rule in rules:
            if _rule_matches(rule, tool_lower, primary_arg):
                kind: RuleDecisionKind = (
                    "deny"
                    if section_decision == "deny"
                    else ("ask_approval" if section_decision == "ask_approval" else "allow")
                )
                return PermissionRuleMatch(
                    decision=kind,
                    rule=rule.raw,
                    reason=reason_code,
                    detail=f"{detail_prefix}: '{rule.raw}'.",
                )
    return None


__all__ = [
    "PermissionRuleMatch",
    "RuleDecisionKind",
    "clear_permission_rules_cache",
    "evaluate_permission_rules",
]
