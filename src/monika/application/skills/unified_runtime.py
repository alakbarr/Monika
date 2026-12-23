# ==============================================================================
# File: skills/unified_runtime.py
# ==============================================================================

"""
Unified Skills Runtime with Two-Tier Progressive Disclosure.
Institutional-grade agent extensibility architecture.

Provides a unified facade combining lightweight prompt indexing (Tier 1)
and on-demand instruction disclosure with dynamic variable substitution (Tier 2).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from monika.application.skills.skills_hub import SkillsHub
from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.Skills.UnifiedRuntime")

_TRADING_ONLY_CATEGORIES = frozenset({"TRADING", "ONBOARDING_EDUCATION", "CRYSTALLIZED"})
_NON_TRADING_PROFILES = frozenset(
    {
        "coding",
        "coding_dev",
        "code",
        "developer",
        "devops",
        "research",
        "research_web",
        "general",
        "chat",
        "cua",
        "desktop",
        "os_cua",
    }
)


class UnifiedSkillsRuntime(metaclass=ContainerSingletonMeta):
    """
    Central runtime coordinator for discovering, indexing, matching,
    and dynamically loading modular skills with progressive disclosure.
    """

    _singleton_key = "singleton:unified_skills_runtime"

    # Core skills pinned per domain so compact indices keep critical guidance visible.
    _CORE_TRADING_SKILLS = ("risk-management-principles", "smc-ict-playbook")
    _CORE_SKILL_NAMES = _CORE_TRADING_SKILLS
    _CORE_CODING_SKILLS = ("software-development", "systematic-debugging", "codebase-inspection")
    _CORE_DEVOPS_SKILLS = ("os-terminal-automation", "devops-automation", "system-devops-lifecycle")
    _CORE_RESEARCH_SKILLS = ("academic-literature", "research-analysis", "web-research-fallback")
    _CORE_CUA_SKILLS = ("desktop-gui-computer-use", "os-terminal-automation")
    _CORE_GENERAL_SKILLS = ("software-development", "systematic-debugging", "research-analysis")

    def __init__(self, search_directories: Optional[List[str]] = None):
        self._has_custom_search_dirs = bool(search_directories)
        self.hub = SkillsHub(search_directories=search_directories)
        self._usage_counts: Dict[str, int] = {}

    def reload(self) -> int:
        return self.hub.discover_skills()

    @classmethod
    def _core_skills_for_profile(cls, domain_profile: Optional[str]) -> Tuple[str, ...]:
        profile = (domain_profile or "").strip().lower()
        if profile in {"coding", "coding_dev", "code", "developer"}:
            return cls._CORE_CODING_SKILLS
        if profile == "devops":
            return cls._CORE_DEVOPS_SKILLS
        if profile in {"research", "research_web"}:
            return cls._CORE_RESEARCH_SKILLS
        if profile in {"cua", "os_cua", "desktop"}:
            return cls._CORE_CUA_SKILLS
        if profile in {"general", "chat"}:
            return cls._CORE_GENERAL_SKILLS
        return cls._CORE_SKILL_NAMES

    @staticmethod
    def _normalize_domain_filter(domain_profile: Optional[str]) -> str:
        return (domain_profile or "").strip().lower()

    def get_skill_catalog(
        self,
        domain_profile: Optional[str] = None,
        category: Optional[str] = None,
        task_role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return ordered skill metadata filtered by domain_profile, category, and per-role consumer bindings."""
        from monika.application.skills.consumer_cache import get_skill_consumer_cache

        all_skills = self.hub.list_skills(category=category)
        profile = self._normalize_domain_filter(domain_profile)
        consumer_cache = get_skill_consumer_cache()

        filtered: List[Dict[str, Any]] = []
        for skill in all_skills:
            cat = str(skill.get("category", "")).strip().upper()
            if profile in _NON_TRADING_PROFILES and not category and cat in _TRADING_ONLY_CATEGORIES:
                continue
            skill_name = str(skill.get("name") or "")
            if task_role and skill_name and not consumer_cache.is_allowed_for_role(skill_name, task_role):
                continue
            filtered.append(skill)

        core_names = self._core_skills_for_profile(domain_profile)
        by_name: Dict[str, Dict[str, Any]] = {}
        for skill in filtered:
            name = skill.get("name")
            if isinstance(name, str) and name:
                by_name[name] = skill

        ordered: List[Dict[str, Any]] = [by_name[name] for name in core_names if name in by_name]
        core_set = set(core_names)
        ordered.extend(s for s in filtered if s.get("name") not in core_set)
        return ordered

    def get_compact_prompt_index(
        self,
        max_skills: Optional[int] = None,
        domain_profile: Optional[str] = None,
        category: Optional[str] = None,
        task_role: Optional[str] = None,
    ) -> str:
        """
        Tier 1 Progressive Disclosure:
        Generates a token-optimized markdown index summarizing available skills.
        Used at system prompt initialization with minimal token consumption.
        """
        ordered_skills = self.get_skill_catalog(
            domain_profile=domain_profile,
            category=category,
            task_role=task_role,
        )
        if max_skills is not None:
            ordered_skills = ordered_skills[:max_skills]

        lines = [
            "### Available Specialization Skills (Tier 1 Index):",
            "To activate a skill, request it by name or execute relevant domain tasks.",
        ]

        for s in ordered_skills:
            name = s.get("name")
            cat = s.get("category")
            desc = s.get("description")
            tags = s.get("tags")
            tags_list = tags if isinstance(tags, list) else []
            tags_str = f" [tags: {', '.join(tags_list[:4])}]" if tags_list else ""
            lines.append(f"- **{name}** ({cat}): {desc}{tags_str}")

        return "\n".join(lines)

    def get_bound_skills_tier2_prompt(
        self,
        *,
        task_role: Optional[str],
        domain_profile: Optional[str] = None,
        max_skills: int = 4,
        max_total_chars: int = 12000,
    ) -> str:
        """
        Tier 2 Progressive Disclosure for explicitly bound role skills.

        Loads full instructions of skills explicitly bound to `task_role` via
        `SkillConsumerCache` so even toolless specialists receive their playbooks.
        """
        if not task_role or not task_role.strip():
            return ""
        from monika.application.skills.consumer_cache import get_skill_consumer_cache

        bound_slugs = get_skill_consumer_cache().get_bound_skills_for_role(task_role)
        if not bound_slugs:
            return ""

        profile = self._normalize_domain_filter(domain_profile)
        sections: List[str] = []
        used_chars = 0
        eff_limit = max(1, int(max_skills))
        budget = max(256, int(max_total_chars))

        for slug in bound_slugs:
            if len(sections) >= eff_limit or used_chars >= budget:
                break
            meta = self.hub.get_skill(slug)
            if meta is not None and profile in _NON_TRADING_PROFILES:
                cat = str(getattr(meta, "category", "") or "").strip().upper()
                if cat in _TRADING_ONLY_CATEGORIES:
                    continue
            content = self.load_skill_content(slug, strip_frontmatter=True, progressive=False)
            if not content or not content.strip():
                continue
            remaining = budget - used_chars
            header = f"#### Bound Skill: {slug}\n"
            body = content.strip()
            if len(header) + len(body) > remaining:
                avail = max(0, remaining - len(header) - 24)
                if avail < 64:
                    break
                body = body[:avail].rstrip() + "\n... [Truncated]"
            block = f"{header}{body}"
            sections.append(block)
            used_chars += len(block)

        if not sections:
            return ""
        return f"### Bound Specialization Skills (Tier 2 — Active for `{task_role}`):\n" + "\n\n".join(sections)

    def match_skills_for_prompt(
        self,
        prompt: str,
        domain_profile: Optional[str] = None,
    ) -> List[str]:
        """
        Scans incoming prompt text for matches against skill names, categories, and tags.
        """
        if not prompt or not prompt.strip():
            return []

        lower_prompt = prompt.lower()
        matched: List[str] = []

        for s in self.get_skill_catalog(domain_profile=domain_profile):
            name = s.get("name")
            if not name or not isinstance(name, str):
                continue
            tags = s.get("tags")
            tags_list = tags if isinstance(tags, list) else []

            # Exact skill name match
            if name.lower() in lower_prompt:
                matched.append(name)
                continue

            # Tag matches
            for tag in tags_list:
                pattern = rf"\b{re.escape(str(tag).lower())}\b"
                if re.search(pattern, lower_prompt):
                    matched.append(name)
                    break

        return matched

    def view_skill_with_usage(
        self,
        skill_name: str,
        file_path: Optional[str] = None,
        session_id: str = "default",
        context_vars: Optional[Dict[str, str]] = None,
    ) -> Tuple[bool, str]:
        """Load full skill instructions with dedup, usage tracking, and variable substitution."""
        success, rendered = self.hub.view_skill(
            name=skill_name,
            file_path=file_path,
            session_id=session_id,
        )
        if not success:
            return False, rendered

        meta = self.hub.get_skill(skill_name)
        canonical_name = meta.name if meta is not None else skill_name
        self._usage_counts[canonical_name] = self._usage_counts.get(canonical_name, 0) + 1

        if context_vars:
            for k, v in context_vars.items():
                rendered = rendered.replace(f"${{{k}}}", str(v))
                rendered = rendered.replace(f"${k}", str(v))

        return True, rendered

    def load_skill_instructions(
        self,
        skill_name: str,
        context_vars: Optional[Dict[str, str]] = None,
        file_path: Optional[str] = None,
        session_id: str = "default",
    ) -> str:
        """
        Tier 2 Progressive Disclosure:
        Loads the complete, detailed instructions for a skill on-demand
        with variable substitution.
        """
        success, rendered = self.view_skill_with_usage(
            skill_name=skill_name,
            file_path=file_path,
            session_id=session_id,
            context_vars=context_vars,
        )
        if not success or not rendered:
            raise KeyError(f"Skill '{skill_name}' not found in registry: {rendered}")

        return rendered

    def load_skill_content(
        self,
        skill_name: str,
        *,
        strip_frontmatter: bool = True,
        progressive: bool = False,
        summary_max_chars: int = 400,
        context_vars: Optional[Dict[str, str]] = None,
        required: bool = False,
    ) -> str:
        """
        Load skill markdown via unified runtime without mutating interactive session dedup state.
        Delegates through `skills.loader.load_skill` first for unified frontmatter/runtime resolution
        and falls back to `SkillsHub` for directory SKILL.md bundles. Supports `progressive=True`
        compact previews for non-pinned skills.
        """
        content = ""
        try:
            from monika.application.skills.loader import load_skill as _loader_load_skill

            try:
                loaded = _loader_load_skill(skill_name, strip_frontmatter=strip_frontmatter)
            except TypeError:
                loaded = _loader_load_skill(skill_name)
            content = loaded if isinstance(loaded, str) else ""
        except FileNotFoundError:
            meta = self.hub.get_skill(skill_name) if self._has_custom_search_dirs else None
            if meta is not None and meta.path:
                from pathlib import Path

                raw = Path(meta.path).read_text(encoding="utf-8", errors="replace")
                if strip_frontmatter:
                    _, content = self.hub._parse_frontmatter(raw)
                else:
                    content = raw
            elif required:
                raise
        except Exception:
            if required:
                raise
            return ""

        if not content:
            return ""

        meta = self.hub.get_skill(skill_name)
        canonical_name = meta.name if meta is not None else skill_name.strip().lower().replace("_", "-")
        self._usage_counts[canonical_name] = self._usage_counts.get(canonical_name, 0) + 1

        if context_vars:
            for k, v in context_vars.items():
                content = content.replace(f"${{{k}}}", str(v))
                content = content.replace(f"${k}", str(v))

        pinned_names = frozenset(
            self._CORE_TRADING_SKILLS
            + self._CORE_GENERAL_SKILLS
            + self._CORE_CODING_SKILLS
            + self._CORE_RESEARCH_SKILLS
            + self._CORE_DEVOPS_SKILLS
            + self._CORE_CUA_SKILLS
        )
        if progressive and canonical_name not in pinned_names and len(content) > summary_max_chars:
            desc = meta.description if meta is not None else "Domain procedural skill"
            preview = content[:summary_max_chars].rstrip()
            return (
                f"[SKILL SUMMARY: {canonical_name}] — {desc}\n"
                f"{preview}...\n"
                f"(Use `skill_view(skill_name='{canonical_name}')` to load full instructions.)"
            )
        return content

    def compose_skills_prompt(
        self,
        *skill_names: str,
        separator: str = "\n\n---\n\n",
        max_tokens: Optional[int] = None,
        progressive: bool = False,
        sandwich_bottom_anchor: Optional[str] = None,
        **template_vars: Any,
    ) -> str:
        """Compose ordered domain skills through UnifiedSkillsRuntime with progressive disclosure support."""
        from monika.application.skills.loader import compose_system_prompt as _compose_loader

        for name in skill_names:
            meta = self.hub.get_skill(name)
            canonical = meta.name if meta is not None else str(name).strip().lower().replace("_", "-")
            if canonical:
                self._usage_counts[canonical] = self._usage_counts.get(canonical, 0) + 1

        return _compose_loader(
            *skill_names,
            separator=separator,
            max_tokens=max_tokens,
            progressive=progressive,
            sandwich_bottom_anchor=sandwich_bottom_anchor,
            **template_vars,
        )

    def select_micro_skills(self, symbol: str, context: Optional[Dict[str, Any]] = None) -> List[str]:
        """Select symbol- and regime-aware micro-skills through UnifiedSkillsRuntime without prompt bloat."""
        from monika.application.skills.loader import get_dynamic_micro_skills as _select_micro

        selected = list(_select_micro(symbol, context=context))
        ctx = context or {}
        regime = str(ctx.get("regime") or ctx.get("macro_regime") or "").strip().lower() or None
        matched_pbs = self.hub.list_playbooks(symbol=symbol, regime=regime, limit=3)
        for pb in matched_pbs:
            pb_name = pb.get("name")
            if isinstance(pb_name, str) and pb_name and pb_name not in selected:
                selected.append(pb_name)
        return selected

    def get_playbook_index(
        self,
        symbol: Optional[str] = None,
        regime: Optional[str] = None,
        max_playbooks: int = 8,
    ) -> str:
        """Return a bounded, symbol/regime-filtered Tier 1 micro-playbook index for on-demand skill_view."""
        pbs = self.hub.list_playbooks(symbol=symbol, regime=regime, limit=max_playbooks)
        if not pbs:
            return ""
        lines = [
            "### Matching Micro-Playbooks (Load on demand with `skill_view`):",
        ]
        for pb in pbs:
            lines.append(
                f"- **{pb['name']}** [{pb.get('symbol') or 'ANY'} | {pb.get('regime') or 'any'}]: {pb['description']}"
            )
        return "\n".join(lines)

    def get_usage_stats(self) -> Dict[str, int]:
        """Return per-skill load counts observed during this runtime lifecycle."""
        return dict(sorted(self._usage_counts.items()))

    def list_skills(
        self,
        category: Optional[str] = None,
        domain_profile: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if domain_profile is not None:
            return self.get_skill_catalog(domain_profile=domain_profile, category=category)
        return self.hub.list_skills(category=category)

    async def amatch_skills_for_prompt(
        self,
        prompt: str,
        *,
        domain_profile: Optional[str] = None,
        decision_client: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        top_k: int = 3,
        min_prob: float = 0.08,
        timeout_seconds: float = 6.0,
    ) -> List[str]:
        """Single-Choice 64+ option full-catalog semantic skill matcher over Noul probabilities (#10)."""
        clean_prompt = str(prompt or "").strip()
        if not clean_prompt:
            return []

        det_matches = list(self.match_skills_for_prompt(clean_prompt, domain_profile=domain_profile))
        catalog = self.get_skill_catalog(domain_profile=domain_profile)
        if not catalog:
            return det_matches[:top_k]

        from monika.core.primitives.decision_primitives import (
            Choice,
            Noul,
            extract_binary_prob,
            normalize_decisions_questions,
        )
        from monika.domain.ports.runtime_ports import resolve_native_decision_client

        dec_client = resolve_native_decision_client(
            settings=settings,
            primary_client=decision_client,
            gateway_role="decision_chat_intent",
            task_role="decision_chat_intent",
        )
        if dec_client is None:
            return det_matches[:top_k]

        criteria: Dict[str, str] = {}
        categories_by_skill: Dict[str, str] = {}
        for item in catalog:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            desc = str(item.get("description") or "").replace("\n", " ").strip()
            criteria[name] = desc[:120] or f"Procedural skill '{name}'"
            cat = str(item.get("category") or "general").strip().lower() or "general"
            categories_by_skill[name] = cat
        if not criteria:
            return det_matches[:top_k]

        active_criteria = criteria
        if len(criteria) > 20:
            unique_cats = sorted(set(categories_by_skill.values()))
            cat_criteria = {c: f"Specialized skills in the '{c}' domain" for c in unique_cats}
            cat_criteria["other"] = "Greeting, casual chat, or general query needing no specialized skill"
            stage1_q = normalize_decisions_questions(
                {
                    "needs_specialized_skill": Noul(
                        instructions="Does `user_prompt` require a specialized procedural skill rather than casual chat or simple lookup?",
                        criteria={
                            "true": "Requests domain-specific trading, coding, research, or operational workflow.",
                            "false": "Simple greeting, thanks, chitchat, or trivial direct question.",
                        },
                    ),
                    "skill_category": Choice(
                        instructions="Select the primary skill category for `user_prompt` (or 'other' if none applies):",
                        criteria=cat_criteria,
                    ),
                },
                allow_indeterminate=False,
            )
            try:
                async with asyncio.timeout(timeout_seconds):
                    s1_res = await dec_client.classify_json(
                        prompt="",
                        state={"user_prompt": clean_prompt[:1800], "domain_profile": domain_profile or "general"},
                        decision_questions=stage1_q,
                        task_role="decision_chat_intent",
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                return det_matches[:top_k]
            if isinstance(s1_res, dict) and s1_res:
                p_need = extract_binary_prob(s1_res, "needs_specialized_skill")
                chosen_cat = str(s1_res.get("skill_category") or "").strip().lower()
                if (p_need is not None and p_need < 0.50) or chosen_cat == "other":
                    return det_matches[:top_k]
                if chosen_cat in unique_cats:
                    filtered = {k: v for k, v in criteria.items() if categories_by_skill.get(k) == chosen_cat}
                    if filtered:
                        active_criteria = filtered

        choice_criteria = dict(active_criteria)
        choice_criteria["other"] = "None of the listed skills match; general chat or greeting"
        questions = normalize_decisions_questions(
            {
                "needs_specialized_skill": Noul(
                    instructions="Does `user_prompt` require a specialized procedural skill?",
                    criteria={
                        "true": "Needs a specialized domain workflow or SOP.",
                        "false": "Greeting, casual chat, or no specialized skill needed.",
                    },
                ),
                "best_skill": Choice(
                    instructions="Select the single best specialization skill matching the user's primary operational intent (or 'other'):",
                    criteria=choice_criteria,
                ),
            },
            allow_indeterminate=False,
        )
        try:
            async with asyncio.timeout(timeout_seconds):
                res = await dec_client.classify_json(
                    prompt="",
                    state={"user_prompt": clean_prompt[:1800], "domain_profile": domain_profile or "general"},
                    decision_questions=questions,
                    task_role="decision_chat_intent",
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            return det_matches[:top_k]

        if not isinstance(res, dict) or not res:
            return det_matches[:top_k]

        p_need_s2 = extract_binary_prob(res, "needs_specialized_skill")
        top_choice = str(res.get("best_skill") or "").strip()
        if (p_need_s2 is not None and p_need_s2 < 0.50) or top_choice == "other":
            return det_matches[:top_k]

        probs_raw = res.get("_probabilities")
        prob_map = probs_raw.get("best_skill") if isinstance(probs_raw, dict) else None
        ranked: List[str] = []
        if isinstance(prob_map, dict):
            scored_items: List[tuple[float, str]] = []
            for name, raw_p in prob_map.items():
                if name in active_criteria and isinstance(raw_p, (int, float)):
                    scored_items.append((float(raw_p), name))
            scored_items.sort(key=lambda pair: pair[0], reverse=True)
            for idx, (prob_val, name) in enumerate(scored_items):
                if prob_val >= min_prob or (idx == 0 and prob_val >= 0.25):
                    ranked.append(name)
                if len(ranked) >= top_k:
                    break

        if top_choice in active_criteria and top_choice not in ranked:
            ranked.insert(0, top_choice)

        for d_name in det_matches:
            if d_name not in ranked:
                ranked.append(d_name)
        return ranked[:top_k]

    @classmethod
    def get_instance(cls) -> "UnifiedSkillsRuntime":
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_skills_runtime() -> UnifiedSkillsRuntime:
    return UnifiedSkillsRuntime.get_instance()
