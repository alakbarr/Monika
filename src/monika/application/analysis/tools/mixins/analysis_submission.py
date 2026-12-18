# ==============================================================================
# File: application/analysis/tools/mixins/analysis_submission.py
# ==============================================================================

"""
Asset Analysis Submission coordinator for ToolExecutor.
Delegates validation, bracket alignment, and persistence to focused sub-components.
"""

from __future__ import annotations

from typing import Optional

from pydantic import ValidationError

from monika.application.analysis.schemas import SubmitAssetAnalysisSchema
from monika.application.analysis.tools.mixins.base import _ToolExecutorBase, logger
from monika.application.analysis.tools.mixins.submission_bracket_validator import SubmissionBracketValidator
from monika.application.analysis.tools.mixins.submission_factor_validator import SubmissionFactorValidator
from monika.application.analysis.tools.mixins.submission_persister import SubmissionPersister
from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort


def _get_tool_submission_store() -> ToolSubmissionStorePort:
    from monika.core.container import resolve_port

    return resolve_port("tool_submission_store", ToolSubmissionStorePort)


_FACTOR_VALIDATOR = SubmissionFactorValidator(lambda: _get_tool_submission_store())
_BRACKET_VALIDATOR = SubmissionBracketValidator(lambda: _get_tool_submission_store())
_PERSISTER = SubmissionPersister(lambda: _get_tool_submission_store())


