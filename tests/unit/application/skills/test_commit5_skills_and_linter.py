"""Unit tests verifying Commit 5 progressive skill slimming, linter hardening, and monika-skills SSOT sync."""

from __future__ import annotations

from pathlib import Path

from monika.application.skills.trading_skill_linter import TradingSkillLinter


def test_core_trading_skills_follow_progressive_disclosure_and_no_pretool_scorecard() -> None:
    event_skill = Path("skills/trading/event-probability-playbook/SKILL.md").read_text(encoding="utf-8")
    cb_skill = Path("skills/trading/central-banks-framework/SKILL.md").read_text(encoding="utf-8")
    smc_skill = Path("skills/trading/smc-ict-playbook/SKILL.md").read_text(encoding="utf-8")

    assert len(event_skill) < 8000
    assert Path("skills/trading/event-probability-playbook/references/historical-event-playbooks.md").is_file()
    assert len(cb_skill) < 8000
    assert Path("skills/trading/central-banks-framework/references/central-bank-mandates.md").is_file()
    assert "Output confluence assessment before calling" not in smc_skill
    assert "NEVER emit a conversational preamble or a printed `CONFLUENCE SCORECARD`" in smc_skill


def test_trading_skill_linter_flags_pretool_scorecard_ssot_drift_and_tier2_budget() -> None:
    linter = TradingSkillLinter()
    bad_skill = (
        "---\nname: sample\ndescription: Short desc\n---\n# Title\n"
        "Output confluence assessment before calling submit_asset_analysis.\n"
        "Do not enter within 30 minutes before or after news. 15.0% Weekly Drawdown.\n" + ("x" * 10500)
    )
    rules = {iss.rule for iss in linter.lint_skill(bad_skill, filename="SKILL.md")}
    assert "PRE_TOOL_SCORECARD_TEXT" in rules
    assert "SSOT_RISK_DRIFT" in rules
    assert "IDEAL_TIER2_BUDGET" in rules


def test_packages_monika_skills_matches_ssot_drawdown_and_blackout() -> None:
    readme = Path("packages/monika-skills/README.md").read_text(encoding="utf-8")
    risk_skill = Path("packages/monika-skills/11-monika-deterministic-risk-math/SKILL.md").read_text(encoding="utf-8")
    engine_01 = Path("packages/monika-skills/01-monika-full-trading-cycle/scripts/monika_quant_engine.py").read_text(
        encoding="utf-8"
    )
    engine_11 = Path(
        "packages/monika-skills/11-monika-deterministic-risk-math/scripts/monika_quant_engine.py"
    ).read_text(encoding="utf-8")

    assert "4.0\\%" in readme
    assert "4.0\\%" in risk_skill
    assert "-15m s/d +30m" not in risk_skill
    assert "if -15.0 <= event_delta_mins <= 15.0:" in engine_01
    assert "if daily_drawdown_pct >= 4.0:" in engine_01
    assert "if daily_drawdown_pct >= 4.0:" in engine_11
