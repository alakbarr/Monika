"""Regression tests for Contract 10 Hexagonal decoupling in skills and governance."""

from __future__ import annotations

import subprocess
import sys

from monika.application.governance.run_manifest import (
    RunManifestGenerator,
    register_strategy_names_provider,
)
from monika.application.skills.crystallized_registry import (
    get_crystallized_skills_for_symbol,
    is_skill_deprecated,
)
from monika.application.skills.skill_manager import SkillManager
from monika.application.skills.skills_hub import get_skills_hub


def test_skills_hub_singleton_and_manager_decoupling() -> None:
    hub = get_skills_hub()
    manager = SkillManager()
    assert manager._get_hub() is hub


def test_crystallized_registry_pure_lookup(tmp_path) -> None:
    active = tmp_path / "eurusd_trending.md"
    active.write_text("---\nname: crystallized_eurusd_trending\nstatus: active\n---\n# Active\n", encoding="utf-8")
    deprecated = tmp_path / "eurusd_ranging.md"
    deprecated.write_text("---\nname: crystallized_eurusd_ranging\nstatus: deprecated\n---\n# Old\n", encoding="utf-8")

    assert get_crystallized_skills_for_symbol("EURUSD", skills_dir=tmp_path) == ["eurusd_trending"]
    assert is_skill_deprecated("eurusd_ranging", skills_dir=tmp_path) is True
    assert is_skill_deprecated("eurusd_trending", skills_dir=tmp_path) is False


def test_run_manifest_strategy_provider_and_explicit_override() -> None:
    explicit = RunManifestGenerator.generate(system_prompt="test", strategy_names=["zeta", "alpha"])
    assert explicit.registered_strategies == ["alpha", "zeta"]

    prev_provider = RunManifestGenerator._get_registered_strategies
    assert callable(prev_provider)
    register_strategy_names_provider(lambda: ["beta_strat", "alpha_strat"])
    manifest = RunManifestGenerator.generate(system_prompt="test")
    assert manifest.registered_strategies == ["alpha_strat", "beta_strat"]

    # Restore StrategyRegistry provider cleanly
    from monika.application.analysis.strategies.registry import StrategyRegistry

    register_strategy_names_provider(lambda: sorted(list(StrategyRegistry._registry.keys())))
    assert "alpha_strat" in manifest.registered_strategies


def test_governance_and_skills_import_cleanly_without_infrastructure() -> None:
    probe = (
        "import sys\n"
        "import monika.application.governance.run_manifest\n"
        "import monika.application.skills.loader\n"
        "import monika.application.skills.skill_manager\n"
        "infra = [m for m in sys.modules if m == 'monika.infrastructure' or m.startswith('monika.infrastructure.')]\n"
        "assert infra == [], f'Infrastructure leaked into governance/skills: {infra}'\n"
    )
    res = subprocess.run([sys.executable, "-c", probe], check=True)
    assert res.returncode == 0
