"""Non-blocking post-mission skill crystallization for verified multi-wave outcomes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
import tempfile

from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
from monika.application.skills.loader import invalidate_cache
from monika.application.skills.skills_guard import SkillsGuard
from monika.core.paths import atomic_write_text
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.domain.ports.mission_store_port import MissionRecord, MissionStatus

logger = logging.getLogger("Monika.Application.Agent.Missions.SkillCrystallizer")

_DEFAULT_TIMEOUT_S = 30.0


def _render_mission_skill_markdown(mission: MissionRecord) -> str:
    safe_goal = " ".join(mission.goal.strip().split())[:220]
    safe_summary = (mission.summary_text or "").strip()[:1200] or "Mission verified and completed."
    delivs = "\n".join(f"- `{p}`" for p in mission.deliverable_paths[:10]) or "- Verified mission outcome"
    arch = mission.archetype.value.lower()
    is_trading = arch in ("strategy_discovery", "mt5_performance_audit")
    if is_trading:
        sym = mission.criteria.target_symbols[0] if mission.criteria.target_symbols else "MULTI"
        tf = mission.criteria.target_timeframes[0] if mission.criteria.target_timeframes else "H1"
        meta_block = f"symbol: {sym}\nregime: ANY\ntimeframe: {tf}\nmin_rr: 1.50"
        section_block = (
            "## Entry Trigger & Conditions\n"
            f"- {safe_summary}\n\n"
            "## Invalidation Scenarios\n"
            "- Reject execution if deterministic verification or RiskGate bounds fail."
        )
    else:
        cat = "devops" if arch == "coding_engineering" else "general"
        meta_block = f"category: {cat}"
        section_block = (
            f"## Verified Strategy & Resolution\n{safe_summary}\n\n## Deliverable & Verification Footprint\n{delivs}"
        )
    return f"""---
name: crystallized_mission_{arch}_{mission.goal_hash[:10]}
description: Reusable operational skill crystallized from completed {mission.archetype.value} mission.
archetype: {mission.archetype.value}
{meta_block}
mission_id: {mission.mission_id}
waves_completed: {mission.current_wave}
best_score: {mission.best_score:.4f}
status: active
last_crystallized_at: {datetime.now(timezone.utc).isoformat()}
---

# Crystallized Mission Playbook ({mission.archetype.value})

## Objective Pattern
{safe_goal}

{section_block}

## Repeatability Constraints
- Preserve deterministic acceptance checks across waves before marking completion.
- Respect budget ceilings and isolated workspace/snapshot verification before finalizing changes.
"""


def _audit_and_persist_skill(mission: MissionRecord, target_dir: Path) -> Path | None:
    content = _render_mission_skill_markdown(mission)
    scan_res = PromptInjectionScanner.scan(content)
    threat_score = float(getattr(scan_res, "threat_score", getattr(scan_res, "score", 0.0)) or 0.0)
    if not getattr(scan_res, "is_safe", True) or getattr(scan_res, "is_threat", False) or threat_score >= 0.70:
        logger.warning("Blocked post-mission skill due to prompt injection signal: %s", mission.mission_id)
        return None

    skill_name = f"mission_{mission.archetype.value.lower()}_{mission.goal_hash[:10]}"
    filename = f"{skill_name}.md"
    with tempfile.TemporaryDirectory() as tmp_dir:
        staged = Path(tmp_dir) / filename
        staged.write_text(content, encoding="utf-8")
        audit = SkillsGuard.audit_skill_directory(tmp_dir, skill_name=skill_name)
        if not getattr(audit, "is_safe", False):
            logger.warning("SkillsGuard blocked mission skill '%s': %s", filename, getattr(audit, "findings", []))
            return None

    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = (target_dir / filename).resolve()
    atomic_write_text(out_path, content)
    invalidate_cache()
    return out_path


async def crystallize_completed_mission(
    mission: MissionRecord,
    *,
    skills_dir: Path | None = None,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    min_waves: int = 2,
) -> Path | None:
    """Persist a reusable Markdown skill for successful multi-wave missions (<= 30s, fail-open)."""
    if mission.status != MissionStatus.COMPLETED or mission.current_wave < max(1, min_waves):
        return None
    target_dir = (skills_dir if skills_dir is not None else SkillCrystallizer.SKILLS_DIR).resolve()
    try:
        async with asyncio.timeout(min(_DEFAULT_TIMEOUT_S, max(0.5, float(timeout_s)))):
            return await asyncio.to_thread(_audit_and_persist_skill, mission, target_dir)
    except Exception as exc:
        logger.warning("Post-mission skill crystallization skipped cleanly for %s: %s", mission.mission_id, exc)
        return None


__all__ = ["crystallize_completed_mission"]
