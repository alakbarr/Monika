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
    r"(?:^|[:/\-_])(0\.5b|1b|1\.5b|2b|3b|4b|7b|8b|9b|12b|13b|14b|20b|22b|24b|27b|30b|32b|tiny|micro|nano)(?:$|[:/\-_])",
    re.IGNORECASE,
)
_STRICT_EIGHT_TOOL_TAG_RE = re.compile(
    r"(?:^|[:/\-_])(0\.5b|1b|1\.5b|2b|3b|4b|7b|8b|9b|12b|13b|14b|tiny|micro|nano|flash[-_]lite)(?:$|[:/\-_])",
    re.IGNORECASE,
)
_GENERAL_ESSENTIAL_PREFIXES = (
    "load_tool_category",
    "execute_analysis_code",
    "inspect_workspace",
    "read_file",
    "write_file",
    "apply_file_patch",
    "edit_file",
    "run_terminal_command",
    "terminal",
    "search_",
    "web_search",
    "fetch_url",
)
_TRADING_ESSENTIAL_PREFIXES = (
    "submit_",
    "calculate_position_size",
    "validate_trade_risk",
    "get_asset_bundle",
    "get_macro_rates",
    "get_price_history",
)
_ESSENTIAL_TOOL_PREFIXES = _GENERAL_ESSENTIAL_PREFIXES + _TRADING_ESSENTIAL_PREFIXES
_ROLE_DOMAIN_PRIORITY_TOOLS: Dict[str, Tuple[str, ...]] = {
    "coding": (
        "read_file",
        "apply_file_patch",
        "write_file",
        "search_files",
        "terminal",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "execute_code",
        "lsp_query",
        "present_deliverables",
        "enter_plan_mode",
        "inspect_workspace",
    ),
    "devops": (
        "read_file",
        "terminal",
        "apply_file_patch",
        "write_file",
        "search_files",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "read_system_logs",
        "process_manage",
        "inspect_workspace",
    ),
    "research": (
        "web_search",
        "read_url",
        "browser",
        "search_academic",
        "read_file",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "retrieve_spilled_context",
        "search_historical_memories",
        "get_fundamental_brief",
        "get_macro_rates",
    ),
    "os_cua": (
        "computer_use",
        "terminal",
        "browser",
        "read_url",
        "read_file",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "capture_terminal_screenshot",
        "process_manage",
        "write_file",
        "inspect_workspace",
    ),
    "trading": (
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "calculate_position_size",
        "get_market_context",
        "get_price_data",
        "get_institutional_data",
        "get_macro_rates",
        "get_macro_sentiment",
        "get_macro_events",
        "web_search",
        "load_tool_category",
        "search_tools",
        "get_price_history",
        "get_technical_indicators",
        "get_smc_zones",
    ),
    "general": (
        "web_search",
        "read_url",
        "read_file",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "get_system_health",
        "present_deliverables",
        "apply_file_patch",
        "write_file",
        "search_files",
        "execute_code",
    ),
    "chat": (
        "web_search",
        "read_url",
        "read_file",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "get_system_health",
        "present_deliverables",
        "get_market_quote",
        "get_account_info",
    ),
    "subagent": (
        "read_file",
        "search_files",
        "apply_file_patch",
        "write_file",
        "terminal",
        "web_search",
        "read_url",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "present_deliverables",
    ),
}
_MUST_KEEP_SECTION_HEADERS = (
    "=== ROLE DIRECTIVE ===",
    "=== SSoT RISK",
    "=== SSoT EXECUTION INVARIANTS",
    "=== NEGATIVE CONSTRAINTS ===",
    "=== OUTPUT CONTRACT ===",
    "=== COMPACT EXECUTION SCAFFOLD",
    "=== PRE-ANSWER 3-POINT SELF-CHECK ===",
    "MONIKA TRADING CONSTITUTION",
)
_CRITICAL_LINE_RE = re.compile(
    r"(^###\s*PHASE\s+\d|riskgate|calculate_position_size|execute_analysis_code|outputverifier|read_file|fail[- ]closed|"
    r"submit_fundamental_brief|submit_asset_analysis|adopted_bracket|LONG_OPTION_A|SHORT_OPTION_B|zero-arithmetic|"
    r"role directive|constitution|schema|json|stop[- ]condition|mandatory|never\b|must\b|prohibit|r:r)",
    re.IGNORECASE,
)


