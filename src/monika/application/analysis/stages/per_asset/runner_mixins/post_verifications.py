# ==============================================================================
# File: analysis/stages/per_asset/runner_mixins/post_verifications.py
# Description: Post-decision validation, grounding, and safety checks mixin
# ==============================================================================

import json
import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Optional, Tuple

from monika.application.analysis.stages.per_asset.runner_mixins.base import (
    _RunnerComponentBase,
    _get_clock,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.runtime_ports import commit_session

logger = logging.getLogger("TradingAgent.PerAssetStage")


class PostProcessVerificationComponent(_RunnerComponentBase):
    """Mixin handling closed-loop validation, grounding checks, and safety penalties."""

    async def _post_process_analysis_verifications(
        self,
        session: Any,
        symbol: str,
        analysis: Optional[Any],
        decision: str,
        confidence: float,
        raw_bundle_data: Any,
        active_client: Any,
        effective_threshold: Any,
        specialist_biases: Dict[str, str],
        specialist_confidence: Dict[str, str],
        specialist_trust: Dict[str, float],
    ) -> Tuple[str, float]:
        """Post-decision closed-loop verification, grounding, and safety gates."""
        if not analysis:
            return decision, confidence

        # Track AI compliance: log when required fields are missing
        if analysis.decision in ("buy", "sell"):
            verified: Optional[Dict[str, Any]] = None
            # Post-Decision Closed-Loop Verification & Self-Correction (Harness Upgrade)
            try:
                from monika.application.analysis.validators.output_verifier import OutputVerifier

                verifier = OutputVerifier(self.settings)
                entry_payload = (
                    json.loads(analysis.entry_zone)
                    if isinstance(analysis.entry_zone, (str, bytes, bytearray))
                    else (analysis.entry_zone if isinstance(analysis.entry_zone, dict) else {})
                )
                if (
                    isinstance(entry_payload, dict)
                    and not entry_payload.get("price")
                    and analysis.entry_price is not None
                ):
                    try:
                        entry_payload["price"] = float(analysis.entry_price)
                    except (TypeError, ValueError) as exc:
                        logger.debug("PostVerification entry_price float coercion skipped: %s", exc)
                adopted_bracket = entry_payload.get("adopted_bracket") if isinstance(entry_payload, dict) else None
                raw_payload = {
                    "decision": analysis.decision,
                    "entry_condition": entry_payload,
                    "stop_loss": analysis.stop_loss,
                    "take_profit": analysis.take_profit,
                    "confluence_score": analysis.confluence_score,
                    "priced_in_score": analysis.priced_in_score,
                    "reevaluation_trigger": json.loads(analysis.reevaluation_trigger)
                    if isinstance(analysis.reevaluation_trigger, (str, bytes, bytearray))
                    else (analysis.reevaluation_trigger if isinstance(analysis.reevaluation_trigger, dict) else {}),
                    "rationale": analysis.rationale,
                }
                if adopted_bracket:
                    raw_payload["adopted_bracket"] = adopted_bracket
                verified, corrections = await verifier.verify_and_correct(
                    session=session,
                    settings=self.settings,
                    symbol=symbol,
                    raw_output=raw_payload,
                    context_data=raw_bundle_data if isinstance(raw_bundle_data, dict) else {},
                    client=active_client,
                    max_retries=1,
                )
                if verified and isinstance(verified, dict):
                    if verified.get("stop_loss"):
                        analysis.stop_loss = verified["stop_loss"]
                    if verified.get("take_profit"):
                        analysis.take_profit = verified["take_profit"]
                    if verified.get("confluence_score") is not None:
                        analysis.confluence_score = verified["confluence_score"]
                    if verified.get("priced_in_score") is not None:
                        analysis.priced_in_score = verified["priced_in_score"]
                    if verified.get("decision"):
                        analysis.decision = verified["decision"]
                        decision = verified["decision"]
                    verified_entry = verified.get("entry_price") or (
                        verified.get("entry_condition", {}).get("price")
                        if isinstance(verified.get("entry_condition"), dict)
                        else None
                    )
                    if verified_entry is not None:
                        try:
                            import json as _j_ent

                            ez_dict = (
                                _j_ent.loads(analysis.entry_zone)
                                if isinstance(analysis.entry_zone, (str, bytes, bytearray))
                                else (analysis.entry_zone if isinstance(analysis.entry_zone, dict) else {})
                            )
                            if isinstance(ez_dict, dict):
                                ez_dict["price"] = float(verified_entry)
                                analysis.entry_zone = _j_ent.dumps(ez_dict)
                        except Exception as exc:
                            logger.debug("PostVerification entry_zone price update skipped: %s", exc)

                if corrections:
                    logger.info(f"[{symbol}] Post-decision self-correction applied: {corrections}")
                    curr_notes = analysis.execution_notes or ""
                    corr_note = f"[OutputVerifier] Corrected: {', '.join(corrections)}"
                    analysis.execution_notes = f"{curr_notes}\n{corr_note}".strip()

                if str(analysis.decision).lower() in ("wait", "avoid", "rejected"):
                    decision = "wait"
                    try:
                        from monika.application.benchmark.trade_trajectory_logger import TradeTrajectoryLogger

                        TradeTrajectoryLogger().log_trajectory(
                            symbol=symbol,
                            decision="REJECTED",
                            risk_decision={
                                "approved": False,
                                "reason": f"output_verifier: {corrections or (verified.get('verification_failures') if isinstance(verified, dict) else [])}",
                            },
                            execution_details={
                                "analysis_id": analysis.id,
                                "decision": "REJECTED",
                                "stage": "output_verifier",
                            },
                        )
                    except Exception as traj_err:
                        logger.debug(f"[{symbol}] OutputVerifier trajectory log error: {traj_err}")
                await commit_session(session)
            except Exception as e:
                logger.error(f"[{symbol}] Output verifier failed, demoting to wait (Fail-Closed): {e}")
                analysis.decision = "wait"
                decision = "wait"
                await commit_session(session)

            # In-Harness Grounding Validator (Extended PR-07: lot_size, spread, margin, equity)
            try:
                from monika.application.analysis.validators.in_harness_grounding import InHarnessGroundingValidator

                ez_parsed = (
                    json.loads(analysis.entry_zone)
                    if analysis.entry_zone and isinstance(analysis.entry_zone, str)
                    else (analysis.entry_zone if isinstance(analysis.entry_zone, dict) else {})
                )

                # Fetch live or paper account equity and margin for grounding
                acc_equity = None
                free_margin = None
                mt5_cli = getattr(self, "mt5_client", None)
                if mt5_cli is not None and callable(getattr(mt5_cli, "get_account_info", None)):
                    try:
                        import inspect

                        acc_fn = getattr(mt5_cli, "get_account_info")
                        if inspect.iscoroutinefunction(acc_fn):
                            acc = await acc_fn()
                        else:
                            acc = acc_fn()
                        if acc and isinstance(acc, dict):
                            acc_equity = float(acc.get("equity", 0.0)) or None
                            free_margin = float(acc.get("margin_free", 0.0)) or None
                    except Exception as exc:
                        logger.debug("PostVerification MT5 equity lookup skipped: %s", exc)
                if acc_equity is None:
                    from monika.core.config.trading_mode import resolve_trading_mode

                    acc_equity = float(resolve_trading_mode(self.settings).initial_balance)
                if free_margin is None:
                    free_margin = acc_equity * 0.95

                bundle_for_grounding = dict(raw_bundle_data) if isinstance(raw_bundle_data, dict) else {}
                bundle_for_grounding.setdefault("symbol", symbol)
                bundle_for_grounding.setdefault("account_equity", acc_equity)
                bundle_for_grounding.setdefault("free_margin", free_margin)

                def _safe_float(val):
                    if val is None or isinstance(val, bool):
                        return None
                    if not isinstance(val, (int, float, Decimal, str)):
                        return None
                    try:
                        return float(val)
                    except Exception:
                        return None

                # Extract lot_size from verification ledger, tool evidence, or ez_parsed
                lot_size_val = _safe_float(getattr(analysis, "lot_size", None))
                if lot_size_val is None and isinstance(verified, dict):
                    lot_size_val = _safe_float(verified.get("lot_size"))
                if lot_size_val is None:
                    v_ledger = getattr(self, "verification_ledger", None)
                    if not v_ledger:
                        tool_exec = getattr(self, "tool_executor", None)
                        if tool_exec:
                            v_ledger = getattr(tool_exec, "verification_ledger", None)
                    if v_ledger and hasattr(v_ledger, "get_passed_records"):
                        passed_records = v_ledger.get_passed_records(symbol)
                        for prec in reversed(passed_records):
                            if prec.tool_name in ("calculate_position_size", "validate_risk_limits") and isinstance(
                                prec.details, dict
                            ):
                                cand_lot = (
                                    prec.details.get("lot_size")
                                    or prec.details.get("lots")
                                    or prec.details.get("recommended_lot_size")
                                )
                                lot_size_val = _safe_float(cand_lot)
                                if lot_size_val is not None:
                                    break
                if lot_size_val is None and isinstance(ez_parsed, dict):
                    lot_size_val = _safe_float(ez_parsed.get("lot_size") or ez_parsed.get("lots"))

                curr_payload = {
                    "symbol": symbol,
                    "decision": analysis.decision,
                    "entry_price": ez_parsed.get("price")
                    or ez_parsed.get("price_high")
                    or getattr(analysis, "entry_price", None),
                    "stop_loss": analysis.stop_loss,
                    "take_profit": analysis.take_profit,
                    "rationale": analysis.rationale,
                    "lot_size": lot_size_val,
                    "account_equity": acc_equity,
                    "free_margin": free_margin,
                }
                is_grounded, ground_errors, ground_meta = InHarnessGroundingValidator.verify_grounding(
                    decision_payload=curr_payload,
                    data_bundle=bundle_for_grounding,
                    symbol=symbol,
                )
                if not is_grounded:
                    logger.warning(f"[{symbol}] InHarnessGrounding violations detected: {ground_errors}")
                    if any(
                        "too far" in err
                        or "too tight" in err
                        or "Ungrounded" in err
                        or "margin" in err.lower()
                        or "spread" in err.lower()
                        or "lot" in err.lower()
                        for err in ground_errors
                    ):
                        logger.warning(
                            f"[{symbol}] Demoting {analysis.decision.upper()} to WAIT due to grounding failure: {ground_errors}"
                        )
                        analysis.decision = "wait"
                        analysis.rationale = (
                            analysis.rationale or ""
                        ) + f" [GROUNDING REJECT: {'; '.join(ground_errors)}]"
                        await commit_session(session)
                        decision = "wait"
            except Exception as ground_err:
                logger.error(
                    f"[{symbol}] InHarnessGroundingValidator error, demoting to wait (Fail-Closed): {ground_err}"
                )
                if str(analysis.decision or "").lower() in ("buy", "sell"):
                    analysis.decision = "wait"
                    analysis.rationale = (analysis.rationale or "") + f" [GROUNDING ERROR REJECT: {ground_err}]"
                    await commit_session(session)
                    decision = "wait"

            # Cross-Timeframe Confirmation Gate (HTF Alignment Sentinel)
            try:
                if str(analysis.decision or "").lower() in ("buy", "sell"):
                    from monika.application.analysis.validators.cross_timeframe_gate import (
                        CrossTimeframeConfirmationGate,
                    )

                    bundle_dict: dict[str, Any] = raw_bundle_data if isinstance(raw_bundle_data, dict) else {}
                    raw_inv = bundle_dict.get("precomputed_invariants")
                    inv_dict: dict[str, Any] = raw_inv if isinstance(raw_inv, dict) else {}
                    dr_pos: Optional[float] = None
                    if "dealing_range_pos" in inv_dict:
                        try:
                            dr_pos = float(inv_dict["dealing_range_pos"])
                        except (TypeError, ValueError) as exc:
                            logger.debug("PostVerification inv dealing_range_pos parse skipped: %s", exc)
                    elif "dealing_range_pos" in bundle_dict:
                        try:
                            dr_pos = float(bundle_dict["dealing_range_pos"])
                        except (TypeError, ValueError) as exc:
                            logger.debug("PostVerification bundle dealing_range_pos parse skipped: %s", exc)
                    reg_name = bundle_dict.get("regime_classification") or inv_dict.get("regime_classification")
                    dec_lower = str(analysis.decision or "").strip().lower()
                    sweep_ctx = bundle_dict.get("get_liquidity_sweep_context") or bundle_dict.get("liquidity_sweep")
                    ctx_sweep = (
                        isinstance(sweep_ctx, dict)
                        and bool(sweep_ctx.get("sweep_detected"))
                        and bool(sweep_ctx.get("structure_confirmed"))
                        and (
                            not sweep_ctx.get("valid_for_direction")
                            or str(sweep_ctx.get("valid_for_direction")).strip().lower() == dec_lower
                        )
                    )
                    inv_bias = inv_dict.get("liquidity_sweep_bias")
                    inv_sweep = (
                        str(inv_bias).strip().lower() == dec_lower
                        if str(inv_bias or "").strip().lower() in ("buy", "sell")
                        else bool(inv_dict.get("liquidity_sweep_detected") or inv_bias)
                    )
                    has_sweep = bool(ctx_sweep or inv_sweep or bundle_dict.get("liquidity_sweep_detected"))

                    is_aligned, htf_reason, htf_meta = CrossTimeframeConfirmationGate.verify_htf_alignment(
                        decision=analysis.decision,
                        data_bundle=bundle_dict,
                        symbol=symbol,
                        dealing_range_pos=dr_pos,
                        regime_classification=str(reg_name) if reg_name else None,
                        has_liquidity_sweep=has_sweep,
                    )
                    if not is_aligned:
                        logger.warning(f"[{symbol}] CrossTimeframeGate REJECT: {htf_reason}")
                        analysis.decision = "wait"
                        analysis.rationale = (analysis.rationale or "") + f" [HTF MISALIGNMENT REJECT: {htf_reason}]"
                        await commit_session(session)
                        decision = "wait"
            except Exception as htf_err:
                logger.error(
                    f"[{symbol}] CrossTimeframeConfirmationGate error, demoting to wait (Fail-Closed): {htf_err}"
                )
                analysis.decision = "wait"
                decision = "wait"
                await commit_session(session)

            missing_fields = []
            if analysis.confluence_score is None:
                missing_fields.append("confluence_score")
            if analysis.priced_in_score is None:
                missing_fields.append("priced_in_score")
            if missing_fields:
                logger.warning(
                    f"[{symbol}] Model submitted {analysis.decision.upper()} without required fields: "
                    f"{missing_fields}. Auto-execute will be blocked. "
                    f"Review system prompt to reinforce mandatory scorecard requirements."
                )
                if not _get_clock().is_simulated():
                    try:
                        data_port = get_analysis_data_port(session)
                        key = f"ai_compliance_missing_fields_{symbol}"
                        existing_val = await data_port.get_system_config(key) if data_port is not None else None
                        count = 1
                        if existing_val:
                            try:
                                count = json.loads(existing_val).get("count", 0) + 1
                            except Exception as exc:
                                logger.debug("PostVerification context drift counter parse skipped: %s", exc)
                        data = json.dumps(
                            {"count": count, "last_seen": _get_clock().now().isoformat(), "fields": missing_fields}
                        )
                        if data_port is not None:
                            await data_port.set_system_config(key, data)
                    except Exception as e:
                        logger.debug(f"Failed to track AI compliance: {e}")

        if analysis.decision in ("buy", "sell", "wait"):
            try:
                from monika.application.analysis.validators.adjudication_verifier import verify_adjudication

                target_biases = specialist_biases if specialist_biases else {}
                target_confidence = specialist_confidence if specialist_confidence else {}
                target_trust_weights = (
                    {k: round(specialist_trust.get(k, 1.0), 3) for k in target_biases} if specialist_trust else {}
                )

                if not target_biases and analysis.specialist_biases_json:
                    try:
                        _b_data = json.loads(analysis.specialist_biases_json)
                        target_biases = _b_data.get("biases", {})
                        target_confidence = _b_data.get("confidence", {})
                        target_trust_weights = _b_data.get("trust_weights_used", {})
                    except Exception as exc:
                        logger.debug("PostVerification persisted specialist biases parse skipped: %s", exc)

                if not target_biases:
                    try:
                        data_port = get_analysis_data_port(session)
                        _biases_key = f"pending_specialist_biases_{symbol}"
                        _cfg_val = await data_port.get_system_config(_biases_key) if data_port is not None else None
                        if _cfg_val:
                            _b_data = json.loads(_cfg_val)
                            computed_at_str = _b_data.get("computed_at")
                            is_fresh = True
                            if computed_at_str:
                                try:
                                    c_dt = datetime.fromisoformat(computed_at_str)
                                    if c_dt.tzinfo is None:
                                        c_dt = c_dt.replace(tzinfo=timezone.utc)
                                    if (_get_clock().now() - c_dt).total_seconds() > 900:  # >15m old is stale
                                        is_fresh = False
                                except Exception as exc:
                                    logger.debug("PostVerification cached bias timestamp parse skipped: %s", exc)
                            if is_fresh:
                                target_biases = _b_data.get("biases", {})
                                target_confidence = _b_data.get("confidence", {})
                                target_trust_weights = _b_data.get("trust_weights_used", {})
                    except Exception as exc:
                        logger.debug("PostVerification pending specialist bias JSON parse skipped: %s", exc)

                if target_biases:
                    parsed_trigger = None
                    if analysis.reevaluation_trigger:
                        try:
                            parsed_trigger = (
                                json.loads(analysis.reevaluation_trigger)
                                if isinstance(analysis.reevaluation_trigger, str)
                                else analysis.reevaluation_trigger
                            )
                        except Exception:
                            parsed_trigger = {"raw": str(analysis.reevaluation_trigger)}

                    adj_check = await verify_adjudication(
                        self.settings,
                        symbol,
                        target_biases,
                        target_confidence,
                        analysis.decision,
                        analysis.rationale or "",
                        specialist_trust_weights=target_trust_weights,
                        confluence_score=int(analysis.confluence_score)
                        if analysis.confluence_score is not None
                        else None,
                        effective_threshold=int(effective_threshold) if effective_threshold is not None else None,
                        reeval_trigger=parsed_trigger if isinstance(parsed_trigger, dict) else None,
                    )
                    if adj_check.get("verdict") == "CONTRADICTS_OWN_FRAMEWORK":
                        logger.warning(
                            f"[{symbol}] Adjudication framework violation: {adj_check.get('mismatch_explanation')}"
                        )
                        analysis.rationale = (analysis.rationale or "") + (
                            f"\n\n[SYSTEM: Adjudication verifier flagged inconsistency between framework rules "
                            f"and actual decision. {adj_check.get('mismatch_explanation', '')}]"
                        )
                        if analysis.decision in ("buy", "sell"):
                            if not adj_check.get("deterministic_fallback"):
                                analysis.decision = "wait"
                                decision = "wait"
                                analysis.confidence = min(float(analysis.confidence or 0.7), 0.35)
                                confidence = analysis.confidence
                            else:
                                analysis.confidence = (analysis.confidence or 0.7) * 0.80
                        await commit_session(session)
                    elif adj_check.get("verdict") == "CONFIRM":
                        if adj_check.get("is_conditional_wait"):
                            logger.info(
                                f"[{symbol}] Adjudication confirmed: conditional WAIT aligned with specialist directional bias and execution timing."
                            )
                        else:
                            logger.debug(
                                f"[{symbol}] Adjudication confirmed: decision strictly aligned with framework."
                            )
                    elif adj_check.get("verdict") == "FLAG_FOR_REVIEW":
                        logger.info(
                            f"[{symbol}] Adjudication flagged for review: {adj_check.get('mismatch_explanation')}"
                        )
                    elif adj_check.get("verdict") == "UNVERIFIED":
                        logger.warning(
                            f"[{symbol}] Adjudication verification could not run (fail-closed): {adj_check.get('mismatch_explanation')}"
                        )
                        analysis.rationale = (analysis.rationale or "") + (
                            f"\n\n[SYSTEM: Adjudication verifier UNREACHABLE this cycle — decision NOT independently re-verified against the framework. Confidence discounted as a precaution.]"
                        )
                        if analysis.decision in ("buy", "sell"):
                            analysis.confidence = (analysis.confidence or 0.7) * 0.92
                        await commit_session(session)
            except Exception as e:
                logger.debug(f"[{symbol}] Adjudication verification failed (non-fatal): {e}")

        if analysis.decision in ("buy", "sell"):
            try:
                from monika.application.analysis.calculators.unified_threshold_calculator import (
                    compute_unified_confluence_threshold,
                )

                effective_threshold, _ = await compute_unified_confluence_threshold(
                    session=session,
                    symbol=symbol,
                    settings=self.settings,
                )
            except Exception as thr_err:
                from monika.core.config.risk_defaults import DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE

                logger.debug(f"[{symbol}] Failed computing unified threshold, using fallback: {thr_err}")
                effective_threshold = self.settings.get("trading", {}).get(
                    "auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE
                )

            near_threshold = analysis.confluence_score and analysis.confluence_score <= effective_threshold + 1
            elevated_priced_in = analysis.priced_in_score and analysis.priced_in_score >= 6

            significant_disagreement_flag = False
            try:
                data_port = get_analysis_data_port(session)
                key = f"specialist_disagreement_{symbol}"
                cfg_val = await data_port.get_system_config(key) if data_port is not None else None
                if cfg_val:
                    try:
                        flag_data = json.loads(cfg_val) if isinstance(cfg_val, str) and cfg_val.startswith("{") else {}
                        flagged_at_str = (
                            flag_data.get("flagged_at")
                            or flag_data.get("timestamp")
                            or (cfg_val if isinstance(cfg_val, str) and not cfg_val.startswith("{") else None)
                        )
                        flagged_at = datetime.fromisoformat(flagged_at_str) if isinstance(flagged_at_str, str) else None
                        if flagged_at:
                            if flagged_at.tzinfo is None:
                                flagged_at = flagged_at.replace(tzinfo=timezone.utc)
                            if (_get_clock().now() - flagged_at).total_seconds() < 900:
                                significant_disagreement_flag = True
                            elif not _get_clock().is_simulated() and data_port is not None:
                                await data_port.delete_system_config(key)
                        else:
                            significant_disagreement_flag = True
                    except Exception:
                        significant_disagreement_flag = False
            except Exception as exc:
                logger.debug("PostVerification arbitration weight disagreement check skipped: %s", exc)

            recent_sl_streak = await self._get_symbol_sl_streak(session, symbol)

            if near_threshold or elevated_priced_in or significant_disagreement_flag or recent_sl_streak >= 2:
                sec_opinion = await self._run_second_opinion_check(session, symbol, analysis)
                if not sec_opinion.get("agree", True):
                    analysis.confidence = (analysis.confidence or 0.8) * 0.92
                    analysis.rationale = (analysis.rationale or "") + (
                        f"\n\n[SYSTEM: Secondary Model disagreed "
                        f"(category={sec_opinion.get('disagreement_category')}, "
                        f"reason={sec_opinion.get('reason')}). Confidence slightly adjusted.]"
                    )
                    confidence = analysis.confidence
                    await commit_session(session)
                elif recent_sl_streak >= 2:
                    analysis.rationale = (
                        (analysis.rationale or "")
                        + f"\n\n[SYSTEM: {recent_sl_streak} SL beruntun terdeteksi, second-opinion tetap setuju — tapi tetap waspada.]"
                    )
                    await commit_session(session)

        return decision, confidence


PostProcessVerificationMixin = PostProcessVerificationComponent