class AssetAnalysisSubmissionComponent(_ToolExecutorBase):
    """Coordinator exposing AssetAnalysis submission workflow on ToolExecutor."""

    async def _apply_zone_overlap_cap(self, symbol: str, decision: str, inp: dict, errors: list) -> list:
        """Apply proportional zone-overlap deduction and verify unified confluence threshold."""
        return await _FACTOR_VALIDATOR.apply_zone_overlap_cap(self, symbol, decision, inp, errors)

    @staticmethod
    def _preflight_bracket_align(
        symbol: str,
        decision: str,
        entry_price: float,
        sl_price: Optional[float],
        tp_price: Optional[float],
        atr_val: Optional[float],
        adr_ctx: Optional[dict],
        min_rr: float,
        min_sl_multiplier: float,
        inp: dict,
        errors: list[str],
        rationale: str,
    ) -> tuple[Optional[float], Optional[float], float, float, str]:
        return SubmissionBracketValidator.preflight_bracket_align(
            symbol,
            decision,
            entry_price,
            sl_price,
            tp_price,
            atr_val,
            adr_ctx,
            min_rr,
            min_sl_multiplier,
            inp,
            errors,
            rationale,
        )

    @staticmethod
    def _attempt3_structural_heal(
        symbol: str,
        decision: str,
        entry_price: float,
        sl_price: float,
        tp_price: float,
        atr_val: float,
        adr_ctx: Optional[dict],
        inp: dict,
        errors: list[str],
        rationale: str,
        attempts: int,
    ) -> tuple[str, Optional[float], float, float, str, list[str]]:
        return SubmissionBracketValidator.attempt3_structural_heal(
            symbol,
            decision,
            entry_price,
            sl_price,
            tp_price,
            atr_val,
            adr_ctx,
            inp,
            errors,
            rationale,
            attempts,
        )

    async def _tool_submit_asset_analysis(self, inp: dict) -> dict:
        """Persist per-asset analysis and trigger execution workflow."""
        inp.pop("submit_attempts", None)
        is_preverified_bracket = False

        for wrapper in ("input", "analysis", "data", "parameters", "args", "payload", "asset_analysis"):
            if wrapper in inp and isinstance(inp[wrapper], dict) and len(inp) == 1:
                inp = inp[wrapper]
                break
        self._resolve_symbol(inp)
        if not inp.get("symbol") and self.symbol:
            inp["symbol"] = self.symbol
        is_preverified_bracket = bool(await self._resolve_adopted_bracket(inp))

        try:
            validated_data = SubmitAssetAnalysisSchema.model_validate(inp)
            inp = validated_data.model_dump(mode="json")
            if inp.get("adopted_bracket") and isinstance(inp.get("entry_condition"), dict):
                inp["entry_condition"]["adopted_bracket"] = str(inp["adopted_bracket"]).strip().upper()
        except ValidationError as e:
            self.submit_attempts += 1
            error_msgs = [f"Field '{'.'.join(str(x) for x in err['loc'])}': {err['msg']}" for err in e.errors()]
            logger.warning(f"Pydantic validation failed for submit_asset_analysis: {error_msgs}")
            sym_fb = str(inp.get("symbol") or self.symbol or "").strip().upper()
            dec_raw = str(inp.get("decision") or "").strip().lower()
            if self.submit_attempts >= 3 and dec_raw in ("buy", "sell") and sym_fb and self.session is not None:
                logger.warning(
                    f"[{sym_fb}] submit_asset_analysis failed Pydantic validation {self.submit_attempts} times: "
                    f"{error_msgs}. Forcing WAIT fail-closed."
                )
                forced_rationale = (
                    "System override: Forced WAIT due to repeated schema validation errors.\n" + "\n".join(error_msgs)
                )
                forced_trigger = {
                    "type": "time",
                    "symbol": sym_fb,
                    "hours": 2,
                    "detail": "Forced WAIT auto-reevaluate after 2 hours",
                }
                forced_inp = SubmitAssetAnalysisSchema.model_validate(
                    {
                        "symbol": sym_fb,
                        "decision": "wait",
                        "confidence": 0.0,
                        "rationale": forced_rationale,
                        "reevaluation_trigger": forced_trigger,
                    }
                ).model_dump(mode="json")
                return await _PERSISTER.persist_submission(
                    self,
                    symbol=sym_fb,
                    decision="wait",
                    confidence=0.0,
                    rationale=forced_rationale,
                    reeval_trigger=forced_trigger,
                    entry_price=None,
                    atr_value=None,
                    context_snapshot_id=None,
                    context_cds_score=None,
                    inp=forced_inp,
                )
            return {
                "status": "validation_failed",
                "errors": error_msgs,
                "error_classification": "SCHEMA_ERROR",
                "attempt": self.submit_attempts,
                "guidance": "Please fix the schema formatting errors above and call the tool again (or set decision='wait').",
            }

        symbol = str(self._resolve_symbol(inp) or inp.get("symbol") or "")
        decision = str(inp.get("decision") or "")
        confidence = float(inp.get("confidence", 0.5))
        rationale = inp.get("rationale", "")
        reeval_trigger = inp.get("reevaluation_trigger")
        errors: list[str] = []

        await _FACTOR_VALIDATOR.check_auto_priced_in(self, symbol, decision, inp, errors)
        _FACTOR_VALIDATOR.normalize_semantic_factors(symbol, inp)

        unverified_resp = await _FACTOR_VALIDATOR.validate_actionable_scores_and_factors(
            self, symbol, decision, inp, errors
        )
        if unverified_resp is not None:
            return unverified_resp

        factors = await self._apply_zone_overlap_cap(symbol, decision, inp, errors)
        await _FACTOR_VALIDATOR.validate_external_factor_claims(self, symbol, decision, factors, inp, errors)
        await _FACTOR_VALIDATOR.validate_macro_and_volatility_gates(self, symbol, decision, inp, errors)

        bracket_state = await _BRACKET_VALIDATOR.validate_brackets_and_freshness(
            self, symbol, decision, confidence, rationale, reeval_trigger, is_preverified_bracket, inp, errors
        )
        confidence = bracket_state["confidence"]
        rationale = bracket_state["rationale"]
        reeval_trigger = bracket_state["reeval_trigger"]
        entry_price = bracket_state["entry_price"]
        sl_price = bracket_state["sl_price"]
        tp_price = bracket_state["tp_price"]
        atr_val = bracket_state["atr_value"]
        adr_ctx = bracket_state["adr_ctx"]

        rationale, context_snapshot_id, context_cds_score = await _FACTOR_VALIDATOR.cross_validate_and_cap_uplift(
            self, symbol, decision, rationale, entry_price, sl_price, tp_price, inp, errors
        )

        if errors:
            resolution = await _BRACKET_VALIDATOR.resolve_validation_errors(
                self,
                symbol,
                decision,
                confidence,
                rationale,
                reeval_trigger,
                entry_price,
                sl_price,
                tp_price,
                atr_val,
                adr_ctx,
                inp,
                errors,
            )
            if resolution.get("early_return") is not None:
                return resolution["early_return"]
            decision = resolution["decision"]
            confidence = resolution["confidence"]
            rationale = resolution["rationale"]
            reeval_trigger = resolution["reeval_trigger"]

        return await _PERSISTER.persist_submission(
            self,
            symbol=symbol,
            decision=decision,
            confidence=confidence,
            rationale=rationale,
            reeval_trigger=reeval_trigger,
            entry_price=entry_price,
            atr_value=atr_val,
            context_snapshot_id=context_snapshot_id,
            context_cds_score=context_cds_score,
            inp=inp,
        )


AssetAnalysisSubmissionMixin = AssetAnalysisSubmissionComponent
