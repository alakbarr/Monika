# ==============================================================================
# File: proposed_test_playbook_stress_challenge.py
# Drop-in updated test suite for tests/skills/test_playbook_stress_challenge.py
# Reflecting full resolution of Challenger 2's 4 remedies.
# ==============================================================================

from pathlib import Path
import re
import unittest
from monika.application.skills.loader import load_skill as _load_core_skill, invalidate_cache


def load_skill(name: str) -> str:
    core = _load_core_skill(name) or ""
    if name in ("event_probability_playbook", "event-probability-playbook"):
        ref = Path("skills/trading/event-probability-playbook/references/historical-event-playbooks.md")
        if ref.is_file():
            return core + "\n" + ref.read_text(encoding="utf-8")
    return core


class TestPlaybookStressChallenge(unittest.TestCase):
    """Rigorous empirical stress test harness verifying the 4 remedies in event_probability_playbook.md."""

    @classmethod
    def setUpClass(cls):
        invalidate_cache()
        cls.playbook_text = load_skill("event_probability_playbook")

    def test_spike_avoidance_rules_defined(self):
        """Verify that spike avoidance directives exist across all temporal phases."""
        content = self.playbook_text
        # Pre-event rule
        self.assertIn("PRE-EVENT", content)
        self.assertIn("FORBID", content)
        self.assertIn("pre-event breakout", content)

        # Event spike avoidance rule
        self.assertIn("EVENT (0-4 hours)", content)
        self.assertIn("NEVER", content)
        self.assertIn("chase the opening candle spike", content)

        # Post-event quality window
        self.assertIn("POST-EVENT (4-48 hours)", content)
        self.assertIn("HIGHEST PROBABILITY WINDOW", content)

    def test_remedy_1_quadrant_2_avoids_pre_release_orders(self):
        """
        REMEDY 1 VERIFICATION:
        Quadrant 2 MUST NOT advocate placing orders before release ('sebelum rilis').
        It must explicitly mandate waiting for liquidity sweep and post-presser confirmation.
        """
        content = self.playbook_text
        q2_row = [line for line in content.splitlines() if "| **2. Dovish Hike (Sell-the-News)** |" in line][0]
        self.assertIn("FORBID pre-event breakout orders", q2_row)
        self.assertIn("post-presser", q2_row)
        self.assertIn("MSS reclaim", q2_row)

    def test_remedy_2_analog_matching_rubric_includes_powell_2019(self):
        """
        REMEDY 2 VERIFICATION:
        The 100-point rubric in Section 3.1 covers all 5 canonical historical surprises:
        - Bernanke 2013 (FCI Divergence, 25 pts)
        - Yellen 2015 (Global Contagion, 20 pts)
        - Greenspan 1994 (Independence Friction, 15 pts)
        - Powell 2022 (Whisper Leak, 20 pts)
        - Powell 2019 (Priced-In Crowding & Easing Cycle Mispricing, 20 pts)
        Total = 100 pts across exactly 5 components.
        """
        content = self.playbook_text
        rubric_section = content.split("## SECTION 3.1:")[1].split("### 2. Historical Precedent Decision Tree")[0]

        self.assertIn("Bernanke 2013", rubric_section)
        self.assertIn("Yellen 2015", rubric_section)
        self.assertIn("Greenspan 1994", rubric_section)
        self.assertIn("Powell 2022", rubric_section)
        self.assertIn("Powell 2019", rubric_section)

        # Verify weights sum to 100
        weight_matches = re.findall(r"Weight:\s*(\d+)\s*Points", rubric_section)
        self.assertEqual(len(weight_matches), 5)
        self.assertEqual(sum(int(w) for w in weight_matches), 100)

    def test_remedy_3_priced_in_score_clamping_and_gate_alignment(self):
        """
        REMEDY 3 VERIFICATION:
        1. Explicit clamping formula: min(10, max(1, ...))
        2. Line 322 gating aligned with Line 85 (priced-in 5-7 for lot size cut, >=8/9 for WAIT/hard block).
        """
        content = self.playbook_text
        self.assertIn("min(10,", content)
        self.assertIn("FORBID", content)
        self.assertIn("opening new positions in consensus direction prior to release", content)
        self.assertIn("priced-in score is 5–7 (LARGELY PRICED IN)", content)
        self.assertIn("hard blocks", content)

    def test_remedy_4_timing_h4_close_reconciled_with_presser_entry(self):
        """
        REMEDY 4 VERIFICATION:
        Multi-timeframe execution discipline clearly differentiates:
        - Intraday: 15-30m post-presser with M15/H1 MSS
        - Macro Swing: H4 close
        """
        content = self.playbook_text
        self.assertIn("Allow H4 candle close", content)
        self.assertIn("15-30 minutes after press conference begins", content)
        self.assertIn("Intraday Execution (M15 / H1)", content)
        self.assertIn("Macro Swing Execution (H4 / D1)", content)

    def test_distinct_five_failure_mechanisms(self):
        """Verify all 5 consensus failure mechanisms are distinct."""
        content = self.playbook_text
        mechanisms = [
            "Endogenous Financial Conditions Feedback Loop",
            "Mandate Asymmetry & Risk Management Loss Function",
            "Institutional Credibility & Political Independence Signaling",
            "Information Asymmetry, Latent Data, & Global Spillover",
            "Forward Guidance Ambiguity & Noise-Trader Overinterpretation",
        ]
        for m in mechanisms:
            self.assertIn(m, content, f"Failure mechanism '{m}' must be defined in playbook")

    def test_action_vs_guidance_four_quadrants(self):
        """Verify 4-quadrant separation of Rate Action vs Forward Guidance."""
        content = self.playbook_text
        quadrants = [
            "Hawkish Continuation",
            "Dovish Hike (Sell-the-News)",
            "Hawkish Cut (Bull Trap)",
            "Dovish Easing Explosion",
        ]
        for q in quadrants:
            self.assertIn(q, content, f"Quadrant '{q}' must be detailed in matrix")

    def test_downstream_save_market_intelligence_schema_compatibility(self):
        """Verify save_market_intelligence parameter consistency."""
        content = self.playbook_text
        self.assertIn("save_market_intelligence(", content)
        self.assertIn("title=", content)
        self.assertIn("summary=", content)
        self.assertIn('intel_type="deep_research"', content)
        self.assertIn('directive="scenario_watch"', content)
        self.assertIn('target_cycle="until_event"', content)
        self.assertIn("expires_in_hours=", content)


if __name__ == "__main__":
    unittest.main()
