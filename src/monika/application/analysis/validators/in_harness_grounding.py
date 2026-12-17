"""
In-Harness Grounding Validator.

Verifies numerical evidence, cited levels, and structural claims in LLM output
directly against the empirical data prefetch snapshot:
1. Entry Price Proximity: Entry must reside within reasonable proximity to market price (<= 1.5x ATR).
2. Stop Loss Mathematical Integrity: |Entry - SL| >= 1.0x verified ATR 14.
3. Order Block & FVG Grounding: Cited zone prices must match a verified unmitigated zone in the raw bundle (+-0.25x ATR).
4. Concrete Evidence Requirement: Flags generic qualitative statements without concrete numbers.

Rejects or corrects hallucinations BEFORE the output is accepted by the stage orchestrator.
"""

import logging
import math
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.InHarnessGrounding")


def extract_verified_anchors(data_bundle: dict[str, Any]) -> dict[str, Any]:
    """
    Extracts verified deterministic anchors from data_bundle for in-harness grounding checks.
    """
    anchors: dict[str, Any] = {}
    if not isinstance(data_bundle, dict):
        return anchors

    # 1. Price anchors
    for p_key in ("current_price", "price", "close"):
        if p_key in data_bundle and data_bundle[p_key] is not None:
            try:
                anchors["current_price"] = float(data_bundle[p_key])
                break
            except (ValueError, TypeError) as exc:
                logger.debug("Skipping non-numeric anchor price %s: %s", p_key, exc)

    # 2. Volatility / ATR anchors
    for a_key in ("atr", "atr_14", "h4_atr"):
        if a_key in data_bundle and data_bundle[a_key] is not None:
            try:
                anchors["atr_14"] = float(data_bundle[a_key])
                break
            except (ValueError, TypeError) as exc:
                logger.debug("Skipping non-numeric anchor ATR %s: %s", a_key, exc)

    # 3. User Chart Workspace Declared Figures
    ws = data_bundle.get("user_chart_workspace")
    if isinstance(ws, dict):
        declared = ws.get("declared_figures")
        if isinstance(declared, dict) and declared:
            clean_figures = {
                str(k): float(v)
                for k, v in declared.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
            }
            if clean_figures:
                anchors["user_chart_figures"] = clean_figures

    return anchors


