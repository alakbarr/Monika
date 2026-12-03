# ==============================================================================
# File: application/skills/consumer_cache.py
# ==============================================================================

"""
Thread-safe read-through cache for per-skill agent consumer bindings.

Enables synchronous PromptCompiler and UnifiedSkillsRuntime calls to filter
skills by assigned canonical role without blocking on async database I/O.
"""

from __future__ import annotations

import threading
from typing import Iterable, Optional

from monika.core.config.role_profiles import resolve_canonical_task_role


class SkillConsumerCache:
    """In-memory read-through cache mapping skill slugs to bound canonical agent roles."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slug_to_roles: dict[str, set[str]] = {}

    @staticmethod
    def _norm_slug(slug: str) -> str:
        return slug.strip().lower().replace("_", "-")

    @staticmethod
    def _norm_role(role: str) -> str:
        clean = role.strip().lower()
        if clean == "monika":
            return "monika"
        return resolve_canonical_task_role(clean, warn=False)

    def hydrate(self, rows: Iterable[dict[str, object]]) -> None:
        """Replace cache contents from persisted `skill_consumer_bindings` rows."""
        rebuilt: dict[str, set[str]] = {}
        for row in rows:
            if not row.get("enabled", True):
                continue
            slug = self._norm_slug(str(row.get("skill_slug") or ""))
            role = self._norm_role(str(row.get("agent_role") or ""))
            if slug and role:
                rebuilt.setdefault(slug, set()).add(role)
        with self._lock:
            self._slug_to_roles = rebuilt

    def set_consumers(self, skill_slug: str, agent_roles: Iterable[str]) -> list[str]:
        slug = self._norm_slug(skill_slug)
        roles = {self._norm_role(r) for r in agent_roles if str(r).strip()}
        with self._lock:
            if roles:
                self._slug_to_roles[slug] = roles
            else:
                self._slug_to_roles.pop(slug, None)
        return sorted(roles)

    def remove_skill(self, skill_slug: str) -> None:
        slug = self._norm_slug(skill_slug)
        with self._lock:
            self._slug_to_roles.pop(slug, None)

    def get_consumers(self, skill_slug: str) -> list[str]:
        slug = self._norm_slug(skill_slug)
        with self._lock:
            return sorted(self._slug_to_roles.get(slug, set()))

    def is_allowed_for_role(self, skill_slug: str, task_role: Optional[str]) -> bool:
        """
        Return True if `skill_slug` is visible to `task_role`.

        Skills with no explicit consumer bindings remain globally eligible by
        domain profile; once explicit bindings exist, ONLY bound roles receive them.
        """
        if not task_role or not task_role.strip():
            return True
        slug = self._norm_slug(skill_slug)
        norm_role = self._norm_role(task_role)
        with self._lock:
            bound = self._slug_to_roles.get(slug)
            if not bound:
                return True
            return norm_role in bound

    def snapshot(self) -> dict[str, list[str]]:
        with self._lock:
            return {slug: sorted(roles) for slug, roles in self._slug_to_roles.items()}

    def clear(self) -> None:
        with self._lock:
            self._slug_to_roles.clear()


_CACHE = SkillConsumerCache()


def get_skill_consumer_cache() -> SkillConsumerCache:
    """Return the process-wide SkillConsumerCache singleton."""
    return _CACHE


__all__ = [
    "SkillConsumerCache",
    "get_skill_consumer_cache",
]