def strip_cache_anchor_padding(prompt_text: str) -> str:
    """Remove Gemini/Anthropic minimum-token cache padding while preserving core role instructions."""
    if not prompt_text or not isinstance(prompt_text, str):
        return prompt_text

    cleaned = prompt_text
    if "\n\n[CACHE_ANCHOR_RULES]:\n" in cleaned:
        cleaned = cleaned.split("\n\n[CACHE_ANCHOR_RULES]:\n", 1)[0]

    start_marker = "=== CANONICAL SYSTEM GOVERNANCE:"
    end_marker = "=== END UNIFIED CANONICAL TIER-0 SYSTEM ANCHOR ==="
    while start_marker in cleaned and end_marker in cleaned:
        start_idx = cleaned.find(start_marker)
        end_idx = cleaned.find(end_marker, start_idx)
        if end_idx == -1:
            break
        before = cleaned[:start_idx].rstrip()
        after = cleaned[end_idx + len(end_marker) :].lstrip()
        if not before and "=== ROLE DIRECTIVE ===\n\n" in after:
            after = after.split("=== ROLE DIRECTIVE ===\n\n", 1)[1].lstrip()
        cleaned = f"{before}\n\n{after}".strip() if (before and after) else (before or after)

    if cleaned.lstrip().startswith("=== CANONICAL SYSTEM GOVERNANCE"):
        if "=== ROLE DIRECTIVE ===\n\n" in cleaned:
            cleaned = cleaned.split("=== ROLE DIRECTIVE ===\n\n", 1)[1]
        elif "\n\n---\n\n" in cleaned:
            cleaned = cleaned.split("\n\n---\n\n", 1)[1]

    return cleaned.strip()


def resolve_prompt_capacity_tier(
    model_name: str,
    provider_name: str = "",
    settings: Optional[Dict[str, Any]] = None,
    max_tokens: Optional[int] = None,
) -> PromptCapacityTier:
    """Resolve COMPACT / STANDARD / FULL tier from model capabilities, provider, and context window."""
    clean_model = str(model_name or "").strip().lower()
    clean_prov = str(provider_name or "").strip().lower()

    if not clean_model and not clean_prov:
        if isinstance(max_tokens, int) and 0 < max_tokens <= 2048:
            return PromptCapacityTier.COMPACT
        return PromptCapacityTier.STANDARD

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


_SECTION_HEADER_RE = re.compile(
    r"^(?:===\s+.+?\s*===|#{1,3}\s+\S.*|\[[A-Z0-9_ -]{3,}\](?:\s*:)?)$",
    re.MULTILINE,
)
_P0_SECTION_RE = re.compile(
    r"(?:role\s*directive|constitution|ssot\s*risk|ssot\s*execution|negative\s*constraints|"
    r"output\s*contract|compact\s*execution\s*scaffold|pre-answer|self[- ]check|\[MUST_KEEP\]|"
    r"fail[- ]closed|riskgate|schema|structured\s+response)",
    re.IGNORECASE,
)
_P1_SECTION_RE = re.compile(
    r"(?:workflow|verification|phase\s+\d|tool\s+usage|capabilities|execution|deliverable|invariant|rules?)",
    re.IGNORECASE,
)
_P3_SECTION_RE = re.compile(
    r"(?:example|examples|sample|few[- ]shot|verbose|historical|chronicle|filler|changelog|appendix)",
    re.IGNORECASE,
)


