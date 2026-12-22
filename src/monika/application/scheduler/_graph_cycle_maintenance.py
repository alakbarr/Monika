import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.GraphCycleScheduler")


async def run_post_cycle_housekeeping(
    scheduler: Any,
    final_state: dict[str, Any],
    summary: dict[str, Any],
    start: datetime,
    elapsed: float,
    cycle_id: str,
    prior_insights: dict[str, Any],
) -> None:
    """Persist cycle metrics, cross-cycle state, cleanup, and post-cycle hooks."""
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    store = _gcs._cycle_store()

    try:
        from monika.application.analysis.event_broadcaster import emit_analysis_event

        appr = final_state.get("approved_trades", [])
        if appr:
            dec_list = []
            for t in appr:
                if isinstance(t, dict):
                    dec_list.append(f"{t.get('symbol')} {t.get('direction', '').upper()}".strip())
                elif isinstance(t, tuple) and len(t) == 2:
                    sym, plan = t
                    d = ""
                    if isinstance(plan, dict):
                        d = plan.get("direction", "")
                    elif hasattr(plan, "direction"):
                        d = getattr(plan, "direction", "")
                    dec_list.append(f"{sym} {str(d).upper()}".strip())
            dec_str = ", ".join(dec_list) if dec_list else "APPROVED"
        else:
            dec_str = "WAIT" if not final_state.get("errors") else "ERROR"
        emit_analysis_event(
            "analysis_cycle_complete",
            {
                "cycle_id": cycle_id,
                "decision": dec_str,
                "outcome_details": f"{len(appr)} trade(s) approved, {len(final_state.get('errors', []))} error(s)",
                "elapsed_s": elapsed,
            },
        )
    except Exception as e:
        logger.debug(f"Failed emitting analysis_cycle_complete: {e}")

    summary_data = final_state.get("summary", {})
    if summary_data.get("api_cost_usd") is None:
        try:
            stage1_in = summary_data.get("fundamental", {}).get("input_tokens", 0)
            stage1_out = summary_data.get("fundamental", {}).get("output_tokens", 0)
            stage2_in = sum(
                r.get("input_tokens", 0) for r in summary_data.get("per_asset", {}).values() if isinstance(r, dict)
            )
            stage2_out = sum(
                r.get("output_tokens", 0) for r in summary_data.get("per_asset", {}).values() if isinstance(r, dict)
            )
            cycle_id_val = final_state.get("cycle_id") or summary_data.get("cycle_id")
            async with _gcs.get_session() as cost_session:
                cost_usd = await store.log_cycle_cost(
                    stage1_in=stage1_in,
                    stage1_out=stage1_out,
                    stage2_in=stage2_in,
                    stage2_out=stage2_out,
                    settings=scheduler.settings,
                    cycle_id=cycle_id_val,
                    tx=cost_session,
                )
                summary_data["api_cost_usd"] = cost_usd
        except Exception as cost_err:
            logger.debug(f"Post-cycle cost tracking fallback failed: {cost_err}")

    await scheduler._log_summary(final_state.get("summary", {}))

    try:
        async with _gcs.get_session() as session:
            await scheduler._check_system_health_trend(session)

            from monika.application.calibration.confidence_calibrator import compute_confidence_calibration

            cal_cfg = (scheduler.settings or {}).get("confidence_calibration")
            cal_interval = max(1, int(cal_cfg.get("check_interval_cycles", 1))) if isinstance(cal_cfg, dict) else 1
            cycle_count = int(getattr(scheduler, "_cycle_count", 0) or 0)
            if cycle_count == 0 or cycle_count % cal_interval == 0:
                import inspect

                cal_params = inspect.signature(compute_confidence_calibration).parameters
                if "settings" in cal_params:
                    calibration = await compute_confidence_calibration(session, settings=scheduler.settings)
                else:
                    calibration = await compute_confidence_calibration(session)
                if not calibration.get("confidence_is_calibrated") and calibration.get("total_analyzed", 0) >= 30:
                    await _gcs._notification_port().send_warning(
                        f"[PERINGATAN] <b>Confidence Calibration Issue</b>\n"
                        f"Higher confidence scores do NOT reliably predict higher win rates.\n"
                        f"{calibration.get('recommendation', '')}"
                    )

                from monika.application.calibration.decision_calibrator import get_decision_calibrator

                dec_cal_enabled = (
                    bool(cal_cfg.get("decision_model_calibration_enabled", True)) if isinstance(cal_cfg, dict) else True
                )
                if dec_cal_enabled:
                    dec_min = max(50, int(cal_cfg.get("decision_min_samples", 50))) if isinstance(cal_cfg, dict) else 50
                    dec_cal = get_decision_calibrator()
                    refit_rep = dec_cal.refit_all_from_observations(min_samples=dec_min)
                    await dec_cal.save_to_store(session)
                    drifted_buckets = [
                        f"{bk} (ECE={m['calibrated_ece']:.3f}, BSS={m['brier_skill_score']:.3f})"
                        for bk, m in refit_rep.items()
                        if m.get("drifted")
                    ]
                    if drifted_buckets:
                        await _gcs._notification_port().send_warning(
                            "[PERINGATAN] <b>Decision Model Calibration Drift</b>\n" + "\n".join(drifted_buckets[:5])
                        )
    except Exception as e:
        logger.debug(f"Health trend check failed (non-fatal): {e}")

    try:
        async with _gcs.get_session() as session:
            await store.cleanup_old_records(settings=scheduler.settings, tx=session)
        logger.debug("Post-cycle DB cleanup completed")

        try:
            from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

            cw = ChronicleWriter(scheduler.settings)
            async with _gcs.get_session() as chron_session:
                chron_res = await cw.maintain_chronicle_lifecycle(chron_session)
                if isinstance(chron_res, dict) and chron_res.get("status") == "success":
                    logger.info(f"MarketChronicle lifecycle consolidation successful: {chron_res.get('stats')}")
        except Exception as chron_err:
            logger.debug(f"MarketChronicle lifecycle maintenance skip: {chron_err}")
        try:
            await store.run_post_cleanup_maintenance()
            logger.debug("Post-cycle DB autocommit maintenance completed")
        except Exception as maint_err:
            logger.debug(f"Post-cycle DB maintenance skipped (non-fatal): {maint_err}")
    except Exception as e:
        logger.error(f"Post-cycle DB cleanup failed: {e}")

    try:
        gc_report = await scheduler.run_memory_lifecycle_gc()
        logger.debug(f"Post-cycle memory lifecycle GC completed: {gc_report}")
    except Exception as e:
        logger.debug(f"Post-cycle memory lifecycle GC skip (non-fatal): {e}")

    try:
        async with _gcs.get_session() as session:
            rolling = await store.get_rolling_7day_cost(tx=session)
            from monika.core.config.settings import DEFAULT_MONTHLY_BUDGET_USD

            monthly_budget = scheduler.settings.get("cost_tracking", {}).get(
                "monthly_budget_usd", DEFAULT_MONTHLY_BUDGET_USD
            )
            raw_proj = rolling.get("projected_monthly", 0.0)
            proj_monthly = (
                float(raw_proj) if isinstance(raw_proj, (int, float, str)) and not isinstance(raw_proj, bool) else 0.0
            )
            if proj_monthly > monthly_budget * 0.9:
                logger.warning(f"Cost projection: ${proj_monthly:.2f}/month (budget: ${monthly_budget:.2f})")
    except Exception as e:
        logger.debug(f"Cost projection check failed (non-fatal): {e}")

    await _record_cycle_performance(scheduler, final_state, summary, start, elapsed, cycle_id)
    await _persist_cross_cycle_state(scheduler, final_state, prior_insights)
    await _run_lesson_consolidation_if_due(scheduler)

    try:
        await scheduler.cleanup_user_market_intel(cycle_id)
    except Exception as e:
        logger.warning(f"UserMarketIntel lifecycle cleanup failed (non-fatal): {e}")

    try:
        from monika.core.telemetry.report_writer import ReportWriter

        writer = ReportWriter()
        await writer.write_cycle_report_async(cycle_id, final_state)
        logger.info(f"Cycle report saved for cycle {cycle_id}")
    except Exception as e:
        logger.debug(f"Report generation failed (non-fatal): {e}")

    try:
        from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager

        await get_plugin_manager().emit(
            PluginHook.POST_CYCLE,
            cycle_id=cycle_id,
            final_state=final_state,
            summary=final_state.get("summary", summary),
        )
    except Exception as e:
        logger.debug(f"POST_CYCLE hook execution failed (non-fatal): {e}")