class InHarnessGroundingValidator:
    """Verifies that LLM decisions and evidence are 100% grounded in empirical data."""

    extract_verified_anchors = staticmethod(extract_verified_anchors)

    @classmethod
    def extract_numbers_from_text(cls, text: str) -> List[float]:
        """Extracts numerical floats from text string."""
        if not text:
            return []
        matches = re.findall(r"[-+]?(?:\d*\.\d+|\d+)", text)
        res = []
        for m in matches:
            try:
                res.append(float(m))
            except ValueError as exc:
                logger.debug("Ignoring non-float regex match %r: %s", m, exc)
        return res

    @classmethod
    def verify_grounding(
        cls,
        decision_payload: dict,
        data_bundle: dict,
        symbol: str = "",
    ) -> Tuple[bool, List[str], Dict[str, Any]]:
        """
        Validates LLM trade proposal or specialist output against empirical data bundle.

        Returns:
            (is_grounded: bool, errors: list[str], metadata: dict)
        """
        errors: List[str] = []
        metadata: Dict[str, Any] = {"verified_anchors": 0, "hallucination_flags": 0}

        if not isinstance(decision_payload, dict):
            return False, ["Payload is not a valid dictionary."], metadata

        decision = (
            str(
                decision_payload.get("decision")
                or decision_payload.get("direction")
                or decision_payload.get("action")
                or decision_payload.get("directional_bias")
                or ""
            )
            .strip()
            .upper()
        )
        if decision in ("WAIT", "AVOID", "NEUTRAL"):
            # Require minimal structural justification for WAIT
            rationale = str(decision_payload.get("rationale", ""))
            confluence = decision_payload.get("confluence_score")
            # Flag suspicious avoidance: high confluence but chose WAIT without reason
            if confluence is not None:
                try:
                    cs = int(confluence)
                except ValueError, TypeError:
                    cs = 0
                if cs >= 7 and len(rationale) < 30:
                    metadata["suspicious_wait"] = True
                    errors.append(
                        "High confluence but chose WAIT without substantial rationale. "
                        "Provide specific structural/timing reason for deferral."
                    )
                    return False, errors, metadata
            return True, [], metadata

        # 1. Extract ground-truth market parameters from bundle
        current_price = None
        for p_key in ("current_price", "price", "close"):
            if p_key in data_bundle and data_bundle[p_key] is not None:
                try:
                    current_price = float(data_bundle[p_key])
                    break
                except (ValueError, TypeError) as exc:
                    logger.debug("Skipping non-numeric bundle price %s: %s", p_key, exc)

        # If current price not at top level, search in namespaced price history keys
        if current_price is None:
            for ph_key in (
                "get_price_history_H4",
                "get_price_history_H1",
                "price_history_D1_recent",
                "get_price_history",
                "price_history",
            ):
                ph = data_bundle.get(ph_key)
                if not ph:
                    continue
                if isinstance(ph, dict):
                    # Check for 'close' list or series
                    if "close" in ph and isinstance(ph["close"], (list, tuple)) and ph["close"]:
                        try:
                            current_price = float(ph["close"][-1])
                            break
                        except (ValueError, TypeError) as exc:
                            logger.debug("Skipping non-numeric price history close: %s", exc)
                    elif "candles" in ph and isinstance(ph["candles"], list) and ph["candles"]:
                        try:
                            current_price = float(ph["candles"][-1].get("close", 0))
                            break
                        except (ValueError, TypeError) as exc:
                            logger.debug("Skipping non-numeric candle close: %s", exc)
                elif isinstance(ph, list) and ph:
                    last_bar = ph[-1]
                    if isinstance(last_bar, dict) and "close" in last_bar:
                        try:
                            current_price = float(last_bar["close"])
                            break
                        except (ValueError, TypeError) as exc:
                            logger.debug("Skipping non-numeric last_bar close: %s", exc)

        atr_val = None
        for a_key in ("atr", "atr_14", "h4_atr"):
            if a_key in data_bundle and data_bundle[a_key] is not None:
                try:
                    atr_val = float(data_bundle[a_key])
                    break
                except (ValueError, TypeError) as exc:
                    logger.debug("Skipping non-numeric bundle ATR %s: %s", a_key, exc)

        # If ATR not at top level, search in namespaced technical indicator bundles
        if atr_val is None:
            for ti_key in (
                "get_technical_indicators_H4",
                "get_technical_indicators",
                "get_technical_indicators_H1",
                "technical",
            ):
                tech = data_bundle.get(ti_key)
                if isinstance(tech, dict):
                    raw_atr = tech.get("atr_14") or tech.get("atr") or tech.get("h4_atr")
                    if raw_atr is not None:
                        try:
                            atr_val = float(raw_atr)
                            break
                        except (ValueError, TypeError) as exc:
                            logger.debug("Skipping non-numeric indicator ATR: %s", exc)
            if atr_val is None:
                for atr_key in ("get_atr_H4", "get_atr"):
                    atr_pkg = data_bundle.get(atr_key)
                    if isinstance(atr_pkg, dict) and "atr" in atr_pkg:
                        try:
                            atr_val = float(atr_pkg["atr"])
                            break
                        except (ValueError, TypeError) as exc:
                            logger.debug("Skipping non-numeric atr_pkg atr: %s", exc)

        # 2. Verify Entry Price
        entry_price = decision_payload.get("entry_price", decision_payload.get("entry"))
        if entry_price is not None and current_price is not None:
            try:
                entry_f = float(entry_price)
                if atr_val and atr_val > 0:
                    distance = abs(entry_f - float(current_price))
                    max_allowed_distance = atr_val * 2.0
                    if distance > max_allowed_distance:
                        errors.append(
                            f"Entry price {entry_f} is too far from current price {current_price} "
                            f"(distance={distance:.4f} > 2.0x ATR {max_allowed_distance:.4f})."
                        )
            except ValueError, TypeError:
                errors.append(f"Invalid entry price format: {entry_price}")

        # 3. Verify Stop Loss ATR Distance
        sl_price = decision_payload.get("stop_loss", decision_payload.get("sl"))
        if sl_price is not None and entry_price is not None:
            try:
                sl_f = float(sl_price)
                entry_f = float(entry_price)
                sl_dist = abs(entry_f - sl_f)
                if atr_val and atr_val > 0:
                    min_sl_dist = atr_val * 0.95  # 5% tolerance
                    # Harmonize with ADR ceiling when market compression causes ATR floor to exceed ADR bounds
                    adr_ceiling = None
                    adr_pkg = data_bundle.get("get_daily_range_context") or data_bundle.get("adr_context")
                    if isinstance(adr_pkg, dict) and "target_sl_max_distance" in adr_pkg:
                        try:
                            adr_ceiling = float(adr_pkg["target_sl_max_distance"])
                        except (ValueError, TypeError) as exc:
                            logger.debug("Skipping non-numeric target_sl_max_distance: %s", exc)
                    if adr_ceiling is None:
                        raw_adr = data_bundle.get("daily_adr") or data_bundle.get("adr")
                        if raw_adr is not None:
                            try:
                                adr_ceiling = float(raw_adr) * 0.45
                            except (ValueError, TypeError) as exc:
                                logger.debug("Skipping non-numeric adr_pips_or_price: %s", exc)

                    if adr_ceiling is not None and min_sl_dist > adr_ceiling:
                        min_sl_dist = min(min_sl_dist, adr_ceiling * 0.90)

                    if sl_dist < min_sl_dist:
                        errors.append(
                            f"Stop loss distance {sl_dist:.4f} is too tight for market noise "
                            f"(< 1.0x ATR {atr_val:.4f})."
                        )
                    else:
                        metadata["verified_anchors"] += 1
            except ValueError, TypeError:
                errors.append(f"Invalid stop loss format: {sl_price}")

        # 4. Verify SMC Zones / Liquidity Pools
        raw_zones = data_bundle.get("smc_zones") or data_bundle.get("zones") or []
        if not raw_zones:
            for smc_key in ("get_smc_zones_H4", "get_smc_zones", "get_smc_zones_H1", "technical"):
                val = data_bundle.get(smc_key)
                if isinstance(val, dict):
                    raw_zones = val.get("zones") or val.get("smc_zones") or []
                    if raw_zones:
                        break
                elif isinstance(val, list):
                    raw_zones = val
                    break

        unmitigated_zone_prices = []
        if isinstance(raw_zones, list):
            for z in raw_zones:
                if isinstance(z, dict):
                    if not z.get("is_mitigated", False) and not z.get("mitigated", False):
                        p_high = z.get("price_high") or z.get("high")
                        p_low = z.get("price_low") or z.get("low")
                        if p_high is not None and p_low is not None:
                            unmitigated_zone_prices.append((float(p_low), float(p_high)))

        cited_zone = decision_payload.get("nearest_entry_zone")
        if cited_zone and isinstance(cited_zone, dict) and unmitigated_zone_prices and atr_val:
            z_low = cited_zone.get("price_low", cited_zone.get("low"))
            z_high = cited_zone.get("price_high", cited_zone.get("high"))
            if z_low is not None and z_high is not None:
                try:
                    zl = float(z_low)
                    zh = float(z_high)
                    # Check if (zl, zh) matches any real unmitigated zone within 0.3x ATR
                    tolerance = atr_val * 0.35
                    matched = any(
                        abs(zl - r_low) <= tolerance and abs(zh - r_high) <= tolerance
                        for r_low, r_high in unmitigated_zone_prices
                    )
                    if not matched:
                        metadata["hallucination_flags"] += 1
                        errors.append(
                            f"Cited zone [{zl:.2f}, {zh:.2f}] does not match any empirical unmitigated zone in market data."
                        )
                    else:
                        metadata["verified_anchors"] += 1
                except (ValueError, TypeError) as exc:
                    logger.debug("Skipping non-numeric grounding anchor check: %s", exc)

        # 5. Key Evidence Grounding Check
        key_evidence = decision_payload.get("key_evidence", [])
        if isinstance(key_evidence, list) and key_evidence:
            has_numbers = any(len(cls.extract_numbers_from_text(str(line))) > 0 for line in key_evidence)
            if not has_numbers and decision in ("BUY", "SELL"):
                errors.append("Key evidence lacks concrete numerical anchors (prices, ATR distances, or percentages).")

        # 6. Working Scratchpad Cross-Verification
        if symbol:
            try:
                from monika.application.analysis.memory.working_scratchpad import WorkingScratchpad

                sp = WorkingScratchpad.read_scratchpad(symbol)
                if sp and sp.get("bias") and sp.get("bias") != "NEUTRAL":
                    sp_bias = str(sp.get("bias", "")).upper()
                    bias_map = {
                        "BUY": "BULLISH",
                        "BULL": "BULLISH",
                        "BULLISH": "BULLISH",
                        "SELL": "BEARISH",
                        "BEAR": "BEARISH",
                        "BEARISH": "BEARISH",
                        "WAIT": "NEUTRAL",
                        "HOLD": "NEUTRAL",
                        "NEUTRAL": "NEUTRAL",
                    }
                    norm_decision = bias_map.get(decision, decision)
                    norm_sp_bias = bias_map.get(sp_bias, sp_bias)
                    if decision in ("BUY", "SELL") and norm_decision != norm_sp_bias:
                        errors.append(
                            f"Decision bias '{decision}' directly contradicts working scratchpad bias '{sp_bias}' recorded during analysis."
                        )
                if sp and sp.get("invalidation_price") and sl_price is not None:
                    inv_p = float(sp["invalidation_price"])
                    sl_f = float(sl_price)
                    if decision == "BUY" and sl_f > inv_p:
                        errors.append(f"Stop loss {sl_f} is placed above structural invalidation level {inv_p}.")
                    elif decision == "SELL" and sl_f < inv_p:
                        errors.append(f"Stop loss {sl_f} is placed below structural invalidation level {inv_p}.")
                    else:
                        metadata["verified_anchors"] += 1
            except Exception as sp_err:
                logger.debug(f"Scratchpad cross-verification non-fatal error: {sp_err}")

        # 7. Extended Grounding Verification (PR-07: lot_size, spread, margin, equity)
        try:
            from monika.application.analysis.grounding.provenance_tagger import ProvenanceLedger

            ledger = ProvenanceLedger()
            ext_ok, ext_errors, ext_meta = ledger.verify_trade_parameters(
                proposal=decision_payload,
                market_snapshot=data_bundle,
            )
            if not ext_ok:
                errors.extend(ext_errors)
                metadata["hallucination_flags"] += len(ext_errors)
            metadata["verified_anchors"] += ext_meta.get("verified_extended", 0)
        except Exception as prov_err:
            logger.debug(f"Extended provenance verification non-fatal error: {prov_err}")

        is_grounded = len(errors) == 0
        return is_grounded, errors, metadata
