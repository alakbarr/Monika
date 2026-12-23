# ==============================================================================
# File: domain/risk/entry_evaluator.py
# ==============================================================================

"""
Entry gate evaluation orchestration, check assembly, bounded exit validation, and slave limits for RiskGate.
"""

from __future__ import annotations

import inspect
import logging
import math
from datetime import datetime
from typing import Any

from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_state_manager import RiskVerdict, dispatch_post_eval_effects

logger = logging.getLogger(__name__)


def build_entry_checks(
    gate: Any,
    *,
    session: Any,
    symbol: str,
    direction: str,
    sizing: SizingResult,
    equity: float,
    analysis: Any | None,
    as_of: datetime | None,
    simulated_positions: list | None,
    simulated_daily_pnl: float | None,
    is_backtest: bool,
    effective_pair_group: str | None,
    effective_is_paper: bool,
    effective_slot: str | None,
    decision_source: Any,
) -> list[tuple[str, Any]]:
    """Assemble all pre-execution risk check coroutines via RiskGate delegation hooks."""
    sizing_meta = getattr(sizing, "metadata", None) if sizing else None
    excl_id_raw = sizing_meta.get("exclude_order_id") if isinstance(sizing_meta, dict) else None
    excl_order_id = str(excl_id_raw) if excl_id_raw else None
    manual_pending_flag = bool(sizing_meta.get("manual_pending")) if isinstance(sizing_meta, dict) else False
    max_pos_kwargs: dict[str, Any] = {
        "simulated_positions": simulated_positions,
        "is_paper": effective_is_paper,
        "symbol": symbol,
        "source_strategy_id": effective_slot,
        "decision_source": decision_source,
    }
    no_dup_kwargs: dict[str, Any] = {
        "simulated_positions": simulated_positions,
        "pair_group_id": effective_pair_group,
        "is_paper": effective_is_paper,
        "direction": direction,
        "source_strategy_id": effective_slot,
        "decision_source": decision_source,
    }
    corr_kwargs: dict[str, Any] = {
        "simulated_positions": simulated_positions,
        "as_of": as_of,
        "volume": getattr(sizing, "recommended_lots", getattr(sizing, "lot_size", None)) if sizing else None,
        "is_paper": effective_is_paper,
        "sizing": sizing,
        "account_equity": equity,
        "source_strategy_id": effective_slot,
        "decision_source": decision_source,
    }
    if excl_order_id is not None:
        max_pos_kwargs["exclude_order_id"] = excl_order_id
        no_dup_kwargs["exclude_order_id"] = excl_order_id
        corr_kwargs["exclude_order_id"] = excl_order_id
    if manual_pending_flag:
        no_dup_kwargs["allow_manual_pending"] = True
    checks: list[tuple[str, Any]] = [
        ("restricted_asset", gate._check_restricted_asset(symbol)),
        ("behavioral_quarantine", gate._check_behavioral_quarantine(session, as_of=as_of, is_backtest=is_backtest)),
        (
            "daily_trade_count",
            gate._check_daily_trade_count(
                session,
                is_backtest=is_backtest,
                is_paper=effective_is_paper,
                source_strategy_id=effective_slot,
                decision_source=decision_source,
            ),
        ),
        ("trading_not_paused", gate._check_not_paused(session, is_backtest=is_backtest)),
        ("edge_status_not_paused", gate._check_edge_status_not_paused(session, is_backtest=is_backtest)),
        ("vix_threshold", gate._check_vix_threshold(session, as_of=as_of, is_backtest=is_backtest, symbol=symbol)),
        ("flash_crash_cooldown", gate._check_flash_crash_cooldown(symbol, is_backtest=is_backtest)),
        ("sizing_valid", gate._check_sizing_valid(sizing)),
        ("lot_size", gate._check_lot_size(sizing)),
        (
            "daily_drawdown",
            gate._check_daily_drawdown(
                session,
                equity,
                simulated_daily_pnl=simulated_daily_pnl,
                is_backtest=is_backtest,
                is_paper=effective_is_paper,
            ),
        ),
        (
            "weekly_drawdown",
            gate._check_weekly_drawdown(session, equity, is_backtest=is_backtest, is_paper=effective_is_paper),
        ),
        (
            "max_concurrent_positions",
            gate._check_max_positions(session, **max_pos_kwargs),
        ),
        (
            "no_duplicate_symbol",
            gate._check_no_duplicate(session, symbol, **no_dup_kwargs),
        ),
        (
            "portfolio_heat",
            gate._check_total_portfolio_heat(
                session, sizing, equity, simulated_positions=simulated_positions, is_paper=effective_is_paper
            ),
        ),
        (
            "daily_new_entry_heat",
            gate._check_daily_new_entry_heat(
                session,
                sizing,
                simulated_positions=simulated_positions,
                is_backtest=is_backtest,
                is_paper=effective_is_paper,
                source_strategy_id=effective_slot,
                decision_source=decision_source,
            ),
        ),
        ("weekend_proximity", gate.assess_weekend_gap_risk(session, symbol, as_of=as_of)),
        ("rollover_window", gate._check_rollover_window(symbol, as_of=as_of)),
        (
            "post_sl_cooldown",
            gate._check_post_loss_cooldown(
                session,
                symbol,
                as_of=as_of,
                is_backtest=is_backtest,
                is_paper=effective_is_paper,
                source_strategy_id=effective_slot,
            ),
        ),
        (
            "news_window",
            gate._check_news_window(session, symbol, as_of=as_of, is_backtest=is_backtest, is_paper=effective_is_paper),
        ),
        (
            "correlation_exposure",
            gate._check_correlation(
                session,
                symbol,
                direction,
                **corr_kwargs,
            ),
        ),
        (
            "consecutive_losses",
            gate._check_consecutive_losses(
                session,
                symbol,
                is_backtest=is_backtest,
                proposed_sizing=sizing,
                is_paper=effective_is_paper,
                source_strategy_id=effective_slot,
            ),
        ),
        ("data_freshness", gate._check_data_freshness(session, symbol, as_of=as_of, is_backtest=is_backtest)),
        (
            "timesfm_expectancy",
            gate._check_timesfm_expectancy(
                session, symbol, direction, sizing, is_backtest=is_backtest, proposal=analysis
            ),
        ),
        (
            "schmitt_regime",
            gate._check_schmitt_regime(
                session,
                symbol,
                simulated_positions=simulated_positions,
                is_backtest=is_backtest,
                is_paper=effective_is_paper,
                source_strategy_id=effective_slot,
                decision_source=decision_source,
            ),
        ),
        (
            "macro_regime",
            gate._check_macro_regime(
                session, symbol, direction, as_of=as_of, is_backtest=is_backtest, proposal=analysis
            ),
        ),
        (
            "vpin_toxicity",
            gate._check_vpin_toxicity(
                session, symbol, as_of=as_of, is_backtest=is_backtest, is_paper=effective_is_paper
            ),
        ),
        (
            "adv_liquidity_floor",
            gate._check_adv_liquidity(session, symbol, sizing, as_of=as_of, is_backtest=is_backtest),
        ),
        (
            "copula_tail_risk",
            gate._check_copula_tail_risk(
                session,
                symbol,
                simulated_positions=simulated_positions,
                as_of=as_of,
                is_backtest=is_backtest,
                is_paper=effective_is_paper,
            ),
        ),
        ("evidence_gate", gate._check_evidence_gate(session, symbol, analysis=analysis, is_backtest=is_backtest)),
        (
            "bounded_mandate",
            gate._check_bounded_mandate(
                session,
                symbol,
                sizing,
                as_of=as_of,
                simulated_positions=simulated_positions,
                is_paper=effective_is_paper,
            ),
        ),
        ("min_rr_ratio", gate._check_min_rr_ratio(sizing, analysis=analysis)),
        (
            "max_spread",
            gate._check_max_spread(
                session,
                symbol,
                is_backtest=is_backtest,
                is_paper=effective_is_paper,
                sizing=sizing,
                analysis=analysis,
            ),
        ),
    ]

    if analysis is not None:
        checks.append(
            ("analysis_quality_scores", gate._check_analysis_quality_scores(analysis, session=session, as_of=as_of))
        )
        checks.append(
            (
                "strategy_factor_exposure",
                gate._check_strategy_factor_exposure(
                    session, analysis, simulated_positions=simulated_positions, is_paper=effective_is_paper
                ),
            )
        )
    return checks


