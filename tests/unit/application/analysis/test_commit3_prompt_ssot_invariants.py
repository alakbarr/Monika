"""Unit tests verifying Commit 3 prompt SSOT invariants, cognitive XML/vision, and mission typed checks."""

from __future__ import annotations

from pathlib import Path

from monika.application.agent.missions.llm_wave_executor import normalize_completed_checks
from monika.application.analysis.council._cognitive_track_prompts import build_audit_prompts
from monika.application.analysis.memory.failure_taxonomy import PREVENTATIVE_RULES, FailureCategory
from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager


def test_canonical_tier0_anchor_uses_ssot_confluence_and_breakeven() -> None:
    anchor = CacheBreakpointManager.CANONICAL_TIER0_ANCHOR
    assert "14.0/20.0" in anchor
    assert "15.0/20.0" in anchor
    assert "+0.05 ATR" in anchor
    assert "7.0/20.0" not in anchor
    assert "9.0/20.0" not in anchor


def test_operator_user_and_risk_skill_match_ssot_drawdown() -> None:
    user_md = Path("skills/operator/USER.md").read_text(encoding="utf-8")
    risk_md = Path("skills/trading/risk-management-principles/SKILL.md").read_text(encoding="utf-8")
    assert "10.0% Weekly Drawdown" in user_md
    assert "15.0% Weekly Drawdown" not in user_md
    assert "4.0%` Daily / `10.0%` Weekly" in risk_md
    assert "15.0%` Weekly" not in risk_md


def test_failure_taxonomy_news_spike_uses_15m_ssot() -> None:
    rule = PREVENTATIVE_RULES[FailureCategory.NEWS_SPIKE]
    assert "15 minutes before or after" in rule
    assert "30 minutes" not in rule


def test_cognitive_audit_prompt_includes_visual_injection_schema() -> None:
    sys_p, usr_p = build_audit_prompts(
        candidate={"symbol": "XAUUSD", "strategy_id": "gold_breakout", "direction": "buy"},
        track="track2_multimodal",
        macro_brief={"macro_regime": "RISK_OFF"},
        telemetry={"atr": 12.5},
        manifest={"panels": 4},
    )
    assert "visual_injection_detected" in sys_p
    assert "<output_schema>" in sys_p
    assert "<untrusted_candidate_payload>" in usr_p


def test_normalize_completed_checks_supports_typed_array_and_legacy_dict() -> None:
    arr = [
        {"check_name": "ruff", "status": "PASSED", "details": "0 errors"},
        {"check_name": "pyright", "status": "PASSED", "details": ""},
        "ignore-non-mapping",
    ]
    assert normalize_completed_checks(arr) == {"ruff": "PASSED: 0 errors", "pyright": "PASSED"}
    assert normalize_completed_checks({"tests": "passed"}) == {"tests": "passed"}
    assert normalize_completed_checks(None) == {}
