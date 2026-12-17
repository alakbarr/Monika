# ==============================================================================
# File: analysis/tools/handlers/skills_tools.py
# Description: Progressive disclosure tool handlers for trading skills & playbooks
# ==============================================================================

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import filter_supported_kwargs, register_tool
from monika.application.skills.loader import _SKILLS_DIR, get_skill_metadata, invalidate_cache, list_skills, load_skill
from monika.application.skills.unified_runtime import get_skills_runtime
from monika.application.skills.usage_tracker import SkillUsageTracker
from monika.core.paths import get_runtime_skills_dir

logger = logging.getLogger("TradingAgent.Tools.Skills")


def _resolve_skill_dir(skill_name: str) -> Path:
    runtime = get_skills_runtime()
    meta = runtime.hub.get_skill(skill_name)
    if meta is not None and meta.path:
        return Path(meta.path).parent
    kebab = skill_name.replace("_", "-")
    for subdir in ("trading", "general", "crystallized"):
        candidate = _SKILLS_DIR / subdir / kebab
        if candidate.exists():
            return candidate
    return _SKILLS_DIR / skill_name


def _extract_summary(skill_name: str) -> str:
    """Extract a 1-sentence summary or title from the skill markdown file."""
    runtime = get_skills_runtime()
    meta = runtime.hub.get_skill(skill_name)
    if meta is not None and meta.description:
        return str(meta.description)[:120]
    try:
        content = load_skill(skill_name)
        lines = [l.strip() for l in content.splitlines() if l.strip()]
        for line in lines:
            if line.startswith("#"):
                clean = re.sub(r"^#+\s*", "", line).strip()
                return clean[:120]
            if not line.startswith("---") and not line.startswith("```") and len(line) > 10:
                return line[:120]
    except Exception as exc:
        logger.debug("Skill summary extract skipped for %s: %s", skill_name, exc)
    return f"Playbook for {skill_name.replace('_', ' ').title()}"


async def handle_skills_list(args: Optional[Dict[str, Any]] = None, **kwargs) -> Dict[str, Any]:
    """Return an index of all available institutional skills, versions, and usage statistics."""
    domain_profile = args.get("domain_profile") if isinstance(args, dict) else None
    runtime = get_skills_runtime()
    all_names = list_skills()
    if domain_profile:
        catalog = runtime.get_skill_catalog(domain_profile=domain_profile)
        allowed = {str(s["name"]).replace("-", "_") for s in catalog} | {str(s["name"]) for s in catalog}
        all_names = [n for n in all_names if n in allowed or n.replace("_", "-") in allowed]

    skills_meta: List[Dict[str, Any]] = []
    usage_stats = runtime.get_usage_stats()

    for name in all_names:
        category = "tactical"
        if "framework" in name or "macro" in name or "banks" in name:
            category = "macro"
        elif "playbook" in name or "smc" in name:
            category = "technical"
        elif "principles" in name or "adjudication" in name or "soul" in name:
            category = "discipline"

        summary = _extract_summary(name)
        meta = get_skill_metadata(name) or {}
        version = meta.get("version", "1.0")

        target_dir = _resolve_skill_dir(name)
        usage = SkillUsageTracker.load(target_dir if target_dir.exists() else _SKILLS_DIR)
        hub_meta = runtime.hub.get_skill(name)
        runtime_views = usage_stats.get(hub_meta.name, 0) if hub_meta else 0

        skills_meta.append(
            {
                "name": name,
                "category": category,
                "version": version,
                "summary": summary,
                "use_count": usage.get("use_count", 0),
                "view_count": max(int(usage.get("view_count", 0) or 0), runtime_views),
                "last_used_at": usage.get("last_used_at"),
            }
        )

    return {
        "status": "success",
        "total_skills": len(skills_meta),
        "skills": skills_meta,
    }


async def handle_skill_view(args: Dict[str, Any], **kwargs) -> Dict[str, Any]:
    """Retrieve the full content of a specific skill or playbook by name."""
    skill_name = args.get("skill_name", "").strip().removesuffix(".md")
    if not skill_name:
        return {
            "status": "error",
            "message": "Missing 'skill_name' parameter.",
            "available_skills": list_skills(),
        }

    try:
        runtime = get_skills_runtime()
        session_id = str(args.get("session_id") or kwargs.get("session_id") or "default")
        content = load_skill(skill_name)
        if runtime.hub.get_skill(skill_name) is not None:
            runtime.view_skill_with_usage(skill_name=skill_name, session_id=session_id)
        target_dir = _resolve_skill_dir(skill_name)
        if target_dir.exists():
            SkillUsageTracker.record_view(target_dir)
        meta = get_skill_metadata(skill_name) or {}
        return {
            "status": "success",
            "skill_name": skill_name,
            "version": meta.get("version", "1.0"),
            "length_chars": len(content),
            "content": content,
        }
    except FileNotFoundError:
        return {
            "status": "error",
            "message": f"Skill '{skill_name}' not found.",
            "available_skills": list_skills(),
        }
    except Exception as e:
        logger.warning(f"Failed to load skill '{skill_name}': {e}")
        return {
            "status": "error",
            "message": str(e),
        }