async def _record_cycle_performance(
    scheduler: Any,
    final_state: dict[str, Any],
    summary: dict[str, Any],
    start: datetime,
    elapsed: float,
    cycle_id: str,
) -> None:
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    store = _gcs._cycle_store()
    try:
        async with _gcs.get_session() as perf_session:
            summary_data = final_state.get("summary", {})
            pa_results = summary_data.get("per_asset", {})

            decisions = {"buy": 0, "sell": 0, "wait": 0, "avoid": 0}
            skipped_symbols_info = []
            error_symbols_info = []

            for sym, r in pa_results.items():
                if isinstance(r, dict):
                    d = r.get("decision", "wait")
                    if d in decisions:
                        decisions[d] += 1
                    elif d == "skip":
                        reason = (
                            "cooldown"
                            if r.get("skipped_by_cooldown")
                            else "prescreen"
                            if r.get("skipped_by_prescreen")
                            else "data_quality"
                            if r.get("skipped_by_data_quality")
                            else "weekend_guard"
                            if r.get("skipped_by_weekend_guard")
                            else "brief_staleness"
                            if r.get("skipped_by_brief_staleness")
                            else "no_brief"
                            if r.get("skipped_no_brief")
                            else "unknown"
                        )
                        skipped_symbols_info.append(f"{sym}({reason})")
                    elif d == "error":
                        error_symbols_info.append(f"{sym}({r.get('error', 'unknown')[:20]})")

            stage1_data = summary_data.get("fundamental", {})
            stage2_in = sum(r.get("input_tokens", 0) for r in pa_results.values() if isinstance(r, dict))
            stage2_out = sum(r.get("output_tokens", 0) for r in pa_results.values() if isinstance(r, dict))

            actionable = final_state.get("actionable_trades", [])
            execution_stats = summary_data.get("execution_stats", {})
            trades_executed = int(execution_stats.get("executed", 0) or 0)

            api_cost_val = summary_data.get("api_cost_usd")
            if api_cost_val is None:
                api_cost_val = 0.0

            def _is_skipped(res: dict) -> bool:
                return bool(
                    res.get("skipped_by_cooldown")
                    or res.get("skipped_by_prescreen")
                    or res.get("skipped_by_data_quality")
                    or res.get("skipped_by_weekend_guard")
                    or res.get("skipped_by_brief_staleness")
                    or res.get("skipped_no_brief")
                    or res.get("decision") == "skip"
                )

            cycle_record_payload = {
                "cycle_at": start,
                "elapsed_seconds": elapsed,
                "stage1_success": stage1_data.get("success", False),
                "stage1_tokens_in": stage1_data.get("input_tokens", 0),
                "stage1_tokens_out": stage1_data.get("output_tokens", 0),
                "assets_analyzed": sum(1 for r in pa_results.values() if isinstance(r, dict) and not _is_skipped(r)),
                "assets_skipped": sum(1 for r in pa_results.values() if isinstance(r, dict) and _is_skipped(r)),
                "decisions_buy": decisions["buy"],
                "decisions_sell": decisions["sell"],
                "decisions_wait": decisions["wait"],
                "decisions_avoid": decisions["avoid"],
                "stage2_tokens_in": stage2_in,
                "stage2_tokens_out": stage2_out,
                "trades_proposed": len(actionable),
                "trades_executed": trades_executed,
                "api_cost_usd": api_cost_val,
            }

            try:
                today_str = _gcs.datetime.now(timezone.utc).strftime("%Y%m%d")
                drift_keys = await store.list_system_config_keys_like(
                    pattern=f"context_drift_%_{today_str}%",
                    tx=perf_session,
                )
                if drift_keys:
                    logger.info(
                        f"Context drift events today: {len(drift_keys)} ({[k.split('_')[2] for k in drift_keys[:5]]})"
                    )
                    summary["context_drift_events_today"] = len(drift_keys)
            except Exception as exc:
                logger.debug("Context drift daily summary skipped: %s", exc)

            store.add_cycle_performance(record=cycle_record_payload, tx=perf_session)
            try:
                await store.emit_trading_event(
                    event_type="cycle.completed",
                    payload={
                        "cycle_id": cycle_id,
                        "elapsed_seconds": elapsed,
                        "decisions": decisions,
                        "trades_proposed": len(actionable),
                        "api_cost_usd": api_cost_val,
                    },
                    correlation_id=cycle_id,
                    actor="graph_cycle_scheduler",
                    tx=perf_session,
                )
            except Exception as exc:
                logger.debug("Performance review audit event persist skipped: %s", exc)
            await store.commit_tx(tx=perf_session)

            skip_log = (
                f", skipped={len(skipped_symbols_info)} ({', '.join(skipped_symbols_info)})"
                if skipped_symbols_info
                else ""
            )
            err_log = (
                f", errors={len(error_symbols_info)} ({', '.join(error_symbols_info)})" if error_symbols_info else ""
            )
            logger.info(f"Cycle performance recorded: {decisions}{skip_log}{err_log}, cost=${api_cost_val:.4f}")
    except Exception as e:
        logger.error(f"Failed to record cycle performance (non-fatal): {e}")


