"""
File: analysis/stages/per_asset/specialist_council.py
Institutional 5-Specialist Council for Per-Asset Trade Decisions.
Orchestrates Macro, Technical, News/Sentiment, Risk Arbitrator (with dynamic negative constraints),
and Execution Strategist to reach high-conviction, risk-guarded trading decisions.
"""

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from monika.application.analysis.memory.failure_taxonomy import get_negative_constraints_for_regime
from monika.application.analysis.stages.per_asset.specialist_helpers import (
    _normalize_specialist_bias as _normalize_specialist_bias,
    compute_specialist_consensus_summary as compute_specialist_consensus_summary,
    format_specialist_consensus_summary as format_specialist_consensus_summary,
)

logger = logging.getLogger("TradingAgent.PerAsset.SpecialistCouncil")


class SpecialistRole(str, Enum):
    MACRO = "macro"
    TECHNICAL = "technical"
    NEWS_SENTIMENT = "news_sentiment"
    RISK_ARBITRATOR = "risk_arbitrator"
    EXECUTION_STRATEGIST = "execution_strategist"


class TradeAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


@dataclass
class SpecialistVote:
    role: SpecialistRole
    bias: str  # "BULLISH", "BEARISH", "NEUTRAL"
    confidence: float  # 0.0 to 1.0
    rationale: str
    veto: bool = False
    veto_reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CouncilVerdict:
    symbol: str
    action: TradeAction
    consensus_score: float
    is_approved: bool
    rationale: str
    specialist_votes: Dict[str, SpecialistVote] = field(default_factory=dict)
    negative_constraints_applied: List[str] = field(default_factory=list)
    execution_parameters: Dict[str, Any] = field(default_factory=dict)
    synergy_state: str = "neutral_or_mixed"
    consensus_summary: Dict[str, Any] = field(default_factory=dict)


