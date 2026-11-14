"""
Three-tier system prompt architecture for prompt cache stability.
Optimized for provider prompt prefix caching across Anthropic, Gemini, and OpenAI.
"""

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union


@dataclass
class PromptTier:
    """Represents a tier of system prompt content with cache stability metadata."""

    content: str
    cache_control: Optional[dict] = None  # e.g., {"type": "ephemeral"} for Anthropic


@dataclass
class TieredSystemPrompt:
    """Three-tier system prompt optimized for provider prompt caching.

    Tier 1 STABLE: Never changes within a session (identity, behavioral rules, tool schemas).
    Tier 2 CONTEXT: Changes only when workspace/project changes (skills catalog, instrument list).
    Tier 3 VOLATILE: Frozen snapshot at session/cycle start (chronicle, macro reality, timestamps).
    """

    tier1_stable: str = ""  # Agent identity, behavioral rules, core tool guidelines
    tier2_context: str = ""  # Skills catalog, instrument list, project context
    tier3_volatile: str = ""  # Chronicle, macro reality snapshot, session state

    def assemble(self, provider: str = "default", quarantine_volatile: bool = False) -> Union[str, List[dict]]:
        """Assemble prompt for the specific provider's caching capabilities.

        When quarantine_volatile is True, tier3_volatile is excluded from the system prompt
        and should be placed into the trailing user message to keep the system prompt KV-cache invariant.
        """
        if provider == "anthropic":
            blocks: List[dict] = []
            if self.tier1_stable:
                blocks.append(
                    {
                        "type": "text",
                        "text": self.tier1_stable,
                        "cache_control": {"type": "ephemeral"},
                    }
                )
            if self.tier2_context:
                blocks.append(
                    {
                        "type": "text",
                        "text": self.tier2_context,
                        "cache_control": {"type": "ephemeral"},
                    }
                )
            if self.tier3_volatile and not quarantine_volatile:
                blocks.append(
                    {
                        "type": "text",
                        "text": self.tier3_volatile,
                    }
                )
            return blocks

        # Default (OpenAI, Gemini, Ollama, Groq):
        if quarantine_volatile:
            parts = [p.strip() for p in (self.tier1_stable, self.tier2_context) if p and p.strip()]
        else:
            parts = [p.strip() for p in (self.tier1_stable, self.tier2_context, self.tier3_volatile) if p and p.strip()]
        return "\n\n".join(parts)

    def compile_stable_system(self) -> str:
        """Returns 100% cache-invariant system prompt (Tier 1 + Tier 2 only)."""
        parts = [p.strip() for p in (self.tier1_stable, self.tier2_context) if p and p.strip()]
        return "\n\n".join(parts)

    def compile_tuple(self) -> Tuple[str, str]:
        """Returns (cacheable_prefix, dynamic_suffix) tuple compatible with PromptCacheManager."""
        prefix_parts = [p.strip() for p in (self.tier1_stable, self.tier2_context) if p and p.strip()]
        prefix = "\n\n".join(prefix_parts)
        suffix = self.tier3_volatile.strip() if self.tier3_volatile else ""
        return (prefix, suffix)

    def get_ephemeral_overlay(self, context: dict) -> str:
        """Build turn-specific overlays injected into USER message, NOT system prompt.

        This preserves cache hits by keeping system prompt byte-stable.
        """
        parts = []
        if context.get("budget_warning"):
            parts.append(f"[System: {context['budget_warning']}]")
        if context.get("context_pressure"):
            parts.append(f"[System: Context at {context['context_pressure']}% capacity]")
        if context.get("session_hint"):
            parts.append(str(context["session_hint"]))
        return "\n".join(parts)


@dataclass
class TieredPrompt:
    """Represents a structured 3-tier prompt."""

    tier1_identity: str = ""
    tier2_domain: str = ""
    tier3_runtime: str = ""

    def get_cacheable_prefix(self) -> str:
        """Combines Tier 1 and Tier 2 into a single stable, cacheable prefix."""
        parts = []
        if self.tier1_identity and self.tier1_identity.strip():
            parts.append(self.tier1_identity.strip())
        if self.tier2_domain and self.tier2_domain.strip():
            parts.append(self.tier2_domain.strip())
        return "\n\n".join(parts)

    def get_dynamic_suffix(self) -> str:
        """Returns Tier 3 dynamic/volatile runtime context."""
        return self.tier3_runtime.strip() if self.tier3_runtime else ""

    def compile_tuple(self) -> Tuple[str, str]:
        """
        Returns (cacheable_prefix, dynamic_suffix) tuple
        compatible with PromptCacheManager and AgentHarness.
        """
        return (self.get_cacheable_prefix(), self.get_dynamic_suffix())

    def compile_full(self) -> str:
        """Returns the full monolithic prompt string."""
        prefix = self.get_cacheable_prefix()
        suffix = self.get_dynamic_suffix()
        if prefix and suffix:
            return f"{prefix}\n\n{suffix}"
        return prefix or suffix


