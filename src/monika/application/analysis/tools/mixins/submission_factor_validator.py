# ==============================================================================
# File: application/analysis/tools/mixins/submission_factor_validator.py
# ==============================================================================

"""Confluence factor, priced-in, mechanical regime, and cross-validation checks."""

from __future__ import annotations

import json
from datetime import timezone
from typing import Any, Callable, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.mixins.base import (
    FACTOR_CONSISTENCY_TOLERANCE,
    FACTORS_WITH_VARIABLE_WEIGHT,
    logger,
)
from monika.core.config.risk_defaults import (
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_MAX_CONFLUENCE_SCORE,
)
from monika.domain.market.instrument_identity import canonical_symbol, resolve_instrument_identity
from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort

_VALID_CONFLUENCE_FACTORS = {
    "fundamental_bias",
    "dxy_confirms",
    "d1_trend",
    "rsi_neutral",
    "near_fvg",
    "near_order_block",
    "in_ote_zone",
    "near_sr_zone",
    "breakout_expansion",
    "volume_expansion",
    "trend_continuation",
    "momentum_expansion",
    "cot_aligned",
    "vix_ok",
    "post_event_entry",
    "session_prime",
    "liquidity_sweep_confirmed",
    "microstructure_ok",
    "microstructure_confirmed",
    "historical_pattern_consensus",
    "pattern_consensus",
    "quant_strategy_edge",
    "rr_ratio_bonus",
    "adr_target_bonus",
    "uncrowded_institutional_synergy",
    "institutional_contrarian_synergy",
}

_BONUS_FACTORS_BEYOND_CORE_14 = {
    "liquidity_sweep_confirmed": 2,
    "session_prime": 1,
    "post_event_entry": 0,
    "quant_strategy_edge": 1,
    "rr_ratio_bonus": 1,
    "adr_target_bonus": 1,
    "uncrowded_institutional_synergy": 2,
    "institutional_contrarian_synergy": 2,
}

_SYMBOL_TO_COT_LOCAL = {
    "XAUUSD": "088691",
    "EURUSD": "099741",
    "GBPUSD": "096742",
    "USDJPY": "097741",
    "AUDUSD": "232741",
}