async def run_entry_evaluation(
    gate: Any,
    session: Any,
    symbol: str,
    direction: str,
    sizing: SizingResult,
    account_equity: float | None = None,
    analysis: Any | None = None,
    as_of: datetime | None = None,
    simulated_positions: list | None = None,
    simulated_equity: float | None = None,
    simulated_daily_pnl: float | None = None,
    is_backtest: bool = False,
    pair_group_id: str | None = None,
    is_paper: bool | None = None,
) -> RiskVerdict:
    """Execute full pre-execution risk evaluation and return an immutable RiskVerdict."""
    checks_passed: list[str] = []
    checks_failed: list[str] = []
    rejections: list[str] = []

    req_action = str(direction).lower().strip()
    if req_action in ("close", "exit", "flatten"):
        return RiskVerdict(
            approved=False,
            symbol=symbol,
            proposed_lots=sizing.recommended_lots if sizing else 0.0,
            checks_passed=[],
            checks_failed=["exit_action_in_entry_gate"],
            rejection_reasons=[
                "Exit/close orders must use RiskGate.evaluate_exit() rather than entry RiskGate.evaluate()"
            ],
        )

    gate.clear_expired_override_if_needed()
    effective_pair_group = pair_group_id or getattr(analysis, "pair_group_id", None)
    effective_is_paper = gate._resolve_is_paper(is_paper)
    source_strategy_id = getattr(analysis, "source_strategy_id", None) or (
        analysis.get("source_strategy_id") if isinstance(analysis, dict) else None
    )
    decision_source = getattr(analysis, "decision_source", None) or (
        analysis.get("decision_source") if isinstance(analysis, dict) else None
    )
    effective_slot = resolve_effective_strategy_slot(source_strategy_id, decision_source) or source_strategy_id

    if not is_backtest:
        ks_active = False
        if callable(gate._kill_switch_callback):
            try:
                ks_active = bool(gate._kill_switch_callback())
            except Exception:
                ks_active = True
        if not ks_active:
            from monika.core.paths import get_data_dir

            ks_active = (get_data_dir() / "kill_switch.flag").exists()
        if ks_active:
            return RiskVerdict(
                approved=False,
                symbol=symbol,
                proposed_lots=sizing.recommended_lots if sizing else 0.0,
                checks_passed=[],
                checks_failed=["disk_kill_switch_active"],
                rejection_reasons=[
                    "Emergency disk kill switch active (data/kill_switch.flag); all trading rejected (Fail-Closed)"
                ],
            )

    if not effective_is_paper and not is_backtest:
        try:
            live_eq_val = float(account_equity) if account_equity is not None else float("nan")
        except TypeError, ValueError:
            live_eq_val = float("nan")
        if account_equity is None or not math.isfinite(live_eq_val) or live_eq_val <= 0:
            return RiskVerdict(
                approved=False,
                symbol=symbol,
                proposed_lots=sizing.recommended_lots if sizing else 0.0,
                checks_passed=[],
                checks_failed=["live_equity_unavailable"],
                rejection_reasons=[
                    "Live account equity is unavailable, non-finite, or zero; order rejected for capital preservation"
                ],
            )
        equity = live_eq_val
    else:
        fallback_equity = gate._resolve_paper_initial_balance()
        equity = (
            simulated_equity if (is_backtest and simulated_equity is not None) else (account_equity or fallback_equity)
        )

    try:
        from monika.domain.ports import emit_risk_hook

        await emit_risk_hook(
            "PRE_RISK_GATE",
            symbol=symbol,
            direction=direction,
            sizing=sizing,
            equity=equity,
            analysis=analysis,
        )
    except Exception as e:
        logger.debug(f"Plugin PRE_RISK_GATE error: {e}")

    async def run_check(name: str, coro: Any) -> None:
        try:
            ok, reason = await coro
            if ok:
                checks_passed.append(name)
            else:
                checks_failed.append(name)
                rejections.append(f"[{name}] {reason}")
        except Exception as e:
            checks_failed.append(name)
            rejections.append(f"[{name}] Check error: {e}")
            logger.error(f"RiskGate check '{name}' raised exception: {e}")

    checks: list[tuple[str, Any]] = []
    try:
        checks = build_entry_checks(
            gate,
            session=session,
            symbol=symbol,
            direction=direction,
            sizing=sizing,
            equity=equity,
            analysis=analysis,
            as_of=as_of,
            simulated_positions=simulated_positions,
            simulated_daily_pnl=simulated_daily_pnl,
            is_backtest=is_backtest,
            effective_pair_group=effective_pair_group,
            effective_is_paper=effective_is_paper,
            effective_slot=effective_slot,
            decision_source=decision_source,
        )
        for name, coro in checks:
            await run_check(name, coro)
    finally:
        for _, coro in checks:
            if inspect.iscoroutine(coro):
                try:
                    coro.close()
                except Exception as exc:
                    logger.debug("Cleanup of unawaited risk check coroutine failed: %s", exc)

    if hasattr(gate, "modular_risk_registry") and gate.modular_risk_registry:
        try:
            _, mod_passed, mod_failed, mod_reasons = await gate.modular_risk_registry.evaluate_modular_rules(
                session=session,
                symbol=symbol,
                direction=direction,
                sizing=sizing,
                account_equity=equity,
                analysis=analysis,
                is_backtest=is_backtest,
            )
            checks_passed.extend(mod_passed)
            checks_failed.extend(mod_failed)
            rejections.extend(mod_reasons)
        except Exception as e:
            logger.error(f"Modular risk registry evaluation failed: {e}")
            checks_failed.append("modular_risk_registry")
            rejections.append(f"[modular_risk_registry] Evaluation crashed: {e}")

    approved = len(checks_failed) == 0
    verdict = RiskVerdict(
        approved=approved,
        symbol=symbol,
        proposed_lots=sizing.recommended_lots,
        checks_passed=checks_passed,
        checks_failed=checks_failed,
        rejection_reasons=rejections,
    )
    try:
        from monika.domain.ports import emit_risk_hook

        await emit_risk_hook(
            "ON_RISK_CHECK",
            symbol=symbol,
            direction=direction,
            verdict=verdict,
            approved=approved,
            checks_failed=checks_failed,
        )
    except Exception as e:
        logger.debug(f"Plugin ON_RISK_CHECK error: {e}")

    if not is_backtest:
        await dispatch_post_eval_effects(gate, session, symbol, direction, sizing, verdict)

    log_fn = logger.debug if is_backtest else (logger.info if approved else logger.warning)
    log_fn(verdict.summary())
    return verdict


