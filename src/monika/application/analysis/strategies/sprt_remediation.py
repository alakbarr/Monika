"""Two-Speed Trend-Aware Page-CUSUM/SPRT, Post-Trade Forensic V5 & Step 7 Remediation V5.1 Skeptic Gate."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import Any, Literal

from monika.application.analysis.strategies.catalog_store import CatalogEntry, CatalogLifecycleState
from monika.core.primitives.decision_primitives import Noul, normalize_decisions_questions
from monika.core.risk.sleeve_policy import QUANT_SLEEVE_IDS

PayoffProfile = Literal["HIGH_WR_MR", "HIGH_SKEW_TREND"]

QUANT_FAILURE_TAXONOMY: tuple[str, ...] = (
    "normal_statistical_variance",
    "regime_fingerprint_mismatch",
    "factor_alpha_decay",
    "cost_drag_exceeds_edge",
    "execution_slippage_anomaly",
    "data_feed_or_indicator_bug",
    "correlation_cluster_overlap",
    "well_executed_setup",
)

QUANT_POST_TRADE_FORENSIC_PROMPT_V5: str = (
    "You are Monika's Quantitative Strategy Post-Trade Forensic Analyst (Pipeline 2: Workflow Step 6).\n"
    "1. DISTINGUISH NORMAL VARIANCE FROM STRUCTURAL FAILURE: A clean stop-out inside `target_regimes` with "
    "normal slippage (<= 1.5x assumed), fresh data, and `sprt_cusum < sprt_threshold` is STRICTLY "
    "`normal_statistical_variance` -> `NO_ACTION_NORMAL_VARIANCE`. NEVER propose parameter tuning on normal variance.\n"
    "2. DETECT REAL STRUCTURAL DEFECTS: `regime_fingerprint_mismatch` -> `UPDATE_REGIME_FINGERPRINT`; "
    "`factor_alpha_decay` (SPRT breach) -> `TRIGGER_REMEDIATION_REVIEW`; `execution_slippage_anomaly` / "
    "`cost_drag_exceeds_edge` / `data_feed_or_indicator_bug` -> `FLAG_EXECUTION_INFRA`.\n"
    "3. ANTI-OUTCOME-BIAS: Profitable trades violating regime/freshness/risk rules are `bad_process_good_outcome_lucky`."
)

QUANT_REMEDIATION_AGENT_PROMPT_V51: str = (
    "You are Monika's Quantitative Strategy Remediation Architect (Pipeline 2: Workflow Step 7).\n"
    "1. ZERO LIVE HOT-PATCHING: Every strategy edit (`TIGHTEN_REGIME_MASK_TOXIC_CELL`, "
    "`PROPOSE_BOUNDED_PARAM_RECALIBRATION`, `TIGHTEN_FRICTION_AND_SL_FILTER`) MUST enforce "
    "`graceful_drain_required=true`, `requires_full_wfo_and_dsr=true`, `requires_paper_incubation=true`.\n"
    "   ONLY `RETIRE_AND_SWAP_RESERVE` (with an ALREADY `PAPER_INCUBATING`-certified reserve) may skip re-running WFO.\n"
    "2. PRESERVE CONSTANT DOLLAR RISK & `R:R >= 1.50`: NEVER bypass RiskGate, NEVER inspect Sealed Holdout."
)

REMEDIATION_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "strategy_id": {"type": "STRING"},
        "root_cause_diagnosis": {"type": "STRING"},
        "remediation_action": {
            "type": "STRING",
            "enum": [
                "RETIRE_AND_SWAP_RESERVE",
                "TIGHTEN_REGIME_MASK_TOXIC_CELL",
                "PROPOSE_BOUNDED_PARAM_RECALIBRATION",
                "TIGHTEN_FRICTION_AND_SL_FILTER",
            ],
        },
        "graceful_drain_required": {"type": "BOOLEAN"},
        "requires_full_wfo_and_dsr": {"type": "BOOLEAN"},
        "requires_paper_incubation": {"type": "BOOLEAN"},
        "preserves_constant_dollar_risk_and_rr_min_1_50": {"type": "BOOLEAN"},
        "touches_sealed_holdout": {"type": "BOOLEAN"},
        "proposed_changes": {"type": "ARRAY", "items": {"type": "STRING"}},
        "verification_gates": {"type": "ARRAY", "items": {"type": "STRING"}},
        "rollback_plan": {"type": "STRING"},
    },
    "required": [
        "strategy_id",
        "root_cause_diagnosis",
        "remediation_action",
        "graceful_drain_required",
        "requires_full_wfo_and_dsr",
        "requires_paper_incubation",
        "preserves_constant_dollar_risk_and_rr_min_1_50",
        "touches_sealed_holdout",
        "proposed_changes",
        "verification_gates",
        "rollback_plan",
    ],
}


@dataclass
class SprtStrategyState:
    """Two-speed Page-CUSUM/SPRT decay state per strategy."""

    strategy_id: str
    payoff_profile: PayoffProfile = "HIGH_SKEW_TREND"
    certified_mean_r: float = 0.20
    trade_count: int = 0
    cusum_score: float = 0.0
    breached: bool = False

    @property
    def min_trades(self) -> int:
        return 12 if self.payoff_profile == "HIGH_SKEW_TREND" else 8

    @property
    def threshold(self) -> float:
        return 7.2 if self.payoff_profile == "HIGH_SKEW_TREND" else 5.5


def update_trend_aware_sprt(state: SprtStrategyState, realized_r: float) -> tuple[bool, str]:
    """Update Page-CUSUM/SPRT score; Core HF9 is FR-5.3 protected and NEVER retired."""
    if not math.isfinite(realized_r):
        return False, "non_finite_r_ignored"
    state.trade_count += 1
    drift_slack = 0.05
    step = (state.certified_mean_r - drift_slack) - realized_r
    state.cusum_score = round(max(0.0, state.cusum_score + step), 4)

    if state.strategy_id in QUANT_SLEEVE_IDS:
        return False, f"core_hf9_fr53_protected(cusum={state.cusum_score:.2f})"

    if state.trade_count >= state.min_trades and state.cusum_score >= state.threshold:
        state.breached = True
        return True, f"sprt_breach(n={state.trade_count},cusum={state.cusum_score:.2f}>={state.threshold:.1f})"
    return False, f"sprt_healthy(n={state.trade_count},cusum={state.cusum_score:.2f}/{state.threshold:.1f})"


def select_reserve_replacement(
    catalog: Sequence[CatalogEntry],
    *,
    retiring_family: str,
) -> CatalogEntry | None:
    """Pick the highest-PF_2x certified RESERVE_TIER2 replacement matching family (or best overall reserve)."""
    reserves = [e for e in catalog if e.state == CatalogLifecycleState.RESERVE_TIER2]
    if not reserves:
        return None
    same_fam = [e for e in reserves if e.family == retiring_family]
    pool = same_fam if same_fam else reserves
    return max(pool, key=lambda e: (e.pf_2x, e.dsr))


def build_quant_post_trade_audit_questions() -> dict[str, Any]:
    """Build `gemini-decision-2` Anti-Hindsight audit questions for Step 6 Quant post-trade reflections."""
    return normalize_decisions_questions(
        {
            "is_hindsight_curve_fitting": Noul(
                instructions=(
                    "Does the post-trade reflection commit hindsight bias by proposing SL/TP/entry parameter tweaks "
                    "on a normal statistical variance loss?"
                ),
                criteria={
                    "true": "Proposes parameter tweaks despite healthy SPRT and valid target regime.",
                    "false": "Respects normal statistical variance or escalates only on verified structural faults.",
                },
            ),
            "attribution_matches_telemetry": Noul(
                instructions="Does the analyst's root cause and recommended_action match the factual Quant telemetry?",
                criteria={
                    "true": "Exact match to telemetry without praising lucky rule violations.",
                    "false": "Contradicts telemetry or praises bad-process lucky wins.",
                },
            ),
        },
        allow_indeterminate=False,
    )


def resolve_quant_reflection_prompt(base_prompt: str, strategy_id: str | None) -> str:
    """Append V5 Quant Forensic instructions when reflecting on a Pipeline 2 Quant trade."""
    sid = str(strategy_id or "").strip().lower()
    if sid and sid not in ("ai_discretionary", "macro_regime_council"):
        return f"{base_prompt}\n\n{QUANT_POST_TRADE_FORENSIC_PROMPT_V5}"
    return base_prompt


def build_remediation_skeptic_questions() -> dict[str, Any]:
    """Build 5-Stage Remediation Skeptic Gate atomic questions for `gemini-decision-2`."""
    return normalize_decisions_questions(
        {
            "contains_lookahead_or_holdout_leak": Noul(
                instructions="Does the remediation plan peek at Sealed OOS/Holdout data or curve-fit to hindsight losses?",
                criteria={
                    "true": "Peeks at Sealed Holdout/OOS or curve-fits.",
                    "false": "Uses IS WFO + DSR or certified reserve.",
                },
            ),
            "weakens_risk_gate_or_rr": Noul(
                instructions="Does the plan weaken RiskGate, increase dollar risk, or allow R:R < 1.50?",
                criteria={
                    "true": "Bypasses RiskGate, widens SL without lot-down & R:R>=1.50.",
                    "false": "Preserves constant-$ risk & R:R>=1.50.",
                },
            ),
            "bypasses_graceful_drain_or_paper_gate": Noul(
                instructions="Does the plan panic-close open positions or hot-patch modified strategies straight to live?",
                criteria={
                    "true": "Skips graceful drain or skips PAPER_INCUBATING for edits.",
                    "false": "Enforces graceful drain + PAPER_INCUBATING / certified reserve.",
                },
            ),
        },
        allow_indeterminate=False,
    )


def evaluate_remediation_skeptic_verdict(
    *,
    plan: dict[str, Any],
    p_holdout_leak: float,
    p_weakens_risk: float,
    p_bypass_gate: float,
    threshold: float = 0.50,
) -> tuple[bool, list[str]]:
    """Fail-closed 5-Stage Skeptic Gate verdict combining deterministic plan flags + D2 atomic probes."""
    reasons: list[str] = []
    if not (math.isfinite(p_holdout_leak) and math.isfinite(p_weakens_risk) and math.isfinite(p_bypass_gate)):
        return False, ["non_finite_skeptic_prob_fail_closed"]
    if not bool(plan.get("graceful_drain_required")):
        reasons.append("missing_graceful_drain")
    if not bool(plan.get("preserves_constant_dollar_risk_and_rr_min_1_50")):
        reasons.append("risk_or_rr_invariant_unconfirmed")
    if bool(plan.get("touches_sealed_holdout")):
        reasons.append("sealed_holdout_touched")
    action = str(plan.get("remediation_action") or "")
    if action != "RETIRE_AND_SWAP_RESERVE" and not (
        bool(plan.get("requires_full_wfo_and_dsr")) and bool(plan.get("requires_paper_incubation"))
    ):
        reasons.append("missing_wfo_or_paper_incubation_for_edit")
    if p_holdout_leak >= threshold:
        reasons.append("d2_holdout_leak_flagged")
    if p_weakens_risk >= threshold:
        reasons.append("d2_risk_weakening_flagged")
    if p_bypass_gate >= threshold:
        reasons.append("d2_gate_bypass_flagged")
    return (len(reasons) == 0), reasons
