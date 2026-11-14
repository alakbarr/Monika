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

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from monika.application.skills.skills_hub import SkillsHub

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


class UnifiedSkillsRuntime:
    """
    Central runtime coordinator for discovering, indexing, matching,
    and dynamically loading modular skills with progressive disclosure.
    """

    # Core skills pinned per domain so compact indices keep critical guidance visible.
    _CORE_TRADING_SKILLS = ("risk-management-principles", "smc-ict-playbook")
    _CORE_SKILL_NAMES = _CORE_TRADING_SKILLS
    _CORE_CODING_SKILLS = ("software-development", "systematic-debugging", "codebase-inspection")
    _CORE_DEVOPS_SKILLS = ("os-terminal-automation", "devops-automation", "system-devops-lifecycle")
    _CORE_RESEARCH_SKILLS = ("academic-literature", "research-analysis", "web-research-fallback")
    _CORE_CUA_SKILLS = ("desktop-gui-computer-use", "os-terminal-automation")
    _CORE_GENERAL_SKILLS = ("software-development", "systematic-debugging", "research-analysis")

    def __init__(self, search_directories: Optional[List[str]] = None):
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
    ) -> List[Dict[str, Any]]:
        """Return ordered skill metadata filtered by domain_profile and/or category."""
        all_skills = self.hub.list_skills(category=category)
        profile = self._normalize_domain_filter(domain_profile)

        filtered: List[Dict[str, Any]] = []
        for skill in all_skills:
            cat = str(skill.get("category", "")).strip().upper()
            if profile in _NON_TRADING_PROFILES and not category and cat in _TRADING_ONLY_CATEGORIES:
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
    ) -> str:
        """
        Tier 1 Progressive Disclosure:
        Generates a token-optimized markdown index summarizing available skills.
        Used at system prompt initialization with minimal token consumption.
        """
        ordered_skills = self.get_skill_catalog(domain_profile=domain_profile, category=category)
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

    _instance: Optional["UnifiedSkillsRuntime"] = None

    @classmethod
    def get_instance(cls) -> "UnifiedSkillsRuntime":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        cls._instance = None


def get_skills_runtime() -> UnifiedSkillsRuntime:
    return UnifiedSkillsRuntime.get_instance()