class SpecialistCouncil:
    """DEPRECATED shim pending Wave 2C removal of non-owned package/test imports.

    Live consensus helpers moved to ``specialist_helpers.py`` (SSOT).
    Non-owned callers still referencing this module:
      - ``src/monika/application/analysis/stages/per_asset/__init__.py``
      - ``src/monika/application/analysis/calculators/confluence_direction_scorer.py``
    """

    ROLE_WEIGHTS = {
        SpecialistRole.MACRO: 0.20,
        SpecialistRole.TECHNICAL: 0.30,
        SpecialistRole.NEWS_SENTIMENT: 0.15,
        SpecialistRole.RISK_ARBITRATOR: 0.25,
        SpecialistRole.EXECUTION_STRATEGIST: 0.10,
    }

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.settings = settings or {}

    def _evaluate_macro(
        self, symbol: str, bundle_data: Dict[str, Any], override: Optional[Dict[str, Any]] = None
    ) -> SpecialistVote:
        if override:
            return SpecialistVote(
                role=SpecialistRole.MACRO,
                bias=override.get("bias", "NEUTRAL").upper(),
                confidence=float(override.get("confidence", 0.5)),
                rationale=override.get("rationale", "Macro evaluation provided via override."),
                metadata=override.get("metadata", {}),
            )
        # Empirical fallback inspection
        macro_score = bundle_data.get("get_macro_bias_score", 0.0)
        if macro_score > 0.3:
            bias = "BULLISH"
            conf = min(1.0, 0.5 + macro_score / 2.0)
        elif macro_score < -0.3:
            bias = "BEARISH"
            conf = min(1.0, 0.5 + abs(macro_score) / 2.0)
        else:
            bias = "NEUTRAL"
            conf = 0.5
        return SpecialistVote(
            role=SpecialistRole.MACRO, bias=bias, confidence=conf, rationale=f"Macro score: {macro_score:.2f}."
        )

    def _evaluate_technical(
        self, symbol: str, bundle_data: Dict[str, Any], override: Optional[Dict[str, Any]] = None
    ) -> SpecialistVote:
        if override:
            return SpecialistVote(
                role=SpecialistRole.TECHNICAL,
                bias=override.get("bias", "NEUTRAL").upper(),
                confidence=float(override.get("confidence", 0.5)),
                rationale=override.get("rationale", "Technical evaluation provided via override."),
                metadata=override.get("metadata", {}),
            )
        # Basic indicators fallback
        regime = bundle_data.get("market_regime", "RANGING").upper()
        bias = "NEUTRAL"
        conf = 0.5
        if "BULLISH" in regime:
            bias = "BULLISH"
            conf = 0.7
        elif "BEARISH" in regime:
            bias = "BEARISH"
            conf = 0.7
        return SpecialistVote(
            role=SpecialistRole.TECHNICAL, bias=bias, confidence=conf, rationale=f"Market regime: {regime}."
        )

    def _evaluate_news_sentiment(
        self, symbol: str, bundle_data: Dict[str, Any], override: Optional[Dict[str, Any]] = None
    ) -> SpecialistVote:
        if override:
            return SpecialistVote(
                role=SpecialistRole.NEWS_SENTIMENT,
                bias=override.get("bias", "NEUTRAL").upper(),
                confidence=float(override.get("confidence", 0.5)),
                rationale=override.get("rationale", "News/Sentiment evaluation provided via override."),
                metadata=override.get("metadata", {}),
            )
        retail_sentiment = bundle_data.get("retail_sentiment", {})
        raw_long = None
        if isinstance(retail_sentiment, dict):
            for k in ("long_pct", "long_percent", "long_percentage"):
                if retail_sentiment.get(k) is not None:
                    raw_long = retail_sentiment.get(k)
                    break
        try:
            long_pct = float(raw_long) if (raw_long is not None and not isinstance(raw_long, bool)) else 50.0
        except TypeError, ValueError:
            long_pct = 50.0

        # Trend momentum check: during explosive impulse (ADX > 32), retail crowding can represent trend continuation
        adx_val = 0.0
        tech_ind = bundle_data.get("get_technical_indicators_H4") or bundle_data.get("get_technical_indicators") or {}
        if isinstance(tech_ind, dict):
            try:
                adx_val = float(tech_ind.get("adx_14", 0.0) or tech_ind.get("adx", 0.0) or 0.0)
            except ValueError, TypeError:
                adx_val = 0.0

        # Contrarian retail sentiment logic with trend exhaustion guard
        if adx_val > 25.0 and 28.0 < long_pct < 72.0:
            bias = "NEUTRAL"
            conf = 0.55
            rationale_str = f"Retail long: {long_pct:.1f}%, but ADX={adx_val:.1f} indicates strong trend impulse (contrarian penalty suspended)."
        elif long_pct >= 72.0:
            bias = "BEARISH"  # Extreme retail long in non-trending -> contrarian short
            conf = 0.65
            rationale_str = f"Retail long: {long_pct:.1f}% (Contrarian bias: BEARISH)."
        elif long_pct <= 28.0:
            bias = "BULLISH"  # Extreme retail short in non-trending -> contrarian long
            conf = 0.65
            rationale_str = f"Retail long: {long_pct:.1f}% (Contrarian bias: BULLISH)."
        else:
            bias = "NEUTRAL"
            conf = 0.5
            rationale_str = f"Retail long: {long_pct:.1f}% (Balanced sentiment)."

        return SpecialistVote(
            role=SpecialistRole.NEWS_SENTIMENT,
            bias=bias,
            confidence=conf,
            rationale=rationale_str,
        )

    def _evaluate_risk_arbitrator(
        self,
        symbol: str,
        regime: str,
        tentative_action: str,
        negative_constraints: List[str],
        bundle_data: Dict[str, Any],
        override: Optional[Dict[str, Any]] = None,
    ) -> SpecialistVote:
        if override:
            return SpecialistVote(
                role=SpecialistRole.RISK_ARBITRATOR,
                bias=override.get("bias", "NEUTRAL").upper(),
                confidence=float(override.get("confidence", 0.5)),
                rationale=override.get("rationale", "Risk Arbitrator evaluation provided via override."),
                veto=override.get("veto", False),
                veto_reason=override.get("veto_reason"),
                metadata=override.get("metadata", {}),
            )

        # Check for news blackout window or adverse risk conditions
        news_event_imminent = bundle_data.get("news_event_imminent", False)
        if news_event_imminent:
            return SpecialistVote(
                role=SpecialistRole.RISK_ARBITRATOR,
                bias="NEUTRAL",
                confidence=0.9,
                rationale="High-impact news event imminent within embargo window.",
                veto=True,
                veto_reason="News embargo window active: entries prohibited.",
            )

        # Invariant checks: minimum R:R >= configured min_rr (Fix 6.3, fail-closed if missing)
        min_rr = float(self.settings.get("trading", {}).get("risk", {}).get("min_rr_ratio", 1.5))
        est_rr = bundle_data.get("estimated_rr")
        if tentative_action != "HOLD":
            if est_rr is None or float(est_rr) < min_rr:
                rr_disp = "missing" if est_rr is None else f"{float(est_rr):.2f}"
                return SpecialistVote(
                    role=SpecialistRole.RISK_ARBITRATOR,
                    bias="NEUTRAL",
                    confidence=0.85,
                    rationale=f"Estimated R:R ratio ({rr_disp}) fails mandatory minimum {min_rr:.1f} (fail-closed).",
                    veto=True,
                    veto_reason=f"Sub-optimal or missing risk-to-reward ratio: {rr_disp} < {min_rr:.1f}",
                )

        return SpecialistVote(
            role=SpecialistRole.RISK_ARBITRATOR,
            bias="NEUTRAL",
            confidence=0.8,
            rationale=f"Risk parameters approved with {len(negative_constraints)} negative constraints applied.",
        )

    def _evaluate_execution_strategist(
        self, symbol: str, action: str, bundle_data: Dict[str, Any], override: Optional[Dict[str, Any]] = None
    ) -> SpecialistVote:
        if override:
            return SpecialistVote(
                role=SpecialistRole.EXECUTION_STRATEGIST,
                bias=override.get("bias", "NEUTRAL").upper(),
                confidence=float(override.get("confidence", 0.5)),
                rationale=override.get("rationale", "Execution Strategist evaluation provided via override."),
                metadata=override.get("metadata", {}),
            )

        # Determine optimal entry order type
        spread = bundle_data.get("spread_pips", 1.2)

        # Default execution params
        exec_params = {"order_type": "LIMIT", "pullback_target_atr": 0.3, "max_slippage_pips": 2.0, "session_ok": True}

        # If spread is wide, enforce limit order
        if spread > 2.5:
            exec_params["order_type"] = "LIMIT"
            exec_params["limit_offset_pips"] = spread * 0.5
            rationale = f"Spread ({spread} pips) elevated; enforcing LIMIT order on pullback."
        else:
            exec_params["order_type"] = "MARKET"
            rationale = f"Spread ({spread} pips) within optimal tolerance; MARKET execution permitted."

        return SpecialistVote(
            role=SpecialistRole.EXECUTION_STRATEGIST,
            bias="NEUTRAL",
            confidence=0.75,
            rationale=rationale,
            metadata=exec_params,
        )

    def evaluate(
        self,
        symbol: str,
        regime: str,
        bundle_data: Dict[str, Any],
        specialist_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> CouncilVerdict:
        """
        Conduct full council deliberation across all 5 specialist domains.
        """
        overrides = specialist_overrides or {}

        # 1. Macro & Technical & News Evaluations
        macro_vote = self._evaluate_macro(symbol, bundle_data, overrides.get("macro"))
        tech_vote = self._evaluate_technical(symbol, bundle_data, overrides.get("technical"))
        news_vote = self._evaluate_news_sentiment(symbol, bundle_data, overrides.get("news_sentiment"))

        # Determine tentative directional bias
        bull_score = 0.0
        bear_score = 0.0

        for vote, role in [
            (macro_vote, SpecialistRole.MACRO),
            (tech_vote, SpecialistRole.TECHNICAL),
            (news_vote, SpecialistRole.NEWS_SENTIMENT),
        ]:
            weight = self.ROLE_WEIGHTS[role]
            if vote.bias == "BULLISH":
                bull_score += weight * vote.confidence
            elif vote.bias == "BEARISH":
                bear_score += weight * vote.confidence

        if bull_score > bear_score and bull_score >= 0.25:
            tentative_action = "BUY"
        elif bear_score > bull_score and bear_score >= 0.25:
            tentative_action = "SELL"
        else:
            tentative_action = "HOLD"

        # 2. Fetch dynamic negative constraints for regime
        negative_constraints = get_negative_constraints_for_regime(symbol=symbol, regime=regime)

        # 3. Risk Arbitrator Deliberation (Has Veto Authority)
        risk_vote = self._evaluate_risk_arbitrator(
            symbol=symbol,
            regime=regime,
            tentative_action=tentative_action,
            negative_constraints=negative_constraints,
            bundle_data=bundle_data,
            override=overrides.get("risk_arbitrator"),
        )

        # 4. Execution Strategist Deliberation
        exec_vote = self._evaluate_execution_strategist(
            symbol=symbol,
            action=tentative_action,
            bundle_data=bundle_data,
            override=overrides.get("execution_strategist"),
        )

        votes = {
            SpecialistRole.MACRO.value: macro_vote,
            SpecialistRole.TECHNICAL.value: tech_vote,
            SpecialistRole.NEWS_SENTIMENT.value: news_vote,
            SpecialistRole.RISK_ARBITRATOR.value: risk_vote,
            SpecialistRole.EXECUTION_STRATEGIST.value: exec_vote,
        }

        consensus_summary = compute_specialist_consensus_summary(
            {
                "technical": tech_vote.bias,
                "macro": macro_vote.bias,
                "sentiment": news_vote.bias,
            },
            dealing_range_pos=bundle_data.get("dealing_range_pos") if isinstance(bundle_data, dict) else None,
        )
        synergy_state = str(consensus_summary.get("synergy_state", "neutral_or_mixed"))
        exec_params_out = dict(exec_vote.metadata)
        exec_params_out["synergy_state"] = synergy_state
        exec_params_out["consensus"] = consensus_summary.get("consensus")

        # Check for Vetoes
        if risk_vote.veto:
            logger.info(f"[SpecialistCouncil] Risk Arbitrator VETO for {symbol}: {risk_vote.veto_reason}")
            return CouncilVerdict(
                symbol=symbol,
                action=TradeAction.HOLD,
                consensus_score=0.0,
                is_approved=False,
                rationale=f"VETO by Risk Arbitrator: {risk_vote.veto_reason} | {consensus_summary['formatted_summary']}",
                specialist_votes=votes,
                negative_constraints_applied=negative_constraints,
                execution_parameters=exec_params_out,
                synergy_state=synergy_state,
                consensus_summary=consensus_summary,
            )

        # Calculate final consensus score
        total_consensus = 0.0
        aligned_weight = 0.0

        target_bias = (
            "BULLISH" if tentative_action == "BUY" else ("BEARISH" if tentative_action == "SELL" else "NEUTRAL")
        )

        for role_name, vote in votes.items():
            role_enum = SpecialistRole(role_name)
            weight = self.ROLE_WEIGHTS[role_enum]
            if vote.bias == target_bias:
                aligned_weight += weight
                total_consensus += weight * vote.confidence
            elif vote.bias == "NEUTRAL":
                aligned_weight += weight * 0.5
                total_consensus += weight * (vote.confidence * 0.75)

        is_approved = tentative_action != "HOLD" and aligned_weight >= 0.50 and total_consensus >= 0.60
        final_action = TradeAction(tentative_action) if is_approved else TradeAction.HOLD

        rationale = (
            f"Council deliberation reached {final_action.value} with consensus score {total_consensus:.2f}. "
            f"Aligned weight: {aligned_weight:.2f}. "
            f"Risk Arbitrator: Approved with {len(negative_constraints)} negative constraints. "
            f"{consensus_summary['formatted_summary']}"
        )

        return CouncilVerdict(
            symbol=symbol,
            action=final_action,
            consensus_score=round(total_consensus, 3),
            is_approved=is_approved,
            rationale=rationale,
            specialist_votes=votes,
            negative_constraints_applied=negative_constraints,
            execution_parameters=exec_params_out,
            synergy_state=synergy_state,
            consensus_summary=consensus_summary,
        )

    @staticmethod
    def summarize_consensus(
        biases: Dict[str, Any],
        dealing_range_pos: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Expose consensus summary dictionary with synergy_state and formatted_summary."""
        return compute_specialist_consensus_summary(biases=biases, dealing_range_pos=dealing_range_pos)
