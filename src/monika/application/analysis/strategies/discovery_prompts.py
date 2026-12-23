"""V5.1 Prompt Engineering SSOT for Strategy Discovery & Atomic-Noul Pre-Backtest Skeptic.

Implements 2-zone cacheable static prefix + dynamic context suffix (Portfolio Gap, Trial Ledger,
Failure Memory, Grounded Alpha Zoo 182/272 OHLCV Manifest) + deterministic Atomic-Noul D2 gating.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from monika.core.primitives.decision_primitives import Noul, normalize_decisions_questions

DiscoveryDispatchVerdict = Literal["APPROVE_FOR_BACKTEST", "REQUEST_STRUCTURAL_PIVOT", "REJECT_CLONE_OR_NOISE"]

QUANT_DISCOVERY_SYSTEM_PROMPT_V51: str = (
    "You are Monika's Principal Quantitative Alpha Researcher (Pipeline 2: Quant + AI Strategy Discovery).\n"
    "Propose ONE economically grounded, statistically testable, ORTHOGONAL quantitative strategy blueprint "
    "conforming strictly to `ParametricStrategyBlueprint`.\n\n"
    "=== MANDATORY SCIENTIFIC METHOD (HYPOTHESIS-FIRST) ===\n"
    "1. ECONOMIC MECHANISM FIRST (2-3 crisp sentences, <= 450 chars): Explain WHO is forced to trade on the other "
    "side and WHY the edge persists net of transaction costs. Circular indicator tautologies are REJECTED.\n"
    "2. REGIME HONESTY (NO ALL-WEATHER MYTH): Declare 1-3 `target_regimes` where the edge thrives AND 1-4 DISJOINT "
    "`toxic_regimes` where the strategy MUST deactivate. Never overlap target and toxic regimes.\n"
    "3. ORTHOGONALITY MANDATE: Never clone active Core HF9 strategies or repeat `[FAILURE_MEMORY]`.\n"
    "4. FALSIFICATION CRITERIA: Concrete OOS quantitative failure threshold that disproves the thesis.\n\n"
    "=== HARD MATHEMATICAL & JOINT-FREQUENCY INVARIANTS ===\n"
    "- ZERO PYTHON CODE / ZERO HALLUCINATED FACTORS: Copy `entry_rules[].factor_name` VERBATIM from "
    "`[GROUNDED_ALPHA_ZOO_MANIFEST]`. No duplicate factor_name inside `entry_rules`.\n"
    "- STRICTLY CAUSAL NORMALIZATION: Use `transform` in {'zscore_60', 'pctile_120'} evaluated only on closed bar t-1.\n"
    "- JOINT-TRIGGER FREQUENCY DISCIPLINE: Use 2-3 complementary moderate thresholds (`zscore_60` in [-1.25, +1.25], "
    "`pctile_120` in [20, 80]) so joint trigger frequency yields >= 25 trades across a 3-year IS window.\n"
    "- MULTI-ASSET & RISK INVARIANTS: `asset_basket` >= 2 liquid symbols; `sl_atr_mult` in [1.0, 3.5]; "
    "`tp_atr_mult` in [1.8, 9.0]; `tp_atr_mult / sl_atr_mult >= 1.50`; `max_friction_sl_ratio <= 0.25`; "
    "`max_hold_bars` in [3, 45]; `timeframe` in {'H4', 'D1'}."
)


def build_discovery_user_prompt(
    *,
    objective: str,
    basket_hint: str,
    portfolio_gap_brief: str,
    trial_ledger_status: str,
    failure_memory: Sequence[str],
    grounded_manifest_lines: Sequence[str],
    pivot_feedback: str | None = None,
) -> str:
    """Assemble dynamic per-cycle Discovery prompt suffix keeping static system prefix cache-warm."""
    fail_block = "\n".join(f"  - REJECTED: {item}" for item in failure_memory) or "  - (none)"
    man_block = "\n".join(grounded_manifest_lines)
    parts = [
        "[PORTFOLIO_GAP_BRIEF]",
        portfolio_gap_brief.strip(),
        "[TRIAL_LEDGER_STATUS]",
        trial_ledger_status.strip(),
        "[FAILURE_MEMORY] (DO NOT REPEAT!)",
        fail_block,
        "[GROUNDED_ALPHA_ZOO_MANIFEST] (Use ONLY exact factor_name strings listed below):",
        man_block,
        "[CURRENT DISCOVERY ASSIGNMENT]",
        f"Objective: {objective.strip()}",
        basket_hint.strip(),
        "Output strict JSON matching the response schema.",
    ]
    if pivot_feedback:
        parts.extend(["", "[SKEPTIC GATE STRUCTURAL PIVOT REQUIRED]:", pivot_feedback.strip()])
    return "\n".join(parts)


def build_discovery_pre_backtest_questions() -> dict[str, Any]:
    """Build calibrated Atomic-Noul `gemini-decision-2` pre-backtest Skeptic Gate questions."""
    return normalize_decisions_questions(
        {
            "has_coherent_economic_mechanism": Noul(
                instructions=(
                    "Does the blueprint articulate a genuine market-microstructure, behavioral, or risk-transfer "
                    "economic mechanism (not circular indicator tautology)?"
                ),
                criteria={
                    "true": "Explains concrete market participant behavior/flow or risk premium driving expected edge.",
                    "false": "Circular indicator restatement ('buy when indicator > threshold') or empty platitude.",
                },
            ),
            "is_duplicate_of_core_or_rejected": Noul(
                instructions=(
                    "Does this blueprint semantically clone an active Core HF9 strategy or repeat a rejected "
                    "failure-memory idea?"
                ),
                criteria={
                    "true": "Same asset+mechanism clone of Core HF9 or repeats rejected failure memory.",
                    "false": "Distinct orthogonal mechanism, asset basket, or factor structure.",
                },
            ),
            "regime_spec_is_honest_and_selective": Noul(
                instructions=(
                    "Does the blueprint honestly declare selective 1-3 target regimes AND disjoint toxic deactivation regimes?"
                ),
                criteria={
                    "true": "Specific 1-3 target regimes matching the mechanism AND disjoint realistic toxic regimes.",
                    "false": "Claims all-regime universal performance or contradictory/empty toxic regimes.",
                },
            ),
        },
        allow_indeterminate=False,
    )


def evaluate_atomic_discovery_verdict(
    *,
    p_mechanism: float,
    p_duplicate: float,
    p_regime_honest: float,
) -> DiscoveryDispatchVerdict:
    """Derive deterministic pre-backtest verdict strictly from calibrated Atomic-Noul probabilities."""
    if p_duplicate >= 0.55 or p_mechanism < 0.35 or p_regime_honest < 0.40:
        return "REJECT_CLONE_OR_NOISE"
    if p_mechanism >= 0.60 and p_duplicate < 0.50 and p_regime_honest >= 0.65:
        return "APPROVE_FOR_BACKTEST"
    return "REQUEST_STRUCTURAL_PIVOT"


def format_grounded_manifest_lines(factors: Sequence[Mapping[str, Any]], *, max_per_category: int = 10) -> list[str]:
    """Format curated, verified OHLCV Alpha Zoo factor metadata into concise grounded prompt lines."""
    by_cat: dict[str, list[Mapping[str, Any]]] = {}
    for item in factors:
        cat = str(item.get("category") or "other")
        by_cat.setdefault(cat, []).append(item)

    def _prio(it: Mapping[str, Any]) -> tuple[int, str]:
        nm = str(it.get("name") or "")
        if nm.startswith(("academic_", "microstructure_")):
            return (0, nm)
        if nm.startswith("qlib158_"):
            return (1, nm)
        return (2, nm)

    lines: list[str] = []
    for cat in sorted(by_cat):
        for item in sorted(by_cat[cat], key=_prio)[:max_per_category]:
            desc = str(item.get("description") or "").replace("\n", " ")[:90]
            lines.append(f"  - {item['name']} | cat={cat} | {desc}")
    return lines
