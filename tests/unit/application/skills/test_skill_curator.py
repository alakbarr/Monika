"""
Unit tests for skill usage tracker and SkillManager protected/archival lifecycle.
"""

from pathlib import Path
from monika.application.skills.usage_tracker import SkillUsageTracker
from monika.application.skills.skill_manager import SkillManager
from monika.application.skills.skills_hub import SkillsHub


def test_usage_tracker(tmp_path: Path):
    skill = tmp_path / "test_strategy.md"
    skill.write_text("# Test Strategy\n", encoding="utf-8")

    SkillUsageTracker.record_view(skill)
    SkillUsageTracker.record_use(skill)

    data = SkillUsageTracker.load(skill)
    assert data["view_count"] == 1
    assert data["use_count"] == 1
    assert data["last_used_at"] is not None


def test_skill_curator_transitions(tmp_path: Path):
    (tmp_path / "trading" / "smc_ict_playbook").mkdir(parents=True)
    (tmp_path / "trading" / "smc_ict_playbook" / "SKILL.md").write_text(
        "---\nname: smc_ict_playbook\ndescription: SMC\n---\n# SMC\n", encoding="utf-8"
    )
    (tmp_path / "general" / "idle_strategy").mkdir(parents=True)
    (tmp_path / "general" / "idle_strategy" / "SKILL.md").write_text(
        "---\nname: idle_strategy\ndescription: Idle\n---\n# Idle\n", encoding="utf-8"
    )

    hub = SkillsHub(search_directories=[str(tmp_path)])
    manager = SkillManager(base_dir=tmp_path, skills_hub=hub)

    # 1. Protected skill -> refuses deletion/archival
    ok_prot, _ = manager.delete_skill("smc_ict_playbook", force=False)
    assert ok_prot is False
    assert (tmp_path / "trading" / "smc_ict_playbook" / "SKILL.md").exists()

    # 2. Non-protected skill -> archived cleanly to .archive
    ok_arch, _ = manager.delete_skill("idle_strategy", archive_instead=True)
    assert ok_arch is True
    assert not (tmp_path / "general" / "idle_strategy").exists()
    assert len(list((tmp_path / ".archive").glob("idle_strategy_*"))) == 1