def _split_semantic_prompt_sections(text: str) -> List[Tuple[str, str]]:
    """Split prompt text into ordered (header, body) sections without mid-sentence slicing."""
    sections: List[Tuple[str, str]] = []
    cur_header = ""
    cur_lines: List[str] = []

    def _flush() -> None:
        nonlocal cur_header, cur_lines
        block = "\n".join(cur_lines).strip()
        if cur_header or block:
            if len(block) > 1600 and "[MUST_KEEP]" not in block and "\n\n" in block:
                paras = [p.strip() for p in block.split("\n\n") if p.strip()]
                for p_idx, para in enumerate(paras):
                    sections.append((cur_header if p_idx == 0 else "", para))
            else:
                sections.append((cur_header, block))
        cur_header = ""
        cur_lines = []

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped == "---":
            _flush()
            continue
        if stripped == "[MUST_KEEP]":
            _flush()
            cur_lines.append(raw_line)
            continue
        if stripped == "[/MUST_KEEP]":
            cur_lines.append(raw_line)
            _flush()
            continue
        if _SECTION_HEADER_RE.match(stripped):
            _flush()
            cur_header = stripped
            continue
        cur_lines.append(raw_line)
    _flush()
    return sections


def _classify_section_priority(idx: int, total: int, header: str, body: str) -> int:
    """Assign semantic priority 0 (never drop) .. 3 (elastic/droppable) to a prompt section."""
    if "[MUST_KEEP]" in body or _P0_SECTION_RE.search(header):
        return 0
    if idx == total - 1 and _P0_SECTION_RE.search(body[:800]):
        return 0
    if _P1_SECTION_RE.search(header) or _CRITICAL_LINE_RE.search(body):
        return 1
    if _P3_SECTION_RE.search(header) or len(body) > 2500:
        return 3
    return 2


def _compact_section_lines(section_text: str, budget: int, *, include_fallback: bool = True) -> str:
    """Compact an oversized section on line boundaries while keeping MUST_KEEP and critical rules."""
    if len(section_text) <= budget:
        return section_text
    lines = [ln.strip() for ln in section_text.splitlines() if ln.strip()]
    if not lines:
        return ""
    header = lines[0] if _SECTION_HEADER_RE.match(lines[0]) else ""
    body_lines = lines[1:] if header else lines
    selected: List[str] = [header] if header else []
    used = len(header) + (1 if header else 0)
    in_must_keep = False
    fallback_lines: List[str] = []

    for ln in body_lines:
        if "[MUST_KEEP]" in ln:
            in_must_keep = True
        if "[/MUST_KEEP]" in ln:
            in_must_keep = False
            continue
        clean = ln.replace("[MUST_KEEP]", "").replace("[/MUST_KEEP]", "").strip()
        if not clean:
            continue
        clipped = clean if len(clean) <= 600 else clean[:597].rstrip() + "..."
        if in_must_keep or _CRITICAL_LINE_RE.search(clean) or clean.startswith(("-", "*", "1.", "2.", "3.")):
            if used + len(clipped) + 1 <= budget:
                selected.append(clipped)
                used += len(clipped) + 1
        else:
            fallback_lines.append(clipped)

    if include_fallback:
        for ln in fallback_lines:
            if used + len(ln) + 1 > budget:
                break
            selected.append(ln)
            used += len(ln) + 1
    elif header and len(selected) == 1 and fallback_lines:
        first_line = fallback_lines[0]
        if len(first_line) <= 200 and used + len(first_line) + 1 <= budget:
            selected.append(first_line)
            used += len(first_line) + 1

    joined = "\n".join(selected).strip()
    if len(joined) <= budget:
        return joined
    return joined[: max(1, budget)].rsplit("\n", 1)[0].strip() or joined[:budget]


