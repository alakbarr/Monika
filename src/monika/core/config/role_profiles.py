"""
Role Capability Profiles covering all Monika canonical task roles across 6 domain profiles:
`trading`, `coding`, `research`, `cua`, `chat`, `subagent`.
"""

from __future__ import annotations

import ast
import logging
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from monika.core.config.profile_applicator import ALL_TASK_ROLES

_logger = logging.getLogger("TradingAgent.RoleProfiles")

# Strictly acyclic LEGACY -> CANONICAL role aliases. Canonical role names must NEVER appear as keys.
# Ordering matters for normalize_task_roles_dict(): chat_interactive_* precede chat_telegram*
# so interactive settings take precedence over legacy Telegram configs during migration.
LEGACY_ROLE_ALIASES: Dict[str, str] = {
    "chat_interactive_fast": "chat_fast",
    "chat_interactive_balanced": "chat_medium",
    "chat_interactive_reasoning": "chat_deep",
    "chat_interactive_pro": "deep_research",
    "chat_telegram": "chat_fast",
    "chat_telegram_medium": "chat_medium",
    "chat_telegram_complex": "chat_deep",
    "chat_telegram_lite": "chat_fast",
    "cron_assistant": "chat_medium",
    "stage2_adjudicator": "stage2_per_asset_primary",
    "stage2_synthesis": "stage2_per_asset_primary",
    "macro_analyst": "specialist_macro",
    "sentiment_analyst": "specialist_sentiment",
    "summarizer": "context_compaction",
    "risk_gate": "portfolio_synthesis",
    "risk_gate_conservative": "portfolio_synthesis",
    "risk_gate_aggressive": "portfolio_synthesis",
    "risk_gate_neutral": "portfolio_synthesis",
    "portfolio_manager_per_trade": "portfolio_synthesis",
    "conservative_risk": "portfolio_synthesis",
    "aggressive_risk": "portfolio_synthesis",
    "neutral_risk": "portfolio_synthesis",
    "portfolio_manager": "portfolio_synthesis",
    "decision_telegram_intent": "decision_chat_intent",
    "decision_debate_evaluator": "debate_judge",
    "reflection": "trade_reflection",
    "bear_analyst": "debate_bear",
    "bull_analyst": "debate_bull",
    "macro_bear": "debate_bear",
    "macro_bull": "debate_bull",
    "investment_judge": "debate_judge",
    "judge": "debate_judge",
    "macro_judge": "debate_judge",
    "debate_synthesizer": "debate_judge",
    "fundamental_stage": "stage1_fundamental",
    "per_asset_stage": "stage2_per_asset_primary",
    "chronicle_writer": "macro_chronicle_curator",
    "lesson_consolidator": "macro_chronicle_curator",
    "code_modification": "coding_agent",
    "self_improver": "coding_agent",
    "skill_crystallizer": "strategy_discovery",
    "output_verifier": "adjudication_verifier",
    "stage2_second_opinion": "stage2_per_asset_secondary",
    "eval_runner": "adjudication_verifier",
    "devops_agent": "coding_agent",
    "jev_thinking_router": "stage1_shadow_check",
    "jev_confluence_gate": "stage2_prescreen",
    "jev_session_timing_gate": "stage2_session_trigger",
    "jev_news_realtime": "decision_news_realtime",
    "jev_trigger_validator": "decision_trigger_validator",
    "jev_position_guard": "decision_position_guard",
    "jev_telegram_intent": "decision_chat_intent",
    "jev_exit_prescreen": "decision_exit_prescreen",
    "jev_debate_evaluator": "debate_judge",
    "moa_proposer": "specialist_macro",
    "moa_aggregator": "debate_judge",
    "subagent_macro": "specialist_macro",
    "subagent_technical": "specialist_technical",
    "subagent_sentiment": "specialist_sentiment",
    "subagent_code_explorer": "repo_researcher",
    "subagent_web_researcher": "deep_research",
    "subagent_verifier": "code_reviewer",
}


LEGACY_BENCHMARK_TIER_ALIASES: Dict[str, str] = {"system_one": "decision_model"}


def resolve_benchmark_tier_name(tier: Optional[str]) -> Optional[str]:
    """Resolve deprecated benchmark tier names (e.g. 'system_one') to canonical names."""
    if not tier:
        return tier
    return LEGACY_BENCHMARK_TIER_ALIASES.get(tier, tier)