async def _persist_cross_cycle_state(
    scheduler: Any, final_state: dict[str, Any], prior_insights: dict[str, Any]
) -> None:
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    store = _gcs._cycle_store()
    try:
        decisions = final_state.get("summary", {}).get("per_asset", {})
        has_buy_sell = any(
            str(r.get("decision", "")).lower() in ("buy", "sell") for r in decisions.values() if isinstance(r, dict)
        ) or bool(final_state.get("actionable_trades"))

        async with _gcs.get_session() as state_session:
            if not has_buy_sell:
                try:
                    recent_cutoff = _gcs.datetime.now(timezone.utc) - timedelta(hours=4)
                    if await store.has_recent_actionable_analysis(since=recent_cutoff, tx=state_session):
                        has_buy_sell = True
                except Exception as p_err:
                    logger.debug(f"Recent proposals check note: {p_err}")

            final_summary = final_state.get("summary", {})
            has_analysis_errors = bool(final_summary.get("per_asset_errors")) or any(
                r.get("decision") in ("error", None) for r in decisions.values() if isinstance(r, dict)
            )

            consecutive_wait = 0 if has_buy_sell else (prior_insights.get("consecutive_wait_count", 0) + 1)

            cycle_state_to_save = {
                "consecutive_wait_count": consecutive_wait,
                "last_buy_sell_cycle": _gcs.datetime.now(timezone.utc).isoformat()
                if has_buy_sell
                else prior_insights.get("last_buy_sell_cycle"),
                "last_cycle_vix": final_summary.get("data_validation", {}).get("vix_latest", None),
                "last_cycle_decisions": {sym: r.get("decision") for sym, r in decisions.items() if isinstance(r, dict)},
            }

            if consecutive_wait >= 5 and not has_analysis_errors:
                logger.warning("5+ consecutive WAIT-only cycles. Possible threshold too high or market regime issue.")
                await _gcs._notification_port().send_warning(
                    f"[PERINGATAN] <b>No Trades for {consecutive_wait} Cycles</b>\n"
                    f"All assets returning WAIT/AVOID for {consecutive_wait} consecutive cycles.\n"
                    f"Consider reviewing: (1) VIX threshold, (2) confluence threshold, "
                    f"(3) market regime, (4) data quality."
                )

            state_json = json.dumps(cycle_state_to_save)
            await store.upsert_system_config(key="prior_cycle_state", value=state_json, tx=state_session)
    except Exception as e:
        logger.debug(f"Prior cycle state save failed (non-fatal): {e}")


