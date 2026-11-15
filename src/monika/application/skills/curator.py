"""
Skill lifecycle curator (Active -> Stale -> Archived).
Automates aging transitions and pruning of deprecated micro-playbooks without deleting historical data.
"""

import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Set, Union

from monika.application.skills.usage_tracker import SkillUsageTracker
from monika.core.paths import get_skills_dir

logger = logging.getLogger("TradingAgent.Skills.Curator")


class SkillCurator:
    """Evaluates skill freshness and transitions stale or unused skills to archive."""

    STALE_AFTER_DAYS: int = 14
    ARCHIVE_AFTER_DAYS: int = 30

    PROTECTED_SKILLS: FrozenSet[str] = frozenset(
        {
            # Core trading, macro, risk, and operator skills
            "smc_ict_playbook",
            "macro_analysis_framework",
            "risk_management_principles",
            "session_timing_rules",
            "adjudication_framework",
            "central_banks_framework",
            "market_dynamics_framework",
            "caveman_mode",
            "cot_positioning_playbook",
            "mql5_ea_builder",
            "intent_resolution",
            "prompt_intent_disambiguation",
            "telegram_persona",
            "trading_tutor",
            # All 16 general-purpose agentic capabilities (protected from archival)
            "academic_literature",
            "code_optimization",
            "codebase_inspection",
            "data_science_modeling",
            "database_analytics_and_reporting",
            "desktop_gui_computer_use",
            "devops_automation",
            "financial_research",
            "institutional_document_reporting",
            "os_terminal_automation",
            "quant_math_verification",
            "research_analysis",
            "software_development",
            "system_devops_lifecycle",
            "systematic_debugging",
            "web_research_fallback",
        }
    )

    _NON_CURATABLE_SUBDIRS: FrozenSet[str] = frozenset(
        {
            ".archive",
            "archive",
            "references",
            "templates",
            "scripts",
            "assets",
            "playbooks",
        }
    )

    def __init__(
        self,
        skills_dir: Optional[Union[str, Path]] = None,
        stale_days: Optional[int] = None,
        archive_days: Optional[int] = None,
    ):
        if skills_dir:
            self.skills_dir = Path(skills_dir).resolve()
            self.archive_dir = self.skills_dir / ".archive"
        else:
            from monika.core.paths import get_runtime_skills_dir

            self.skills_dir = get_skills_dir()
            self.archive_dir = get_runtime_skills_dir() / ".archive"

        self.stale_days = stale_days or self.STALE_AFTER_DAYS
        self.archive_days = archive_days or self.ARCHIVE_AFTER_DAYS

    def apply_lifecycle_transitions(self, reference_time: Optional[datetime] = None) -> Dict[str, List[str]]:
        """
        Evaluates skills against age ladders:
        - Inactive >= stale_days -> Stale status
        - Inactive >= archive_days -> Moved to .archive/
        Protected core skills are completely immune.
        """
        now = reference_time or datetime.now(timezone.utc)
        results: Dict[str, List[str]] = {"active": [], "stale": [], "archived": []}

        if not self.skills_dir.exists():
            return results

        # Scan for markdown skill files (excluding .archive, playbooks, and linked resource subdirs)
        for skill_file in self.skills_dir.glob("**/*.md"):
            rel_parts = set(skill_file.relative_to(self.skills_dir).parts)
            if rel_parts & self._NON_CURATABLE_SUBDIRS:
                continue

            stem = skill_file.parent.name if skill_file.name == "SKILL.md" else skill_file.stem
            stem_norm = stem.replace("-", "_")
            stem_kebab = stem.replace("_", "-")
            if (
                stem in self.PROTECTED_SKILLS
                or stem_norm in self.PROTECTED_SKILLS
                or stem_kebab in self.PROTECTED_SKILLS
            ):
                results["active"].append(stem)
                continue

            telemetry = SkillUsageTracker.load(skill_file)
            last_activity_str = telemetry.get("last_used_at") or telemetry.get("created_at")

            days_idle = 0
            if last_activity_str:
                try:
                    dt = datetime.fromisoformat(last_activity_str.replace("Z", "+00:00"))
                    days_idle = max(0, (now - dt).days)
                except Exception:
                    days_idle = 0

            if days_idle >= self.archive_days:
                # Move to .archive directory
                try:
                    if skill_file.name == "SKILL.md":
                        skill_folder = skill_file.parent
                        rel_path = skill_folder.relative_to(self.skills_dir)
                        dest = self.archive_dir / rel_path
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(skill_folder), str(dest))
                    else:
                        rel_path = skill_file.relative_to(self.skills_dir)
                        dest = self.archive_dir / rel_path
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(skill_file), str(dest))
                        usage_file = skill_file.parent / f"{skill_file.stem}.usage.json"
                        if usage_file.exists():
                            shutil.move(str(usage_file), str(dest.parent / usage_file.name))
                    results["archived"].append(stem)
                    logger.info(f"[SkillCurator] Archived idle skill '{stem}' ({days_idle} days idle).")
                except Exception as e:
                    logger.warning(f"[SkillCurator] Failed to archive skill '{stem}': {e}")
            elif days_idle >= self.stale_days:
                results["stale"].append(stem)
            else:
                results["active"].append(stem)

        return results