@register_tool("skills_list", aliases=["list_skills", "available_skills"], category="KNOWLEDGE", parallel_safe=True)
class SkillsListHandler(ToolHandler):
    name = "skills_list"
    category = "KNOWLEDGE"
    parallel_safe = True

    async def execute(
        self, args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
    ) -> Any:
        return await handle_skills_list(args, session=session, executor=executor, **kwargs)


@register_tool(
    "skill_view", aliases=["view_skill", "read_skill", "inspect_skill"], category="KNOWLEDGE", parallel_safe=True
)
class SkillViewHandler(ToolHandler):
    name = "skill_view"
    category = "KNOWLEDGE"
    parallel_safe = True

    async def execute(
        self, args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
    ) -> Any:
        return await handle_skill_view(args, session=session, executor=executor, **kwargs)


async def handle_create_skill(args: Dict[str, Any], **kwargs) -> Dict[str, Any]:
    """Create and persist a new skill markdown file (or crystallized corrective skill) using SkillManager."""
    skill_name = args.get("skill_name", "").strip().removesuffix(".md").replace(" ", "_").lower()
    content = args.get("content", "").strip()
    category = args.get("category", "trading").strip()
    description = args.get("description", "").strip()
    problem_or_mistake = args.get("problem_or_mistake", "").strip()
    solution_procedure = args.get("solution_procedure", "").strip()

    if not skill_name:
        return {"status": "error", "message": "Missing 'skill_name' parameter."}

    if problem_or_mistake and solution_procedure:
        from monika.application.skills.skill_manager import SkillManager

        mgr_kwargs = filter_supported_kwargs(
            SkillManager,
            {"skills_hub": get_skills_runtime().hub, "base_dir": get_runtime_skills_dir()},
        )
        manager = SkillManager(**mgr_kwargs)
        success, message = manager.create_crystallized_skill(
            skill_name=skill_name,
            description=description or skill_name,
            problem_or_mistake=problem_or_mistake,
            solution_procedure=solution_procedure,
        )
        invalidate_cache()
        return {
            "status": "success" if success else "error",
            "message": message,
            "skill_name": skill_name,
            "category": "crystallized",
        }

    if not content:
        return {"status": "error", "message": "Missing 'content' parameter."}

    # Ensure valid frontmatter matching SkillsGuard metadata schema
    if not content.startswith("---"):
        desc_safe = (description or skill_name).replace('"', "'")[:80]
        frontmatter = (
            f"---\n"
            f"name: {skill_name}\n"
            f'description: "{desc_safe}"\n'
            f"version: 1.0.0\n"
            f"category: {category}\n"
            f"symbol: {str(args.get('symbol') or 'ALL').strip()}\n"
            f"regime: {str(args.get('regime') or 'ANY').strip()}\n"
            f"timeframe: {str(args.get('timeframe') or 'ANY').strip()}\n"
            f"min_rr: {args.get('min_rr', 1.5)}\n"
            f"---\n\n"
        )
        content = frontmatter + content

    try:
        from monika.application.skills.skill_manager import SkillManager

        runtime_dir = get_runtime_skills_dir()
        mgr_kwargs = filter_supported_kwargs(
            SkillManager,
            {"skills_hub": get_skills_runtime().hub, "base_dir": runtime_dir},
        )
        manager = SkillManager(**mgr_kwargs)
        create_kwargs = filter_supported_kwargs(
            manager.create_skill,
            {
                "name": skill_name,
                "content": content,
                "category": category,
                "target_base": runtime_dir,
            },
        )
        success, message = manager.create_skill(**create_kwargs)
        if success:
            invalidate_cache()
            return {
                "status": "success",
                "message": message,
                "skill_name": skill_name,
                "category": category,
            }
        else:
            return {
                "status": "error",
                "message": f"Failed to create skill '{skill_name}': {message}",
            }
    except Exception as e:
        logger.error(f"Error creating skill '{skill_name}': {e}")
        return {"status": "error", "message": str(e)}