async def _run_lesson_consolidation_if_due(scheduler: Any) -> None:
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    store = _gcs._cycle_store()
    try:
        from monika.application.analysis.memory.lesson_consolidator import (
            auto_promote_high_confidence_rules,
            consolidate_lessons_to_playbook,
        )

        async with _gcs.get_session() as session:
            key = "lesson_consolidation_last_run"
            cfg: Any = await store.get_system_config_row(key=key, tx=session)
            should_run = True
            if cfg and cfg.value:
                last_run = datetime.fromisoformat(cfg.value)
                if last_run.tzinfo is None:
                    last_run = last_run.replace(tzinfo=timezone.utc)
                should_run = (_gcs.datetime.now(timezone.utc) - last_run).total_seconds() > 7 * 86400
            if should_run:
                content = await consolidate_lessons_to_playbook(session, scheduler.settings)
                promoted_ids = await auto_promote_high_confidence_rules(session, scheduler.settings)
                if content or promoted_ids:
                    logger.info(
                        f"Lessons Learned playbook consolidated and updated (promoted_rules={len(promoted_ids)})."
                    )
                    now_iso = _gcs.datetime.now(timezone.utc).isoformat()
                    if cfg:
                        cfg.value = now_iso
                        await store.commit_tx(tx=session)
                    else:
                        await store.upsert_system_config(key=key, value=now_iso, tx=session)
    except Exception as e:
        logger.error(f"Lesson consolidation failed: {e}")