def build_tiered_prompt(
    tier1_identity: str,
    tier2_domain: str = "",
    tier3_runtime: str = "",
) -> TieredPrompt:
    """Helper factory for creating a TieredPrompt."""
    return TieredPrompt(
        tier1_identity=tier1_identity,
        tier2_domain=tier2_domain,
        tier3_runtime=tier3_runtime,
    )


class PromptCapacityTier(str, Enum):
    """Capacity-aware system prompt compilation tiers across model sizes."""

    COMPACT = "compact"
    STANDARD = "standard"
    FULL = "full"


_COMPACT_CHAR_LIMIT = 10000  # ~2,500-3,200 tokens (P1.1 compact upper ceiling)
_STANDARD_CHAR_LIMIT = 24000  # ~6,000 tokens (P1.1 standard upper ceiling)
_COMPACT_PARAM_TAG_RE = re.compile(
    r"(?:^|[:/\-_])(0\.5b|1b|1\.5b|2b|3b|4b|7b|8b|9b|12b|13b|14b|tiny|micro|nano)(?:$|[:/\-_])",
    re.IGNORECASE,
)
_ESSENTIAL_TOOL_PREFIXES = (
    "load_tool_category",
    "submit_",
    "calculate_position_size",
    "validate_trade_risk",
    "execute_analysis_code",
    "inspect_workspace",
    "read_file",
    "terminal",
    "search_",
    "get_asset_bundle",
    "get_macro_rates",
    "get_price_history",
)
_CRITICAL_LINE_RE = re.compile(
    r"(riskgate|calculate_position_size|execute_analysis_code|outputverifier|read_file|fail[- ]closed|"
    r"role directive|constitution|schema|json|stop[- ]condition|mandatory|never\b|must\b|prohibit|r:r)",
    re.IGNORECASE,
)


def strip_cache_anchor_padding(prompt_text: str) -> str:
    """Remove Gemini/Anthropic minimum-token cache padding while preserving core role instructions."""
    if not prompt_text or not isinstance(prompt_text, str):
        return prompt_text

    cleaned = prompt_text
    if cleaned.lstrip().startswith("=== CANONICAL SYSTEM GOVERNANCE"):
        if "=== ROLE DIRECTIVE ===\n\n" in cleaned:
            cleaned = cleaned.split("=== ROLE DIRECTIVE ===\n\n", 1)[1]
        elif "\n\n---\n\n" in cleaned:
            cleaned = cleaned.split("\n\n---\n\n", 1)[1]

    if "\n\n[CACHE_ANCHOR_RULES]:\n" in cleaned:
        cleaned = cleaned.split("\n\n[CACHE_ANCHOR_RULES]:\n", 1)[0]

    anchor_marker = "\n\n=== CANONICAL SYSTEM GOVERNANCE:"
    end_marker = "=== END UNIFIED CANONICAL TIER-0 SYSTEM ANCHOR ==="
    if anchor_marker in cleaned and end_marker in cleaned:
        before, remainder = cleaned.split(anchor_marker, 1)
        if end_marker in remainder:
            after = remainder.split(end_marker, 1)[1].lstrip()
            cleaned = f"{before.rstrip()}\n\n{after}" if after else before.rstrip()

    return cleaned


def resolve_prompt_capacity_tier(
    model_name: str,
    provider_name: str = "",
    settings: Optional[Dict[str, Any]] = None,
    max_tokens: Optional[int] = None,
) -> PromptCapacityTier:
    """Resolve COMPACT / STANDARD / FULL tier from model capabilities, provider, and context window."""
    clean_model = str(model_name or "").strip().lower()
    clean_prov = str(provider_name or "").strip().lower()

    if (
        clean_model in ("openrouter/free", "free")
        or ":free" in clean_model
        or clean_model.endswith("-free")
        or _COMPACT_PARAM_TAG_RE.search(clean_model)
    ):
        return PromptCapacityTier.COMPACT

    from monika.infrastructure.providers.capabilities import get_model_capabilities

    caps = get_model_capabilities(clean_model)
    ctx_win = int(getattr(caps, "context_window", 200000) or 200000)
    if isinstance(settings, dict):
        llm_cfg = settings.get("llm", {})
        if isinstance(llm_cfg, dict):
            models_cfg = llm_cfg.get("models", {})
            if isinstance(models_cfg, dict) and clean_model in models_cfg and isinstance(models_cfg[clean_model], dict):
                cfg_ctx = models_cfg[clean_model].get("context_window")
                if isinstance(cfg_ctx, int) and cfg_ctx > 0:
                    ctx_win = cfg_ctx

    if ctx_win <= 32768 or clean_prov == "ollama":
        # Non-huge Ollama models (or anything <=32k context) default to COMPACT unless explicitly frontier >=65k non-small
        if ctx_win <= 32768:
            return PromptCapacityTier.COMPACT
        if clean_prov == "ollama" and not any(tag in clean_model for tag in ("70b", "72b", "120b", "235b", "405b")):
            return PromptCapacityTier.COMPACT

    if isinstance(max_tokens, int) and 0 < max_tokens <= 2048:
        return PromptCapacityTier.COMPACT

    is_compact_variant = any(tag in clean_model for tag in ("flash", "haiku", "mini", "lite", "small", "fast"))
    is_full_frontier = any(
        tag in clean_model for tag in ("opus", "pro", "sonnet", "gpt-5", "gpt-4o", "o1", "o3", "reasoner", "r1")
    )
    if is_full_frontier and not is_compact_variant and ctx_win >= 128000:
        return PromptCapacityTier.FULL

    return PromptCapacityTier.STANDARD


