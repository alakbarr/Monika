"""
Deterministic Trade Pre-Commit Gate.

Executes last-mile assertions on trade decisions before routing to Risk Gate or MT5 execution:
1. Price Staleness Assertion: Entry price vs current market price / ATR buffer.
2. Crisis Regime Coherence: Prohibits low-confluence trades during extreme market stress (VIX > 35).
3. High-Impact Event Proximity: Prohibits entering market trades within 15 minutes of Tier-1 news.
4. Structural Geometry: Verifies SL/TP placement sides, non-zero risk, and minimum R:R ratio.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.TradePreCommitGate")


class TradePreCommitGate:
    """
    Deterministic last-mile pre-commit assertions for trade decisions.
    """

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}

    async def verify_precommit(
        self, session: Any, decision_data: Dict[str, Any], symbol: str
    ) -> Tuple[bool, List[str]]:
        """
        Runs all pre-commit gate assertions.

        Returns:
            (passed, failure_reasons)
        """
        failures: List[str] = []
        sym = (symbol or decision_data.get("symbol") or "").strip().upper().replace("/", "")
        decision = str(decision_data.get("decision", "")).lower()
        eval_time = decision_data.get("timestamp") or decision_data.get("now") or clock.now()

        # Only evaluate actionable buy/sell setups
        if decision not in ("buy", "sell"):
            return True, []

        # Resolve entry, sl, tp with support for nested entry_condition
        entry_cond = decision_data.get("entry_condition") or {}
        entry_val = (
            decision_data.get("entry_price")
            or decision_data.get("price")
            or (entry_cond.get("price") if isinstance(entry_cond, dict) else None)
        )
        entry = float(entry_val or 0.0)
        sl = float(decision_data.get("stop_loss") or decision_data.get("sl") or 0.0)
        tp = float(decision_data.get("take_profit") or decision_data.get("tp") or 0.0)

        # Fallback to database AssetAnalysis if levels are missing in decision_data
        analysis_id = decision_data.get("analysis_id")
        if (sl <= 0.0 or tp <= 0.0 or entry <= 0.0) and analysis_id:
            try:
                port = get_analysis_data_port(session)
                ana = await port.get_analysis_by_id(int(analysis_id)) if port is not None else None
                if ana:
                    if sl <= 0.0 and ana.get("stop_loss") is not None:
                        sl = float(ana["stop_loss"])
                    if tp <= 0.0 and ana.get("take_profit") is not None:
                        tp = float(ana["take_profit"])
                    if entry <= 0.0:
                        ez_raw = ana.get("entry_zone")
                        if ez_raw:
                            try:
                                ez = json.loads(ez_raw) if isinstance(ez_raw, str) else ez_raw
                                if isinstance(ez, dict) and "price" in ez:
                                    entry = float(ez["price"])
                            except Exception as exc:
                                logger.debug("PreCommitGate entry_zone price parse skipped: %s", exc)
                        if entry <= 0.0 and ana.get("entry_price") is not None:
                            entry = float(ana["entry_price"])
                        if entry <= 0.0 and ana.get("price_at_analysis") is not None:
                            entry = float(ana["price_at_analysis"])
            except Exception as e:
                logger.debug(f"PreCommitGate DB fallback lookup failed for #{analysis_id}: {e}")

        # -------------------------------------------------------------
        # 1. Structural Geometry & Minimum R:R Assertion
        # -------------------------------------------------------------
        if entry <= 0.0:
            failures.append("STRUCTURAL: Entry price must be strictly positive (> 0.0).")
        if sl <= 0.0 or tp <= 0.0:
            failures.append("STRUCTURAL: Stop loss and take profit must be strictly positive numeric values.")
        elif sl == tp:
            failures.append("STRUCTURAL: Stop loss and take profit cannot be identical.")
        else:
            if decision == "buy":
                if entry > 0.0 and sl >= entry:
                    failures.append(f"GEOMETRY: Buy SL ({sl}) must be strictly below entry ({entry}).")
                if entry > 0.0 and tp <= entry:
                    failures.append(f"GEOMETRY: Buy TP ({tp}) must be strictly above entry ({entry}).")
            else:
                if entry > 0.0 and sl <= entry:
                    failures.append(f"GEOMETRY: Sell SL ({sl}) must be strictly above entry ({entry}).")
                if entry > 0.0 and tp >= entry:
                    failures.append(f"GEOMETRY: Sell TP ({tp}) must be strictly below entry ({entry}).")
            if entry > 0.0:
                from monika.core.risk.ev_rr_policy import resolve_effective_min_rr_float
                from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot

                eff_slot = resolve_effective_strategy_slot(
                    decision_data.get("source_strategy_id"),
                    decision_data.get("decision_source"),
                ) or decision_data.get("source_strategy_id")
                min_rr = resolve_effective_min_rr_float(self.settings, source_strategy_id=eff_slot)
                sl_dist = abs(entry - sl)
                tp_dist = abs(entry - tp)
                if sl_dist > 0.0 and (tp_dist / sl_dist) < min_rr:
                    failures.append(f"GEOMETRY: R:R = {tp_dist / sl_dist:.2f} < minimum {min_rr:.2f}.")

        # -------------------------------------------------------------
        # 2. Price Staleness & Slippage Assertion (Fix 6.5: MARKET orders only)
        # -------------------------------------------------------------
        order_type = str(
            decision_data.get("order_type")
            or (entry_cond.get("type") if isinstance(entry_cond, dict) else "")
            or "MARKET"
        ).upper()

        if entry > 0.0 and order_type in ("MARKET", ""):
            try:
                eval_time = decision_data.get("timestamp") or decision_data.get("now") or clock.now()
                port = get_analysis_data_port(session)
                bars = await port.get_ohlcv_bars(sym, "M15", limit=1, as_of=eval_time) if port is not None else []
                latest_bar = bars[-1] if bars else None

                if latest_bar and latest_bar.get("close"):
                    current_price = float(latest_bar["close"])
                    price_diff = abs(current_price - entry)

                    # Estimate 1.5 ATR buffer if available
                    atr_est = float(decision_data.get("atr_14") or (entry * 0.015))
                    max_allowed_drift = max(atr_est * 1.5, entry * 0.02)

                    if price_diff > max_allowed_drift:
                        failures.append(
                            f"STALENESS: Entry {entry} drifted {price_diff:.5f} from live price {current_price} "
                            f"(max allowed drift: {max_allowed_drift:.5f})."
                        )
            except Exception as e:
                logger.warning(f"Pre-commit price staleness check error: {e}")
                failures.append(f"STALENESS_CHECK_ERROR: Price staleness check failed: {e}")

        # -------------------------------------------------------------
        # 2b. Ground-Truth Market Snapshot Validation (H-1)
        # -------------------------------------------------------------
        try:
            from monika.application.analysis.validators.market_snapshot import VerifiedMarketSnapshot

            snap_time = eval_time or clock.now()
            snap = await VerifiedMarketSnapshot().compute(sym, session, as_of=snap_time)
            if snap and snap.get("latest_close") is not None:
                plan = {
                    "direction": decision,
                    "action": decision,
                    "decision": decision,
                    "entry_price": entry,
                    "stop_loss": sl,
                    "take_profit": tp,
                    "order_type": order_type,
                }
                snap_valid, snap_issues = VerifiedMarketSnapshot.validate_plan_against_snapshot(plan, snap)
                if not snap_valid:
                    for issue in snap_issues:
                        failures.append(f"SNAPSHOT_VALIDATION: {issue}")
        except Exception as snap_err:
            logger.warning(f"Pre-commit snapshot validation error: {snap_err}")
            failures.append(f"SNAPSHOT_ERROR: Pre-commit snapshot validation failed: {snap_err}")

        # -------------------------------------------------------------
        # 3. Crisis Regime Coherence Assertion
        # -------------------------------------------------------------
        try:
            eod_cutoff = clock.get_eod_cutoff(eval_time)
            macro = get_macro_data_port(session)
            latest_vix = await macro.get_latest_vix(as_of=eod_cutoff) if macro is not None else None

            if latest_vix and latest_vix.get("close"):
                from monika.core.config.risk_defaults import DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE

                vix_val = float(latest_vix["close"])
                confluence = int(decision_data.get("confluence_score") or 0)
                if vix_val >= 35.0 and confluence < DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE:
                    failures.append(
                        f"REGIME COHERENCE: VIX is in extreme crisis ({vix_val:.1f} >= 35.0). "
                        f"Trades with confluence < {DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE} (got {confluence}) are prohibited during market panic."
                    )
        except Exception as e:
            logger.warning(f"Pre-commit VIX regime check error: {e}")
            failures.append(f"VIX_CHECK_ERROR: Pre-commit VIX check failed: {e}")

        # -------------------------------------------------------------
        # 4. High-Impact Event Proximity Assertion
        # -------------------------------------------------------------
        try:
            if isinstance(eval_time, str):
                try:
                    eval_time = datetime.fromisoformat(eval_time.replace("Z", "+00:00"))
                except Exception:
                    eval_time = None
            now = eval_time or clock.now()
            window_start = now - timedelta(minutes=15)
            window_end = now + timedelta(minutes=15)

            from monika.domain.market.currency_utils import get_symbol_currencies

            sym_currencies = get_symbol_currencies(sym)

            macro = get_macro_data_port(session)
            all_events = (
                await macro.get_economic_calendar(start_time=window_start, end_time=window_end)
                if macro is not None
                else []
            )
            events = [
                e
                for e in all_events
                if str(e.get("impact", "")).upper() == "HIGH"
                and (not sym_currencies or e.get("currency") in sym_currencies)
            ]

            if events:
                event_names = [e["event_name"] for e in events[:2]]
                failures.append(
                    f"CALENDAR PROXIMITY: High-impact economic release scheduled within 15 minutes for {sym_currencies}: {event_names}. "
                    "Pre-commit blocked to avoid immediate news spread widening and slippage."
                )
        except Exception as e:
            logger.warning(f"Pre-commit calendar check error: {e}")
            failures.append(f"CALENDAR_CHECK_ERROR: Pre-commit calendar check failed: {e}")

        passed = len(failures) == 0
        if not passed:
            logger.warning(f"[{sym}] TradePreCommitGate assertions failed: {failures}")
        else:
            logger.info(f"[{sym}] TradePreCommitGate passed all deterministic assertions.")

        return passed, failures