async def check_system_health_trend(scheduler: Any, session: Any) -> None:
    """Detect if system health is degrading over recent cycles."""
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    store = _gcs._cycle_store()
    try:
        from monika.application.analytics.paper_tracker import PaperTracker

        await PaperTracker(scheduler.settings).check_and_alert_winrate(session, scheduler.settings, min_trades=10)
    except Exception as e:
        logger.warning(f"Winrate check alert failed: {e}")

    recent_cycles: list[Any] = await store.list_cycle_performances(
        since=_gcs.datetime.now(timezone.utc) - timedelta(days=2),
        limit=10,
        tx=session,
    )

    if len(recent_cycles) < 5:
        return

    recent_skip_rates = []
    for c in recent_cycles[:5]:
        total = (c.assets_analyzed or 0) + (c.assets_skipped or 0)
        if total > 0:
            recent_skip_rates.append(c.assets_skipped / total)

    if len(recent_skip_rates) > 0:
        avg_skip_rate = sum(recent_skip_rates) / len(recent_skip_rates)
        if avg_skip_rate > 0.7:
            try:
                await _gcs._notification_port().send_warning(
                    f"[PERINGATAN] HIGH SKIP RATE DETECTED\n"
                    f"Average skip rate last 5 cycles: {avg_skip_rate:.0%}\n"
                    "This suggests: (1) Haiku prescreen too aggressive, "
                    "(2) Market in ranging regime, or (3) Data quality issues."
                )
            except Exception as exc:
                logger.debug("Full-WAIT notification skipped: %s", exc)


async def cleanup_user_market_intel(cycle_id: str) -> dict:
    """
    Post-cycle lifecycle cleanup for UserMarketIntel.
    1. Mark 'next_cycle_only' intel as consumed and deactivated.
    2. Mark expired intel as deactivated.
    3. Record audit entry in ActivityLog.
    """
    import monika.core.primitives.clock as clock
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    store = _gcs._cycle_store()
    consumed_count = 0
    expired_count = 0
    now_cleanup = clock.now()

    async with _gcs.get_session() as intel_session:
        next_cycle_rows_raw, expired_rows_raw = await store.list_active_user_intel_for_cleanup(
            now=now_cleanup,
            tx=intel_session,
        )
        next_cycle_rows: list[Any] = next_cycle_rows_raw
        expired_rows: list[Any] = expired_rows_raw
        for row in next_cycle_rows:
            row.is_active = False
            row.consumed_at = now_cleanup
            row.consumed_by_cycle_id = cycle_id
            consumed_count += 1

        for row in expired_rows:
            row.is_active = False
            expired_count += 1

        if consumed_count > 0 or expired_count > 0:
            store.add_activity_log(
                category="intel",
                description=f"Cycle {cycle_id}: Cleaned up market intel (consumed {consumed_count} next_cycle_only, deactivated {expired_count} expired)",
                actor="graph_cycle_scheduler",
                tx=intel_session,
            )
            await store.commit_tx(tx=intel_session)
            logger.info(f"UserMarketIntel lifecycle cleanup: {consumed_count} consumed, {expired_count} expired")

    return {"consumed": consumed_count, "expired": expired_count}