def _compact_prose_preserving_invariants(text: str, char_limit: int) -> str:
    """Compact long prompts via semantic P0-P3 block priority without blind mid-section slicing."""
    if len(text) <= char_limit:
        return text

    text = strip_cache_anchor_padding(text)
    if len(text) <= char_limit:
        return text

    collapsed = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(collapsed) <= char_limit:
        return collapsed

    raw_sections = _split_semantic_prompt_sections(collapsed)
    if not raw_sections:
        return collapsed[:char_limit]

    total = len(raw_sections)
    rendered_sections: List[Tuple[int, int, str]] = []
    for idx, (hdr, body) in enumerate(raw_sections):
        prio = _classify_section_priority(idx, total, hdr, body)
        clean_body = body.replace("[MUST_KEEP]", "").replace("[/MUST_KEEP]", "").strip()
        full_sec = f"{hdr}\n{clean_body}".strip() if (hdr and clean_body) else (hdr or clean_body)
        if full_sec:
            rendered_sections.append((idx, prio, full_sec))

    chosen: Dict[int, str] = {}
    used = 0
    sep_len = 2  # "\n\n"

    # Pass 1: Allocate P0 and P1 sections with fair reservation so bloated prose cannot starve tail invariants.
    for tier in (0, 1):
        tier_indices = [idx for idx, prio, _ in rendered_sections if prio == tier]
        for pos, (idx, prio, sec_txt) in enumerate([item for item in rendered_sections if item[1] == tier]):
            remaining_count = len(tier_indices) - pos
            remaining_budget = char_limit - used - (sep_len if chosen else 0)
            if remaining_budget <= 0:
                break
            fair_budget = remaining_budget if remaining_count <= 1 else max(320, remaining_budget // remaining_count)
            if len(sec_txt) <= min(remaining_budget, fair_budget):
                chosen[idx] = sec_txt
                used += len(sec_txt) + (sep_len if len(chosen) > 1 else 0)
            else:
                compacted_sec = _compact_section_lines(
                    sec_txt, min(remaining_budget, fair_budget), include_fallback=False
                )
                if not compacted_sec and remaining_budget >= 160:
                    compacted_sec = _compact_section_lines(
                        sec_txt, min(remaining_budget, fair_budget), include_fallback=True
                    )
                if compacted_sec:
                    cost = len(compacted_sec) + (sep_len if chosen else 0)
                    if used + cost <= char_limit:
                        chosen[idx] = compacted_sec
                        used += cost

    # Pass 2: Fill remaining budget with elastic P2 and P3 sections
    for tier in (2, 3):
        for idx, prio, sec_txt in rendered_sections:
            if prio != tier or idx in chosen:
                continue
            remaining_budget = char_limit - used - (sep_len if chosen else 0)
            if remaining_budget < 120:
                break
            if len(sec_txt) <= remaining_budget:
                chosen[idx] = sec_txt
                used += len(sec_txt) + (sep_len if chosen else 0)
            else:
                compacted_sec = _compact_section_lines(sec_txt, remaining_budget, include_fallback=True)
                if compacted_sec and len(compacted_sec) <= remaining_budget:
                    chosen[idx] = compacted_sec
                    used += len(compacted_sec) + (sep_len if chosen else 0)

    if not chosen:
        return _compact_section_lines(collapsed.replace("[MUST_KEEP]", "").replace("[/MUST_KEEP]", ""), char_limit)

    ordered = [chosen[idx] for idx in sorted(chosen.keys())]
    compiled = "\n\n".join(ordered).strip()
    if len(compiled) <= char_limit:
        return compiled
    return _compact_section_lines(compiled, char_limit)[:char_limit]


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
        or (clean_prov and not any(p in clean_prov for p in ("gemini", "anthropic", "openai", "deepseek")))
    ):
        text = strip_cache_anchor_padding(text)

    if resolved_tier == PromptCapacityTier.COMPACT:
        return _compact_prose_preserving_invariants(text, _COMPACT_CHAR_LIMIT)
    if resolved_tier == PromptCapacityTier.STANDARD:
        return _compact_prose_preserving_invariants(text, _STANDARD_CHAR_LIMIT)
    return text


def resolve_adaptive_compact_tool_budget(
    model_name: str,
    provider_name: str = "",
    settings: Optional[Dict[str, Any]] = None,
    explicit_cap: Optional[int] = None,
) -> int:
    """Return adaptive compact tool budget (8 for <=14B/local/Ollama/:free/flash-lite, 12 for 20B-32B hosted)."""
    if explicit_cap is not None and not isinstance(explicit_cap, bool):
        return max(1, int(explicit_cap))

    clean_model = str(model_name or "").strip().lower()
    clean_prov = str(provider_name or "").strip().lower()
    if (
        clean_prov == "ollama"
        or clean_model in ("openrouter/free", "free")
        or ":free" in clean_model
        or clean_model.endswith("-free")
        or _STRICT_EIGHT_TOOL_TAG_RE.search(clean_model)
    ):
        return 8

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
    if ctx_win <= 16384:
        return 8
    return 12


