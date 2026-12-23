# ==============================================================================
# File: application/execution/service/executors/_analysis_preflight_sizing.py
# ==============================================================================

"""
Entry condition parsing, price staleness & spread verification, market drift checks,
position sizing under transactional advisory lock, RiskGate evaluation, and quant
scorecard checks for AssetAnalysis preflight.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.application.execution.service.executors._preplanned_order_helpers import evaluate_sizing_via_proposal
from monika.core.config.risk_defaults import (
    DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE,
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
)
from monika.core.config.strategy_profiles import DETERMINISTIC_QUANT_PROFILE_STRATEGIES
from monika.core.risk.ev_rr_policy import resolve_effective_min_rr_float
from monika.core.risk.quant_scorecard import (
    extract_macro_council_scorecard,
    is_concordant_source,
    is_macro_council_source,
    is_quantitative_source,
    resolve_effective_strategy_slot,
)
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
from monika.domain.risk.position_sizing import PositionSizer, SizingResult

if TYPE_CHECKING:
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")

_SLOT_DECAY_QUANT_SLEEVES: frozenset[str] = frozenset(
    {
        "connors_rsi2_equity",
        "equity_intraday_gap_fade",
        "equity_gap_fade_bear_short",
        "index_ibs_pullback",
        "metals_donchian_trend",
        "london_gold_breakout",
        "fx_yield_carry_jpy",
        "crypto_asymmetric_trend",
        "crypto_donchian_h4",
    }
)


def _resolve_timesfm_meta_with_outage(t_meta: dict[str, Any]) -> Any:
    """Return TimesFM 3-frame/forecast metadata or preserve fail-closed outage multiplier."""
    meta = t_meta.get("timesfm_3frame") or t_meta.get("timesfm_forecast")
    if meta is not None or t_meta.get("timesfm_risk_multiplier") is None:
        return meta
    return {
        "risk_multiplier": float(t_meta["timesfm_risk_multiplier"]),
        "outage_policy": str(t_meta.get("timesfm_outage_policy") or "outage_preserved"),
    }


@dataclass
class PreflightSizingOutcome:
    """Intermediate sizing and RiskGate output during preflight validation."""

    sizing: SizingResult
    verdict: Any
    is_edge_signal: bool
    current_price: float
    order_type: str
    entry_price: float
    sl_price: float
    tp_price: Optional[float]
    account_equity: Optional[float]
    is_council_signal: bool = False


async def run_preflight_entry_and_sizing(
    self: Any,
    *,
    session: object,
    analysis: Any,
    start: datetime,
    symbol: str,
    decision: str,
    account_equity: Optional[float],
    order_store: ExecutionOrderStorePort,
) -> Tuple[Optional[ExecutionResult], Optional[PreflightSizingOutcome]]:
    """Parse entry conditions, check price/spread/drift, run position sizing and RiskGate."""
    from monika.application.execution.service.order_executor import (
        ExecutionResult,
        transactional_advisory_lock,
    )

    # Parsing kondisi entry
    entry_cond: dict[str, Any] = {}
    if analysis.entry_zone:
        if isinstance(analysis.entry_zone, dict):
            entry_cond = analysis.entry_zone
        elif isinstance(analysis.entry_zone, str):
            try:
                parsed = json.loads(analysis.entry_zone)
                if isinstance(parsed, dict):
                    entry_cond = parsed
            except Exception as e:
                logger.debug(f"Failed to parse entry_zone JSON: {e}")
                entry_cond = {}

    max_price_staleness = self.settings.get("execution", {}).get("max_price_staleness_seconds", 120)
    entry_price_raw, is_stale, age_seconds = await self._get_current_price(symbol, decision)

    if symbol == "USDJPY" and not is_stale:
        PositionSizer.update_usdjpy_cache(entry_price_raw)

    if is_stale and age_seconds > max_price_staleness:
        logger.error(
            f"Execution ABORTED for {symbol}: price data is {age_seconds:.0f}s old "
            f"(limit={max_price_staleness}s). MT5 must be connected for safe execution."
        )
        elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
        return ExecutionResult(
            symbol=symbol,
            analysis_id=analysis.id,
            decision=decision,
            sizing=None,
            risk_approved=False,
            risk_checks_passed=[],
            risk_checks_failed=["stale_price_data"],
            risk_rejection_reasons=[f"Price data {age_seconds:.0f}s old — MT5 connection required for execution"],
            executed=False,
            mt5_ticket=None,
            executed_price=None,
            executed_lots=None,
            mt5_error=None,
            position_id=None,
            timestamp=start,
            elapsed_ms=elapsed,
        ), None

    if not self.dry_run:
        try:
            from monika.application.validation.data_validator import is_spread_acceptable

            if hasattr(self, "broker_adapter") and self.broker_adapter is not None:
                tick = await self.broker_adapter.get_tick(symbol)
            else:
                tick = await self.mt5.get_current_price(symbol)
            raw_bid = float(tick.get("bid", 0.0) or 0.0) if tick is not None else 0.0
            raw_ask = float(tick.get("ask", 0.0) or 0.0) if tick is not None else 0.0
            if (
                tick is None
                or not (math.isfinite(raw_bid) and math.isfinite(raw_ask))
                or raw_bid <= 0
                or raw_ask <= 0
                or raw_ask < raw_bid
            ):
                elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["spread_check_unavailable"],
                    risk_rejection_reasons=["Cannot verify spread: price data unavailable or non-positive."],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                ), None
            if tick and not is_spread_acceptable(symbol, tick["bid"], tick["ask"]):
                elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["spread_too_high"],
                    risk_rejection_reasons=["Spread circuit breaker triggered. Spread too wide."],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                ), None
        except Exception as e:
            logger.error(f"Live spread verification failed closed: {e}")
            elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["spread_verification_error"],
                risk_rejection_reasons=[f"Live spread verification threw exception: {e}"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            ), None

    try:
        raw_spec = entry_cond.get("price")
        specified_price = float(raw_spec) if raw_spec is not None else None
    except ValueError, TypeError:
        specified_price = None

    entry_price = specified_price if specified_price is not None else entry_price_raw
    current_price = float(entry_price_raw) if entry_price_raw is not None else float(entry_price or 0.0)
    order_type = entry_cond.get("order_type") or entry_cond.get("type", "market")

    MAX_DEVIATION = {
        "XAUUSD": 0.5,
        "XAGUSD": 0.6,
        "US500": 0.6,
        "EURUSD": 0.2,
        "GBPUSD": 0.2,
        "USDJPY": 0.2,
        "AUDUSD": 0.2,
        "XTIUSD": 0.7,
        "BTCUSD": 1.0,
        "XBRUSD": 0.7,
    }

    if specified_price is not None and entry_price_raw:
        from monika.domain.market.instrument_identity import is_equity_cfd_symbol

        current_price = float(entry_price_raw)
        threshold = MAX_DEVIATION.get(symbol, 0.5)
        if is_equity_cfd_symbol(symbol) and specified_price > 0:
            _raw_gap_meta = getattr(analysis, "_trade_meta", None)
            t_meta_gap: dict[str, Any] = _raw_gap_meta if isinstance(_raw_gap_meta, dict) else {}
            atr_val = t_meta_gap.get("atr") or getattr(analysis, "atr_at_analysis", None)
            max_gap_atr = float(self.settings.get("trading", {}).get("risk", {}).get("max_open_gap_atr", 1.5))
            if isinstance(atr_val, (int, float)) and float(atr_val) > 0:
                atr_pct = (max_gap_atr * float(atr_val) / float(specified_price)) * 100.0
                threshold = max(threshold, min(3.5, atr_pct))
            else:
                threshold = max(threshold, 2.0)

        if order_type == "limit":
            # Validasi pergeseran harga pasar sejak analisis dibuat (Market Drift), BUKAN jarak limit ke harga pasar
            analyzed_market_price = float(getattr(analysis, "price_at_analysis", current_price) or current_price)
            is_drift_valid, market_drift_pct = SizingCalculator.validate_price_drift(
                current_market_price=current_price,
                reference_price=analyzed_market_price,
                max_drift_pct=threshold * 2,
            )
            if not is_drift_valid:
                logger.warning(
                    f"Skipping {symbol} execution: Market price drifted {market_drift_pct:.2f}% "
                    f"since analysis (Analyzed Market: {analyzed_market_price}, Current: {current_price})"
                )
                elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["stale_entry_price"],
                    risk_rejection_reasons=[
                        f"Market moved {market_drift_pct:.2f}% from analysis price (threshold {threshold * 2}%)"
                    ],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                ), None
        elif order_type == "market":
            is_drift_valid, price_diff_pct = SizingCalculator.validate_price_drift(
                current_market_price=current_price,
                reference_price=specified_price,
                max_drift_pct=threshold,
            )
            if not is_drift_valid:
                logger.warning(
                    f"Skipping {symbol} execution: Market price deviated {price_diff_pct:.2f}% "
                    f"from analysis price {specified_price} (Current: {current_price}). Too much slippage risk."
                )
                elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["stale_entry_price"],
                    risk_rejection_reasons=[f"Market price deviated {price_diff_pct:.2f}% (threshold {threshold}%)"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                ), None

    # Ambil live equity hanya jika bukan mode paper/dry_run
    if account_equity is None and not self.dry_run:
        account_equity = await self._get_equity()
    if account_equity is None or account_equity <= 0:
        if not self.dry_run:
            elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
            logger.error(f"Live execution ABORTED for {symbol}: broker account equity unavailable ({account_equity})")
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["live_equity_unavailable"],
                risk_rejection_reasons=["Live trading requires verified broker account equity (> 0)"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error="LIVE_EQUITY_UNAVAILABLE",
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            ), None
        from monika.core.config.trading_mode import resolve_trading_mode

        account_equity = float(resolve_trading_mode(self.settings).initial_balance)

    # Ambil level VIX terbaru untuk risiko dinamis
    vix_level = 18.0
    try:
        vix_close = await order_store.get_latest_vix_close(tx=session)
        if vix_close is not None:
            vix_level = vix_close
    except Exception as e:
        logger.debug(f"Failed to fetch VIX for sizing: {e}")

    # Ambil scaling risiko dinamis
    risk_cfg = self.settings.get("trading", {}).get("risk", {})
    base_risk_pct = float(risk_cfg.get("risk_percent_per_trade", 1.5))
    ana_strat_id = getattr(analysis, "source_strategy_id", None)
    ana_dec_src = getattr(analysis, "decision_source", None)
    is_council_signal = is_macro_council_source(ana_strat_id, ana_dec_src)
    _raw_meta = getattr(analysis, "_trade_meta", None)
    t_meta: dict[str, Any] = _raw_meta if isinstance(_raw_meta, dict) else {}
    is_profile_quant = isinstance(ana_strat_id, str) and ana_strat_id in DETERMINISTIC_QUANT_PROFILE_STRATEGIES
    is_metals_quant = isinstance(ana_strat_id, str) and ana_strat_id in (
        "asia_brk_metals",
        "metals_donchian_trend",
        "london_gold_breakout",
    )
    is_slot_decay_eligible = bool(t_meta.get("slot_decay_eligible")) or (
        ana_strat_id in DETERMINISTIC_QUANT_PROFILE_STRATEGIES
    )

    if is_council_signal:
        raw_council_risk = risk_cfg.get("ai_council_risk_percent_per_trade")
        risk_percent_override = float(0.40 if raw_council_risk is None else raw_council_risk)
    elif is_profile_quant:
        risk_percent_override = base_risk_pct
    else:
        risk_percent_override = await self._get_dynamic_risk_percent(session, symbol, base_risk_pct)

    # Pass validated signal_risk_multiplier directly to PositionSizer so upside caps do not double-compound
    analysis_risk_multiplier = getattr(analysis, "risk_multiplier", None)
    signal_risk_mult: float | None = None
    if analysis_risk_multiplier is not None and not isinstance(analysis_risk_multiplier, bool):
        try:
            clamped_mult = max(0.0, min(2.0, float(analysis_risk_multiplier)))
            if not is_slot_decay_eligible and 0.0 < clamped_mult < 0.30:
                clamped_mult = 0.30
        except TypeError, ValueError:
            clamped_mult = 1.0
        if clamped_mult != float(analysis_risk_multiplier):
            logger.warning(f"[{symbol}] risk_multiplier {analysis_risk_multiplier} adjusted/clamped to {clamped_mult}")
        signal_risk_mult = clamped_mult

    tp_price = float(analysis.take_profit) if analysis.take_profit is not None else None
    sl_price = float(analysis.stop_loss) if analysis.stop_loss is not None else 0.0

    # (TP distance sanity checks are now centralized in tool_executor.py during generation)

    # Langkah 1: Position sizing under advisory lock
    async with transactional_advisory_lock(session, lock_key=f"sizing_{symbol}") as is_locked:
        if not is_locked:
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["advisory_lock_contention"],
                risk_rejection_reasons=["Concurrent execution locked by another transaction/worker."],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=0,
            ), None

        sizing_kwargs: dict[str, Any] = {
            "enforce_risk_ceiling": True,
            "source_strategy_id": ana_strat_id,
            "decision_source": getattr(analysis, "decision_source", None),
            "timesfm_meta": _resolve_timesfm_meta_with_outage(t_meta),
        }
        if signal_risk_mult is not None:
            sizing_kwargs["signal_risk_multiplier"] = signal_risk_mult
        if is_profile_quant:
            from monika.domain.market.instrument_identity import is_equity_cfd_symbol

            eff_is_paper = bool(getattr(self, "dry_run", True))
            slot_decay_mult: float | None = None
            if "slot_decay_multiplier" in t_meta and t_meta["slot_decay_multiplier"] is not None:
                slot_decay_mult = float(t_meta["slot_decay_multiplier"])
            elif ana_strat_id in _SLOT_DECAY_QUANT_SLEEVES:
                from monika.domain.risk._sizing_core import resolve_quant_sleeve_multiplier

                group_sids = (
                    ("connors_rsi2_equity", "equity_intraday_gap_fade")
                    if ana_strat_id in ("connors_rsi2_equity", "equity_intraday_gap_fade")
                    else (str(ana_strat_id),)
                )
                has_legacy_s1 = ana_strat_id == "connors_rsi2_equity" and bool(risk_cfg.get("slot_decay_weights"))
                has_vp_gd = bool(
                    risk_cfg.get("sleeve_vol_parity_multipliers") or risk_cfg.get("group_slot_decay_weights")
                )
                if has_legacy_s1 or has_vp_gd:
                    open_grp_count = 0
                    try:
                        for q_sid in group_sids:
                            open_rows = await order_store.list_open_strategy_symbols(
                                q_sid,
                                is_paper=eff_is_paper,
                                tx=session,
                            )
                            if ana_strat_id in ("connors_rsi2_equity", "equity_intraday_gap_fade"):
                                open_grp_count += sum(
                                    1 for sym_s in open_rows if is_equity_cfd_symbol(str(sym_s or ""))
                                )
                            else:
                                open_grp_count += len(list(open_rows))
                    except Exception as eq_decay_err:
                        logger.error(
                            f"Execution ABORTED for {symbol}: failed querying open slots for slot_decay (fail-closed): {eq_decay_err}"
                        )
                        return ExecutionResult(
                            symbol=symbol,
                            analysis_id=analysis.id,
                            decision=decision,
                            sizing=None,
                            risk_approved=False,
                            risk_checks_passed=[],
                            risk_checks_failed=["slot_decay_query_error"],
                            risk_rejection_reasons=[
                                f"Failed verifying open exposure for slot_decay (fail-closed): {eq_decay_err}"
                            ],
                            executed=False,
                            mt5_ticket=None,
                            executed_price=None,
                            executed_lots=None,
                            mt5_error="Slot decay verification error",
                            position_id=None,
                            timestamp=start,
                            elapsed_ms=(clock.now() - start).total_seconds() * 1000,
                        ), None
                    slot_decay_mult = resolve_quant_sleeve_multiplier(
                        risk_cfg, strategy_id=ana_strat_id, open_group_count=open_grp_count
                    )
                    if slot_decay_mult is None and has_legacy_s1:
                        weights = [float(w) for w in (risk_cfg.get("slot_decay_weights") or [])]
                        slot_decay_mult = weights[min(open_grp_count, len(weights) - 1)] if weights else None
                elif is_metals_quant:
                    slot_decay_mult = float(risk_cfg.get("metals_risk_multiplier", 0.85))
            elif is_metals_quant:
                slot_decay_mult = float(risk_cfg.get("metals_risk_multiplier", 0.85))
            sizing_kwargs["deterministic_quant"] = True
            sizing_kwargs["is_paper"] = eff_is_paper
            if slot_decay_mult is not None:
                sizing_kwargs["slot_decay_multiplier"] = slot_decay_mult

        sizing = await self.sizer.calculate_with_session(
            session=session,
            symbol=symbol,
            direction=decision,
            entry_price=entry_price,
            stop_loss=sl_price,
            take_profit=tp_price,
            account_equity=account_equity,
            risk_percent_override=risk_percent_override,
            vix_level=vix_level,
            **sizing_kwargs,
        )

        verdict = await evaluate_sizing_via_proposal(
            self.gate,
            session=session,
            symbol=symbol,
            direction=decision,
            sizing=sizing,
            account_equity=account_equity,
            analysis=analysis,
        )

        if not verdict.approved:
            elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
            result = ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=sizing,
                risk_approved=False,
                risk_checks_passed=verdict.checks_passed,
                risk_checks_failed=verdict.checks_failed,
                risk_rejection_reasons=verdict.rejection_reasons,
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )
            await self._log_result(session, result, analysis.id)
            logger.warning(f"Execution blocked: {result.summary()}")
            return result, None

    decision_source = str(getattr(analysis, "decision_source", "") or "")
    is_edge_signal = is_quantitative_source(decision_source)
    trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
    risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg, dict) else {}
    min_confidence = float(trading_cfg.get("auto_execute_min_confidence", DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE))
    eff_slot = resolve_effective_strategy_slot(ana_strat_id, decision_source) or ana_strat_id
    min_rr_ratio = resolve_effective_min_rr_float(self.settings, source_strategy_id=eff_slot)

    if verdict.approved and analysis.decision in ("buy", "sell") and is_edge_signal:
        confidence = analysis.confidence or 0.0
        if confidence < min_confidence:
            elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=sizing,
                risk_approved=False,
                risk_checks_passed=verdict.checks_passed,
                risk_checks_failed=verdict.checks_failed + ["edge_signal_low_confidence"],
                risk_rejection_reasons=[f"Edge signal confidence {analysis.confidence} < {min_confidence:.2f} minimum"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            ), None

    if (
        verdict.approved
        and analysis.decision in ("buy", "sell")
        and (is_edge_signal or is_concordant_source(decision_source) or is_council_signal)
    ):
        eff_min_conf = int(trading_cfg.get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE))
        if is_concordant_source(decision_source):
            try:
                from monika.application.analysis.calculators.unified_threshold_calculator import (
                    compute_unified_confluence_threshold,
                )

                u_thresh, _ = await compute_unified_confluence_threshold(
                    session,
                    symbol,
                    self.settings,
                    source_strategy_id=getattr(analysis, "source_strategy_id", None),
                )
                eff_min_conf = int(u_thresh)
            except Exception as exc:
                logger.debug("[%s] Unified confluence threshold lookup skipped: %s", symbol, exc)
        from monika.application.execution.service.executors import analysis_preflight as _ap_mod

        sc_kwargs: dict[str, Any] = {
            "decision_source": decision_source,
            "quant_scorecard": _ap_mod.extract_quant_scorecard(analysis),
            "confluence_score": getattr(analysis, "confluence_score", None),
            "priced_in_score": getattr(analysis, "priced_in_score", None),
            "min_confidence": min_confidence,
            "min_rr_ratio": min_rr_ratio,
            "min_confluence": eff_min_conf,
        }
        if is_council_signal:
            sc_kwargs["macro_council_scorecard"] = extract_macro_council_scorecard(analysis)
        scorecard_ok, scorecard_reason = _ap_mod.evaluate_analysis_scorecard(**sc_kwargs)
        if not scorecard_ok:
            elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=sizing,
                risk_approved=False,
                risk_checks_passed=verdict.checks_passed,
                risk_checks_failed=verdict.checks_failed + ["analysis_quant_scorecard"],
                risk_rejection_reasons=[scorecard_reason],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            ), None

    return None, PreflightSizingOutcome(
        sizing=sizing,
        verdict=verdict,
        is_edge_signal=is_edge_signal,
        current_price=current_price,
        order_type=order_type,
        entry_price=entry_price,
        sl_price=sl_price,
        tp_price=tp_price,
        account_equity=account_equity,
        is_council_signal=is_council_signal,
    )