def normalize_task_roles_dict(task_roles: Dict[str, object], *, pop_legacy: bool = True) -> List[str]:
    """Translate deprecated task_role keys inside a task_roles mapping to canonical names."""
    migrated: List[str] = []
    for legacy_role, canonical_role in LEGACY_ROLE_ALIASES.items():
        if legacy_role not in task_roles:
            continue
        legacy_val = task_roles.pop(legacy_role) if pop_legacy else task_roles[legacy_role]
        if canonical_role not in task_roles:
            task_roles[canonical_role] = legacy_val
            migrated.append(f"Migrated 'llm.task_roles.{legacy_role}' -> 'llm.task_roles.{canonical_role}'")
        elif pop_legacy:
            migrated.append(
                f"Removed redundant legacy 'llm.task_roles.{legacy_role}' (canonical '{canonical_role}' already present)"
            )
    return migrated


def resolve_canonical_task_role(role_name: str, *, warn: bool = True) -> str:
    """Resolve legacy task_role aliases to their canonical name, emitting a deprecation warning."""
    key = (role_name or "").strip()
    canonical = LEGACY_ROLE_ALIASES.get(key)
    if canonical:
        if warn:
            msg = (
                f"Deprecated task_role '{key}' resolved to canonical '{canonical}'. "
                "Update caller to use the canonical role name."
            )
            warnings.warn(msg, DeprecationWarning, stacklevel=2)
            _logger.warning(f"[RoleProfiles] {msg}")
        return canonical
    return key


@dataclass(frozen=True, slots=True)
class RoleCapabilityProfile:
    """Immutable capability, budget, and safety policy for a task role."""

    role_name: str
    domain_profile: str  # 'trading' | 'coding' | 'research' | 'cua' | 'chat' | 'subagent'
    allowed_tool_categories: Tuple[str, ...]
    allow_broker_write: bool = False
    allow_filesystem_write: bool = False
    allow_deliverable_write: bool = False
    allow_cua: bool = False
    default_thinking_budget: int = 1024
    max_turns: int = 15
    max_turn_cost_usd: float = 1.50
    min_answer_tokens: int = 1024


_ZERO_THINKING_SET = frozenset(
    {
        "chat_fast",
        "news_classification",
        "news_classification_escalation",
        "news_classification_verifier",
        "news_digest",
        "news_digest_macro_overview",
        "stage1_shadow_check",
        "stage2_prescreen",
        "decision_news_realtime",
        "decision_trigger_validator",
        "decision_position_guard",
        "decision_chat_intent",
        "decision_exit_prescreen",
        "pattern_context_verifier",
        "context_compaction",
        "voice_transcription",
    }
)

# Per AGENTS.md §1 ("AI proposes, the Mechanical Fortress disposes"):
# No LLM task role may directly hold broker write authority.
_EXECUTION_ROLES: frozenset[str] = frozenset()

_CODING_ROLES = frozenset(
    {
        "coding_agent",
        "code_reviewer",
        "repo_researcher",
        "plan_architect",
    }
)

_CUA_ROLES = frozenset(
    {
        "cua_desktop_operator",
    }
)

_RESEARCH_ROLES = frozenset(
    {
        "deep_research",
        "deep_research_synthesizer",
        "strategy_discovery",
        "report_synthesizer",
        "macro_chronicle_curator",
    }
)

_CHAT_ROLES = frozenset(
    {
        "chat_fast",
        "chat_medium",
        "chat_deep",
    }
)


def is_interactive_chat_role(role_name: Optional[str]) -> bool:
    """Return True if role_name (or its legacy alias) resolves to a canonical Monika chat role."""
    resolved = resolve_canonical_task_role(str(role_name or ""), warn=False).lower()
    return resolved in _CHAT_ROLES


_UTILITY_MEDIA_ROLES = frozenset(
    {
        "voice_transcription",
    }
)

_MEMORY_INTERNAL_ROLES = frozenset(
    {
        "context_compaction",
        "trade_reflection",
    }
)

_DECISION_MODEL_ROLES = frozenset(
    {
        "decision_news_realtime",
        "decision_trigger_validator",
        "decision_position_guard",
        "decision_chat_intent",
        "decision_exit_prescreen",
    }
)