def filter_tool_schemas_for_capacity(
    tools: Optional[Sequence[Dict[str, Any]]],
    model_name: str,
    provider_name: str = "",
    settings: Optional[Dict[str, Any]] = None,
    priority_names: Optional[Sequence[str]] = None,
    max_compact_tools: Optional[int] = None,
    *,
    task_role: Optional[str] = None,
    domain_profile: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Bound initial injected tool schemas for COMPACT models using task/domain-aware prioritization."""
    if not tools:
        return []

    tool_list = [dict(t) for t in tools if isinstance(t, dict)]
    tier = resolve_prompt_capacity_tier(
        model_name=model_name,
        provider_name=provider_name,
        settings=settings,
    )
    effective_cap = resolve_adaptive_compact_tool_budget(
        model_name=model_name,
        provider_name=provider_name,
        settings=settings,
        explicit_cap=max_compact_tools,
    )
    clean_model_for_tools = str(model_name or "").strip().lower()
    needs_lightweight_tool_cap = tier == PromptCapacityTier.COMPACT or bool(
        _STRICT_EIGHT_TOOL_TAG_RE.search(clean_model_for_tools)
    )
    if not needs_lightweight_tool_cap or len(tool_list) <= effective_cap:
        return tool_list

    priority_order = [str(n).strip() for n in (priority_names or ()) if n]
    priority_set = set(priority_order)

    resolved_domain = str(domain_profile or "").strip().lower()
    if not resolved_domain and task_role:
        try:
            from monika.core.config.role_profiles import get_role_capability_profile

            resolved_domain = str(get_role_capability_profile(task_role).domain_profile or "").lower()
        except Exception:
            resolved_domain = ""
    if resolved_domain in ("cua",):
        resolved_domain = "os_cua"
    elif resolved_domain in ("code", "coding_dev", "developer"):
        resolved_domain = "coding"
    elif resolved_domain in ("research_web",):
        resolved_domain = "research"
    elif resolved_domain in ("chat_assistant", "interactive", "telegram"):
        resolved_domain = "chat"
    elif resolved_domain in ("worker", "subagent_worker"):
        resolved_domain = "subagent"

    fallback_domain = "general" if resolved_domain else "trading"
    domain_priority = _ROLE_DOMAIN_PRIORITY_TOOLS.get(resolved_domain, _ROLE_DOMAIN_PRIORITY_TOOLS[fallback_domain])
    domain_priority_set = set(domain_priority)

    def _tool_name(tool_def: Dict[str, Any]) -> str:
        fn = tool_def.get("function")
        if isinstance(fn, dict) and fn.get("name"):
            return str(fn["name"])
        return str(tool_def.get("name", ""))

    allow_trading_prefixes = fallback_domain == "trading" or resolved_domain in ("", "trading", "macro", "risk")
    active_prefixes = _ESSENTIAL_TOOL_PREFIXES if allow_trading_prefixes else _GENERAL_ESSENTIAL_PREFIXES

    caller_priority: List[Dict[str, Any]] = []
    domain_essential: List[Dict[str, Any]] = []
    prefix_essential: List[Dict[str, Any]] = []
    remaining: List[Dict[str, Any]] = []
    for t in tool_list:
        t_name = _tool_name(t)
        if t_name in priority_set:
            caller_priority.append(t)
        elif t_name in domain_priority_set:
            domain_essential.append(t)
        elif t_name.startswith(active_prefixes):
            prefix_essential.append(t)
        else:
            remaining.append(t)

    # Sort caller-priority by explicit priority_order and domain_essential by domain order.
    order_map = {name: idx for idx, name in enumerate(priority_order)}
    dom_order_map = {name: idx for idx, name in enumerate(domain_priority)}
    caller_priority.sort(key=lambda t: order_map.get(_tool_name(t), 999))
    domain_essential.sort(key=lambda t: dom_order_map.get(_tool_name(t), 999))

    selected: List[Dict[str, Any]] = []
    for bucket in (caller_priority, domain_essential, prefix_essential, remaining):
        if len(selected) >= effective_cap:
            break
        slots_left = effective_cap - len(selected)
        selected.extend(bucket[:slots_left])
    return selected
