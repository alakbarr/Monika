"""
Four-Block Prompt Compiler & SSoT Parameter Renderer.

Compiles role prompts across all task_role categories and domains with:
1. Single Source of Truth (SSoT) numerical risk/threshold injection.
2. Strict 4-Block KV-cache prefix invariance.
3. Capacity-aware compilation (COMPACT / STANDARD / FULL) via ``prompt_tiers``.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("TradingAgent.PromptAssembler")

from monika.application.analysis.prompt.prompt_assembler import (
    _split_memory,
    get_canonical_constitution,
)
from monika.application.analysis.prompt.prompt_compiler_templates import (
    _CODING_SELF_CHECK,
    _CUA_SELF_CHECK,
    _DEFAULT_GENERAL_DISCIPLINE,
    _GENERAL_SELF_CHECK,
    _RESEARCH_SELF_CHECK,
    _ROLE_DIRECTIVE_DEFAULTS,
    _TRADING_SELF_CHECK,
    _VOLATILE_CONTEXT_LINE_RE,
    FourBlockCompiledPrompt,
    PromptSSoTParameters,
    _build_compact_execution_scaffold,
    _build_self_check,
    _normalize_domain_profile,
    _safe_positive_float,
    _safe_positive_int,
    quarantine_volatile_context,
    render_ssot_parameter_block,
    resolve_prompt_ssot_params,
)
from monika.core.config.role_profiles import (
    ROLE_CAPABILITY_PROFILES,
    get_role_capability_profile,
    resolve_canonical_task_role,
)
from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.domain.ports.runtime_ports import (
    PromptCapacityTier,
    compile_system_prompt_for_capacity,
    get_adaptive_thinking_allocator,
    get_cache_breakpoint_manager,
    get_instruction_budgeter_cls,
    get_model_discipline,
    get_universal_execution_discipline,
    resolve_prompt_capacity_tier,
    strip_cache_anchor_padding,
)


def compile_four_block_prompt(
    *,
    task_role: str = "general",
    domain_profile: str = "trading",
    role_directive: str = "",
    negative_constraints: Sequence[str] = (),
    output_contract: str = "",
    task_prompt: str = "",
    dynamic_context: str = "",
    core_memory: str = "",
    extra_static_sections: Sequence[str] = (),
    extra_volatile: Optional[Sequence[str]] = None,
    settings: Optional[Dict[str, Any]] = None,
    symbol: str = "DEFAULT",
    model_name: str = "",
    provider_name: str = "",
    max_tokens: Optional[int] = None,
    capacity_tier: Optional[PromptCapacityTier] = None,
    include_skills_index: bool = True,
    include_bound_skills: bool = True,
    include_workspace_instructions: bool = True,
    workspace_cwd: Optional[Path] = None,
    inject_cache_anchor: Optional[bool] = None,
) -> FourBlockCompiledPrompt:
    """
    Assemble a deterministic 4-block prompt optimized for both Frontier KV-cache reuse
    and Small-Model (:free / <=32k / local) instruction following.
    """
    profile = _normalize_domain_profile(domain_profile)
    params = resolve_prompt_ssot_params(settings=settings, symbol=symbol)
    resolved_tier = capacity_tier or resolve_prompt_capacity_tier(
        model_name=model_name,
        provider_name=provider_name,
        settings=settings,
        max_tokens=max_tokens,
    )

    # Block 1: Frozen Prefix (Constitution, Role Mandate, SSoT Params, Constraints, Contract)
    effective_directive = (
        role_directive.strip()
        if role_directive and role_directive.strip()
        else _ROLE_DIRECTIVE_DEFAULTS.get(profile, _ROLE_DIRECTIVE_DEFAULTS["general"])
    )
    block1_parts: List[str] = [
        get_canonical_constitution(profile),
        "=== ROLE DIRECTIVE ===",
        effective_directive,
        f"ACTIVE_TASK_ROLE: {task_role} | DOMAIN_PROFILE: {profile}",
        render_ssot_parameter_block(params, domain_profile=profile),
    ]
    if negative_constraints:
        clean_constraints = [f"- {str(c).strip()}" for c in negative_constraints if str(c).strip()]
        if clean_constraints:
            block1_parts.append("=== NEGATIVE CONSTRAINTS ===\n" + "\n".join(clean_constraints))
    if output_contract and output_contract.strip():
        block1_parts.append("=== OUTPUT CONTRACT ===\n" + output_contract.strip())

    if profile == "trading":
        block1_parts.append(get_universal_execution_discipline("trading"))
    else:
        block1_parts.append(_DEFAULT_GENERAL_DISCIPLINE)
        block1_parts.append(get_universal_execution_discipline(profile))

    if model_name:
        model_disc = get_model_discipline(model_name, domain_profile=profile)
        if model_disc:
            block1_parts.append(model_disc)

    raw_block1 = "\n\n".join(part for part in block1_parts if part and part.strip()).strip()

    cbm = get_cache_breakpoint_manager()
    use_anchor = inject_cache_anchor
    if use_anchor is None:
        # CANONICAL_TIER0_ANCHOR contains trading/MT5/SMC governance rules; never leak it into non-trading domains.
        use_anchor = (
            profile == "trading"
            and resolved_tier != PromptCapacityTier.COMPACT
            and cbm.should_inject_anchor(
                model_name=model_name or None,
                provider_name=provider_name or None,
                current_prompt_chars=len(raw_block1),
                settings=settings,
                task_role=task_role,
            )
        )
    if use_anchor:
        anchor = cbm.CANONICAL_TIER0_ANCHOR.strip()
        if not raw_block1.startswith(anchor[:60]):
            block1_frozen = f"{anchor}\n\n---\n\n{raw_block1}"
        else:
            block1_frozen = raw_block1
    else:
        block1_frozen = raw_block1

    # Block 2: Session-Static Context (Skills Index + Workspace Instructions + Stable Memory)
    block2_parts: List[str] = []
    included_workspace = False
    included_skills = False

    if include_workspace_instructions:
        try:
            from monika.application.skills.instruction_loader import load_workspace_instructions

            loaded_instr = load_workspace_instructions(cwd=workspace_cwd)
            if loaded_instr:
                byte_budget = (
                    2048
                    if resolved_tier == PromptCapacityTier.COMPACT
                    else (4096 if resolved_tier == PromptCapacityTier.STANDARD else 8192)
                )
                rendered_instr = get_instruction_budgeter_cls().render_budgeted_instructions(
                    [{"path": str(item.path), "content": item.content} for item in loaded_instr],
                    max_bytes=byte_budget,
                )
                if rendered_instr.strip():
                    block2_parts.append(rendered_instr.strip())
                    included_workspace = True
        except Exception:
            included_workspace = False

    if include_skills_index:
        try:
            from monika.application.skills.unified_runtime import get_skills_runtime

            skill_cap = 8 if resolved_tier == PromptCapacityTier.COMPACT else 16
            compact_index = get_skills_runtime().get_compact_prompt_index(
                max_skills=skill_cap,
                domain_profile=profile,
                task_role=task_role,
            )
            if compact_index and compact_index.strip():
                block2_parts.append(compact_index.strip())
                included_skills = True
        except Exception:
            included_skills = False

    if include_bound_skills and task_role and task_role.strip():
        try:
            from monika.application.skills.unified_runtime import get_skills_runtime

            bound_tier2 = get_skills_runtime().get_bound_skills_tier2_prompt(
                task_role=task_role,
                domain_profile=profile,
                max_skills=3 if resolved_tier == PromptCapacityTier.COMPACT else 6,
                max_total_chars=4000 if resolved_tier == PromptCapacityTier.COMPACT else 12000,
            )
            if bound_tier2 and bound_tier2.strip():
                block2_parts.append(bound_tier2.strip())
                included_skills = True
        except Exception:
            included_skills = bool(included_skills)

    stable_memory, volatile_tail = quarantine_volatile_context(
        dynamic_context=dynamic_context,
        core_memory=core_memory,
        extra_volatile=extra_volatile,
    )
    if stable_memory:
        block2_parts.append(f"=== STABLE SESSION MEMORY ===\n{stable_memory}")

    for extra_sec in extra_static_sections:
        if extra_sec and str(extra_sec).strip():
            block2_parts.append(str(extra_sec).strip())

    from monika.core.config.role_profiles import is_interactive_chat_role

    if is_interactive_chat_role(task_role):
        from monika.application.agent.chat._interactive_prompt_blocks import MONIKA_SELF_HELP_GUIDANCE

        if MONIKA_SELF_HELP_GUIDANCE not in block1_frozen and not any(
            "monika-platform-guide" in part for part in block2_parts
        ):
            block2_parts.append(MONIKA_SELF_HELP_GUIDANCE)

    block2_static = "\n\n---\n\n".join(block2_parts).strip()

    raw_system = f"{block1_frozen}\n\n---\n\n{block2_static}".strip() if block2_static else block1_frozen
    compiled_system = compile_system_prompt_for_capacity(
        raw_system,
        model_name=model_name,
        provider_name=provider_name,
        settings=settings,
        max_tokens=max_tokens,
        tier=resolved_tier,
    )

    # Block 3: Volatile Payload (Placed in User Message so System Prefix stays invariant)
    block3_parts: list[str] = []
    if volatile_tail:
        block3_parts.append(f"[VOLATILE RUNTIME CONTEXT]\n{volatile_tail}")
    from monika.application.services.agent_memory_service import AgentMemoryService

    agent_mem_block = AgentMemoryService.format_agent_memory_notes(task_role)
    if agent_mem_block:
        block3_parts.append(agent_mem_block)
    block3_volatile = "\n\n".join(block3_parts).strip()

    # Block 4: Task Instruction + COMPACT Scaffolding (for small/free/local) + 3-Point Self-Check at Tail
    self_check = _build_self_check(profile, params, task_role=task_role)
    clean_task = task_prompt.strip() if task_prompt else ""
    compact_scaffold = (
        _build_compact_execution_scaffold(
            profile,
            task_role=task_role,
            task_prompt=clean_task,
            params=params,
        )
        if resolved_tier == PromptCapacityTier.COMPACT
        else ""
    )
    block4_parts = [part for part in (clean_task, compact_scaffold, self_check) if part]
    block4_scaffold = "\n\n".join(block4_parts).strip()

    user_sections = [s for s in (block3_volatile, block4_scaffold) if s]
    user_message = "\n\n---\n\n".join(user_sections).strip()

    prefix_hash = hashlib.sha256(block1_frozen.encode("utf-8")).hexdigest()
    system_hash = hashlib.sha256(compiled_system.encode("utf-8")).hexdigest()

    return FourBlockCompiledPrompt(
        domain_profile=profile,
        task_role=task_role,
        capacity_tier=resolved_tier,
        block1_frozen_prefix=block1_frozen,
        block2_session_static=block2_static,
        block3_volatile_user=block3_volatile,
        block4_scaffold=block4_scaffold,
        system_prompt=compiled_system,
        user_message=user_message,
        cache_prefix_sha256=prefix_hash,
        compiled_system_sha256=system_hash,
        ssot_params=params,
        included_workspace_instructions=included_workspace,
        skills_index_included=included_skills,
        self_check_suffix=self_check.strip(),
    )


class PromptCompiler:
    """Object-oriented facade wrapping SSoT resolution and 4-block compilation."""

    def __init__(self, settings: Optional[Dict[str, Any]] = None) -> None:
        self.settings: Dict[str, Any] = settings if isinstance(settings, dict) else {}

    def resolve_params(self, symbol: str = "DEFAULT") -> PromptSSoTParameters:
        return resolve_prompt_ssot_params(settings=self.settings, symbol=symbol)

    def compile(
        self,
        *,
        task_role: str = "general",
        domain_profile: str = "trading",
        role_directive: str = "",
        negative_constraints: Sequence[str] = (),
        output_contract: str = "",
        task_prompt: str = "",
        dynamic_context: str = "",
        core_memory: str = "",
        extra_static_sections: Sequence[str] = (),
        extra_volatile: Optional[Sequence[str]] = None,
        symbol: str = "DEFAULT",
        model_name: str = "",
        provider_name: str = "",
        max_tokens: Optional[int] = None,
        capacity_tier: Optional[PromptCapacityTier] = None,
        include_skills_index: bool = True,
        include_bound_skills: bool = True,
        include_workspace_instructions: bool = True,
        workspace_cwd: Optional[Path] = None,
        inject_cache_anchor: Optional[bool] = None,
    ) -> FourBlockCompiledPrompt:
        return compile_four_block_prompt(
            task_role=task_role,
            domain_profile=domain_profile,
            role_directive=role_directive,
            negative_constraints=negative_constraints,
            output_contract=output_contract,
            task_prompt=task_prompt,
            dynamic_context=dynamic_context,
            core_memory=core_memory,
            extra_static_sections=extra_static_sections,
            extra_volatile=extra_volatile,
            settings=self.settings,
            symbol=symbol,
            model_name=model_name,
            provider_name=provider_name,
            max_tokens=max_tokens,
            capacity_tier=capacity_tier,
            include_skills_index=include_skills_index,
            include_bound_skills=include_bound_skills,
            include_workspace_instructions=include_workspace_instructions,
            workspace_cwd=workspace_cwd,
            inject_cache_anchor=inject_cache_anchor,
        )

    @staticmethod
    def _safe_client_model_provider(client: Any) -> tuple[str, str]:
        if client is None:
            return ("", "")
        raw_mod = getattr(client, "model_name", None)
        if not isinstance(raw_mod, str):
            raw_mod = getattr(client, "model", "")
        raw_prov = getattr(client, "provider_name", None)
        if not isinstance(raw_prov, str):
            raw_prov = getattr(client, "provider", "")
        if not raw_prov and hasattr(client, "_get_provider_name"):
            try:
                cand_prov = client._get_provider_name()
                if isinstance(cand_prov, str):
                    raw_prov = cand_prov
            except Exception as exc:
                logger.debug("Client _get_provider_name lookup failed: %s", exc)
        return (raw_mod if isinstance(raw_mod, str) else "", raw_prov if isinstance(raw_prov, str) else "")

    _SELF_CHECK_DOMAINS = frozenset({"trading", "coding", "devops", "research", "os_cua", "general"})
    _SELF_CHECK_MARKERS = ("<epistemic_verification_and_stopping_rubric>", "=== PRE-ANSWER 3-POINT SELF-CHECK ===")

    @classmethod
    def ensure_verification_self_check(
        cls,
        prompt: str,
        *,
        task_role: str = "",
        domain_profile: str = "",
        settings: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Append the calibrated epistemic skepticism & stopping rubric for non-zero-thinking roles."""
        if any(marker in prompt for marker in cls._SELF_CHECK_MARKERS):
            return prompt

        canonical_role = resolve_canonical_task_role(task_role, warn=False) if task_role else ""
        profile = get_role_capability_profile(canonical_role) if canonical_role in ROLE_CAPABILITY_PROFILES else None
        if canonical_role and canonical_role in get_adaptive_thinking_allocator().ZERO_THINKING_ROLES:
            return prompt
        if profile is not None and profile.default_thinking_budget <= 0:
            return prompt

        norm_caller = _normalize_domain_profile(domain_profile) if domain_profile else ""
        norm_profile = _normalize_domain_profile(profile.domain_profile) if profile is not None else ""

        if norm_caller in cls._SELF_CHECK_DOMAINS:
            target_domain = norm_caller
        elif norm_profile in cls._SELF_CHECK_DOMAINS:
            target_domain = norm_profile
        else:
            return prompt

        safe_settings = settings if isinstance(settings, dict) else None
        check_block = _build_self_check(target_domain, resolve_prompt_ssot_params(safe_settings))
        stripped_prompt = prompt.rstrip()
        return f"{stripped_prompt}\n\n{check_block}".strip() if stripped_prompt else check_block

    @classmethod
    def append_bound_skills_tier2(
        cls,
        prompt: str,
        *,
        task_role: str = "",
        domain_profile: str = "trading",
        max_skills: int = 4,
        max_total_chars: int = 12000,
    ) -> str:
        """Append explicitly bound Tier-2 full skill instructions for `task_role` when absent."""
        if not task_role or "### Bound Specialization Skills (Tier 2" in prompt:
            return prompt
        try:
            from monika.application.skills.unified_runtime import get_skills_runtime

            block = get_skills_runtime().get_bound_skills_tier2_prompt(
                task_role=task_role,
                domain_profile=domain_profile,
                max_skills=max_skills,
                max_total_chars=max_total_chars,
            )
            if not block:
                return prompt
            base = prompt.rstrip()
            return f"{base}\n\n{block}" if base else block
        except Exception:
            return prompt

    @classmethod
    def compile_role_system_prompt(
        cls,
        base_prompt: str,
        *,
        task_role: str,
        client: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        domain_profile: str = "trading",
        force_anchor_for_capable: bool = False,
        fallback_padded_prompt: Optional[str] = None,
    ) -> str:
        """Compile a role system prompt adapted to the runtime client's capacity & caching tier.

        COMPACT / :free / Ollama / Groq / DeepSeek slots receive stripped, high-signal instructions
        with zero cache-anchor token bloat; capable Gemini/Anthropic/Standard slots retain
        prefix cache optimization while honoring settings opt-outs.
        """
        safe_settings = settings if isinstance(settings, dict) else None
        model_name, provider_name = cls._safe_client_model_provider(client)
        if getattr(client, "supports_native_decisions", False) is True or (
            CacheBreakpointManager.is_non_caching_decision_target(
                model_name=model_name or None,
                provider_name=provider_name or None,
                task_role=task_role,
            )
        ):
            return strip_cache_anchor_padding(base_prompt)

        low_mod = model_name.lower()
        low_prov = provider_name.lower()
        resolved_tier = resolve_prompt_capacity_tier(
            model_name=model_name,
            provider_name=provider_name,
            settings=safe_settings,
        )
        is_free = low_mod in ("openrouter/free", "free") or ":free" in low_mod or low_mod.endswith("-free")
        is_non_anchor = any(p in low_prov for p in ("ollama", "groq", "vllm", "local", "deepseek")) or (
            "deepseek" in low_mod
        )
        if resolved_tier == PromptCapacityTier.COMPACT or is_free or is_non_anchor:
            stripped = strip_cache_anchor_padding(base_prompt)
            stripped_with_skills = cls.append_bound_skills_tier2(
                stripped,
                task_role=task_role,
                domain_profile=domain_profile,
                max_skills=3,
                max_total_chars=4000,
            )
            stripped_with_check = cls.ensure_verification_self_check(
                stripped_with_skills,
                task_role=task_role,
                domain_profile=domain_profile,
                settings=safe_settings,
            )
            return compile_system_prompt_for_capacity(
                stripped_with_check,
                model_name=model_name,
                provider_name=provider_name,
                settings=safe_settings,
                tier=resolved_tier,
            )

        if fallback_padded_prompt and not model_name and not provider_name and not safe_settings:
            return cls.append_bound_skills_tier2(
                fallback_padded_prompt,
                task_role=task_role,
                domain_profile=domain_profile,
            )

        if force_anchor_for_capable:
            cbm = get_cache_breakpoint_manager()
            if base_prompt.strip().startswith(cbm.CANONICAL_TIER0_ANCHOR.strip()[:60]):
                return cls.append_bound_skills_tier2(
                    base_prompt,
                    task_role=task_role,
                    domain_profile=domain_profile,
                )
            prepared_base = cls.append_bound_skills_tier2(
                cls.ensure_verification_self_check(
                    base_prompt,
                    task_role=task_role,
                    domain_profile=domain_profile,
                    settings=safe_settings,
                ),
                task_role=task_role,
                domain_profile=domain_profile,
            )
            resolved_domain = _normalize_domain_profile(domain_profile)
            if resolved_domain != "trading":
                return prepared_base
            return cbm.pad_system_prompt_to_threshold(
                prepared_base,
                model_name=model_name or None,
                provider_name=provider_name or None,
                force=True,
                task_role=task_role,
                settings=safe_settings,
            )

        compiled = compile_four_block_prompt(
            task_role=task_role,
            domain_profile=domain_profile,
            role_directive=strip_cache_anchor_padding(base_prompt),
            settings=safe_settings,
            model_name=model_name,
            provider_name=provider_name,
            include_skills_index=False,
            include_workspace_instructions=False,
        )
        return cls.ensure_verification_self_check(
            compiled.system_prompt,
            task_role=task_role,
            domain_profile=domain_profile,
            settings=safe_settings,
        )


__all__ = [
    "FourBlockCompiledPrompt",
    "PromptCompiler",
    "PromptSSoTParameters",
    "compile_four_block_prompt",
    "quarantine_volatile_context",
    "render_ssot_parameter_block",
    "resolve_prompt_ssot_params",
]