_VERIFIER_CLASSIFIER_ROLES = frozenset(
    {
        "stage1_shadow_check",
        "stage2_prescreen",
        "news_classification",
        "news_classification_escalation",
        "news_classification_verifier",
        "news_digest",
        "news_digest_macro_overview",
        "news_digest_verifier",
        "fundamental_verifier",
        "adjudication_verifier",
        "pattern_context_verifier",
    }
)

_SUBAGENT_ROLES = frozenset(
    {
        "specialist_technical",
        "specialist_sentiment",
        "specialist_macro",
        "debate_bear",
        "debate_bull",
        "debate_judge",
        "adversarial_check",
    }
)


def _build_profile(role_name: str) -> RoleCapabilityProfile:
    if role_name in _CODING_ROLES:
        can_write = role_name in ("coding_agent", "plan_architect")
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="coding",
            allowed_tool_categories=(
                "CORE",
                "CODING",
                "COMPUTATION",
                "SHELL",
                "FILESYSTEM",
                "GIT",
                "SEARCH",
                "MULTI_AGENT",
                "MEMORY",
                "TASK_MANAGEMENT",
                "INTERACTIVE",
                "MCP",
                "STRATEGY_LAB",
            ),
            allow_broker_write=False,
            allow_filesystem_write=can_write,
            allow_cua=False,
            default_thinking_budget=10000 if role_name in ("coding_agent", "plan_architect") else 4096,
            max_turns=45 if role_name == "coding_agent" else 30,
            max_turn_cost_usd=3.50,
            min_answer_tokens=2048,
        )

    if role_name in _CUA_ROLES:
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="cua",
            allowed_tool_categories=(
                "CORE",
                "CUA",
                "BROWSER",
                "WEB",
                "SHELL",
                "FILESYSTEM",
                "GENERAL",
                "SYSTEM",
                "MCP",
            ),
            allow_broker_write=False,
            allow_filesystem_write=True,
            allow_cua=True,
            default_thinking_budget=4096,
            max_turns=35,
            max_turn_cost_usd=2.50,
            min_answer_tokens=2048,
        )

    if role_name in _RESEARCH_ROLES:
        if "deep_research" in role_name:
            res_budget = 10000
        elif role_name == "report_synthesizer":
            res_budget = 1024
        elif role_name == "macro_chronicle_curator":
            res_budget = 2048
        else:
            res_budget = 4096
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="research",
            allowed_tool_categories=(
                "CORE",
                "WEB",
                "MACRO",
                "TECHNICAL",
                "SENTIMENT",
                "POSITION",
                "MEMORY",
                "SEARCH",
                "FILESYSTEM",
                "MCP",
                "MISSIONS",
                "STRATEGY_LAB",
            ),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_deliverable_write=role_name in ("report_synthesizer", "deep_research_synthesizer"),
            allow_cua=False,
            default_thinking_budget=res_budget,
            max_turns=30,
            max_turn_cost_usd=2.00,
            min_answer_tokens=2048,
        )

    if role_name in _CHAT_ROLES:
        is_deep_chat = role_name == "chat_deep"
        budget = 0 if role_name in _ZERO_THINKING_SET else (4096 if is_deep_chat else 1024)
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="chat",
            allowed_tool_categories=(
                "CORE",
                "MACRO",
                "TECHNICAL",
                "SENTIMENT",
                "POSITION",
                "EXECUTION",
                "WEB",
                "MEMORY",
                "SEARCH",
                "FILESYSTEM",
                "CODING",
                "COMPUTATION",
                "KNOWLEDGE",
                "REPORTING",
                "ANALYSIS",
                "GIT",
                "SHELL",
                "BROWSER",
                "CUA",
                "MULTI_AGENT",
                "INTERACTIVE",
                "TASK_MANAGEMENT",
                "MCP",
                "MISSIONS",
                "STRATEGY_LAB",
            ),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_deliverable_write=role_name in ("chat_medium", "chat_deep"),
            allow_cua=False,
            default_thinking_budget=budget,
            max_turns=20 if is_deep_chat else 12,
            max_turn_cost_usd=1.00,
            min_answer_tokens=2048 if budget >= 4096 else 1024,
        )

    if role_name in _UTILITY_MEDIA_ROLES:
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="chat",
            allowed_tool_categories=(),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_deliverable_write=False,
            allow_cua=False,
            default_thinking_budget=0,
            max_turns=1,
            max_turn_cost_usd=0.10,
            min_answer_tokens=512,
        )

    if role_name in _MEMORY_INTERNAL_ROLES:
        if role_name == "context_compaction":
            return RoleCapabilityProfile(
                role_name=role_name,
                domain_profile="subagent",
                allowed_tool_categories=("CORE", "MEMORY"),
                allow_broker_write=False,
                allow_filesystem_write=False,
                allow_deliverable_write=False,
                allow_cua=False,
                default_thinking_budget=0,
                max_turns=1,
                max_turn_cost_usd=0.15,
                min_answer_tokens=1024,
            )
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="trading",
            allowed_tool_categories=("CORE", "MEMORY", "MACRO"),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_deliverable_write=False,
            allow_cua=False,
            default_thinking_budget=2048,
            max_turns=3,
            max_turn_cost_usd=0.25,
            min_answer_tokens=1024,
        )

    if role_name in _SUBAGENT_ROLES:
        budget = 0 if role_name in _ZERO_THINKING_SET else 4096
        sub_max_turns = 15
        if role_name == "specialist_technical":
            cats: Tuple[str, ...] = ("CORE", "TECHNICAL")
            budget = 2048
        elif role_name == "specialist_sentiment":
            cats = ("CORE", "SENTIMENT", "MACRO")
            budget = 2048
        elif role_name == "specialist_macro":
            cats = ("CORE", "MACRO")
            budget = 2048
        elif role_name == "adversarial_check":
            cats = ("CORE", "MACRO", "TECHNICAL", "SENTIMENT", "POSITION")
            budget = 1024
        elif role_name in ("debate_bull", "debate_bear", "debate_judge"):
            cats = ("CORE", "MACRO", "TECHNICAL", "SENTIMENT", "POSITION", "WEB", "MULTI_AGENT")
            budget = 2048
        else:
            cats = ("CORE", "MACRO", "TECHNICAL", "SENTIMENT", "POSITION")
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="subagent",
            allowed_tool_categories=cats,
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_deliverable_write=False,
            allow_cua=False,
            default_thinking_budget=budget,
            max_turns=sub_max_turns,
            max_turn_cost_usd=0.50,
            min_answer_tokens=2048 if budget > 0 else 1024,
        )

    if role_name in _DECISION_MODEL_ROLES:
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="trading",
            allowed_tool_categories=(),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_deliverable_write=False,
            allow_cua=False,
            default_thinking_budget=0,
            max_turns=1,
            max_turn_cost_usd=0.05,
            min_answer_tokens=256,
        )

    if role_name in _VERIFIER_CLASSIFIER_ROLES:
        default_budget = 0 if role_name in _ZERO_THINKING_SET else 1024
        answer_floor = 2048 if role_name == "adjudication_verifier" else 1024
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="trading",
            allowed_tool_categories=(),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_deliverable_write=False,
            allow_cua=False,
            default_thinking_budget=default_budget,
            max_turns=1,
            max_turn_cost_usd=0.15,
            min_answer_tokens=answer_floor,
        )

    # Default: trading domain role
    _trading_budget_overrides = {
        "stage1_delta_revision": 1024,
        "stage2_session_trigger": 1024,
        "cot_precompute": 2048,
        "portfolio_synthesis": 2048,
        "trade_reflection": 2048,
    }
    budget = 0 if role_name in _ZERO_THINKING_SET else _trading_budget_overrides.get(role_name, 4096)
    return RoleCapabilityProfile(
        role_name=role_name,
        domain_profile="trading",
        allowed_tool_categories=("CORE", "MACRO", "TECHNICAL", "SENTIMENT", "POSITION", "WEB", "MULTI_AGENT"),
        allow_broker_write=False,
        allow_filesystem_write=False,
        allow_deliverable_write=False,
        allow_cua=False,
        default_thinking_budget=budget,
        max_turns=25,
        max_turn_cost_usd=1.50,
        min_answer_tokens=2048
        if (budget >= 2048 or "stage" in role_name or "judge" in role_name or "adjudicat" in role_name)
        else 1024,
    )


