"""
Harness Proposer for Monika (Task-Level Recursion - Phase 1: Propose).

Generates structured candidate modifications to the active harness tree
tailored to specific market conditions or regime shifts, strictly respecting
all safety invariants and size limits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from monika.domain.harness.models import HarnessDiff, HarnessViolationError, SurfaceSpec
from monika.application.analysis.recursive_harness.surface import MONIKA_SURFACE, validate_tree_invariants
from monika.application.analysis.recursive_harness.tree import HarnessTree

logger = logging.getLogger("TradingAgent.HarnessProposer")


@dataclass(frozen=True)
class CandidateProposal:
    """A proposed candidate variation of the harness tree."""

    candidate_id: str
    dimension: str  # e.g., "volatility_defense", "regime_adaptation", "entry_precision"
    rationale: str
    tree: HarnessTree
    diff: HarnessDiff


class HarnessProposer:
    """
    Proposes candidate adjustments to mutable harness components
    based on current market regime and historical domain evidence.
    """

    def __init__(self, spec: SurfaceSpec = MONIKA_SURFACE):
        self.spec = spec

    def propose_candidates(
        self,
        base_tree: HarnessTree,
        domain: str,
        regime_context: Mapping[str, Any],
        historical_lessons: str = "",
        k_candidates: int = 2,
    ) -> Sequence[CandidateProposal]:
        """
        Synthesizes k candidate harness trees from the base tree.
        Ensures all proposed trees pass full invariant validation.
        """
        proposals: list[CandidateProposal] = []
        domain_clean = domain.lower().replace("/", "_").replace(" ", "_")

        # Candidate 1: Targeted Domain Skill / Playbook Enhancement
        try:
            cand1_dict = dict(base_tree.to_dict())
            skill_path = f"skills/trading/playbooks/{domain_clean}.md"
            domain_parts = [p.strip() for p in domain.split("__") if p.strip()]
            playbook_sym = domain_parts[0].upper() if domain_parts else "MULTI"
            playbook_regime = domain_parts[1].upper() if len(domain_parts) > 1 else "TRENDING"
            cand1_skill_content = (
                f"---\n"
                f"name: {domain_clean}\n"
                f"description: Empirical playbook for {domain} market regime\n"
                f"symbol: {playbook_sym}\n"
                f"regime: {playbook_regime}\n"
                f"timeframe: H1\n"
                f"min_rr: 2.0\n"
                f"---\n\n"
                f"# Playbook: {domain}\n\n"
                f"## Entry Conditions\n"
                f"1. Applies when market regime is identified as {domain}.\n"
                f"2. Wait for multi-timeframe structural confluence before trade proposal.\n"
                f"3. Confirm liquidity sweep on lower timeframe.\n"
                f"4. Strictly maintain minimum 1:2 Risk-to-Reward ratio.\n\n"
                f"## Invalidation\n"
                f"1. Abort or exit if H1 structural swing breaks against thesis or spread spikes above limit.\n\n"
                f"## Empirical Context\n"
                f"{historical_lessons.strip() or 'No prior recorded failures.'}\n"
            )
            from monika.application.skills.skills_guard import TRADING_SAFETY_OVERRIDE_PATTERNS
            from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

            scan_res = PromptInjectionScanner.scan(cand1_skill_content)
            if getattr(scan_res, "is_threat", False) or getattr(scan_res, "score", 0.0) >= 0.70:
                raise HarnessViolationError("Candidate 1 rejected by PromptInjectionScanner.")
            for pat in TRADING_SAFETY_OVERRIDE_PATTERNS:
                if pat.search(cand1_skill_content):
                    raise HarnessViolationError(f"Candidate 1 rejected by safety override guard: {pat.pattern}")

            cand1_dict[skill_path] = cand1_skill_content
            cand1_tree = HarnessTree.from_dict(cand1_dict, self.spec)
            diff1 = base_tree.diff(cand1_tree)
            proposals.append(
                CandidateProposal(
                    candidate_id="cand_1",
                    dimension="domain_playbook",
                    rationale=f"Synthesize dedicated procedural playbook for {domain}",
                    tree=cand1_tree,
                    diff=diff1,
                )
            )
        except HarnessViolationError as exc:
            logger.warning(f"[HarnessProposer] Candidate 1 rejected by invariants: {exc}")

        # Candidate 2: Analytical Guardrail / Grounding Tightening
        if k_candidates >= 2:
            try:
                cand2_dict = dict(base_tree.to_dict())
                base_guardrails = cand2_dict.get("guardrails.md", "")
                regime_note = (
                    f"\n- Specific Guard for [{domain}]: Demand minimum 2-candle absorption "
                    f"confirmation on M15 before formulating directional bias.\n"
                )
                regime_tag = f"<!-- REGIME_GUARD: {domain} -->"
                regime_note = (
                    f"\n{regime_tag}\n- Specific Guard for [{domain}]: Demand minimum 2-candle absorption "
                    f"confirmation on M15 before formulating directional bias.\n<!-- /REGIME_GUARD: {domain} -->\n"
                )
                if regime_tag in base_guardrails:
                    import re

                    pattern = re.compile(
                        rf"{re.escape(regime_tag)}.*?<!-- /REGIME_GUARD: {re.escape(domain)} -->\n?", re.DOTALL
                    )
                    cand2_dict["guardrails.md"] = pattern.sub(regime_note, base_guardrails)
                else:
                    cand2_dict["guardrails.md"] = base_guardrails.strip() + regime_note
                cand2_tree = HarnessTree.from_dict(cand2_dict, self.spec)
                diff2 = base_tree.diff(cand2_tree)
                proposals.append(
                    CandidateProposal(
                        candidate_id="cand_2",
                        dimension="guardrail_tightening",
                        rationale=f"Add M15 absorption confirmation guardrail for {domain}",
                        tree=cand2_tree,
                        diff=diff2,
                    )
                )
            except HarnessViolationError as exc:
                logger.warning(f"[HarnessProposer] Candidate 2 rejected by invariants: {exc}")

        return proposals
