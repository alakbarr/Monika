"""Non-blocking post-mission skill crystallization and trajectory-guided SkillManager patching."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from pathlib import Path
import tempfile
from typing import Any

from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
from monika.application.skills.loader import invalidate_cache
from monika.application.skills.skill_manager import SkillManager
from monika.application.skills.skills_guard import SkillsGuard
from monika.application.skills.skills_hub import SkillsHub
from monika.core.paths import atomic_write_text
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.domain.ports.mission_store_port import (
    MissionRecord,
    MissionStatus,
    MissionStorePort,
    MissionWaveRecord,
)

logger = logging.getLogger("Monika.Application.Agent.Missions.SkillCrystallizer")

_DEFAULT_TIMEOUT_S = 30.0


@dataclass(frozen=True, slots=True)
class MissionTrajectory:
    """Distilled execution telemetry and recovery steps from completed mission waves."""

    tools_used: tuple[str, ...] = field(default_factory=tuple)
    error_recoveries: tuple[str, ...] = field(default_factory=tuple)
    verification_checks: tuple[str, ...] = field(default_factory=tuple)
    wave_notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def has_entries(self) -> bool:
        return bool(self.tools_used or self.error_recoveries or self.verification_checks or self.wave_notes)


def _clean_trace_text(raw: Any, *, max_len: int = 180) -> str:
    txt = " ".join(str(raw or "").strip().split())[:max_len]
    if not txt:
        return ""
    return PromptInjectionScanner.sanitize_or_block(txt, source="mission_trajectory")


def _extract_wave_eval_fields(
    ev_json: Mapping[str, Any],
    tools_seen: list[str],
    recoveries_seen: list[str],
    checks_seen: list[str],
) -> None:
    for raw_t in ev_json.get("tools_used") or ():
        clean_t = _clean_trace_text(raw_t, max_len=64)
        if clean_t and clean_t not in tools_seen:
            tools_seen.append(clean_t)
    for raw_rec in ev_json.get("error_recoveries") or ():
        clean_r = _clean_trace_text(raw_rec)
        if clean_r and clean_r not in recoveries_seen:
            recoveries_seen.append(clean_r)
    raw_checks = ev_json.get("checks") or ev_json.get("completed_checks")
    if isinstance(raw_checks, Mapping):
        for chk_name, chk_val in raw_checks.items():
            clean_c = _clean_trace_text(f"{chk_name}: {chk_val}")
            if clean_c and clean_c not in checks_seen:
                checks_seen.append(clean_c)
    elif isinstance(raw_checks, (list, tuple)):
        for item in raw_checks:
            clean_c = _clean_trace_text(item)
            if clean_c and clean_c not in checks_seen:
                checks_seen.append(clean_c)


def extract_mission_trajectory(
    mission: MissionRecord,
    waves: Sequence[MissionWaveRecord] = (),
    trace_events: Sequence[Mapping[str, Any]] = (),
) -> MissionTrajectory:
    """Extract sanitized tool sequence, error-recovery transitions, and checks across waves/traces."""
    tools_seen: list[str] = []
    recoveries_seen: list[str] = []
    checks_seen: list[str] = []
    wave_notes: list[str] = []

    for wave in waves:
        summary_clean = _clean_trace_text(wave.summary, max_len=140)
        note = f"Wave {wave.wave_number} ({wave.status}, score={wave.best_score_after:.3f}): {summary_clean or 'ok'}"
        wave_notes.append(note)
        if isinstance(wave.evaluation_json, Mapping):
            _extract_wave_eval_fields(wave.evaluation_json, tools_seen, recoveries_seen, checks_seen)

    last_err: str | None = None
    for ev in trace_events:
        if not isinstance(ev, Mapping):
            continue
        t_name = _clean_trace_text(ev.get("tool_name") or ev.get("tool") or ev.get("name"), max_len=64)
        if t_name and t_name not in tools_seen:
            tools_seen.append(t_name)
        if ev.get("is_error") or str(ev.get("status") or "").lower() in ("error", "failed", "blocked"):
            err_detail = _clean_trace_text(ev.get("error") or ev.get("detail") or t_name or "failure", max_len=90)
            last_err = f"{t_name or 'step'} ({err_detail})"
        elif last_err and t_name:
            rec_entry = f"Recovered from {last_err} -> succeeded with `{t_name}`"
            if rec_entry not in recoveries_seen:
                recoveries_seen.append(rec_entry)
            last_err = None

    if mission.summary_text and not wave_notes:
        clean_sum = _clean_trace_text(mission.summary_text, max_len=140)
        if clean_sum:
            wave_notes.append(f"Summary ({mission.current_wave} waves, best={mission.best_score:.3f}): {clean_sum}")

    return MissionTrajectory(
        tools_used=tuple(tools_seen[:16]),
        error_recoveries=tuple(recoveries_seen[:10]),
        verification_checks=tuple(checks_seen[:12]),
        wave_notes=tuple(wave_notes[:8]),
    )


def _format_trajectory_section(trajectory: MissionTrajectory | None) -> str:
    if trajectory is None or not trajectory.has_entries:
        return ""
    lines = ["", "## Verified Tool & Recovery Trajectory"]
    if trajectory.tools_used:
        lines.append(f"- Observed Tools: {', '.join(f'`{t}`' for t in trajectory.tools_used)}")
    for chk in trajectory.verification_checks:
        lines.append(f"- Verified Check: {chk}")
    for rec in trajectory.error_recoveries:
        lines.append(f"- Error Recovery: {rec}")
    for note in trajectory.wave_notes:
        lines.append(f"- Wave Record: {note}")
    return "\n".join(lines) + "\n"


def _render_mission_skill_markdown(
    mission: MissionRecord,
    trajectory: MissionTrajectory | None = None,
) -> str:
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
    traj_block = _format_trajectory_section(trajectory)
    desc = f"Playbook from verified {mission.archetype.value} mission."[:78]
    return f"""---
