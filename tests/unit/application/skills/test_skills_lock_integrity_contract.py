"""Contract tests ensuring skills/skills-lock.json matches all static skill markdown files."""

from __future__ import annotations

import json
import logging

import pytest

from monika.application.skills import loader as skill_loader


def test_skills_lock_manifest_matches_all_disk_markdown_files(caplog: pytest.LogCaptureFixture) -> None:
    """Verify every markdown file under skills/ is tracked cleanly in skills-lock.json with zero drift."""
    static_root = skill_loader.get_static_skills_dir().resolve()
    lock_path = static_root / "skills-lock.json"
    assert lock_path.is_file(), f"Missing skills-lock.json at {lock_path}"

    manifest = json.loads(lock_path.read_text(encoding="utf-8")).get("files", {})
    assert isinstance(manifest, dict) and manifest

    disk_files = {p.relative_to(static_root).as_posix(): p for p in static_root.rglob("*.md")}
    assert disk_files

    missing = sorted(set(disk_files) - set(manifest))
    orphans = sorted(set(manifest) - set(disk_files))
    assert not missing, f"Skill files missing from skills-lock.json: {missing}"
    assert not orphans, f"Orphan entries in skills-lock.json without disk file: {orphans}"

    skill_loader._load_skills_lock_manifest.cache_clear()
    with caplog.at_level(logging.WARNING, logger="TradingAgent.SkillLoader"):
        mismatches = [
            rel for rel, path in sorted(disk_files.items()) if not skill_loader.verify_skill_lock_integrity(path)
        ]
        content = skill_loader.load_skill("risk-management-principles")

    assert not mismatches, f"Skill lock hash mismatches detected: {mismatches}"
    assert content and "Risk" in content
    assert not [rec for rec in caplog.records if "Skill integrity mismatch" in rec.message]