ROLE_CAPABILITY_PROFILES: Dict[str, RoleCapabilityProfile] = {role: _build_profile(role) for role in ALL_TASK_ROLES}


def get_role_capability_profile(role_name: str) -> RoleCapabilityProfile:
    """Resolve the immutable capability profile for `role_name`, falling back to fail-closed read-only trading."""
    key = resolve_canonical_task_role(role_name, warn=False)
    if key in ROLE_CAPABILITY_PROFILES:
        return ROLE_CAPABILITY_PROFILES[key]
    return RoleCapabilityProfile(
        role_name=key or "unknown",
        domain_profile="trading",
        allowed_tool_categories=("CORE",),
        allow_broker_write=False,
        allow_filesystem_write=False,
        allow_deliverable_write=False,
        allow_cua=False,
        default_thinking_budget=1024,
        max_turns=10,
        max_turn_cost_usd=1.50,
    )


def validate_all_role_profiles() -> Dict[str, RoleCapabilityProfile]:
    """Verify all canonical task roles, zero broker write authority, and strictly acyclic legacy aliases."""
    canonical_set = set(ALL_TASK_ROLES)
    missing = [r for r in ALL_TASK_ROLES if r not in ROLE_CAPABILITY_PROFILES]
    if missing:
        raise ValueError(f"Missing RoleCapabilityProfile definitions for roles: {missing}")
    broker_writers = [r for r, p in ROLE_CAPABILITY_PROFILES.items() if p.allow_broker_write]
    if broker_writers:
        raise ValueError(f"LLM roles must never set allow_broker_write=True: {broker_writers}")
    alias_cycles = sorted(set(LEGACY_ROLE_ALIASES.keys()) & canonical_set)
    if alias_cycles:
        raise ValueError(f"LEGACY_ROLE_ALIASES contains canonical role keys (cycle risk): {alias_cycles}")
    invalid_targets = sorted(set(LEGACY_ROLE_ALIASES.values()) - canonical_set)
    if invalid_targets:
        raise ValueError(f"LEGACY_ROLE_ALIASES points to non-canonical targets: {invalid_targets}")
    return dict(ROLE_CAPABILITY_PROFILES)


