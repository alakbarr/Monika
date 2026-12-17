import json
import logging
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Dict, Optional

from langchain_core.runnables.config import RunnableConfig

import monika.core.primitives.clock as clock
from monika.application.analysis.strategies.base_strategy import StrategyTier
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.graph.state import TradingState
from monika.application.validation.data_validator import is_equity_market_closed
from monika.core.risk.quant_scorecard import (
    AI_DISCRETIONARY_SLOT,
    extract_macro_council_scorecard,
    extract_quant_scorecard,
    is_concordant_source,
    is_macro_council_source,
    is_quantitative_source,
)
from monika.domain.market.instrument_identity import is_equity_cfd_symbol
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.ExecutionNode")


def _graph_store() -> GraphStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _graph_runtime() -> GraphRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


from monika.core.config.strategy_profiles import (
    DETERMINISTIC_QUANT_PROFILE_STRATEGIES as _QUANT_PROFILE_STRATS,
)


async def execution_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Node untuk mengeksekusi order via ExecutionService (auto_execute).
    Hard-locks cooperative sub-agent interrupts while active broker execution runs.
    """
    from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry

    with get_agent_interrupt_registry().critical_execution_guard("execution_node"):
        return await _execution_node_impl(state, config)


async def _execution_node_impl(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    summary = state.get("summary", {})
    approved_trades = state.get("approved_trades")
    if approved_trades is None:
        logger.error("[ExecutionNode] Fail-closed: 'approved_trades' missing from state (RiskGate clearance required).")
        return {
            "summary": {
                **dict(summary),
                "execution": {"status": "blocked_missing_risk_gate", "executed": 0},
            }
        }
    # RiskGate clearance strictly respected: if approved_trades is empty, zero trades executed!
    actionable = list(approved_trades)

    if scheduler is None:
        logger.error("Scheduler not found in config")
        return {"summary": summary}

    trading_cfg = scheduler.settings.get("trading", {})
    auto_execute: bool = trading_cfg.get("auto_execute", False)

    if auto_execute and scheduler._mt5 and actionable:
        from monika.core.config.risk_defaults import DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE

        min_confluence = trading_cfg.get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE)
        min_confidence = trading_cfg.get("auto_execute_min_confidence", 0.60)
        # Structured execution telemetry. CyclePerformance must report what
        # actually reached the broker, not a string log grep.
        exec_stats: Dict[str, Any] = {
            "attempted": 0,
            "executed": 0,
            "rejected": 0,
            "failed": 0,
            "symbols_executed": [],
        }

        # [NEW] Check override
        try:
            async with get_session() as session:
                cfg_val = await _graph_store().get_system_config_value(
                    "auto_execute_min_confidence_override", tx=session
                )
                if cfg_val:
                    min_confidence = float(cfg_val)
        except Exception as exc:
            logger.debug("ExecutionNode auto_execute_min_confidence_override lookup skipped: %s", exc)

        start_hr = trading_cfg.get("auto_execute_active_hours_utc_start", 6)
        end_hr = trading_cfg.get("auto_execute_active_hours_utc_end", 22)
        hour = clock.now().hour

        # Support overnight windows (e.g., start=22, end=6)
        if start_hr <= end_hr:
            is_active = start_hr <= hour < end_hr
        else:
            is_active = hour >= start_hr or hour < end_hr

        trades_to_execute = list(actionable)
        if not is_active:
            # Check Asian session assets (Tokyo 00:00 - 09:00 UTC), 24/7 crypto, Metals, Open NYSE equities, and Quant Profile strategies
            from monika.domain.market.session_info import is_symbol_eligible_outside_active_hours

            now_utc = clock.now()

            eligible_outside = []
            bypassed_outside = []
            for item in actionable:
                sym = item[0] if isinstance(item, tuple) else (item.get("symbol") if isinstance(item, dict) else "")
                item_meta = (
                    item[1]
                    if (isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], dict))
                    else (item if isinstance(item, dict) else {})
                )
                strat_id = str(item_meta.get("source_strategy_id") or "").strip()
                dec_src = str(item_meta.get("decision_source") or "").strip()

                if (
                    is_symbol_eligible_outside_active_hours(sym, hour)
                    or is_macro_council_source(strat_id, dec_src)
                    or (
                        strat_id in _QUANT_PROFILE_STRATS
                        and StrategyRegistry.get_tier(strat_id, symbol=sym) == StrategyTier.VALIDATED
                    )
                    or (is_equity_cfd_symbol(sym) and not is_equity_market_closed(now_utc))
                ):
                    eligible_outside.append(item)
                else:
                    bypassed_outside.append(item)

            if eligible_outside:
                logger.info(
                    f"[Step 7b] Outside active hours ({hour} UTC), but {len(eligible_outside)} Asian/Crypto eligible trades proceed to auto-execution: {[t[0] if isinstance(t, tuple) else t.get('symbol') for t in eligible_outside]}"
                )
                trades_to_execute = eligible_outside
                if bypassed_outside:
                    try:
                        from monika.application.graph.nodes.risk.proposal_notifier import send_proposal_notifications

                        await send_proposal_notifications(
                            bypassed_outside,
                            banner_notice=f"Auto-execution bypassed: Outside active trading hours ({hour}:00 UTC not in {start_hr}:00-{end_hr}:00 UTC).",
                        )
                    except Exception as notify_err:
                        logger.error(f"Failed to dispatch fallback proposal: {notify_err}")
            else:
                logger.info(
                    f"[Step 7b] auto_execute skipped: Outside active hours ({hour} UTC not in {start_hr}-{end_hr})"
                )
                summary["execution"] = {"status": "skipped_outside_active_hours"}
                try:
                    from monika.application.graph.nodes.risk.proposal_notifier import send_proposal_notifications

                    await send_proposal_notifications(
                        actionable,
                        banner_notice=f"Auto-execution bypassed: Outside active trading hours ({hour}:00 UTC not in {start_hr}:00-{end_hr}:00 UTC).",
                    )
                except Exception as notify_err:
                    logger.error(f"Failed to dispatch fallback proposal: {notify_err}")
                trades_to_execute = []

        if not trades_to_execute:
            pass
        else:
            logger.info("[Step 7b] auto_execute=true — executing orders immediately...")

            exec_svc = getattr(scheduler, "execution_service", None) or getattr(scheduler, "_execution_service", None)
            if exec_svc is None:
                from monika.application.bootstrap import resolve_shared_execution_service

                exec_svc = resolve_shared_execution_service(
                    settings=scheduler.settings,
                    mt5_client=scheduler._mt5,
                    dry_run=getattr(scheduler, "dry_run", False),
                )
            equity = None
            try:
                account = await scheduler._mt5.get_account_info()
                if account and account.get("equity", 0) > 0:
                    equity = account.get("equity")
                else:
                    logger.error("MT5 returned zero or null equity. Auto-execute BLOCKED this cycle.")
                    try:
                        await _graph_runtime().send_warning(
                            "[PERINGATAN] <b>Auto-Execute BLOCKED</b>\nMT5 could not verify account equity."
                        )
                    except Exception as exc:
                        logger.debug("Equity missing block warning notification skipped: %s", exc)
                    summary["execution"] = {"status": "blocked_no_equity_data", "count": 0}
                    return {"summary": summary}
            except Exception as e:
                logger.error(f"Could not get account equity for auto-execute: {e}.")
                summary["execution"] = {"status": "blocked_equity_error", "error": str(e)}
                return {"summary": summary}

            exec_results = {}
            for sym, r in trades_to_execute:
                analysis_id = r.get("analysis_id")
                if analysis_id is None:
                    logger.error(
                        f"[ExecutionNode] Missing 'analysis_id' for actionable proposal {sym} — failing closed and skipping execution."
                    )
                    exec_results[sym] = "failed_closed_missing_analysis_id"
                    continue
                raw_conf = r.get("confidence", 0)
                from monika.application.calibration.confidence_calibrator import get_calibrated_confidence

                async with get_session() as cal_session:
                    calibrated_conf = await get_calibrated_confidence(
                        cal_session, raw_conf, regime=r.get("market_regime") or r.get("regime")
                    )
                effective_min = max(0.50, min_confidence - 0.08)
                if calibrated_conf < effective_min:
                    logger.info(
                        f"Execution for {sym} skipped: calibrated confidence {calibrated_conf:.2f} < {effective_min:.2f} (base: {min_confidence:.2f})"
                    )
                    exec_results[sym] = "skipped_low_confidence"
                    try:
                        from monika.application.graph.nodes.risk.proposal_notifier import send_proposal_notifications

                        await send_proposal_notifications(
                            [(sym, r)],
                            banner_notice=f"Auto-execution bypassed: Calibrated confidence ({calibrated_conf:.0%}) below automated threshold ({effective_min:.0%}).",
                        )
                    except Exception as notify_err:
                        logger.error(f"Failed to dispatch fallback proposal for {sym}: {notify_err}")
                    continue

                async with get_session() as check_session:
                    sym_stats = await scheduler._get_symbol_paper_stats(check_session, sym)

                from monika.application.analysis.memory.decision_log import DecisionLogger

                item_strat_id = str(r.get("source_strategy_id") or "").strip() if isinstance(r, dict) else ""
                exempt_sym_wr_block = (
                    item_strat_id in _QUANT_PROFILE_STRATS
                    and StrategyRegistry.get_tier(item_strat_id, symbol=sym) == StrategyTier.VALIDATED
                )
                if sym_stats.get("blocked") and not exempt_sym_wr_block:
                    logger.warning(f"Auto-execute blocked for {sym}: symbol WR < 35%")
                    exec_results[sym] = f"blocked_symbol_wr_{sym_stats.get('win_rate', 0):.0f}pct"
                    async with get_session() as session:
                        await DecisionLogger.log_paper_whatif(
                            session,
                            analysis_id,
                            sym,
                            r.get("decision", "wait"),
                            r.get("confidence", 0),
                            None,
                            "Blocked by symbol WR",
                            "execution_node_blocked",
                        )
                    continue

                max_execute_age_minutes = scheduler.settings.get("execution", {}).get(
                    "max_analysis_age_for_execute_minutes", 20
                )

                async with get_session() as session:
                    store = _graph_store()
                    ana: Any = await store.find_asset_analysis_by_id(analysis_id, tx=session)

                    if ana:
                        if scheduler.settings.get("adversarial_check", {}).get("enabled", True):
                            cached_val = await store.get_system_config_value(
                                f"adversarial_outcome_{analysis_id}", tx=session
                            )

                            if cached_val:
                                try:
                                    adversarial_result = json.loads(cached_val)
                                    if adversarial_result.get("hard_block"):
                                        logger.warning(
                                            f"[AdversarialCheck] HARD BLOCK {sym} (cached): {adversarial_result.get('hard_block_reason', 'unknown')}"
                                        )
                                        exec_results[sym] = f"hard_blocked_adversarial_cached"
                                        continue

                                    alert_on_extreme_val = await store.get_system_config_value(
                                        "adversarial_alert_on_extreme_only_override", tx=session
                                    )
                                    alert_on_extreme = (
                                        (alert_on_extreme_val == "true")
                                        if alert_on_extreme_val is not None
                                        else scheduler.settings.get("adversarial_check", {}).get(
                                            "alert_on_extreme_only", True
                                        )
                                    )

                                    if adversarial_result.get("recommend_block"):
                                        if not alert_on_extreme or adversarial_result.get("quality") == "low":
                                            logger.warning(
                                                f"[AdversarialCheck] Blocking {sym} (cached): {adversarial_result.get('block_reason', 'unknown')}"
                                            )
                                            exec_results[sym] = f"blocked_adversarial_cached"
                                            continue
                                except Exception as e:
                                    logger.debug(f"Failed to read cached adversarial check: {e}")

                        if ana.execution_status == "rejected":
                            exec_results[sym] = "rejected_by_admin"
                            await DecisionLogger.log_paper_whatif(
                                session,
                                analysis_id,
                                sym,
                                r.get("decision", "wait"),
                                r.get("confidence", 0),
                                None,
                                "Rejected by admin",
                                "admin_reject",
                                context_snapshot_id=ana.context_snapshot_id,
                                ssvp_cds_score=ana.ssvp_cds_score_at_analysis,
                            )
                            continue

                        if ana.generated_at:
                            gen_at = (
                                ana.generated_at.replace(tzinfo=timezone.utc)
                                if ana.generated_at.tzinfo is None
                                else ana.generated_at
                            )
                            age_minutes = (clock.now() - gen_at).total_seconds() / 60
                            if age_minutes > max_execute_age_minutes:
                                exec_results[sym] = f"skipped_stale_analysis_{age_minutes:.0f}min"
                                await DecisionLogger.log_paper_whatif(
                                    session,
                                    analysis_id,
                                    sym,
                                    r.get("decision", "wait"),
                                    r.get("confidence", 0),
                                    None,
                                    "Analysis stale",
                                    "stale_analysis",
                                    context_snapshot_id=ana.context_snapshot_id,
                                    ssvp_cds_score=ana.ssvp_cds_score_at_analysis,
                                )
                                continue

                        cs = ana.confluence_score
                        dec_source = getattr(ana, "decision_source", None)
                        is_edge_signal = (
                            is_quantitative_source(dec_source)
                            or (
                                is_concordant_source(dec_source)
                                and cs is None
                                and extract_quant_scorecard(ana) is not None
                            )
                            or (
                                is_macro_council_source(getattr(ana, "source_strategy_id", None), dec_source)
                                and extract_macro_council_scorecard(ana) is not None
                            )
                        )
                        if not is_edge_signal:
                            eff_min_confluence = min_confluence
                            try:
                                from monika.application.analysis.calculators.unified_threshold_calculator import (
                                    compute_unified_confluence_threshold,
                                )

                                eff_thresh, _ = await compute_unified_confluence_threshold(
                                    session,
                                    sym,
                                    scheduler.settings,
                                    source_strategy_id=getattr(ana, "source_strategy_id", None)
                                    or AI_DISCRETIONARY_SLOT,
                                )
                                eff_min_confluence = int(eff_thresh)
                            except Exception:
                                eff_min_confluence = min_confluence
                            if cs is None:
                                exec_results[sym] = "blocked_missing_confluence_score"
                                await DecisionLogger.log_paper_whatif(
                                    session,
                                    analysis_id,
                                    sym,
                                    r.get("decision", "wait"),
                                    r.get("confidence", 0),
                                    None,
                                    "Missing confluence",
                                    "no_confluence",
                                    context_snapshot_id=ana.context_snapshot_id,
                                    ssvp_cds_score=ana.ssvp_cds_score_at_analysis,
                                )
                                continue
                            if cs < eff_min_confluence:
                                exec_results[sym] = f"skipped_low_confluence_{cs}"
                                await DecisionLogger.log_paper_whatif(
                                    session,
                                    analysis_id,
                                    sym,
                                    r.get("decision", "wait"),
                                    r.get("confidence", 0),
                                    cs,
                                    "Low confluence",
                                    "low_confluence",
                                    context_snapshot_id=ana.context_snapshot_id,
                                    ssvp_cds_score=ana.ssvp_cds_score_at_analysis,
                                )
                                try:
                                    from monika.application.graph.nodes.risk.proposal_notifier import (
                                        send_proposal_notifications,
                                    )

                                    from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE

                                    await send_proposal_notifications(
                                        [(sym, r)],
                                        banner_notice=f"Auto-execution bypassed: Confluence score ({cs}/{DEFAULT_MAX_CONFLUENCE_SCORE}) below automated threshold ({eff_min_confluence}).",
                                    )
                                except Exception as notify_err:
                                    logger.error(f"Failed to dispatch fallback proposal for {sym}: {notify_err}")
                                continue

                        ps = ana.priced_in_score
                        if ps is not None and ps >= 8:
                            exec_results[sym] = "blocked_priced_in_too_high"
                            await DecisionLogger.log_paper_whatif(
                                session,
                                analysis_id,
                                sym,
                                r.get("decision", "wait"),
                                r.get("confidence", 0),
                                cs,
                                "Priced in too high",
                                "priced_in",
                                context_snapshot_id=ana.context_snapshot_id,
                                ssvp_cds_score=ana.ssvp_cds_score_at_analysis,
                            )
                            continue

                        # Phase 7: Pre-Execution Market Replay & Slippage Simulation Sandbox
                        try:
                            from monika.domain.risk.execution_simulator import ExecutionSimulator

                            simulator = ExecutionSimulator(scheduler.settings, mt5_client=scheduler._mt5)
                            entry_p = float(ana.entry_price or ana.price_at_analysis or r.get("entry_price") or 0.0)
                            sl_p = float(ana.stop_loss or r.get("stop_loss") or 0.0)
                            tp_p = float(ana.take_profit or r.get("take_profit") or 0.0)
                            direction_str = str(ana.decision or r.get("decision") or "buy")
                            volume_val = float(getattr(ana, "lot_size", None) or r.get("lot_size", 0.01) or 0.01)

                            if entry_p > 0 and sl_p > 0 and tp_p > 0:
                                sim_result = await simulator.simulate_execution(
                                    symbol=sym,
                                    direction=direction_str,
                                    entry_price=entry_p,
                                    stop_loss=sl_p,
                                    take_profit=tp_p,
                                    volume=volume_val,
                                    session=session,
                                    as_of=clock.now(),
                                )

                                if not sim_result.resilient:
                                    logger.warning(
                                        f"[SlippageSandbox] Execution for {sym} blocked: {sim_result.rejection_reason}"
                                    )
                                    exec_results[sym] = "blocked_slippage_drag"
                                    ana.execution_status = "rejected"
                                    ana.execution_notes = sim_result.rejection_reason
                                    await DecisionLogger.log_paper_whatif(
                                        session,
                                        analysis_id,
                                        sym,
                                        r.get("decision", "wait"),
                                        r.get("confidence", 0),
                                        cs,
                                        f"Slippage drag: {sim_result.rejection_reason}",
                                        "slippage_drag",
                                        context_snapshot_id=ana.context_snapshot_id,
                                        ssvp_cds_score=ana.ssvp_cds_score_at_analysis,
                                    )
                                    await session.commit()
                                    continue
                        except Exception as sim_err:
                            logger.error(
                                f"[SlippageSandbox] Simulation check error for {sym}: {sim_err} — failing closed to avoid unverified execution risk.",
                                exc_info=True,
                            )
                            exec_results[sym] = "blocked_slippage_simulation_error"
                            ana.execution_status = "rejected"
                            ana.execution_notes = f"Slippage simulation error: {sim_err}"
                            await DecisionLogger.log_paper_whatif(
                                session,
                                analysis_id,
                                sym,
                                r.get("decision", "wait"),
                                r.get("confidence", 0),
                                cs,
                                f"Slippage simulation error: {sim_err}",
                                "slippage_sim_error",
                                context_snapshot_id=ana.context_snapshot_id,
                                ssvp_cds_score=ana.ssvp_cds_score_at_analysis,
                            )
                            await session.commit()
                            continue

                        try:
                            exec_stats["attempted"] += 1
                            if isinstance(r, dict):
                                t_json = r.get("trailing_override_json")
                                if not t_json and isinstance(r.get("trailing_override"), dict):
                                    t_json = json.dumps(r["trailing_override"])
                                if t_json:
                                    setattr(ana, "_trailing_override_json", str(t_json))
                                setattr(ana, "_trade_meta", r)
                            result = await exec_svc.execute_analysis(session, ana, equity)
                            exec_results[sym] = result.summary() if hasattr(result, "summary") else str(result)
                            logger.info(f"Execution for {sym}: {exec_results[sym]}")

                            # TAMBAHKAN: Update status di DB agar tidak diulang
                            if hasattr(result, "executed"):
                                if result.executed:
                                    ana.execution_status = "executed"
                                    exec_stats["executed"] += 1
                                    exec_stats["symbols_executed"].append(sym)
                                    try:
                                        from monika.application.graph.nodes.risk.proposal_notifier import (
                                            send_execution_notification,
                                        )

                                        await send_execution_notification(ana, result)
                                    except Exception as notify_err:
                                        logger.warning(
                                            f"Failed to dispatch execution notification for {sym}: {notify_err}"
                                        )
                                elif not getattr(result, "risk_approved", False):
                                    ana.execution_status = "rejected"
                                    exec_stats["rejected"] += 1
                                else:
                                    ana.execution_status = "failed"  # MT5 Error
                                    exec_stats["failed"] += 1
                            else:
                                ana.execution_status = "failed"
                                exec_stats["failed"] += 1
                        except Exception as e:
                            logger.error(f"Execution failed for {sym}: {e}")
                            exec_results[sym] = f"error: {str(e)[:100]}"
                            exec_stats["failed"] += 1
                            try:
                                await store.rollback_tx(tx=session)
                                ana = await store.find_asset_analysis_by_id(analysis_id, tx=session)
                                if ana:
                                    ana.execution_status = "failed"
                            except Exception as rb_err:
                                logger.debug(f"Rollback failed: {rb_err}")

                        await store.commit_tx(tx=session)
                    else:
                        logger.warning(f"Analysis {analysis_id} not found for execution")

            summary["execution"] = exec_results
            summary["execution_stats"] = exec_stats

    # Hitung API Cost
    try:
        stage1_in = summary.get("fundamental", {}).get("input_tokens", 0)
        stage1_out = summary.get("fundamental", {}).get("output_tokens", 0)
        stage2_in = sum(r.get("input_tokens", 0) for r in summary.get("per_asset", {}).values() if isinstance(r, dict))
        stage2_out = sum(
            r.get("output_tokens", 0) for r in summary.get("per_asset", {}).values() if isinstance(r, dict)
        )
        for cog_key in ("debate", "reflection", "plan_refinements", "risk_gate"):
            cog_data = summary.get(cog_key)
            if isinstance(cog_data, dict):
                if "input_tokens" in cog_data or "output_tokens" in cog_data:
                    stage2_in += int(cog_data.get("input_tokens", 0) or 0)
                    stage2_out += int(cog_data.get("output_tokens", 0) or 0)
                else:
                    for sub_v in cog_data.values():
                        if isinstance(sub_v, dict):
                            stage2_in += int(sub_v.get("input_tokens", 0) or 0)
                            stage2_out += int(sub_v.get("output_tokens", 0) or 0)

        cycle_id_val = state.get("cycle_id")

        async with get_session() as session:
            cost_usd = await _graph_store().log_cycle_cost(
                stage1_in=stage1_in,
                stage1_out=stage1_out,
                stage2_in=stage2_in,
                stage2_out=stage2_out,
                settings=scheduler.settings,
                cycle_id=cycle_id_val,
                tx=session,
            )
            summary["api_cost_usd"] = cost_usd
    except Exception as e:
        logger.error(f"Failed to calculate cycle cost: {e}")

    return {"summary": summary}
