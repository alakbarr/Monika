# ==============================================================================
# File: application/analysis/tools/mixins/analysis_validation.py
# ==============================================================================

"""
Asset Analysis Structural & Risk Validation Mixin for ToolExecutor.
Encapsulates SMC proximity validation, TP structural targets, dynamic ATR fallbacks,
and error classification.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.mixins.base import _ToolExecutorBase, logger
from monika.application.analysis.tools.mixins.validation_coherence import (
    _cross_validate_directional_coherence as _coherence_cross_validate_directional_coherence,
    _cross_validate_priced_in as _coherence_cross_validate_priced_in,
    _validate_ssvp_and_context_drift as _coherence_validate_ssvp_and_context_drift,
)
from monika.application.analysis.tools.mixins.validation_structural import (
    _classify_validation_errors as _structural_classify_validation_errors,
    _format_smc_data as _structural_format_smc_data,
    _get_dynamic_atr_fallback as _structural_get_dynamic_atr_fallback,
    _get_precomputed_data as _structural_get_precomputed_data,
    _validate_manual_order_structural as _structural_validate_manual_order_structural,
    _validate_smc_entry_proximity as _structural_validate_smc_entry_proximity,
    _validate_tp_structural_target as _structural_validate_tp_structural_target,
)
from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort


def _get_tool_submission_store() -> ToolSubmissionStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_submission_store", ToolSubmissionStorePort)


class AssetAnalysisValidationComponent(_ToolExecutorBase):
    """Mixin providing structural and proximity validation for AssetAnalysis."""

    def _format_smc_data(self, zones_data: dict, current_price: Optional[float] = None) -> dict:
        """Helper to trim SMC data to save tokens, prioritized by proximity to current price."""
        return _structural_format_smc_data(self, zones_data, current_price=current_price)

    async def _get_precomputed_data(self, key: str) -> dict:
        return await _structural_get_precomputed_data(self, key)

    _get_gemini_precomputed = _get_precomputed_data

    async def _validate_smc_entry_proximity(
        self,
        symbol: str,
        entry_price: float,
        direction: str,
        stop_loss: float,
        atr: float,
        confluence_factors: Optional[list[str]] = None,
    ) -> list[str]:
        return await _structural_validate_smc_entry_proximity(
            self,
            symbol=symbol,
            entry_price=entry_price,
            direction=direction,
            stop_loss=stop_loss,
            atr=atr,
            confluence_factors=confluence_factors,
        )

    async def _validate_tp_structural_target(
        self,
        symbol: str,
        direction: str,
        tp_price: Optional[float],
        atr: Optional[float],
        adr_ctx: Optional[dict] = None,
    ) -> list[str]:
        return await _structural_validate_tp_structural_target(
            self,
            symbol=symbol,
            direction=direction,
            tp_price=tp_price,
            atr=atr,
            adr_ctx=adr_ctx,
        )

    async def _get_dynamic_atr_fallback(self, symbol: str) -> Optional[float]:
        return await _structural_get_dynamic_atr_fallback(self, symbol)

    @staticmethod
    def _classify_validation_errors(errs: list[str]) -> str:
        """Classify submit_asset_analysis validation errors into GATE, GATE_FIXABLE, STRUCTURAL, THRESHOLD, or FATAL."""
        return _structural_classify_validation_errors(errs)

    async def _validate_manual_order_structural(
        self,
        symbol: str,
        direction: str,
        entry_price: Optional[float],
        stop_loss: Optional[float],
        take_profit: Optional[float],
    ) -> list[str]:
        return await _structural_validate_manual_order_structural(
            self,
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
        )

    async def _cross_validate_priced_in(
        self,
        symbol: str,
        decision: str,
        rationale: str,
        inp: dict,
        errors: list[str],
        brief_row: Any,
    ) -> tuple[str, Any]:
        return await _coherence_cross_validate_priced_in(
            self,
            symbol=symbol,
            decision=decision,
            rationale=rationale,
            inp=inp,
            errors=errors,
            brief_row=brief_row,
        )

    async def _cross_validate_directional_coherence(
        self,
        symbol: str,
        decision: str,
        rationale: str,
        inp: dict,
        errors: list[str],
        brief_row: Any,
    ) -> str:
        return await _coherence_cross_validate_directional_coherence(
            self,
            symbol=symbol,
            decision=decision,
            rationale=rationale,
            inp=inp,
            errors=errors,
            brief_row=brief_row,
        )

    async def _validate_ssvp_and_context_drift(
        self,
        symbol: str,
        decision: str,
        rationale: str,
        inp: dict,
        errors: list[str],
    ) -> tuple[Optional[str], Optional[float]]:
        return await _coherence_validate_ssvp_and_context_drift(
            self,
            symbol=symbol,
            decision=decision,
            rationale=rationale,
            inp=inp,
            errors=errors,
        )

    async def _resolve_adopted_bracket(self, inp: dict) -> bool:
        """Resolves adopted_bracket from pre-computed or dynamic bracket options."""
        adopted = inp.get("adopted_bracket")
        if not adopted and isinstance(inp.get("entry_condition"), dict):
            adopted = inp["entry_condition"].get("adopted_bracket")
        if not adopted:
            return False

        adopted_norm = str(adopted).strip().upper()
        inp["adopted_bracket"] = adopted_norm

        from monika.application.analysis.calculators.invariant_calculator import resolve_bracket_choice

        sym_lookup = str(inp.get("symbol") or getattr(self, "symbol", "") or "")
        inst_dict = getattr(self, "__dict__", {})
        bracket_opts = inst_dict.get("bracket_options")
        if not bracket_opts and sym_lookup:
            from monika.application.analysis.stages.per_asset.evaluation_context import (
                get_active_evaluation_context,
            )

            active_ctx = get_active_evaluation_context(sym_lookup)
            if active_ctx is not None and active_ctx.bracket_options:
                bracket_opts = active_ctx.bracket_options
        if not bracket_opts:
            bracket_opts = getattr(self, "bracket_options", None)
        if not bracket_opts:
            sess_state = getattr(self, "_session_state", None)
            if isinstance(sess_state, dict):
                bracket_opts = sess_state.get("bracket_options") or sess_state.get("brackets")
        resolved = resolve_bracket_choice(adopted_norm, bracket_opts)
        if not resolved and isinstance(bracket_opts, dict):
            cand = bracket_opts.get(adopted_norm) or bracket_opts.get(adopted_norm.lower())
            if isinstance(cand, dict):
                resolved = cand
        if not resolved and inp.get("symbol"):
            try:
                from monika.application.analysis.calculators.invariant_calculator import (
                    generate_concrete_bracket_options,
                )

                sym_c = str(inp.get("symbol") or "")
                store = _get_tool_submission_store()
                last_px_val = await store.get_latest_price_close(
                    symbol=sym_c, timeframe="M15", as_of=clock.now(), tx=self.session
                )
                atr_val_json = await store.get_latest_indicator_value_json(
                    symbol=sym_c, timeframe="H4", indicator_name="ATR_14", as_of=clock.now(), tx=self.session
                )
                atr_raw_val = None
                if atr_val_json:
                    import json as _jb_json

                    try:
                        parsed_atr = _jb_json.loads(atr_val_json)
                        if isinstance(parsed_atr, dict):
                            atr_raw_val = parsed_atr.get("atr", parsed_atr.get("value"))
                        elif isinstance(parsed_atr, (int, float)):
                            atr_raw_val = parsed_atr
                    except Exception as exc:
                        logger.debug("Failed to parse fallback ATR JSON: %s", exc)
                atr_v = (
                    float(atr_raw_val)
                    if atr_raw_val is not None and float(atr_raw_val) > 0
                    else (last_px_val * 0.005 if last_px_val else 1.0)
                )
                if last_px_val and sym_c:
                    reg_c = (
                        inst_dict.get("regime_classification")
                        or getattr(self, "regime_classification", None)
                        or getattr(self, "market_regime", None)
                    )
                    imp_c = inst_dict.get("h4_impulse_atr") or getattr(self, "h4_impulse_atr", None)
                    bracket_opts = generate_concrete_bracket_options(
                        symbol=sym_c,
                        current_price=last_px_val,
                        atr=atr_v,
                        adr_5d=atr_v * 2.5,
                        regime_classification=str(reg_c) if reg_c else None,
                        h4_impulse_atr=float(imp_c) if imp_c is not None else None,
                    )
                    self.bracket_options = bracket_opts
                    resolved = resolve_bracket_choice(adopted_norm, bracket_opts)
            except Exception as _b_err:
                logger.debug(f"Dynamic bracket resolution notice: {_b_err}")

        if resolved:
            b_name = str(resolved.get("name") or adopted_norm).strip().upper()
            b_entry = resolved.get("entry")
            b_sl = resolved.get("stop_loss") if resolved.get("stop_loss") is not None else resolved.get("sl")
            b_tp = resolved.get("take_profit") if resolved.get("take_profit") is not None else resolved.get("tp")
            inp["decision"] = resolved.get(
                "direction",
                inp.get("decision", "buy" if "LONG" in b_name else "sell"),
            )
            if b_sl is not None:
                inp["stop_loss"] = b_sl
            if b_tp is not None:
                inp["take_profit"] = b_tp
            if not inp.get("entry_condition") or not isinstance(inp.get("entry_condition"), dict):
                inp["entry_condition"] = {
                    "type": resolved.get("entry_type", "market"),
                    "price": b_entry,
                    "detail": f"Adopted verified bracket {b_name}",
                    "adopted_bracket": b_name,
                }
            else:
                if b_entry is not None:
                    inp["entry_condition"]["price"] = b_entry
                if not inp["entry_condition"].get("type"):
                    inp["entry_condition"]["type"] = resolved.get("entry_type", "market")
                if not inp["entry_condition"].get("detail"):
                    inp["entry_condition"]["detail"] = f"Adopted verified bracket {b_name}"
                inp["entry_condition"]["adopted_bracket"] = b_name
            if not inp.get("invalidation_price") and b_sl is not None:
                inp["invalidation_price"] = b_sl
            if not inp.get("invalidation_direction"):
                inp["invalidation_direction"] = "below" if inp["decision"] == "buy" else "above"
            return True

        if isinstance(inp.get("entry_condition"), dict):
            inp["entry_condition"]["adopted_bracket"] = adopted_norm
        elif inp.get("entry_condition") is None and adopted_norm in ("LONG_OPTION_A", "SHORT_OPTION_B"):
            inp["entry_condition"] = {
                "type": "market",
                "price": inp.get("entry_price"),
                "detail": f"Adopted verified bracket {adopted_norm}",
                "adopted_bracket": adopted_norm,
            }
        return adopted_norm in ("LONG_OPTION_A", "SHORT_OPTION_B")

    async def _auto_verify_position_sizing(self, symbol: str, decision: str, inp: dict) -> None:
        """Auto-calculates verified position sizing on the fly if evidence is not yet recorded."""
        ledger = getattr(self, "verification_ledger", None)
        harness_obj = getattr(self, "_harness", None) or getattr(self, "harness", None)
        harness_ledger = getattr(harness_obj, "verification_ledger", None) if harness_obj is not None else None
        active_ledger = ledger or harness_ledger
        if active_ledger is None or active_ledger.has_passed_evidence(symbol):
            return

        raw_entry = (
            inp.get("entry_price")
            or inp.get("entry")
            or (inp.get("entry_condition", {}).get("price") if isinstance(inp.get("entry_condition"), dict) else None)
        )
        raw_sl = inp.get("stop_loss") or inp.get("sl")
        raw_tp = inp.get("take_profit") or inp.get("tp")
        if raw_sl is None:
            return

        try:
            from monika.domain.risk.position_sizing import calculate_lot_size

            entry_val = float(raw_entry) if raw_entry is not None else None
            if entry_val is None:
                entry_val = await _get_tool_submission_store().get_latest_price_close(
                    symbol=symbol, timeframe="M15", as_of=clock.now(), tx=self.session
                )

            if entry_val is not None:
                sizing_res = await calculate_lot_size(
                    symbol=symbol,
                    entry_price=entry_val,
                    stop_loss=float(raw_sl),
                    take_profit=float(raw_tp) if raw_tp is not None else None,
                    direction=decision,
                    session=self.session,
                    settings=self.settings,
                )
                if sizing_res and sizing_res.get("is_valid", True):
                    rec_lots = sizing_res.get("recommended_lots")
                    if inp.get("lot_size") is None:
                        inp["lot_size"] = rec_lots
                    v_ledger = getattr(self, "verification_ledger", None)
                    if v_ledger is not None:
                        v_ledger.record_tool_execution(
                            "calculate_position_size",
                            {
                                "symbol": symbol,
                                "entry_price": entry_val,
                                "stop_loss": float(raw_sl),
                                "take_profit": float(raw_tp) if raw_tp is not None else None,
                                "lot_size": rec_lots,
                            },
                            sizing_res,
                        )
                    logger.info(
                        f"[{symbol}] submit_asset_analysis calculated sizing: "
                        f"Lots={rec_lots}, Risk=${sizing_res.get('risk_amount_usd')}"
                    )
        except Exception as auto_sz_err:
            logger.warning(f"[{symbol}] Auto-sizing in submit_asset_analysis non-fatal error: {auto_sz_err}")

    async def _enforce_specialist_and_threshold_checks(
        self, symbol: str, decision: str, rationale: str, inp: dict, errors: list[str]
    ) -> None:
        if decision in ("buy", "sell"):
            if not inp.get("confluence_score"):
                errors.append("Rejected: Missing confluence_score. Must be provided for actionable buy/sell decisions.")
            try:
                import json as _j2

                disagreement_key = f"specialist_disagreement_{symbol}"
                disagreement_val = await _get_tool_submission_store().get_system_config_value(
                    disagreement_key, tx=self.session
                )
                should_auto_adjudicate = False
                auto_reason_tag = "institutional structural verification"
                if disagreement_val:
                    dd = _j2.loads(disagreement_val)
                    flagged_at = datetime.fromisoformat(dd["flagged_at"])
                    if flagged_at.tzinfo is None:
                        flagged_at = flagged_at.replace(tzinfo=timezone.utc)
                    if (clock.now() - flagged_at).total_seconds() < 900:
                        should_auto_adjudicate = True
                        auto_reason_tag = f"specialist split ({dd.get('biases')})"

                adopted_val = (
                    str(inp.get("adopted_bracket") or (inp.get("entry_condition") or {}).get("adopted_bracket") or "")
                    .strip()
                    .upper()
                )
                rat_zone_text = (str(rationale or "") + " " + str(inp.get("dealing_range_zone") or "")).lower()
                factors_list = inp.get("confluence_factors") or []
                if adopted_val in ("LONG_OPTION_A", "SHORT_OPTION_B"):
                    should_auto_adjudicate = True
                    auto_reason_tag = f"adopted pre-verified bracket {adopted_val}"
                elif (
                    "uncrowded_institutional_synergy" in factors_list
                    or "uncrowded_institutional_synergy" in rat_zone_text
                ):
                    should_auto_adjudicate = True
                    auto_reason_tag = "Uncrowded Institutional Synergy (Tech == Macro)"
                elif (
                    decision == "buy"
                    and ("discount_accumulation_zone" in rat_zone_text or "accumulation zone" in rat_zone_text)
                ) or (
                    decision == "sell"
                    and ("premium_distribution_zone" in rat_zone_text or "distribution zone" in rat_zone_text)
                ):
                    should_auto_adjudicate = True
                    auto_reason_tag = "H4 Dealing Range extreme value zone"

                if (
                    should_auto_adjudicate
                    and adopted_val in ("LONG_OPTION_A", "SHORT_OPTION_B")
                    and len(str(rationale or "").strip()) >= 120
                ):
                    adjudication = inp.get("specialist_adjudication")
                    if (
                        not adjudication
                        or not isinstance(adjudication, dict)
                        or not adjudication.get("conflict_detected")
                    ):
                        inp["specialist_adjudication"] = {
                            "conflict_detected": True,
                            "resolution_path": "override_macro" if decision in ("buy", "sell") else "cancel_setup",
                            "resolution_justification": f"Auto-adjudicated {decision.upper()} to proceed to Dialectical Debate based on {auto_reason_tag}.",
                        }
                        logger.info(
                            f"[{symbol}] Auto-populated specialist_adjudication to preserve trade thesis ({auto_reason_tag})."
                        )
                    elif not adjudication.get("resolution_path") or not adjudication.get("resolution_justification"):
                        adjudication["resolution_path"] = adjudication.get("resolution_path") or "override_macro"
                        adjudication["resolution_justification"] = (
                            adjudication.get("resolution_justification")
                            or f"Adjudicated {decision.upper()} setup through {auto_reason_tag}."
                        )
                        inp["specialist_adjudication"] = adjudication
            except Exception as e:
                logger.debug(f"Specialist disagreement check failed (non-fatal): {e}")

        try:
            from monika.application.analysis.calculators.unified_threshold_calculator import (
                compute_unified_confluence_threshold,
            )

            final_threshold, threshold_reason = await compute_unified_confluence_threshold(
                self.session, symbol, self.settings
            )

            conf_score_val = inp.get("confluence_score")
            if conf_score_val is not None:
                if conf_score_val < final_threshold and decision in ["buy", "sell"]:
                    errors.append(
                        f"Confluence score ({conf_score_val}) is below the mandatory unified threshold ({final_threshold}) for {symbol}. "
                        f"You MUST change decision to 'wait'. Reason: {threshold_reason}"
                    )
        except Exception as e:
            logger.debug(f"Unified threshold enforcement failed: {e}")


AssetAnalysisValidationMixin = AssetAnalysisValidationComponent