def validate_literal_task_roles_in_src(src_root: Optional[Path | str] = None) -> List[Tuple[str, int, str, str]]:
    """
    AST-scan production source files under `src/monika/` for literal task role strings passed to
    `get_client_for_task(...)`, `get_role_capability_profile(...)`, `PromptCompiler.compile_role_system_prompt(...)`,
    or any explicit `task_role="..."` call keyword. Returns `(path, lineno, call_name, role_literal)` tuples for any
    non-canonical role (typo or unresolved legacy alias).
    """
    root = Path(src_root) if src_root is not None else Path(__file__).resolve().parents[2]
    canonical_set = set(ALL_TASK_ROLES)
    violations: List[Tuple[str, int, str, str]] = []
    for py_file in sorted(root.rglob("*.py")):
        try:
            src_text = py_file.read_text(encoding="utf-8-sig")
            if (
                "task_role" not in src_text
                and "get_client_for_task" not in src_text
                and "get_role_capability_profile" not in src_text
            ):
                continue
            tree = ast.parse(src_text)
        except Exception as exc:
            logging.getLogger(__name__).debug("Skipping unparseable file %s in task role scan: %s", py_file, exc)
            continue
        rel_path = py_file.as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn_name = ""
            if isinstance(node.func, ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr

            if fn_name in ("get_client_for_task", "get_role_capability_profile"):
                arg = node.args[0] if node.args else None
                for kw in node.keywords:
                    if kw.arg in ("task_role", "role_name"):
                        arg = kw.value
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    if arg.value not in canonical_set:
                        violations.append((rel_path, node.lineno, fn_name, arg.value))

            for kw in node.keywords:
                if kw.arg == "task_role" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    if kw.value.value not in canonical_set:
                        violations.append((rel_path, node.lineno, f"{fn_name}(task_role=)", kw.value.value))
    return violations


def validate_all_62_role_profiles() -> Dict[str, RoleCapabilityProfile]:
    """Deprecated backward-compatible wrapper around `validate_all_role_profiles` (47 canonical roles)."""
    return validate_all_role_profiles()
