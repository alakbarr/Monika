# ==============================================================================
# File: application/services/skill_workspace_service.py
# ==============================================================================

"""
Dynamic Skills CRUD & Per-Agent Consumer Bindings Service.

Reuses `SkillManager` targeting `get_runtime_skills_dir()` so tracked static
skills and `skills/skills-lock.json` are never mutated while user-created
skills still pass `SkillsGuard` AST auditing and `TradingSkillLinter`.
"""

from __future__ import annotations

import logging
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional, Sequence

from monika.application.bootstrap import resolve_port
from monika.application.skills.consumer_cache import get_skill_consumer_cache
from monika.application.skills.loader import (
    _read_skill_raw,
    get_skill_metadata,
    invalidate_cache,
    list_skills,
)
from monika.application.skills.skill_manager import PROTECTED_SKILLS, SkillManager
from monika.core.paths import get_runtime_skills_dir
from monika.domain.agents.hierarchy import normalize_agent_id
from monika.domain.ports.agent_workspace_ports import SkillBindingStorePort

logger = logging.getLogger("TradingAgent.Services.SkillWorkspace")

_VALID_SLUG_RE = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")
_VALID_CATEGORIES = frozenset({"general", "trading", "playbooks", "crystallized"})


class SkillWorkspaceError(ValueError):
    """Domain error with explicit HTTP status mapping for Skill CRUD operations."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        self.status_code = status_code
        super().__init__(message)


def _binding_store() -> SkillBindingStorePort:
    return resolve_port("skill_binding_store", SkillBindingStorePort)


def _runtime_manager() -> SkillManager:
    return SkillManager(base_dir=get_runtime_skills_dir())


def _is_protected_slug(slug: str) -> bool:
    clean = slug.strip().lower()
    return clean in PROTECTED_SKILLS or clean.replace("-", "_") in PROTECTED_SKILLS


def _validate_slug(slug: str) -> str:
    clean = re.sub(r"\.md$", "", (slug or "").strip())
    if not _VALID_SLUG_RE.match(clean):
        raise SkillWorkspaceError(f"Invalid skill slug: {slug!r}", status_code=400)
    return clean.lower()


def _find_runtime_skill_path(slug: str) -> Optional[Path]:
    rt_dir = get_runtime_skills_dir()
    variants = (slug, slug.replace("_", "-"), slug.replace("-", "_"))
    for cat in ("general", "trading", "playbooks", "crystallized"):
        for v in variants:
            for candidate in (rt_dir / cat / v / "SKILL.md", rt_dir / cat / f"{v}.md"):
                if candidate.exists() and candidate.is_file():
                    return candidate
    return None


class SkillWorkspaceService:
    """Facade combining SkillManager (runtime skills dir) with SkillConsumerBindings."""

    @staticmethod
    def is_runtime_skill(slug: str) -> bool:
        return _find_runtime_skill_path(slug) is not None

    @classmethod
    async def hydrate_consumer_cache(
        cls,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> int:
        rows = await _binding_store().list_all_skill_bindings(tx_opener=session_factory)
        get_skill_consumer_cache().hydrate(rows)
        get_skill_consumer_cache().persist_runtime_bindings()
        return len(rows)

    @classmethod
    async def list_skills_catalog(
        cls,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        await cls.hydrate_consumer_cache(session_factory=session_factory)
        cache = get_skill_consumer_cache()
        skills_names = list_skills()
        items: List[Dict[str, Any]] = []
        for name in skills_names:
            meta = get_skill_metadata(name)
            rt_path = _find_runtime_skill_path(name)
            cat = str(
                meta.get("category")
                or (rt_path.parents[1].name if rt_path and rt_path.name == "SKILL.md" else "trading")
            ).lower()
            raw_tags = meta.get("tags")
            tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
            items.append(
                {
                    "name": name,
                    "description": str(meta.get("description") or ""),
                    "category": cat,
                    "tags": tags,
                    "markets": meta.get("markets", []),
                    "requires_tools": meta.get("requires_tools", []),
                    "fallback_for_tools": meta.get("fallback_for_tools", []),
                    "is_playbook": "playbook" in name.lower(),
                    "is_protected": _is_protected_slug(name),
                    "is_runtime": rt_path is not None,
                    "consumers": cache.get_consumers(name),
                }
            )
        return {"skills": items, "total": len(items)}

    @classmethod
    async def get_skill_detail(
        cls,
        *,
        slug: str,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        clean_slug = _validate_slug(slug)
        try:
            content = _read_skill_raw(clean_slug)
        except FileNotFoundError as exc:
            raise SkillWorkspaceError(f"Skill '{clean_slug}' not found.", status_code=404) from exc
        meta = get_skill_metadata(clean_slug)
        bindings = await _binding_store().list_skill_consumers(
            skill_slug=clean_slug,
            tx_opener=session_factory,
        )
        consumers = sorted(str(b["agent_role"]) for b in bindings if b.get("enabled", True))
        get_skill_consumer_cache().set_consumers(clean_slug, consumers)
        rt_path = _find_runtime_skill_path(clean_slug)
        raw_tags = meta.get("tags")
        tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
        return {
            "slug": clean_slug,
            "name": str(meta.get("name") or clean_slug),
            "description": str(meta.get("description") or ""),
            "category": str(meta.get("category") or "general").lower(),
            "tags": tags,
            "content": content,
            "is_protected": _is_protected_slug(clean_slug),
            "is_runtime": rt_path is not None,
            "consumers": consumers,
        }

    @classmethod
    async def create_skill(
        cls,
        *,
        slug: str,
        content: str,
        category: str = "general",
        description: Optional[str] = None,
        tags: Optional[List[str]] = None,
        consumers: Optional[Sequence[str]] = None,
        updated_by: str = "operator",
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        clean_slug = _validate_slug(slug)
        if _is_protected_slug(clean_slug):
            raise SkillWorkspaceError(
                f"Skill '{clean_slug}' is a protected core skill and cannot be overwritten.",
                status_code=403,
            )
        clean_cat = (category or "general").strip().lower()
        if clean_cat not in _VALID_CATEGORIES:
            raise SkillWorkspaceError(
                f"Invalid skill category '{clean_cat}'. Allowed: {sorted(_VALID_CATEGORIES)}",
                status_code=400,
            )

        mgr = _runtime_manager()
        ok, msg = mgr.create_skill(
            name=clean_slug,
            content=content,
            category=clean_cat,
            description=description,
            tags=tags,
            overwrite=False,
            target_base=get_runtime_skills_dir(),
        )
        if not ok:
            status = 409 if "already exists" in msg.lower() else 422
            raise SkillWorkspaceError(msg, status_code=status)
        invalidate_cache()

        if consumers is not None:
            await cls.update_consumers(
                slug=clean_slug,
                agent_roles=consumers,
                updated_by=updated_by,
                session_factory=session_factory,
            )
        return await cls.get_skill_detail(slug=clean_slug, session_factory=session_factory)

    @classmethod
    async def update_skill(
        cls,
        *,
        slug: str,
        content: str,
        category: Optional[str] = None,
        description: Optional[str] = None,
        tags: Optional[List[str]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        clean_slug = _validate_slug(slug)
        if _is_protected_slug(clean_slug):
            raise SkillWorkspaceError(
                f"Skill '{clean_slug}' is a protected core skill and cannot be modified.",
                status_code=403,
            )
        rt_path = _find_runtime_skill_path(clean_slug)
        if rt_path is None:
            raise SkillWorkspaceError(
                f"Runtime skill '{clean_slug}' not found (clone static skills into a new slug first).",
                status_code=404,
            )
        eff_cat = (
            category.strip().lower()
            if category
            else (rt_path.parents[1].name.lower() if rt_path.name == "SKILL.md" else rt_path.parent.name.lower())
        )
        if eff_cat not in _VALID_CATEGORIES:
            raise SkillWorkspaceError(
                f"Invalid skill category '{eff_cat}'. Allowed: {sorted(_VALID_CATEGORIES)}",
                status_code=400,
            )

        mgr = _runtime_manager()
        ok, msg = mgr.create_skill(
            name=clean_slug,
            content=content,
            category=eff_cat,
            description=description,
            tags=tags,
            overwrite=True,
            target_base=get_runtime_skills_dir(),
        )
        if not ok:
            raise SkillWorkspaceError(msg, status_code=422)
        invalidate_cache()
        return await cls.get_skill_detail(slug=clean_slug, session_factory=session_factory)

    @classmethod
    async def delete_skill(
        cls,
        *,
        slug: str,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        clean_slug = _validate_slug(slug)
        if _is_protected_slug(clean_slug):
            raise SkillWorkspaceError(
                f"Skill '{clean_slug}' is a protected core skill and cannot be deleted.",
                status_code=403,
            )
        rt_path = _find_runtime_skill_path(clean_slug)
        if rt_path is None:
            raise SkillWorkspaceError(f"Runtime skill '{clean_slug}' not found.", status_code=404)

        mgr = _runtime_manager()
        ok, msg = mgr.delete_skill(clean_slug, force=False, archive_instead=False)
        if not ok:
            raise SkillWorkspaceError(msg, status_code=400)
        await _binding_store().delete_skill_bindings(skill_slug=clean_slug, tx_opener=session_factory)
        get_skill_consumer_cache().remove_skill(clean_slug)
        get_skill_consumer_cache().persist_runtime_bindings()
        invalidate_cache()
        return {"status": "ok", "skill_name": clean_slug, "success": True, "message": msg}

    @classmethod
    async def update_consumers(
        cls,
        *,
        slug: str,
        agent_roles: Sequence[str],
        updated_by: str = "operator",
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        clean_slug = _validate_slug(slug)
        try:
            _read_skill_raw(clean_slug)
        except FileNotFoundError as exc:
            raise SkillWorkspaceError(f"Skill '{clean_slug}' not found.", status_code=404) from exc

        normalized_roles: List[str] = []
        for raw_role in agent_roles:
            norm = normalize_agent_id(str(raw_role))
            if norm is None:
                raise SkillWorkspaceError(f"Unknown agent role in consumers: {raw_role!r}", status_code=400)
            normalized_roles.append(norm)

        rows = await _binding_store().replace_skill_consumers(
            skill_slug=clean_slug,
            agent_roles=normalized_roles,
            updated_by=updated_by,
            tx_opener=session_factory,
        )
        bound = sorted(str(r["agent_role"]) for r in rows if r.get("enabled", True))
        get_skill_consumer_cache().set_consumers(clean_slug, bound)
        get_skill_consumer_cache().persist_runtime_bindings()
        return {
            "status": "ok",
            "slug": clean_slug,
            "consumers": bound,
            "count": len(bound),
        }


__all__ = ["SkillWorkspaceError", "SkillWorkspaceService"]