class SubmissionFactorValidator:
    """Validates automated priced-in gates, confluence consistency, and macro/regime gates."""

    def __init__(self, get_store: Callable[[], ToolSubmissionStorePort]) -> None:
        self._get_store = get_store

    async def apply_zone_overlap_cap(self, ctx: Any, symbol: str, decision: str, inp: dict, errors: list) -> list:
        """Apply proportional zone-overlap deduction and verify unified confluence threshold."""
        factors = inp.get("confluence_factors") or []
        if not factors or decision not in ("buy", "sell"):
            return factors
        zone_factors = {"near_fvg", "near_order_block", "in_ote_zone", "near_sr_zone"}
        active_zone_factors = set(factors) & zone_factors
        if len(active_zone_factors) < 2:
            return factors

        zone_factor_score = sum(
            [
                2 if "near_fvg" in active_zone_factors else 0,
                2 if "near_order_block" in active_zone_factors else 0,
                1 if "in_ote_zone" in active_zone_factors else 0,
                1 if "near_sr_zone" in active_zone_factors else 0,
            ]
        )
        if zone_factor_score < 3:
            return factors

        confluence_score = inp.get("confluence_score", 0) or 0
        effective_score = confluence_score
        effective_zone_contribution = min(max(2, 2 + (len(active_zone_factors) - 1) * 0.5), zone_factor_score)
        score_reduction = min(1, int(zone_factor_score - effective_zone_contribution))

        if score_reduction > 0:
            effective_score = confluence_score - score_reduction
            logger.warning(
                f"[{symbol}] Zone overlap cap applied: "
                f"claimed={confluence_score}, effective={effective_score} "
                f"(zone factors {active_zone_factors} likely describe same area, "
                f"zone contribution capped at {effective_zone_contribution} pts)"
            )
            inp["confluence_score"] = effective_score

        unified_ok = False
        try:
            from monika.application.analysis.calculators.unified_threshold_calculator import (
                compute_unified_confluence_threshold,
            )

            min_confluence, _ = await compute_unified_confluence_threshold(
                ctx.session, symbol, getattr(ctx, "settings", {}) or {}
            )
            unified_ok = True
        except Exception:
            min_confluence = (
                getattr(ctx, "settings", {})
                .get("trading", {})
                .get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE)
            )
        if effective_score < min_confluence and (unified_ok or confluence_score >= min_confluence):
            errors.append(
                f"Zone overlap correction: effective confluence score "
                f"{effective_score} < threshold {min_confluence}. "
                f"Multiple zone factors ({active_zone_factors}) likely describe "
                f"the same price area. Capped contribution: "
                f"{zone_factor_score} -> {effective_zone_contribution} pts."
            )
        return factors

    async def check_auto_priced_in(self, ctx: Any, symbol: str, decision: str, inp: dict, errors: list[str]) -> None:
        """Enforce automated priced-in score thresholds from SystemConfig."""
        try:
            auto_pi_key = f"auto_pi_score_{symbol}"
            auto_pi_val = await self._get_store().get_system_config_value(auto_pi_key, tx=ctx.session)
            if not auto_pi_val:
                return

            auto_pi_data = json.loads(auto_pi_val)
            auto_pi_score = auto_pi_data.get("total_auto", 0)
            pi_freshness = auto_pi_data.get("computed_at")
            if not pi_freshness:
                return

            computed_dt = datetime_from_iso(pi_freshness)
            now_utc = clock.get_simulated_now() or clock.now()
            if now_utc.tzinfo is None:
                now_utc = now_utc.replace(tzinfo=timezone.utc)
            age_minutes = (now_utc - computed_dt).total_seconds() / 60
            if age_minutes >= 120:
                return

            submitted_pi = inp.get("priced_in_score", 0) or 0
            override = inp.get("priced_in_override_justification")
            has_valid_override = isinstance(override, dict) and all(
                isinstance(val := override.get(k), str) and bool(val.strip())
                for k in ("override_reason", "why_stage1_wrong", "post_event_evidence")
            )
            if auto_pi_score >= 8 and decision in ("buy", "sell"):
                if has_valid_override:
                    logger.warning(
                        f"[{symbol}] Auto-PI score={auto_pi_score}/9 overridden with valid 3-field "
                        "priced_in_override_justification (logged for audit)."
                    )
                else:
                    errors.append(
                        f"AUTO-PI ENFORCEMENT BLOCK: Automated priced-in calculation "
                        f"scored {auto_pi_score}/9 (FedWatch+COT+Momentum). "
                        f"Score >= 8 indicates event is fully priced in. "
                        f"Decision must be WAIT. Cannot override without explicit "
                        f"priced_in_override_justification with all 3 fields."
                    )
            elif abs(submitted_pi - auto_pi_score) > 3 and decision in ("buy", "sell"):
                logger.warning(
                    f"[{symbol}] Priced-in score discrepancy: "
                    f"AI={submitted_pi}, Automated={auto_pi_score}. "
                    f"Gap > 3 recorded for audit."
                )
        except Exception as pi_enforcement_err:
            logger.warning(f"Auto-PI enforcement check failed (non-fatal): {pi_enforcement_err}")

    def normalize_semantic_factors(self, symbol: str, inp: dict) -> None:
        """Normalize aliases and prune mutually exclusive confluence factor claims."""
        factors = inp.get("confluence_factors")
        if not isinstance(factors, list):
            return
        factors = ["uncrowded_institutional_synergy" if f == "uncrowded_synergy_bonus" else f for f in factors]
        if "rsi_neutral" in factors and "momentum_expansion" in factors:
            logger.warning(
                f"[{symbol}] Contradictory factors detected ('rsi_neutral' and 'momentum_expansion'). "
                "Pruning 'rsi_neutral' to maintain semantic coherence."
            )
            factors = [f for f in factors if f != "rsi_neutral"]

        raw_bracket = str(inp.get("adopted_bracket") or "").upper().strip()
        entry_cond = inp.get("entry_condition")
        entry_type = str(entry_cond.get("type") or "").strip().lower() if isinstance(entry_cond, dict) else ""
        decision_low = str(inp.get("decision") or "").strip().lower()
        is_actionable_market = decision_low in ("buy", "sell") and entry_type == "market"
        if (
            raw_bracket in ("LONG_OPTION_A", "SHORT_OPTION_B")
            and "breakout_expansion" in factors
            and not is_actionable_market
        ):
            logger.warning(
                f"[{symbol}] Conflicting setup regime: adopted_bracket '{raw_bracket}' represents "
                "a zone pullback/range entry, but 'breakout_expansion' was claimed. "
                "Pruning 'breakout_expansion' to align with adopted bracket geometry."
            )
            factors = [f for f in factors if f != "breakout_expansion"]
        inp["confluence_factors"] = factors

    async def validate_actionable_scores_and_factors(
        self, ctx: Any, symbol: str, decision: str, inp: dict, errors: list[str]
    ) -> Optional[dict[str, Any]]:
        """Check verification ledger, score bounds, valid factors, and scorecard math."""
        if decision not in ("buy", "sell"):
            return None

        await ctx._auto_verify_position_sizing(symbol, decision, inp)
        ledger = getattr(ctx, "verification_ledger", None)
        if ledger is not None and not ledger.has_passed_evidence(symbol):
            return {
                "status": "rejected_verification_required",
                "errors": [
                    f"TRADE VERIFICATION GATE BLOCKED: You recommended {decision.upper()} {symbol}, "
                    f"but no passing RiskGate or PositionSize verification evidence was recorded in this cycle. "
                    f"You MUST call 'calculate_position_size' or 'get_optimal_intraday_levels' to compute and verify "
                    f"lot sizing, stop-loss, and take-profit bounds before submitting analysis."
                ],
                "error_classification": "UNVERIFIED_TRADE_PROPOSAL",
                "guidance": "Call 'calculate_position_size' now with exact parameters before calling submit_asset_analysis.",
            }

        conf_score = inp.get("confluence_score")
        if conf_score is None:
            errors.append(
                "confluence_score REQUIRED for buy/sell. "
                "Fill the CONFLUENCE SCORECARD in your system prompt "
                "and submit the TOTAL RAW SCORE. This field is mandatory for auto-execute."
            )
        elif conf_score < 5:
            errors.append(
                f"confluence_score {conf_score} is impossibly low for a buy/sell decision. "
                f"Score < 5 should result in 'avoid' decision, not 'buy'/'sell'."
            )
        if inp.get("priced_in_score") is None:
            errors.append("priced_in_score is REQUIRED for buy/sell decision. Must provide a valid 1-10 score.")

        factors = inp.get("confluence_factors", [])
        invalid_factors = [f for f in factors if f not in _VALID_CONFLUENCE_FACTORS]
        if invalid_factors:
            errors.append(
                f"Invalid confluence_factors detected: {invalid_factors}. Only use exact IDs from the prompt."
            )

        if inp.get("confluence_factors") and inp.get("confluence_score") is not None:
            declared_factors = inp["confluence_factors"]
            effective_point_map = await ctx._get_effective_factor_point_map()
            expected_from_factors = sum((effective_point_map.get(f, 0) for f in declared_factors))
            claimed_score = inp["confluence_score"]
            overclaim_gap = claimed_score - expected_from_factors
            effective_tolerance = FACTOR_CONSISTENCY_TOLERANCE
            if any(f in FACTORS_WITH_VARIABLE_WEIGHT for f in declared_factors):
                effective_tolerance += 1
            effective_tolerance += sum(v for f, v in _BONUS_FACTORS_BEYOND_CORE_14.items() if f in declared_factors)
            if overclaim_gap > effective_tolerance:
                errors.append(
                    f"FACTOR_SCORE_MISMATCH: confluence_factors {declared_factors} mathematically "
                    f"evaluate to only {expected_from_factors} points, but submitted confluence_score={claimed_score} "
                    f"(overclaim {overclaim_gap} > tolerance {effective_tolerance}). Re-evaluate your scorecard — "
                    f"the declared confluence_factors must substantiate your claimed score."
                )
        return None

    async def validate_external_factor_claims(
        self, ctx: Any, symbol: str, decision: str, factors: list, inp: dict, errors: list[str]
    ) -> None:
        """Verify fundamental_bias, cot_aligned, vix_ok, and liquidity_sweep_confirmed claims."""
        store = self._get_store()
        if factors and "fundamental_bias" in factors and decision in ("buy", "sell"):
            try:
                from monika.application.protocol.context_coherence import SYMBOL_CURRENCY_MAP

                pair_info = SYMBOL_CURRENCY_MAP.get(symbol)
                if pair_info:
                    brief_row_check = await store.get_latest_fundamental_brief(tx=ctx.session)
                    if brief_row_check and brief_row_check.structured_json:
                        b_data_check = json.loads(brief_row_check.structured_json)
                        conf_map = b_data_check.get("currency_confidence", {})
                        base_conf = conf_map.get(pair_info["base"], 0.5)
                        quote_conf = conf_map.get(pair_info["quote"], 0.5)
                        relevant_conf = max(base_conf, quote_conf)
                        if relevant_conf < 0.55:
                            errors.append(
                                f"FUNDAMENTAL_BIAS_LOW_CONFIDENCE: You claimed the 'fundamental_bias' factor "
                                f"(+2 points) but Stage 1 currency_confidence is only {relevant_conf:.2f} "
                                f"(< 0.55 threshold). Remove this factor from confluence_factors or provide "
                                f"independent confirmation (DXY, technical structure) to support the thesis."
                            )
            except Exception as e:
                logger.debug(f"fundamental_bias confidence check failed (non-fatal): {e}")

        if "cot_aligned" in factors and decision in ("buy", "sell"):
            cot_code = _SYMBOL_TO_COT_LOCAL.get(symbol)
            if cot_code:
                as_of = clock.now() if clock.is_simulated() else None
                cot_row = await store.get_latest_cot_report(market_code=cot_code, tx=ctx.session, as_of=as_of)
                if not cot_row or cot_row.report_date is None:
                    errors.append(
                        "COT_ALIGNED_NO_DATA: Factor 'cot_aligned' claimed (+1) but no COT data exists for this symbol. Remove this factor."
                    )
                else:
                    rep_dt = (
                        cot_row.report_date.replace(tzinfo=timezone.utc)
                        if cot_row.report_date.tzinfo is None
                        else cot_row.report_date
                    )
                    now_cot = clock.get_simulated_now() or clock.now()
                    if now_cot.tzinfo is None:
                        now_cot = now_cot.replace(tzinfo=timezone.utc)
                    days_old = (now_cot - rep_dt).days
                    if days_old > 10:
                        errors.append(
                            f"COT_ALIGNED_STALE: Factor 'cot_aligned' claimed (+1) but COT data is {days_old} days old (>10 days, considered stale/unreliable). Remove this factor from confluence_factors."
                        )

        if "vix_ok" in factors and decision in ("buy", "sell"):
            vix_close = await store.get_latest_vix_close(tx=ctx.session)
            if vix_close is not None:
                canon_sym = canonical_symbol(symbol)
                asset_cls = resolve_instrument_identity(canon_sym).asset_class
                is_safe_haven_asset = (
                    asset_cls == "COMMODITY" and not canon_sym.startswith(("XTI", "XBR", "WTI", "BRENT", "NG"))
                ) or (asset_cls == "FOREX" and not any(c in canon_sym for c in ("AUD", "NZD")))
                vix_limit = 35.0 if is_safe_haven_asset else 20.0
                if vix_close >= vix_limit:
                    errors.append(
                        f"VIX_OK_INVALID: Factor 'vix_ok' claimed (+1) but actual VIX={vix_close:.1f} (>={vix_limit:.0f}, elevated volatility regime for {asset_cls}). Remove this factor."
                    )

        if "liquidity_sweep_confirmed" in factors and decision in ("buy", "sell"):
            current_cs = int(inp.get("confluence_score") or 0)
            threshold = int(inp.get("effective_threshold") or DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE)
            try:
                from monika.application.analysis.calculators.liquidity_sweep_detector import detect_liquidity_sweep

                sweep_check = await detect_liquidity_sweep(ctx.session, symbol, ctx.settings)
                if not (sweep_check.get("structure_confirmed") and sweep_check.get("valid_for_direction") == decision):
                    if (current_cs - 2) >= threshold:
                        logger.info(
                            f"[{symbol}] Auto-pruning unconfirmed liquidity_sweep_confirmed: "
                            f"score {current_cs} - 2 = {current_cs - 2} still meets threshold {threshold}."
                        )
                        factors.remove("liquidity_sweep_confirmed")
                        inp["confluence_factors"] = factors
                        inp["confluence_score"] = current_cs - 2
                    else:
                        errors.append(
                            "LIQUIDITY_SWEEP_UNCONFIRMED: factor claimed (+2) but deterministic check "
                            "does not confirm a validated sweep+structure-shift for this direction."
                        )
            except Exception as e:
                logger.warning(f"[{symbol}] Liquidity sweep check failed (fail-closed): {e}")
                if (current_cs - 2) >= threshold:
                    factors.remove("liquidity_sweep_confirmed")
                    inp["confluence_factors"] = factors
                    inp["confluence_score"] = current_cs - 2
                else:
                    errors.append(
                        f"LIQUIDITY_SWEEP_UNCONFIRMED: verification failed ({e}); factor credit rejected fail-closed."
                    )

    async def validate_macro_and_volatility_gates(
        self, ctx: Any, symbol: str, decision: str, inp: dict, errors: list[str]
    ) -> None:
        """Run macro alignment warning and volatility squeeze / structural limit gate."""
        try:
            edge_cfg = ctx.settings.get("trading", {}).get("edge_strategy", {})
            if edge_cfg.get("macro_bias", {}).get("enabled", True):
                from monika.application.analysis.calculators.macro_bias_filter import evaluate_macro_alignment

                macro_check = await evaluate_macro_alignment(ctx.session, symbol, decision, ctx.settings)
                if macro_check.get("strong_conflict"):
                    logger.warning(f"MACRO BIAS WARNING for {symbol}: {'; '.join(macro_check['reasons'])}")

            if edge_cfg.get("volatility_regime", {}).get("enabled", True) and decision in ("buy", "sell"):
                from monika.application.analysis.calculators.technical_regime_calculator import (
                    compute_bollinger_donchian_chop,
                )

                chop = await compute_bollinger_donchian_chop(ctx.session, symbol, "H4", ctx.settings)
                if chop.get("chop_block"):
                    self._apply_squeeze_structural_rule(symbol, decision, inp, chop, errors)
        except Exception as e:
            logger.exception(f"[{symbol}] Mechanical gates failed (fail-closed): {e}")
            errors.append(f"MECHANICAL GATE ERROR (fail-closed): {e}")

    def _apply_squeeze_structural_rule(
        self, symbol: str, decision: str, inp: dict, chop: dict, errors: list[str]
    ) -> None:
        entry_cond = inp.get("entry_condition") or {}
        cond_type = ""
        cond_price = None
        if isinstance(entry_cond, dict):
            cond_type = str(entry_cond.get("type", "")).lower()
            cond_price = (
                entry_cond.get("price")
                or entry_cond.get("entry_price")
                or entry_cond.get("price_high")
                or entry_cond.get("price_low")
                or entry_cond.get("level")
                or inp.get("entry_price")
            )
        elif isinstance(entry_cond, str):
            cond_type = entry_cond.lower()
            cond_price = inp.get("entry_price") or inp.get("stop_loss")

        limit_keywords = (
            "limit",
            "order_block",
            "ob",
            "fvg",
            "pullback",
            "pending",
            "structural",
            "rejection",
            "breakout",
            "sweep",
        )
        is_limit_type = any(t in cond_type for t in limit_keywords)
        conf_score = int(inp.get("confluence_score", 0) or 0)
        is_structural_limit = is_limit_type and bool(cond_price) and conf_score >= 5
        cand_price = cond_price or inp.get("entry_price")
        if is_structural_limit:
            logger.info(
                f"[{symbol}] Volatility squeeze detected ({chop.get('reason')}), "
                f"allowing structural entry ({cond_type}) with confluence {conf_score}."
            )
        elif conf_score >= 5 and decision in ("buy", "sell") and cand_price:
            inp["entry_condition"] = {
                "type": "limit",
                "price": float(cand_price),
                "detail": f"Structural limit entry in squeeze ({chop.get('reason')}) with confluence {conf_score}",
            }
            logger.info(
                f"[{symbol}] Volatility squeeze: auto-adapted market entry to structural limit at {cand_price} (confluence={conf_score})."
            )
        else:
            errors.append(
                f"VOLATILITY REGIME GATE: {chop.get('reason')} — market order in squeeze is prone to chop. "
                f"Specify a structural limit/pullback/breakout entry condition at a confirmed level (OB/FVG/sweep) with confluence >= 5, or submit decision='wait'."
            )

    async def cross_validate_and_cap_uplift(
        self,
        ctx: Any,
        symbol: str,
        decision: str,
        rationale: str,
        entry_price: Optional[float],
        sl_price: Optional[float],
        tp_price: Optional[float],
        inp: dict,
        errors: list[str],
    ) -> tuple[str, Optional[str], Optional[float]]:
        """Run specialist/brief/SSVP cross-checks and deterministic confluence uplift cap."""
        await ctx._enforce_specialist_and_threshold_checks(symbol, decision, rationale, inp, errors)

        brief_row = None
        rationale, brief_row = await ctx._cross_validate_priced_in(
            symbol=symbol,
            decision=decision,
            rationale=rationale,
            inp=inp,
            errors=errors,
            brief_row=brief_row,
        )
        rationale = await ctx._cross_validate_directional_coherence(
            symbol=symbol,
            decision=decision,
            rationale=rationale,
            inp=inp,
            errors=errors,
            brief_row=brief_row,
        )
        context_snapshot_id, context_cds_score = await ctx._validate_ssvp_and_context_drift(
            symbol=symbol,
            decision=decision,
            rationale=rationale,
            inp=inp,
            errors=errors,
        )

        if decision in ("buy", "sell") and inp.get("confluence_score"):
            rationale = await self._enforce_uplift_cap(
                ctx, symbol, decision, rationale, entry_price, sl_price, tp_price, inp, errors
            )
        return rationale, context_snapshot_id, context_cds_score

    async def _enforce_uplift_cap(
        self,
        ctx: Any,
        symbol: str,
        decision: str,
        rationale: str,
        entry_price: Optional[float],
        sl_price: Optional[float],
        tp_price: Optional[float],
        inp: dict,
        errors: list[str],
    ) -> str:
        from monika.application.analysis.calculators.confluence_calculator import calculate_confluence

        submitted_score = inp["confluence_score"]
        specialist_biases = await self._resolve_specialist_biases(ctx, symbol)
        try:
            det_calc = await calculate_confluence(
                ctx.session,
                symbol,
                decision,
                entry_price,
                sl_price,
                tp_price,
                settings=ctx.settings,
                confluence_factors=inp.get("confluence_factors", []),
                specialist_biases=specialist_biases,
            )
        except TypeError:
            det_calc = await calculate_confluence(
                ctx.session,
                symbol,
                decision,
                entry_price,
                sl_price,
                tp_price,
                settings=ctx.settings,
                confluence_factors=inp.get("confluence_factors", []),
            )
        det_score = det_calc.get("computed_score", 0)
        non_det_uplift = submitted_score - det_score
        hard_block_uplift = 6
        soft_warn_uplift = 3

        if non_det_uplift > hard_block_uplift:
            max_allowable = det_score + soft_warn_uplift
            errors.append(
                f"Non-deterministic score uplift EXTREME: reported={submitted_score}, "
                f"verified_base={det_score} (recomputed at submission time), uplift={non_det_uplift} > "
                f"hard-block threshold {hard_block_uplift}. Max allowable reported score is {max_allowable}/{DEFAULT_MAX_CONFLUENCE_SCORE}. "
                f"Review each non-deterministic factor claim, reduce confluence_score to <= {max_allowable}, "
                f"or submit decision='wait'."
            )
        elif non_det_uplift > soft_warn_uplift:
            effective_score = det_score + soft_warn_uplift
            logger.warning(
                f"[{symbol}] Confluence uplift soft-warning: reported={submitted_score}, verified_base={det_score}, uplift={non_det_uplift}. Capping effective_score to {effective_score} for threshold re-validation."
            )
            try:
                from monika.application.analysis.calculators.unified_threshold_calculator import (
                    compute_unified_confluence_threshold,
                )

                recheck_threshold, _ = await compute_unified_confluence_threshold(ctx.session, symbol, ctx.settings)
                if effective_score < recheck_threshold:
                    errors.append(
                        f"Non-deterministic score uplift ({non_det_uplift}) capped effective_score to {effective_score}/{DEFAULT_MAX_CONFLUENCE_SCORE}, which is BELOW the required threshold ({recheck_threshold}). Reported score {submitted_score} cannot be trusted at face value for this decision. Submit WAIT instead, or provide additional deterministic evidence."
                    )
            except Exception as e:
                logger.debug(f"Unified threshold recheck for uplift cap failed (non-fatal): {e}")
            rationale = (
                rationale
                + f"\n\n[SYSTEM NOTE: Deterministic re-check at submission time scored {det_score}/{DEFAULT_MAX_CONFLUENCE_SCORE} vs reported {submitted_score}/{DEFAULT_MAX_CONFLUENCE_SCORE} (delta={non_det_uplift}). Effective score capped at {effective_score}/{DEFAULT_MAX_CONFLUENCE_SCORE} for threshold validation; flagged for audit.]"
            )
            inp["rationale"] = rationale
        return rationale

    async def _resolve_specialist_biases(self, ctx: Any, symbol: str) -> Optional[dict[str, Any]]:
        biases = getattr(ctx, "specialist_biases", None)
        if isinstance(biases, dict) and biases:
            return biases
        from monika.application.analysis.stages.per_asset.evaluation_context import get_active_evaluation_context

        active_ctx = get_active_evaluation_context(symbol)
        if active_ctx is not None and active_ctx.specialist_biases:
            return active_ctx.specialist_biases
        try:
            store = self._get_store()
            for b_key in (f"pending_specialist_biases_{symbol}", f"specialist_disagreement_{symbol}"):
                b_val = await store.get_system_config_value(b_key, tx=ctx.session)
                if b_val:
                    parsed = json.loads(b_val)
                    if isinstance(parsed, dict):
                        resolved = parsed.get("biases") if "biases" in parsed else parsed
                        if isinstance(resolved, dict) and resolved:
                            return resolved
        except Exception:
            return None
        return None


def datetime_from_iso(iso_val: str):
    from datetime import datetime

    dt = datetime.fromisoformat(iso_val)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt
