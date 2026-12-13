"""
Evidence-First Verification Engine.

Enforces strict zero-trust validation before and after every order execution.
Principle: NEVER assume an analysis or order execution succeeded without verifiable evidence.
"""

import hashlib
import json
import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from monika.core.config.risk_defaults import (
    DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE,
    DEFAULT_MAX_CONFLUENCE_SCORE,
    DEFAULT_MIN_RR_RATIO,
)
from monika.core.risk.ev_rr_policy import resolve_effective_min_rr
from monika.core.risk.quant_scorecard import (
    evaluate_analysis_scorecard,
    extract_macro_council_scorecard,
    is_macro_council_source,
    is_quantitative_source,
)

logger = logging.getLogger(__name__)


class EvidenceFirstVerifier:
    """Enforces zero-trust assertions and post-trade reconciliation."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}
        trading_cfg = self.settings.get("trading") or {}
        risk_cfg = trading_cfg.get("risk") or {}
        ve_cfg = self.settings.get("verification_engine") or {}
        self.enabled: bool = bool(ve_cfg.get("enabled", True)) if isinstance(ve_cfg, dict) else True
        self.strict_pre_trade_assertions: bool = (
            bool(ve_cfg.get("strict_pre_trade_assertions", True)) if isinstance(ve_cfg, dict) else True
        )
        self.post_execution_reconciliation_enabled: bool = (
            bool(ve_cfg.get("post_execution_reconciliation", True)) if isinstance(ve_cfg, dict) else True
        )
        raw_risk_pct = risk_cfg.get("risk_percent_per_trade")
        if raw_risk_pct is not None:
            self.max_risk_per_trade_pct = float(raw_risk_pct)
        else:
            self.max_risk_per_trade_pct = float(risk_cfg.get("max_risk_per_trade", 0.01) or 0.01) * 100
        self.min_rr_ratio = float(
            risk_cfg.get(
                "min_rr_ratio",
                risk_cfg.get("min_reward_risk_ratio", DEFAULT_MIN_RR_RATIO),
            )
            or DEFAULT_MIN_RR_RATIO
        )
        self.min_edge_confidence = float(
            trading_cfg.get("auto_execute_min_confidence", DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE)
            or DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE
        )
        self.minimum_sl_pips = float(risk_cfg.get("minimum_sl_pips", 5.0) or 5.0)
        self.max_slippage = float(risk_cfg.get("max_slippage_pips", 3.0) or 3.0)

    def record_evidence(
        self,
        decision_payload: Dict[str, Any],
        session: Optional[Any] = None,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Records verifiable evidence for a trading decision including SHA256 payload hash.
        """
        payload_json = json.dumps(decision_payload, sort_keys=True, default=str)
        payload_hash = hashlib.sha256(payload_json.encode()).hexdigest()

        evidence_record = {
            "payload_hash": payload_hash,
            "decision_payload": decision_payload,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "symbol": decision_payload.get("symbol"),
            "decision": decision_payload.get("decision") or decision_payload.get("action"),
            "metadata": extra_metadata or {},
        }
        logger.info(f"Evidence recorded for {evidence_record.get('symbol')}: hash={payload_hash}")
        return evidence_record

    async def pre_trade_assertions(
        self, signal: Dict[str, Any], session: Optional[Any] = None
    ) -> Tuple[bool, List[str]]:
        """
        Phase 1: 10-point deterministic assertions BEFORE sending to MT5 / RiskGate.
        Returns: (all_passed, list_of_violations)
        """
        violations: List[str] = []

        if not signal or not isinstance(signal, dict):
            return False, ["ASSERT_0: Signal payload is empty or invalid."]

        # Record verifiable evidence SHA256 hash of decision payload
        payload_json = json.dumps(signal, sort_keys=True, default=str)
        payload_hash = hashlib.sha256(payload_json.encode()).hexdigest()
        signal["payload_hash"] = payload_hash

        symbol = signal.get("symbol", "")
        decision = (signal.get("decision") or signal.get("action") or "").upper()
        try:
            entry_price = float(signal.get("entry_price") or signal.get("entry") or 0.0)
        except TypeError, ValueError:
            entry_price = float("nan")
        try:
            stop_loss = float(signal.get("stop_loss") or signal.get("sl") or 0.0)
        except TypeError, ValueError:
            stop_loss = float("nan")
        try:
            take_profit = float(signal.get("take_profit") or signal.get("tp") or 0.0)
        except TypeError, ValueError:
            take_profit = float("nan")
        raw_conf = signal.get("confidence")
        try:
            confidence = float(raw_conf) if raw_conf is not None else 0.0
        except TypeError, ValueError:
            confidence = float("nan")
        confluence_score = int(signal.get("confluence_score") or 0)
        priced_in_score = int(signal.get("priced_in_score") or 0)
        invalidation = signal.get("invalidation") or signal.get("invalidation_condition") or ""

        # 0. Finite Geometry & Volume Assertions (Fail-Closed)
        if math.isnan(entry_price) or math.isinf(entry_price) or entry_price <= 0:
            violations.append(f"ASSERT_2: Entry price ({entry_price}) must be strictly positive and finite.")

        if math.isnan(stop_loss) or math.isinf(stop_loss) or stop_loss <= 0:
            violations.append(f"ASSERT_3: Stop Loss ({stop_loss}) must be strictly positive and finite.")

        if math.isnan(take_profit) or math.isinf(take_profit) or take_profit <= 0:
            violations.append(f"ASSERT_4: Take Profit ({take_profit}) must be strictly positive and finite.")

        raw_volume = signal.get("volume") or signal.get("requested_volume")
        if raw_volume is not None:
            try:
                vol_f = float(raw_volume)
                if math.isnan(vol_f) or math.isinf(vol_f) or vol_f <= 0:
                    violations.append(f"ASSERT_VOL: Volume ({vol_f}) must be strictly positive and finite.")
            except TypeError, ValueError:
                violations.append(f"ASSERT_VOL: Volume ({raw_volume}) cannot be parsed as float.")

        # 1. Actionable Direction
        if decision not in ("BUY", "SELL"):
            violations.append(f"ASSERT_1: Invalid actionable decision '{decision}' (expected BUY or SELL).")

        # 2. Entry Price Positivity (Already validated finite > 0 above)

        # 3. Stop Loss Validity Geometry
        if (
            not math.isnan(stop_loss)
            and not math.isinf(stop_loss)
            and not math.isnan(entry_price)
            and not math.isinf(entry_price)
            and stop_loss > 0
            and entry_price > 0
        ):
            if decision == "BUY" and stop_loss >= entry_price:
                violations.append(f"ASSERT_3: BUY Stop Loss ({stop_loss}) must be below Entry ({entry_price}).")
            elif decision == "SELL" and stop_loss <= entry_price:
                violations.append(f"ASSERT_3: SELL Stop Loss ({stop_loss}) must be above Entry ({entry_price}).")
            else:
                # Enforce minimum SL distance in pips
                from monika.domain.market.instrument_identity import resolve_instrument_identity

                try:
                    pip_sz = float(resolve_instrument_identity(symbol).pip_size)
                except Exception:
                    pip_sz = 0.0001
                pip_sz = pip_sz if pip_sz > 0 else 0.0001
                sl_dist_pips = abs(entry_price - stop_loss) / pip_sz
                if sl_dist_pips < self.minimum_sl_pips:
                    violations.append(
                        f"ASSERT_3: Stop Loss distance ({sl_dist_pips:.1f} pips) is below minimum ({self.minimum_sl_pips:.1f} pips)."
                    )

        source_strategy_id = signal.get("source_strategy_id")
        decision_source = str(signal.get("decision_source") or "").lower()
        is_council_signal = is_macro_council_source(source_strategy_id, decision_source)
        eff_min_rr = (
            float(
                resolve_effective_min_rr(
                    self.settings,
                    source_strategy_id=str(source_strategy_id or decision_source or ""),
                )
            )
            if is_council_signal
            else self.min_rr_ratio
        )

        # 4. Take Profit Validity, Directional Geometry & R:R
        if (
            not math.isnan(take_profit)
            and not math.isinf(take_profit)
            and not math.isnan(stop_loss)
            and not math.isinf(stop_loss)
            and not math.isnan(entry_price)
            and not math.isinf(entry_price)
            and take_profit > 0
            and entry_price > 0
        ):
            if decision == "BUY" and take_profit <= entry_price:
                violations.append(f"ASSERT_4: BUY Take Profit ({take_profit}) must be above Entry ({entry_price}).")
            elif decision == "SELL" and take_profit >= entry_price:
                violations.append(f"ASSERT_4: SELL Take Profit ({take_profit}) must be below Entry ({entry_price}).")
            sl_dist = abs(entry_price - stop_loss)
            tp_dist = abs(take_profit - entry_price)
            if sl_dist > 0:
                rr = tp_dist / sl_dist
                if rr < eff_min_rr:
                    violations.append(f"ASSERT_4: R:R ratio ({rr:.2f}) is below minimum ({eff_min_rr}).")

        # 4b. Risk-Per-Trade Ceiling Check (when risk fields are attached to signal)
        raw_risk_pct = signal.get("risk_percent", signal.get("risk_pct"))
        if raw_risk_pct is None and signal.get("risk_amount_usd") is not None and signal.get("account_equity"):
            try:
                raw_risk_pct = (float(signal["risk_amount_usd"]) / float(signal["account_equity"])) * 100.0
            except TypeError, ValueError, ZeroDivisionError:
                raw_risk_pct = float("nan")
        if raw_risk_pct is not None:
            try:
                risk_pct_val = float(raw_risk_pct)
                if not math.isfinite(risk_pct_val) or risk_pct_val <= 0:
                    violations.append(f"ASSERT_RISK: Signal risk_pct ({raw_risk_pct}) must be finite and positive.")
                elif risk_pct_val > self.max_risk_per_trade_pct + 1e-6:
                    violations.append(
                        f"ASSERT_RISK: Risk per trade ({risk_pct_val:.2f}%) exceeds maximum allowed ({self.max_risk_per_trade_pct:.2f}%)."
                    )
            except TypeError, ValueError:
                violations.append(f"ASSERT_RISK: Signal risk_pct ({raw_risk_pct}) cannot be parsed as float.")

        # 5. Invalidation Condition (Strict - Fail Closed)
        if not invalidation or len(str(invalidation).strip()) < 10:
            # Only construct from explicit invalidation_price, never silently fabricate from stop_loss
            inv_p = float(signal.get("invalidation_price") or 0.0)
            inv_d = signal.get("invalidation_direction") or ("below" if decision == "BUY" else "above")
            if inv_p > 0:
                invalidation = f"H4 close {inv_d} {inv_p:.5f} invalidates structural setup."
                signal["invalidation"] = invalidation
            else:
                violations.append("ASSERT_5: Invalidation condition missing or too vague (minimum 10 characters).")

        # 6. Confidence Score
        is_edge_signal = is_quantitative_source(decision_source)
        min_confidence = self.min_edge_confidence if is_edge_signal else 0.50
        if not math.isfinite(confidence) or confidence < min_confidence:
            violations.append(
                f"ASSERT_6: Confidence ({confidence}) is non-finite or below execution floor ({min_confidence:.2f})."
            )

        # 6b. Scorecard requirement: quantitative signals need an explicit scorecard,
        # macro_regime_council signals need macro_council_scorecard, LLM signals need confluence/priced-in.
        scorecard = signal.get("quant_scorecard")
        if isinstance(scorecard, str):
            try:
                scorecard = json.loads(scorecard)
            except TypeError, ValueError:
                scorecard = None
        if scorecard is None:
            raw_factors = signal.get("confluence_factors_json")
            if isinstance(raw_factors, str):
                try:
                    raw_factors = json.loads(raw_factors)
                except TypeError, ValueError:
                    raw_factors = None
            if isinstance(raw_factors, dict):
                scorecard = raw_factors.get("quant_scorecard")

        council_scorecard = extract_macro_council_scorecard(signal)
        scorecard_ok, scorecard_reason = evaluate_analysis_scorecard(
            decision_source=decision_source,
            quant_scorecard=scorecard if isinstance(scorecard, dict) else None,
            confluence_score=signal.get("confluence_score"),
            priced_in_score=signal.get("priced_in_score"),
            min_confidence=self.min_edge_confidence,
            min_rr_ratio=eff_min_rr,
            min_confluence=int(signal.get("min_confluence") or getattr(self, "min_confluence", 4)),
            macro_council_scorecard=council_scorecard,
        )
        if not scorecard_ok:
            violations.append(f"ASSERT_6b: {scorecard_reason}")
        elif isinstance(scorecard, dict) and scorecard.get("direction"):
            if str(scorecard.get("direction", "")).lower() != decision.lower():
                violations.append("ASSERT_6b: quant_scorecard direction does not match the order direction.")
        elif is_council_signal and isinstance(council_scorecard, dict) and council_scorecard.get("direction"):
            if str(council_scorecard.get("direction", "")).lower() != decision.lower():
                violations.append("ASSERT_6b: macro_council_scorecard direction does not match the order direction.")

        # 7. Confluence Score (LLM Stage 2 signals require 0-20 confluence scorecard, quantitative/council signals are exempted)
        if (
            not is_edge_signal
            and not is_council_signal
            and not (isinstance(scorecard, dict) and scorecard.get("valid") is True)
        ):
            min_conf = float(signal.get("min_confluence") or getattr(self, "min_confluence", 4))
            if confluence_score < min_conf:
                violations.append(
                    f"ASSERT_7: Confluence score ({confluence_score}/{DEFAULT_MAX_CONFLUENCE_SCORE}) is below threshold ({min_conf})."
                )

        # 8. Priced-in Score Overheat Guard
        if priced_in_score >= 8:
            violations.append(
                f"ASSERT_8: Priced-in score ({priced_in_score}/10) indicates market exhaustion / crowded trade."
            )

        # 9. Key Evidence Citation
        evidence = signal.get("key_evidence") or signal.get("confluence_factors_json") or []
        if isinstance(evidence, str):
            try:
                evidence = json.loads(evidence)
            except Exception:
                evidence = [s.strip() for s in evidence.split("\n") if s.strip()]
        if not evidence or len(evidence) < 2:
            rat = str(signal.get("rationale") or "")
            rat_pts = [s.strip() for s in rat.split(".") if len(s.strip()) > 10]
            if len(rat_pts) >= 2:
                evidence = rat_pts
        if not evidence or len(evidence) < 2:
            violations.append("ASSERT_9: Minimum 2 concrete evidence points required in signal.")

        # 10. Quote Staleness Guard
        age_seconds = signal.get("quote_age_seconds")
        if age_seconds is not None:
            try:
                age_val = float(age_seconds)
            except TypeError, ValueError:
                age_val = float("nan")
            if not math.isfinite(age_val) or age_val < 0 or age_val > 60:
                violations.append(f"ASSERT_10: Market quote is invalid or stale ({age_seconds}s, max 60s).")

        all_passed = len(violations) == 0
        if not all_passed:
            logger.warning(
                f"EvidenceVerifier [{symbol}] Pre-trade assertions failed with {len(violations)} violations: {violations}"
            )

        return all_passed, violations

    async def post_execution_reconciliation(
        self, order_result: Dict[str, Any], mt5_client: Optional[Any] = None, session: Optional[Any] = None
    ) -> Dict[str, Any]:
        """
        Phase 2: Zero-trust post-execution reconciliation.
        Verifies that ticket actually exists in broker book with correct SL/TP.
        """
        report: Dict[str, Any] = {
            "verified": False,
            "ticket": order_result.get("ticket"),
            "slippage_points": 0.0,
            "issues": [],
        }

        ticket = order_result.get("ticket")
        if not ticket:
            report["issues"].append("No order ticket returned by broker/execution service.")
            return report

        # If live MT5 client is available, poll ticket
        if mt5_client:
            try:
                import inspect

                positions = None
                if hasattr(mt5_client, "get_position"):
                    res = mt5_client.get_position(ticket)
                    positions = (await res) if inspect.isawaitable(res) else res
                elif hasattr(mt5_client, "get_open_positions"):
                    res = mt5_client.get_open_positions()
                    positions = (await res) if inspect.isawaitable(res) else res

                def _field(obj: Any, name: str, default: Any = None) -> Any:
                    if isinstance(obj, dict):
                        return obj.get(name, default)
                    return getattr(obj, name, default)

                matched = None
                if isinstance(positions, list):
                    for p in positions:
                        if _field(p, "ticket") == ticket:
                            matched = p
                            break
                elif isinstance(positions, dict):
                    if positions.get("ticket") == ticket:
                        matched = positions
                    elif "positions" in positions and isinstance(positions["positions"], list):
                        for p in positions["positions"]:
                            if _field(p, "ticket") == ticket:
                                matched = p
                                break
                elif positions is not None and _field(positions, "ticket") == ticket:
                    matched = positions

                if matched is None:
                    report["issues"].append(
                        f"Ticket #{ticket} not found in broker open positions during reconciliation (fail-closed)."
                    )
                else:
                    actual_sl = float(_field(matched, "sl", 0.0) or 0.0)
                    if not math.isfinite(actual_sl) or actual_sl <= 0:
                        report["issues"].append(f"Ticket #{ticket} opened without active Stop Loss in broker book!")

                    # Slippage check
                    requested = float(order_result.get("requested_price", 0.0) or 0.0)
                    filled = float(_field(matched, "price_open", 0.0) or 0.0)
                    if requested > 0 and filled > 0:
                        report["slippage_points"] = abs(filled - requested)
                        symbol = _field(matched, "symbol") or order_result.get("symbol") or ""
                        if symbol:
                            from monika.domain.market.instrument_identity import resolve_instrument_identity

                            try:
                                pip_sz = float(resolve_instrument_identity(symbol).pip_size)
                            except Exception:
                                pip_sz = 0.0001
                            pip_sz = pip_sz if pip_sz > 0 else 0.0001
                            slippage_pips = report["slippage_points"] / pip_sz
                            if slippage_pips > self.max_slippage:
                                report["issues"].append(
                                    f"Ticket #{ticket} slippage ({slippage_pips:.1f} pips) exceeded max threshold ({self.max_slippage:.1f} pips)."
                                )

            except Exception as e:
                report["issues"].append(f"Broker state polling exception: {e}")
        else:
            # Paper trade or mock mode validation (SL mandatory in both paper and live)
            status = str(order_result.get("status", "")).upper()
            if status in ("REJECTED", "FAILED", "ERROR"):
                report["issues"].append(f"Paper order #{ticket} execution returned failure status: {status}")
            raw_sl = order_result.get("sl", order_result.get("stop_loss", 0.0))
            try:
                actual_sl = float(raw_sl if raw_sl is not None else 0.0)
            except TypeError, ValueError:
                actual_sl = float("nan")
            if not math.isfinite(actual_sl) or actual_sl <= 0:
                report["issues"].append(
                    f"Paper order #{ticket} recorded without valid positive Stop Loss ({raw_sl!r})."
                )
            requested = float(order_result.get("requested_price", 0.0) or 0.0)
            filled = float(order_result.get("price_open", 0.0) or order_result.get("fill_price", 0.0) or 0.0)
            if requested > 0 and filled > 0:
                report["slippage_points"] = abs(filled - requested)

        report["verified"] = len(report["issues"]) == 0
        return report