def _compact_prose_preserving_invariants(text: str, char_limit: int) -> str:
    """Compact long prompts to char_limit while preserving head identity, critical rules, and tail schema."""
    if len(text) <= char_limit:
        return text

    text = strip_cache_anchor_padding(text)
    if len(text) <= char_limit:
        return text

    collapsed = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(collapsed) <= char_limit:
        return collapsed

    head_budget = min(2800, int(char_limit * 0.30))
    tail_budget = min(2800, int(char_limit * 0.30))
    head = collapsed[:head_budget].rstrip()
    tail = collapsed[-tail_budget:].lstrip()
    middle = collapsed[head_budget : len(collapsed) - tail_budget]

    critical_lines: List[str] = []
    used = len(head) + len(tail) + 64
    for raw_line in middle.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("---", "===")):
            continue
        if _CRITICAL_LINE_RE.search(line):
            compact_line = line if len(line) <= 220 else line[:217] + "..."
            if used + len(compact_line) + 1 >= char_limit:
                break
            critical_lines.append(compact_line)
            used += len(compact_line) + 1

    if critical_lines:
        core_mid = "\n".join(critical_lines)
        compiled = f"{head}\n\n[COMPACT INVARIANTS]\n{core_mid}\n\n{tail}"
    else:
        compiled = f"{head}\n\n[...compact mode omitted verbose examples...]\n\n{tail}"

    if len(compiled) > char_limit:
        head_only = max(1200, char_limit - len(tail) - 48)
        compiled = f"{head[:head_only].rstrip()}\n\n[...compact trimmed...]\n\n{tail}"
    return compiled[:char_limit]


def compile_system_prompt_for_capacity(
    system_prompt: str,
    model_name: str,
    provider_name: str = "",
    settings: Optional[Dict[str, Any]] = None,
    max_tokens: Optional[int] = None,
    tier: Optional[PromptCapacityTier] = None,
) -> str:
    """Compile system prompt for COMPACT / STANDARD / FULL model capacity tiers."""
    if not system_prompt or not isinstance(system_prompt, str):
        return system_prompt

    resolved_tier = tier or resolve_prompt_capacity_tier(
        model_name=model_name,
        provider_name=provider_name,
        settings=settings,
        max_tokens=max_tokens,
    )
    clean_prov = str(provider_name or "").strip().lower()
    clean_model = str(model_name or "").strip().lower()
    is_free = clean_model in ("openrouter/free", "free") or ":free" in clean_model

    text = system_prompt
    if (
        resolved_tier == PromptCapacityTier.COMPACT
        or (resolved_tier == PromptCapacityTier.STANDARD and len(text) > _STANDARD_CHAR_LIMIT)
        or is_free
        or (clean_prov and "gemini" not in clean_prov)
    ):
        text = strip_cache_anchor_padding(text)

    if resolved_tier == PromptCapacityTier.COMPACT:
        return _compact_prose_preserving_invariants(text, _COMPACT_CHAR_LIMIT)
    if resolved_tier == PromptCapacityTier.STANDARD:
        return _compact_prose_preserving_invariants(text, _STANDARD_CHAR_LIMIT)
    return text


def filter_tool_schemas_for_capacity(
    tools: Optional[Sequence[Dict[str, Any]]],
    model_name: str,
    provider_name: str = "",
    settings: Optional[Dict[str, Any]] = None,
    priority_names: Optional[Sequence[str]] = None,
    max_compact_tools: int = 14,
) -> List[Dict[str, Any]]:
    """Bound initial injected tool schemas for COMPACT models to prevent tool-choice confusion."""
    if not tools:
        return []

    tool_list = [dict(t) for t in tools if isinstance(t, dict)]
    tier = resolve_prompt_capacity_tier(
        model_name=model_name,
        provider_name=provider_name,
        settings=settings,
    )
    if tier != PromptCapacityTier.COMPACT or len(tool_list) <= max_compact_tools:
        return tool_list

    priority_set = {str(n).strip() for n in (priority_names or ()) if n}

    def _tool_name(tool_def: Dict[str, Any]) -> str:
        fn = tool_def.get("function")
        if isinstance(fn, dict) and fn.get("name"):
            return str(fn["name"])
        return str(tool_def.get("name", ""))

    essential: List[Dict[str, Any]] = []
    remaining: List[Dict[str, Any]] = []
    for t in tool_list:
        t_name = _tool_name(t)
        if t_name in priority_set or t_name.startswith(_ESSENTIAL_TOOL_PREFIXES):
            essential.append(t)
        else:
            remaining.append(t)

    selected = essential[:max_compact_tools]
    slots_left = max_compact_tools - len(selected)
    if slots_left > 0:
        selected.extend(remaining[:slots_left])
    return selected