def evaluate_exit_verdict(symbol: str, close_lots: float, open_position_volume: float) -> RiskVerdict:
    """Explicit, bounded exit gate ensuring closures are finite, positive, and <= open volume."""
    try:
        close_f = float(close_lots)
        open_f = float(open_position_volume)
    except TypeError, ValueError:
        close_f = float("nan")
        open_f = float("nan")

    if not math.isfinite(close_f) or not math.isfinite(open_f) or close_f <= 0.0 or open_f <= 0.0:
        return RiskVerdict(
            approved=False,
            symbol=symbol,
            proposed_lots=0.0,
            checks_passed=[],
            checks_failed=["invalid_exit_volume"],
            rejection_reasons=[
                f"Exit volume ({close_lots!r}) and open position volume ({open_position_volume!r}) must be finite and > 0"
            ],
        )
    if close_f > open_f + 1e-8:
        return RiskVerdict(
            approved=False,
            symbol=symbol,
            proposed_lots=close_f,
            checks_passed=[],
            checks_failed=["exit_exceeds_open_volume"],
            rejection_reasons=[f"Exit volume {close_f} exceeds open position volume {open_f}"],
        )
    return RiskVerdict(
        approved=True,
        symbol=symbol,
        proposed_lots=close_f,
        checks_passed=["bounded_exit_verified"],
        checks_failed=[],
        rejection_reasons=[],
    )