async def run_memory_lifecycle_gc() -> dict:
    """
    Executes daily Ebbinghaus-decay memory garbage collection pass on PostgreSQL records.
    Archives obsolete items to cold storage JSONL files.
    """
    from monika.application.analysis.memory.memory_lifecycle_gc import DatabaseMemoryGCAdapter
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    async with _gcs.get_session() as session:
        adapter = DatabaseMemoryGCAdapter()
        report = await adapter.run_database_gc(session)
        await session.commit()
        return {
            "run_at": report.run_at,
            "total_scanned": report.total_scanned,
            "active_retained": report.active_retained,
            "dormant_flagged": report.dormant_flagged,
            "archived_evicted": report.archived_evicted,
            "tokens_recovered_est": report.tokens_recovered_est,
        }


async def run_weekend_harness_recursion(scheduler: Any) -> dict:
    """
    Executes autonomous Harness^2 recursion cycle across active asset universe
    during weekend closure to update domain playbooks and guardrails.
    """
    from monika.application.analysis.recursive_harness.service import get_harness_service

    svc = get_harness_service(settings=scheduler.settings)
    universe = scheduler.settings.get("trading", {}).get(
        "asset_universe", ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD"]
    )
    results = {}

    for sym in universe:
        domain = f"{sym.strip().upper()}__TRENDING"
        try:
            res = await svc.run_recursion_cycle_async(
                domain=domain,
                scenario_data={"domain": domain, "mode": "weekend_cadence"},
                k_candidates=2,
            )
            results[sym] = {
                "run_id": res.run_id,
                "chosen_candidate": res.selection.chosen_candidate_id,
                "composite_score": res.selection.composite_score,
                "modified": res.composition.was_modified,
            }
        except Exception as e:
            logger.warning(f"[GraphCycleScheduler] Weekend recursion notice for {sym}: {e}")

    logger.info(f"[GraphCycleScheduler] Weekend harness recursion completed for {len(results)} assets.")
    return results


async def run_prompt_evolution_cycle(scheduler: Any, force: bool = False) -> Optional[dict]:
    """
    Evaluates closed trade trajectories and executes GEPA evolutionary prompt optimization
    with a production deterministic evaluator if trigger thresholds are met.
    """
    from monika.application.benchmark.prompt_evolution import GEPAEvolutionRunner, GEPAFullEvolver
    from monika.application.evals.runner import OfflineEvalRunner, get_default_golden_candidates
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    async with _gcs.get_session() as session:
        runner = GEPAEvolutionRunner(scheduler.settings)

        def _production_gepa_evaluator(candidate_prompt: str, scenario_list: list[dict]) -> float:
            role_cat = GEPAFullEvolver.resolve_role_category("stage2_system_prompt")
            is_safe, _ = runner.evolver.verify_invariant_compliance(
                candidate_prompt,
                role_category=role_cat,
            )
            if not is_safe:
                return 0.0
            eval_report = OfflineEvalRunner().run_suite(get_default_golden_candidates())
            offline_rate = float(eval_report.get("pass_rate_pct", 0.0)) / 100.0
            traj_bonus = 0.0
            if scenario_list:
                pnls = [float(s.get("pnl_pct", s.get("pnl", 0.0)) or 0.0) for s in scenario_list if isinstance(s, dict)]
                if pnls:
                    traj_bonus = sum(1 for p in pnls if p > 0) / len(pnls)
            return round(min(10.0, 6.5 + (2.5 * offline_rate) + (1.0 * traj_bonus)), 4)

        result = await runner.evaluate_and_evolve(
            session=session,
            force=force,
            evaluator_fn=_production_gepa_evaluator,
        )
        if result:
            logger.info(
                f"[GraphCycleScheduler] GEPA prompt evolution completed (generation {result.get('generation', 0)}): "
                f"tokens={result.get('tokens', 0)}, score={result.get('score', 0)}"
            )
        return result
