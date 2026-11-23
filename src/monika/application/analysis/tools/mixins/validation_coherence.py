# ==============================================================================
# File: application/analysis/tools/mixins/validation_coherence.py
# ==============================================================================

"""
Stage 1 / Stage 2 priced-in cross-validation, macro directional coherence checks,
and SSVP / Context Discrepancy Score (CDS) drift validation helpers.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.mixins.base import logger
from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort


def _get_tool_submission_store() -> ToolSubmissionStorePort:
    from monika.application.analysis.tools.mixins import analysis_validation as _av_mod

    return _av_mod._get_tool_submission_store()


async def _cross_validate_priced_in(
    self,
    symbol: str,
    decision: str,
    rationale: str,
    inp: dict,
    errors: list[str],
    brief_row: Any,
) -> tuple[str, Any]:
    """Cross-validate priced-in score with Stage 1 brief."""
    try:
        if not brief_row:
            brief_row = await _get_tool_submission_store().get_latest_fundamental_brief(tx=self.session)

        if brief_row and brief_row.structured_json:
            import json as _j

            brief_data = _j.loads(brief_row.structured_json)
            brief_priced_in = brief_data.get("priced_in_assessment", {})
            brief_pi_score = brief_priced_in.get("priced_in_score") if brief_priced_in else None
            asset_pi_map = brief_data.get("asset_priced_in_scores", {})
            if isinstance(asset_pi_map, dict) and symbol in asset_pi_map and asset_pi_map[symbol] is not None:
                brief_pi_score = asset_pi_map[symbol]

            submitted_pi = inp.get("priced_in_score")

            if brief_pi_score is not None and submitted_pi is not None:
                priced_in_override = inp.get("priced_in_override_justification")

                # Check: Stage 2 asset score is significantly higher than Stage 1 macro score
                if submitted_pi >= 8 and brief_pi_score <= 4 and decision in ("buy", "sell"):
                    if not (
                        isinstance(priced_in_override, dict)
                        and all(
                            priced_in_override.get(k)
                            for k in ["override_reason", "why_stage1_wrong", "post_event_evidence"]
                        )
                    ):
                        errors.append(
                            f"PRICED-IN CONFLICT (REVERSE): Your asset-specific score={submitted_pi} "
                            f"contradicts Stage 1 macro score={brief_pi_score}. "
                            f"Stage 1 says market not priced in, but you say asset is fully priced in. "
                            f"Provide priced_in_override_justification with all 3 required fields, "
                            f"or align your assessment with macro context."
                        )

                if brief_pi_score >= 8 and submitted_pi <= 4 and decision in ("buy", "sell"):
                    if isinstance(priced_in_override, dict) and all(
                        priced_in_override.get(k)
                        for k in ["override_reason", "why_stage1_wrong", "post_event_evidence"]
                    ):
                        # Override accepted - log for audit trail
                        rationale = (
                            rationale
                            + f"\n\n[SYSTEM: Priced-in override accepted with explicit justification: {_j.dumps(priced_in_override)}]"
                        )
                    else:
                        errors.append(
                            f"PRICED-IN CONFLICT HARD BLOCKED: Stage 1 priced_in_score={brief_pi_score}. To override, you must fill priced_in_override_justification with all 3 required fields. Keyword-based justification in rationale is NOT accepted."
                        )

                # IMP-6 / Fix: Allow gap tolerance of 2 if explicitly justified in rationale
                elif abs(brief_pi_score - submitted_pi) >= 2 and decision in ("buy", "sell"):
                    gap = abs(brief_pi_score - submitted_pi)
                    rat_lower = (rationale or "").lower()
                    has_rationale_justification = any(
                        k in rat_lower
                        for k in [
                            "priced-in gap justification",
                            "priced_in",
                            "priced in",
                            "justification for",
                            "macro divergence",
                            "stage 1",
                            "idiosyncratic",
                            "independent justification",
                            "discount",
                            "premium",
                            "technical",
                            "structure",
                            "order block",
                            "fvg",
                        ]
                    )
                    if gap == 2 and has_rationale_justification:
                        rationale = (
                            rationale
                            + f"\n\n[SYSTEM: Priced-in gap ({gap}) acknowledged and accepted based on rationale context.]"
                        )
                    elif gap >= 3 and isinstance(priced_in_override, dict) and any(priced_in_override.values()):
                        rationale = (
                            rationale
                            + f"\n\n[SYSTEM: Priced-in gap ({gap}) accepted with override: {_j.dumps(priced_in_override)}]"
                        )
                    elif gap >= 2 and not has_rationale_justification:
                        direction_of_conflict = "underestimating" if submitted_pi < brief_pi_score else "overestimating"
                        errors.append(
                            f"PRICED-IN ASSESSMENT CONFLICT: Stage 1 macro assessment={brief_pi_score}/10, "
                            f"your asset-specific assessment={submitted_pi}/10 (gap={gap}). "
                            f"You appear to be {direction_of_conflict} priced-in risk. "
                            f"Either explicitly justify this gap in rationale, or re-evaluate your score. "
                            f"Unresolved 2+ point gaps suggest analysis inconsistency."
                        )

                # IMP-6: Mid-range 5-7 now a THRESHOLD warning (not just a note)
                elif 5 <= submitted_pi <= 7 and decision in ("buy", "sell"):
                    rationale = rationale + (
                        f"\n\n[SYSTEM: Mid-range priced-in score ({submitted_pi}/10) detected. "
                        f"If major event occurs within 12h and result meets expectations, "
                        f"consider immediate re-evaluation for potential counter-trend opportunity.]"
                    )

                # IMP-6: High score (8+) without override should force 'wait'
                if submitted_pi >= 8 and decision in ("buy", "sell") and not priced_in_override:
                    errors.append(
                        f"PRICED-IN HIGH SCORE BLOCK: Asset priced_in_score={submitted_pi}/10 >= 8. "
                        f"Must use priced_in_override_justification to proceed with buy/sell, "
                        f"or set decision to wait."
                    )
    except Exception as e:
        logger.debug(f"Stage 1/2 priced-in cross-validation failed (non-fatal): {e}")

    return rationale, brief_row


async def _cross_validate_directional_coherence(
    self,
    symbol: str,
    decision: str,
    rationale: str,
    inp: dict,
    errors: list[str],
    brief_row: Any,
) -> str:
    """Cross-validate trade directional coherence against Stage 1 macro brief."""
    if decision not in ("buy", "sell"):
        return rationale

    try:
        import json as _json

        from monika.application.protocol.context_coherence import SYMBOL_CURRENCY_MAP
        from monika.domain.market.bias_utils import normalize_bias

        pair_info = SYMBOL_CURRENCY_MAP.get(symbol)

        # Retrieve brief if not already retrieved
        if not brief_row:
            brief_row = await _get_tool_submission_store().get_latest_fundamental_brief(tx=self.session)

        if pair_info and brief_row and brief_row.structured_json:
            _b_data = _json.loads(brief_row.structured_json)
            _currency_bias = _b_data.get("currency_bias", {})
            base_curr = pair_info["base"]
            quote_curr = pair_info["quote"]
            base_bias = normalize_bias(_currency_bias.get(base_curr, "neutral"))
            quote_bias = normalize_bias(_currency_bias.get(quote_curr, "neutral"))

            # 1. Base & Quote Directional Coherence Check (with per_asset_macro_matrix priority)
            contradictions = []
            matrix = _b_data.get("per_asset_macro_matrix", {})
            clean_sym = symbol.upper().replace("/", "")
            asset_ctx = matrix.get(clean_sym) or matrix.get(symbol.upper())
            asset_bias = ""
            asset_conf = 0.5
            if isinstance(asset_ctx, dict):
                asset_bias = normalize_bias(asset_ctx.get("directional_bias", "neutral"))
                try:
                    asset_conf = float(asset_ctx.get("confidence", 0.70))
                except ValueError, TypeError:
                    asset_conf = 0.70

            if asset_bias and asset_bias != "neutral":
                if decision == "buy" and asset_bias == "bearish":
                    contradictions.append(f"{symbol}='{asset_bias}' (matrix)")
                elif decision == "sell" and asset_bias == "bullish":
                    contradictions.append(f"{symbol}='{asset_bias}' (matrix)")
            else:
                if decision == "buy":
                    if base_bias == "bearish":
                        contradictions.append(f"{base_curr}='{base_bias}'")
                    if quote_bias == "bullish":
                        contradictions.append(f"{quote_curr}='{quote_bias}'")
                elif decision == "sell":
                    if base_bias == "bullish":
                        contradictions.append(f"{base_curr}='{base_bias}'")
                    if quote_bias == "bearish":
                        contradictions.append(f"{quote_curr}='{quote_bias}'")

            _reconciliation_keywords = [
                "trust price action",
                "trust brief",
                "trust the brief",
                "trust macro",
                "contradicts brief",
                "despite brief",
                "brief is stale",
                "overriding brief",
                "post-event",
                "brief may be wrong",
                "narrative shift",
                "technical overrides macro",
                "price action contradicts",
                "macro-technical conflict",
                "brief conflict",
                "coherence warning",
                "divergence closed",
                "pre-event positioning",
                "divergence",
                "ssvp",
                "discrepancy",
                "unresolved",
            ]

            if contradictions:
                contra_str = ", ".join(contradictions)
                conf_map = _b_data.get("currency_confidence", {})
                base_conf = float(conf_map.get(base_curr, 0.5)) if isinstance(conf_map, dict) else 0.5
                quote_conf = float(conf_map.get(quote_curr, 0.5)) if isinstance(conf_map, dict) else 0.5
                relevant_conf = max(
                    base_conf if any(base_curr in c for c in contradictions) else 0.0,
                    quote_conf if any(quote_curr in c for c in contradictions) else 0.0,
                    asset_conf if any(symbol in c for c in contradictions) else 0.0,
                )

                spec_adj = inp.get("specialist_adjudication")
                has_valid_adjudication = False
                if isinstance(spec_adj, dict):
                    has_valid_adjudication = (
                        bool(spec_adj.get("conflict_detected"))
                        and spec_adj.get("resolution_path")
                        in ("override_macro", "cancel_setup", "hedged_entry", "scale_out")
                        and len(str(spec_adj.get("resolution_justification") or "").strip()) >= 15
                    )

                if relevant_conf >= 0.55 and not has_valid_adjudication:
                    errors.append(
                        f"CONTRA_MACRO_HARD_REJECT: Decision {decision.upper()} for {symbol} directly "
                        f"opposes Stage 1 macro bias ({contra_str}) with conviction ({relevant_conf:.2f} >= 0.55). "
                        f"Trading against the macro bias is prohibited unless you complete the 'specialist_adjudication' object "
                        f"(conflict_detected=true, resolution_path in ('override_macro', 'cancel_setup', 'hedged_entry', 'scale_out'), "
                        f"and provide structural level invalidation justification >= 15 characters)."
                    )
                else:
                    _rationale_lower = (rationale or "").lower()
                    _has_reconciliation = (
                        any(kw in _rationale_lower for kw in _reconciliation_keywords) or has_valid_adjudication
                    )

                    if not _has_reconciliation:
                        logger.warning(
                            f"[{symbol}] DIRECTIONAL COHERENCE FLAG: "
                            f"{decision.upper()} submitted but Stage 1 brief indicates {contra_str}. "
                            f"No explicit reconciliation found in rationale. Appending coherence flag."
                        )
                        rationale = rationale + (
                            f"\n\n[SYSTEM COHERENCE FLAG: {decision.upper()} submitted "
                            f"despite Stage 1 brief indicating {contra_str}. "
                            f"This creates a macro-technical conflict. "
                            f"Human reviewer: verify that rationale above explicitly "
                            f"addresses WHY technical analysis overrides macro bias.]"
                        )
                        inp["rationale"] = rationale
    except Exception as _dcc_err:
        logger.debug(f"Directional coherence check failed (non-fatal): {_dcc_err}")

    return rationale


async def _validate_ssvp_and_context_drift(
    self,
    symbol: str,
    decision: str,
    rationale: str,
    inp: dict,
    errors: list[str],
) -> tuple[Optional[str], Optional[float]]:
    """Validate Context Discrepancy Score (SSVP/CDS) against system thresholds."""
    if decision not in ("buy", "sell"):
        return None, None

    context_snapshot_id: Optional[str] = None
    context_cds_score: Optional[float] = None
    try:
        import json as _j

        from monika.application.protocol.context_snapshot import compute_context_snapshot_id

        context_snapshot_id, _ = await compute_context_snapshot_id(self.session)
        now_str = clock.now().strftime("%Y%m%d_%H")
        mon_key = f"context_drift_{symbol}_{now_str}"
        mon_val = await _get_tool_submission_store().get_system_config_value(mon_key, tx=self.session)
        if mon_val:
            mon_data = _j.loads(mon_val)
            context_cds_score = mon_data.get("cds_score")
            if context_cds_score is not None:
                cds_block_threshold = (
                    self.settings.get("ssvp", {}).get("cds_thresholds", {}).get("block_buysell", 0.65)
                    if self.settings
                    else 0.65
                )
                cds_warn_threshold = (
                    self.settings.get("ssvp", {}).get("cds_thresholds", {}).get("warning", 0.35)
                    if self.settings
                    else 0.35
                )
                if context_cds_score >= cds_block_threshold:
                    errors.append(
                        f"SSVP BLOCKED: Context Discrepancy Score ({context_cds_score:.2f}) >= {cds_block_threshold:.2f}. "
                        f'You MUST submit a "wait" decision until context drift is resolved.'
                    )
                elif context_cds_score >= cds_warn_threshold:
                    _rationale_lower = (rationale or "").lower()
                    adj_obj = inp.get("specialist_adjudication") or {}
                    adj_text = (
                        str(adj_obj.get("resolution_justification", "")) + " " + str(adj_obj.get("conflict_reason", ""))
                    ).lower()
                    combined_text = _rationale_lower + " " + adj_text
                    _has_substantive_adj = len(adj_text.strip()) >= 30 or (
                        len(_rationale_lower.strip()) >= 120
                        and any(
                            token in _rationale_lower
                            for token in (
                                "price action",
                                "structure",
                                "discount",
                                "premium",
                                "order block",
                                "absorption",
                                "divergence",
                                "fvg",
                                "cvd",
                                "brief",
                                "specialist",
                                "macro",
                                "sentiment",
                                "catalyst",
                                "momentum",
                                "trend",
                                "reversal",
                                "liquidity",
                            )
                        )
                    )
                    _reconciled = _has_substantive_adj or any(
                        kw in combined_text
                        for kw in [
                            "trust price action",
                            "trust brief",
                            "trust the brief",
                            "trust macro",
                            "divergence",
                            "pre-event positioning",
                            "ssvp",
                            "discrepancy",
                            "unresolved",
                            "contradicts brief",
                            "despite brief",
                            "overriding brief",
                            "technical overrides macro",
                            "override_macro",
                            "price action overrides",
                            "macro overrides",
                            "override",
                            "reconcile",
                            "adjudicat",
                        ]
                    )
                    if not _reconciled:
                        errors.append(
                            f"SSVP ADJUDICATION REQUIRED: CDS is {context_cds_score:.2f} (Warning Level >= {cds_warn_threshold:.2f}). "
                            f"You must explicitly acknowledge and adjudicate the conflicting context in your "
                            f'rationale (e.g. "I trust price action because..." or "I trust the brief because...") '
                            f"before submitting {decision.upper()}."
                        )
    except Exception as ssvp_err:
        logger.debug(f"SSVP data retrieval failed (non-fatal): {ssvp_err}")

    return context_snapshot_id, context_cds_score