async def evaluate_slave_limits(
    gate: Any,
    account_id: str,
    symbol: str,
    volume: float,
    slave_info: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Validate multi-account slave execution limits fail-closed."""
    if gate._kill_switch_callback and gate._kill_switch_callback():
        return False, "Kill switch is active"

    if gate.flash_crash_detector:
        if hasattr(
            gate.flash_crash_detector, "is_symbol_quarantined"
        ) and gate.flash_crash_detector.is_symbol_quarantined(symbol):
            return False, f"Symbol {symbol} is quarantined by FlashCrashDetector"
        if hasattr(gate.flash_crash_detector, "is_symbol_blocked") and gate.flash_crash_detector.is_symbol_blocked(
            symbol
        ):
            return False, f"Symbol {symbol} is quarantined by FlashCrashDetector"

    try:
        vol_f = float(volume)
    except TypeError, ValueError:
        return False, "Slave volume is non-numeric"

    if not math.isfinite(vol_f) or vol_f <= 0.0:
        return False, f"Slave volume {vol_f} is non-positive or NaN"
    if vol_f > 100.0:
        return False, f"Slave volume {vol_f} exceeds hard safety cap of 100.0 lots"

    if slave_info:
        free_margin = slave_info.get("free_margin") if "free_margin" in slave_info else slave_info.get("margin_free")
        if free_margin is not None:
            try:
                fm_f = float(free_margin)
                if not math.isfinite(fm_f) or fm_f <= 0.0:
                    return False, f"Slave account {account_id} has non-positive free margin: {fm_f}"
            except TypeError, ValueError:
                return False, "Slave free_margin is unparseable"
    return True, "Slave limits passed"


__all__ = [
    "build_entry_checks",
    "evaluate_exit_verdict",
    "evaluate_slave_limits",
    "run_entry_evaluation",
]