@register_tool(
    "create_skill", aliases=["learn_skill", "save_skill", "register_skill"], category="KNOWLEDGE", parallel_safe=False
)
class CreateSkillHandler(ToolHandler):
    name = "create_skill"
    category = "KNOWLEDGE"
    parallel_safe = False

    async def execute(
        self, args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
    ) -> Any:
        return await handle_create_skill(args, session=session, executor=executor, **kwargs)


def _normalize_roles_input(raw_roles: Any) -> tuple[list[str], list[str]]:
    from monika.domain.agents.hierarchy import normalize_agent_id

    if isinstance(raw_roles, str):
        candidates = [r.strip() for r in raw_roles.split(",") if r.strip()]
    elif isinstance(raw_roles, (list, tuple, set)):
        candidates = [str(r).strip() for r in raw_roles if str(r).strip()]
    else:
        candidates = []

    valid: list[str] = []
    invalid: list[str] = []
    for cand in candidates:
        norm = normalize_agent_id(cand)
        if norm is None:
            invalid.append(cand)
        elif norm not in valid:
            valid.append(norm)
    return valid, invalid


def _skill_exists(skill_name: str) -> bool:
    runtime = get_skills_runtime()
    if runtime.hub.get_skill(skill_name) is not None:
        return True
    try:
        load_skill(skill_name)
        return True
    except Exception:
        return False


async def handle_bind_skill_to_agents(args: Dict[str, Any], **kwargs) -> Dict[str, Any]:
    """Bind a skill slug explicitly to target agent roles for automatic Tier-2 prompt injection."""
    from monika.application.skills.consumer_cache import get_skill_consumer_cache

    raw_skill = str(args.get("skill_name") or args.get("slug") or "").strip().removesuffix(".md")
    if not raw_skill:
        return {"status": "error", "message": "Missing required parameter 'skill_name'."}

    clean_slug = raw_skill.lower().replace(" ", "_")
    if not _skill_exists(clean_slug):
        return {
            "status": "error",
            "message": f"Skill '{raw_skill}' not found. Create or verify it before binding.",
            "available_skills": list_skills(),
        }

    mode = str(args.get("mode") or "add").strip().lower()
    if mode not in ("add", "replace", "remove"):
        return {"status": "error", "message": f"Invalid mode '{mode}'. Expected 'add', 'replace', or 'remove'."}

    roles, invalid_roles = _normalize_roles_input(args.get("agent_roles"))
    if invalid_roles:
        return {"status": "error", "message": f"Unknown agent role(s): {', '.join(invalid_roles)}"}
    if not roles and mode != "replace":
        return {"status": "error", "message": "Missing non-empty 'agent_roles' parameter."}

    cache = get_skill_consumer_cache()
    canonical_slug = cache._norm_slug(clean_slug)
    existing_roles = cache.get_consumers(canonical_slug)
    if mode == "add":
        target_roles = sorted(set(existing_roles) | set(roles))
    elif mode == "remove":
        target_roles = sorted(r for r in existing_roles if r not in set(roles))
    else:
        target_roles = sorted(roles)

    db_persisted = False
    try:
        from monika.application.services.skill_workspace_service import SkillWorkspaceService

        db_res = await SkillWorkspaceService.update_consumers(
            slug=canonical_slug,
            agent_roles=target_roles,
            updated_by="agent_tool",
        )
        bound_roles = list(db_res.get("consumers") or target_roles)
        db_persisted = True
    except Exception as exc:
        logger.debug(f"[BindSkill] Offline/non-DB binding fallback for {canonical_slug}: {exc}")
        bound_roles = cache.set_consumers(canonical_slug, target_roles)
        cache.persist_runtime_bindings()

    return {
        "status": "success",
        "skill_name": canonical_slug,
        "mode": mode,
        "bound_agents": bound_roles,
        "db_persisted": db_persisted,
        "runtime_persisted": True,
    }


@register_tool(
    "bind_skill_to_agents",
    aliases=["bind_skill", "assign_skill_to_agents", "assign_skill"],
    category="KNOWLEDGE",
    parallel_safe=False,
)
class BindSkillToAgentsHandler(ToolHandler):
    name = "bind_skill_to_agents"
    category = "KNOWLEDGE"
    parallel_safe = False

    async def execute(
        self, args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
    ) -> Any:
        return await handle_bind_skill_to_agents(args, session=session, executor=executor, **kwargs)