name: crystallized_mission_{arch}_{mission.goal_hash[:10]}
description: {desc}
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
{traj_block}
## Repeatability Constraints
- Preserve deterministic acceptance checks across waves before marking completion.
- Respect budget ceilings and isolated workspace/snapshot verification before finalizing changes.
"""


def _scan_is_safe(content: str, mission_id: str) -> bool:
    scan_res = PromptInjectionScanner.scan(content)
    threat_score = float(getattr(scan_res, "threat_score", getattr(scan_res, "score", 0.0)) or 0.0)
    if not getattr(scan_res, "is_safe", True) or getattr(scan_res, "is_threat", False) or threat_score >= 0.70:
        logger.warning("Blocked post-mission skill due to prompt injection signal: %s", mission_id)
        return False
    return True


def _merge_trajectory_patch(existing: str, mission: MissionRecord, trajectory: MissionTrajectory) -> str:
    section_hdr = "## Verified Tool & Recovery Trajectory"
    add_lines: list[str] = [
        f"- Mission `{mission.mission_id}` (waves={mission.current_wave}, score={mission.best_score:.4f})"
    ]
    if trajectory.tools_used:
        add_lines.append(f"- Observed Tools: {', '.join(f'`{t}`' for t in trajectory.tools_used)}")
    for chk in trajectory.verification_checks:
        add_lines.append(f"- Verified Check: {chk}")
    for rec in trajectory.error_recoveries:
        add_lines.append(f"- Error Recovery: {rec}")
    for note in trajectory.wave_notes:
        add_lines.append(f"- Wave Record: {note}")
    fresh = [ln for ln in add_lines if ln not in existing]
    if not fresh:
        return existing
    block = "\n".join(fresh)
    if section_hdr in existing:
        return existing.replace(section_hdr, f"{section_hdr}\n{block}", 1)
    return existing.rstrip() + f"\n\n{section_hdr}\n{block}\n"


def _audit_and_persist_skill(
    mission: MissionRecord,
    target_dir: Path,
    *,
    trajectory: MissionTrajectory | None = None,
    target_skill_name: str | None = None,
) -> Path | None:
    arch = mission.archetype.value.lower()
    skill_name = (target_skill_name or f"mission_{arch}_{mission.goal_hash[:10]}").strip()
    target_dir.mkdir(parents=True, exist_ok=True)
    mgr = SkillManager(base_dir=target_dir, skills_hub=SkillsHub(search_directories=[str(target_dir)]))
    existing_candidates = list(target_dir.glob(f"**/{skill_name}/SKILL.md")) + list(
        target_dir.glob(f"**/{skill_name}.md")
    )

    if existing_candidates and trajectory is not None and trajectory.has_entries:
        cand_path = existing_candidates[0].resolve()
        raw_existing = cand_path.read_text(encoding="utf-8")
        patched = _merge_trajectory_patch(raw_existing, mission, trajectory)
        if not _scan_is_safe(patched, mission.mission_id):
            return None
        ok, msg = mgr.edit_skill(skill_name, new_content=patched)
        if not ok:
            logger.warning("SkillManager.edit_skill blocked trajectory patch '%s': %s", skill_name, msg)
            return None
        invalidate_cache()
        return cand_path

    content = _render_mission_skill_markdown(mission, trajectory=trajectory)
    if not _scan_is_safe(content, mission.mission_id):
        return None

    filename = f"{skill_name}.md"
    with tempfile.TemporaryDirectory() as tmp_dir:
        staged = Path(tmp_dir) / filename
        staged.write_text(content, encoding="utf-8")
        audit = SkillsGuard.audit_skill_directory(tmp_dir, skill_name=skill_name)
        if not getattr(audit, "is_safe", False):
            logger.warning("SkillsGuard blocked mission skill '%s': %s", filename, getattr(audit, "findings", []))
            return None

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
    waves: Sequence[MissionWaveRecord] = (),
    trace_events: Sequence[Mapping[str, Any]] = (),
    store: MissionStorePort | None = None,
    target_skill_name: str | None = None,
) -> Path | None:
    """Persist or patch a reusable Markdown skill for successful multi-wave missions (<= 30s, fail-closed scan)."""
    if mission.status != MissionStatus.COMPLETED or mission.current_wave < max(1, min_waves):
        return None
    target_dir = (skills_dir if skills_dir is not None else SkillCrystallizer.SKILLS_DIR).resolve()
    try:
        resolved_waves: Sequence[MissionWaveRecord] = waves
        if not resolved_waves and store is not None:
            resolved_waves = await store.list_waves(mission.mission_id)
        trajectory = extract_mission_trajectory(mission, waves=resolved_waves, trace_events=trace_events)
        async with asyncio.timeout(min(_DEFAULT_TIMEOUT_S, max(0.5, float(timeout_s)))):
            return await asyncio.to_thread(
                _audit_and_persist_skill,
                mission,
                target_dir,
                trajectory=trajectory,
                target_skill_name=target_skill_name,
            )
    except Exception as exc:
        logger.warning("Post-mission skill crystallization skipped cleanly for %s: %s", mission.mission_id, exc)
        return None


__all__ = ["MissionTrajectory", "crystallize_completed_mission", "extract_mission_trajectory"]
