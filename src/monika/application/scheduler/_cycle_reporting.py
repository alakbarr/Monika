import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger("TradingAgent.CycleScheduler")


async def run_daily_calibrations(scheduler: Any) -> None:
    from monika.application.scheduler import cycle_scheduler as _cs

    try:
        store = _cs._cycle_store()
        async with _cs.get_session() as session:
            logger.info("Running daily background calibrations...")

            # 0. Strategy Edge tracker
            try:
                from monika.application.analytics.strategy_edge_tracker import apply_disable_flags

                disabled = await apply_disable_flags(session, scheduler.settings)
                if disabled:
                    logger.info(f"EdgeStrategyRunner disabled underperforming strategies: {disabled}")
            except Exception as e:
                logger.error(f"Strategy edge tracking failed: {e}")

            # 1. CDS Threshold Calibration
            try:
                from monika.application.calibration.cds_threshold_calibrator import run_calibration_if_due

                cds_result = await run_calibration_if_due(session, scheduler.settings)
                if cds_result.get("status") == "calibrated" and cds_result.get("recommendations"):
                    logger.info(f"CDS thresholds auto-calibrated: {cds_result['recommendations']}")
            except Exception as e:
                logger.error(f"CDS threshold calibration failed: {e}")

            try:
                from monika.application.analytics.cds_outcome_tracker import auto_calibrate_cds_threshold

                new_thresh, reason = await auto_calibrate_cds_threshold(session)
                logger.info(f"CDS Outcome auto-calibration: {new_thresh} ({reason})")
            except Exception as e:
                logger.debug(f"CDS outcome auto-calibration failed: {e}")

            # 2. Adversarial Correlation Check
            try:
                from monika.application.analytics.adversarial_outcome_tracker import (
                    compute_adversarial_check_correlation,
                )

                adv_result = await compute_adversarial_check_correlation(session)
                if adv_result.get("status") == "analyzed":
                    logger.info(f"Adversarial logic analyzed: {adv_result.get('recommendation')}")
                    key = "adversarial_alert_on_extreme_only_override"
                    should_widen = (
                        not adv_result.get("is_predictive", True) and adv_result.get("flagged_total", 0) >= 10
                    )
                    val = "false" if should_widen else "true"
                    await store.upsert_system_config(key=key, value=val, tx=session)
                    if should_widen:
                        logger.warning(
                            "[AdversarialCalib] Flagged trades tidak terbukti lebih buruk dari clean "
                            "trades -> memperluas alert scope (alert_on_extreme_only=false)"
                        )
            except Exception as e:
                logger.error(f"Adversarial correlation check failed: {e}")

            # IMP-2: News classification calibration
            try:
                from monika.application.analytics.news_classification_tracker import (
                    compute_news_classification_calibration,
                )

                news_calib = await compute_news_classification_calibration(session)
                if news_calib.get("over_classification_suspected"):
                    await store.upsert_system_config(key="news_auto_tighten", value="1", tx=session)
                    logger.warning(f"[NewsCalib] Outcome-based over-classification detected: {news_calib['by_impact']}")
            except Exception as e:
                logger.error(f"News classification calibration failed: {e}")

            # IMP-9: Confidence calibration
            try:
                from monika.application.calibration.confidence_calibrator import apply_calibration_correction

                await apply_calibration_correction(session, scheduler.settings)
            except (ImportError, AttributeError) as e:
                logger.warning(f"Calibration correction not yet implemented: {e}")
            except Exception as e:
                logger.debug(f"Confidence calibration correction failed: {e}")

            # IMP-7: Consolidate lessons
            try:
                from monika.application.analysis.memory.lesson_consolidator import (
                    auto_promote_high_confidence_rules,
                    consolidate_lessons_to_playbook,
                )

                key = "lesson_consolidation_last_run"
                cfg: Any = await store.get_system_config_row(key=key, tx=session)
                should_run = True
                if cfg and cfg.value:
                    last_run = datetime.fromisoformat(cfg.value)
                    if last_run.tzinfo is None:
                        last_run = last_run.replace(tzinfo=timezone.utc)
                    should_run = (datetime.now(timezone.utc) - last_run).total_seconds() > 7 * 86400
                if should_run:
                    content = await consolidate_lessons_to_playbook(session, scheduler.settings)
                    promoted_ids = await auto_promote_high_confidence_rules(session, scheduler.settings)
                    if content or promoted_ids:
                        logger.info(
                            f"Lessons Learned playbook consolidated and updated (promoted_rules={len(promoted_ids)})."
                        )
                        now_iso = datetime.now(timezone.utc).isoformat()
                        if cfg:
                            cfg.value = now_iso
                            await store.commit_tx(tx=session)
                        else:
                            await store.upsert_system_config(key=key, value=now_iso, tx=session)
            except Exception as e:
                logger.error(f"Lesson consolidation failed: {e}")

    except Exception as e:
        logger.error(f"Failed to run daily calibrations: {e}")


async def send_weekly_edge_assessment(scheduler: Any) -> None:
    from monika.application.scheduler import cycle_scheduler as _cs

    try:
        from monika.application.analysis.memory.memory_compressor import compress_agent_memory
        from monika.application.analytics.analysis_tracker import (
            analyze_debate_impact,
            compute_factor_effectiveness,
            get_direction_accuracy_report,
        )
        from monika.application.analytics.edge_tracker import compute_edge_status
        from monika.application.protocol.coherence_flag_tracker import compute_coherence_override_impact

        store = _cs._cycle_store()
        async with _cs.get_session() as session:
            dir_acc = await get_direction_accuracy_report(session, 14)
            factors = await compute_factor_effectiveness(session, 30)
            stats = await scheduler._paper_tracker.get_statistics(session)
            edge_data = await compute_edge_status(session)
            debate_impact = await analyze_debate_impact(session, 30)
            coherence_impact = await compute_coherence_override_impact(session, 30)

            await compress_agent_memory(session, scheduler.settings)

            from monika.application.analytics.specialist_tracker import check_specialist_model_quality

            spec_qual = await check_specialist_model_quality(session, scheduler.settings)

            try:
                all_paper: list[Any] = await store.list_closed_paper_trades(tx=session)
            except Exception as paper_err:
                logger.debug(f"Could not load closed paper trades for weekly tearsheet: {paper_err}")
                all_paper = []

        msg = "[LAPORAN] *WEEKLY EDGE ASSESSMENT*\n\n"
        msg += f"• *Win Rate (Paper):* {stats.get('win_rate_pct', 0)}% (Total: {stats.get('total_trades', 0)})\n"
        try:
            from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

            if all_paper:
                ts_res = QuantTearsheetGenerator.generate_from_trades(all_paper)
                msg += f"• *Quant Tearsheet (All-Time):* Sharpe: `{ts_res.annualized_sharpe:.2f}` | Sortino: `{ts_res.annualized_sortino:.2f}` | Calmar: `{ts_res.calmar_ratio:.2f}`\n"
                msg += f"• *Drawdown & Risk:* Max DD: `{ts_res.max_drawdown_pct:.2f}%` ({ts_res.max_drawdown_duration_days:.1f}d) | Vol: `{ts_res.daily_std_pct:.2f}%`\n"
                msg += f"• *Expectancy Profile:* PF: `{ts_res.profit_factor:.2f}` | Payoff: `{ts_res.payoff_ratio:.2f}` | Expectancy: `{ts_res.expectancy_r:+.2f}R`\n"
        except Exception as e:
            logger.debug(f"Weekly tearsheet generation failed: {e}")

        if "direction_accuracy_4h" in dir_acc:
            msg += f"• *Direction Accuracy (4H):* {dir_acc['direction_accuracy_4h']}%\n"
        if debate_impact:
            msg += f"• *Debate Alignment (Judge)*: {debate_impact.get('judge_alignment_pct', 0)}% match with outcome\n"
        if coherence_impact and not coherence_impact.get("insufficient_data"):
            msg += f"• *Coherence Override Impact*: {coherence_impact.get('recommendation', '')}\n"
        msg += "\n"
        if edge_data["status"] != "insufficient_data":
            status_emoji = {"positive_edge": "[AKTIF]", "uncertain": "[WASPADA]", "no_edge": "[KRITIS]"}.get(
                edge_data["status"], "[NONAKTIF]"
            )
            msg += f"*Edge Analysis ({status_emoji})*\n"
            msg += f"Z-Score: {edge_data['z_score']} (CI: {edge_data['ci_lower']}-{edge_data['ci_upper']}%)\n"
            msg += f"{edge_data['action']}\n\n"
        msg += "*Top Edge Factors:*\n"
        top_factors = sorted(factors.items(), key=lambda x: x[1].get("win_rate", 0), reverse=True)[:3]
        for factor, data in top_factors:
            msg += f"- {factor.upper()}: {data.get('win_rate', 0)}% WR\n"
        if spec_qual.get("alerts"):
            msg += "\n\n[DARURAT] *SPECIALIST ALERTS*\n"
            for alert in spec_qual["alerts"]:
                msg += f"- {alert}\n"

        try:
            client: Any = _cs._model_provider().resolve_client_for_role("report_synthesizer", scheduler.settings)
            prompt = (
                "Synthesize the following weekly edge assessment metrics into a concise executive narrative "
                "(2-3 sentences covering edge health, top factor drivers, and operational takeaways for risk posture):\n\n"
                f"{msg}"
            )
            summary = await client.generate_text(
                prompt, system_prompt="You are the Chief Risk Officer for an institutional trading desk."
            )
            if summary and summary.strip():
                msg = (
                    f"[LAPORAN] *WEEKLY EDGE ASSESSMENT*\n\n*Executive Synthesis:*\n{summary.strip()}\n\n"
                    + msg[len("[LAPORAN] *WEEKLY EDGE ASSESSMENT*\n\n") :]
                )
        except Exception as llm_err:
            logger.debug(f"LLM weekly edge assessment synthesis fallback to raw: {llm_err}")

        await _cs._notification_port().send_markdown(msg)
    except Exception as e:
        logger.error(f"Failed to send weekly edge assessment: {e}")


async def send_daily_report(scheduler: Any) -> None:
    from monika.application.scheduler import cycle_scheduler as _cs

    try:
        store = _cs._cycle_store()
        now = datetime.now(timezone.utc)
        yesterday = now - timedelta(days=1)
        async with _cs.get_session() as session:
            closed_today: list[Any] = await store.list_trade_outcomes_since(since=yesterday, tx=session)
            total_pnl = sum((t.pnl_usd or 0 for t in closed_today))
            wins = [t for t in closed_today if (t.pnl_usd or 0) > 0]
            open_pos: list[Any] = await store.list_open_positions(tx=session)
            next_24h = now + timedelta(hours=24)
            events: list[Any] = await store.list_high_impact_events(start=now, end=next_24h, tx=session)
            vix: Any = await store.get_latest_vix(tx=session)

            paper_stats = {}
            try:
                from monika.application.analytics.paper_tracker import PaperTracker

                tracker = PaperTracker()
                paper_stats = await tracker.get_statistics(session)
            except Exception as e:
                logger.debug(f"Paper stats in report failed: {e}")

            health_score = 10
            if not getattr(scheduler, "_mt5", None):
                health_score -= 3
            try:
                rolling = await store.get_rolling_7day_cost(tx=session)
                from monika.core.config.settings import DEFAULT_MONTHLY_BUDGET_USD

                budget = scheduler.settings.get("cost_tracking", {}).get(
                    "monthly_budget_usd", DEFAULT_MONTHLY_BUDGET_USD
                )
                if _cs._to_float(rolling.get("projected_monthly", 0.0)) > budget:
                    health_score -= 2
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

            last_7d = now - timedelta(days=7)
            paper_7d: list[Any] = await store.list_closed_paper_trades(since=last_7d, tx=session)
            wins_7d = sum((1 for p in paper_7d if p.exit_reason == "tp_hit" or (p.pnl_pct and p.pnl_pct > 0)))
            wr_7d = wins_7d / len(paper_7d) * 100 if paper_7d else 0.0
            cycles_24h: list[Any] = await store.list_cycle_performances(since=yesterday, tx=session)
            total_assets = sum(((c.assets_analyzed or 0) + (c.assets_skipped or 0) for c in cycles_24h))
            skip_rate = (
                sum((c.assets_skipped or 0 for c in cycles_24h)) / total_assets * 100 if total_assets > 0 else 0.0
            )
            recent_analyses: list[Any] = await store.list_recent_actionable_analyses(limit=3, tx=session)

            lines = [
                f"[LAPORAN] <b>Daily Report — {now.strftime('%d %b %Y %H:%M UTC')}</b>\n",
                f"<b> System Health: {health_score}/10</b>",
                f"<b> Trending WR (7d): {wr_7d:.1f}%</b> ({len(paper_7d)} trades)",
                f"<b> Haiku Skip Rate: {skip_rate:.1f}%</b>\n",
                f"<b>Yesterday's Live Trades ({len(closed_today)} closed):</b>",
                f"  P&L: ${total_pnl:+.2f}",
                f"  Win rate: {len(wins)}/{max(len(closed_today), 1)} ({len(wins) / max(len(closed_today), 1) * 100:.0f}%)\n",
                "<b>Top 3 Recent Setups:</b>",
            ]
            for a in recent_analyses:
                lines.append(f"  • {a.symbol}: {a.decision.upper()} (Conf: {getattr(a, 'confidence', 0):.0%})")
            if not recent_analyses:
                lines.append("  • None recently")
            lines.append(f"\n<b>Open Positions ({len(open_pos)}):</b>")

            try:
                from monika.application.analytics.analysis_tracker import get_confluence_calibration_status

                calib = await get_confluence_calibration_status(session)
                if not calib.get("insufficient_data"):
                    rec = calib.get("recommendation", "MAINTAIN")
                    if rec != "MAINTAIN":
                        lines.insert(
                            1,
                            f"[PERINGATAN] <b>Calibration Alert:</b> threshold {calib['current_threshold']} → {calib['optimal_threshold_from_data']} ({rec})\n",
                        )
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

            for pos in open_pos:
                lines.append(
                    f"  • {pos.symbol} {pos.direction.upper()} {pos.volume}L @ {pos.entry_price} | SL: {pos.sl}"
                )
            if events:
                lines.append("")
                lines.append("<b>Today's High-Impact Events:</b>")
                for ev in events[:5]:
                    ts = ev.event_time.strftime("%H:%M UTC") if ev.event_time else "?"
                    lines.append(f"  • {ts} {ev.currency}: {ev.event_name}")
            if vix:
                risk_cfg = scheduler.settings.get("trading", {}).get("risk", {})
                vix_thresholds = risk_cfg.get("vix_thresholds", {})
                vix_pause = vix_thresholds.get("pause", 30)
                vix_defensive = vix_thresholds.get("defensive", 25)
                if vix.close >= vix_pause:
                    vix_status = f"[KRITIS] {vix.close:.2f} — TRADING BLOCKED (>{vix_pause})"
                elif vix.close >= vix_defensive:
                    vix_status = f"[WASPADA] {vix.close:.2f} — Defensive mode (>{vix_defensive}, 50% risk)"
                else:
                    vix_status = f"[AKTIF] {vix.close:.2f} — Normal"
                lines.append(f"\n<b>VIX:</b> {vix_status}")

            try:
                stats = paper_stats
                if stats.get("total_trades", 0) >= 3:
                    wr = stats.get("win_rate_pct", 0)
                    wr_emoji = "[KRITIS]" if wr < 35 else "[WASPADA]" if wr < 50 else "[AKTIF]"
                    lines.append(
                        f"\n<b>[LAPORAN] Paper Trading (All-Time {stats['total_trades']} trades):</b>\n  Win rate: {wr_emoji} {wr:.1f}% | Avg P&L: {stats.get('avg_pnl_pct', 0):.3f}%\n  Total PnL: {stats.get('total_pnl_pct', 0):+.3f}%"
                    )
                    by_sym = stats.get("by_symbol", {})
                    worst_symbols = sorted(
                        [(s, d) for s, d in by_sym.items() if d.get("trades", 0) >= 3],
                        key=lambda x: x[1].get("win_rate", 50),
                    )[:3]
                    if worst_symbols:
                        lines.append("  Worst performers:")
                        for sym, data in worst_symbols:
                            lines.append(
                                f"    • {sym}: {data.get('win_rate', 0):.0f}% WR ({data.get('trades', 0)} trades)"
                            )
            except Exception as e:
                logger.warning(f"Paper stats in report failed: {e}")

            try:
                from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

                if paper_7d and len(paper_7d) >= 3:
                    ts_res = QuantTearsheetGenerator.generate_from_trades(paper_7d)
                    lines.append(
                        f"\n<b> Quant Tearsheet (7d):</b>\n"
                        f"  Sharpe: <code>{ts_res.annualized_sharpe:.2f}</code> | Sortino: <code>{ts_res.annualized_sortino:.2f}</code>\n"
                        f"  Max DD: <code>{ts_res.max_drawdown_pct:.2f}%</code> | Profit Factor: <code>{ts_res.profit_factor:.2f}</code>\n"
                        f"  Expectancy: <code>{ts_res.expectancy_r:+.2f}R</code> (${ts_res.expectancy_usd:+.2f})"
                    )
            except Exception as e:
                logger.debug(f"Quant tearsheet in daily report failed: {e}")

            try:
                from monika.application.analytics.analysis_tracker import compute_analysis_quality_report

                quality_report = await compute_analysis_quality_report(session, days_back=30)
                if quality_report.get("total_outcomes", 0) >= 5:
                    lines.append(f"\n<b>Analysis Quality (30d, {quality_report['total_outcomes']} trades):</b>")
                    lines.append(f"  Overall win rate: {quality_report.get('overall_win_rate', 0)}%")
                    for sym, data in quality_report.get("by_symbol", {}).items():
                        sym_total = data.get("total", data.get("trades", 0))
                        sym_wr = data.get("win_rate", 100)
                        if sym_total >= 3 and sym_wr < 35:
                            lines.append(f"  [PERINGATAN] {sym}: {sym_wr:.0f}% WR — below breakeven!")
            except Exception as e:
                logger.warning(f"Analysis quality report failed: {e}")

            try:
                from monika.application.calibration.prescreen_calibrator import compute_prescreen_skip_quality

                skip_qual = await compute_prescreen_skip_quality(session)
                if not skip_qual.get("insufficient_data"):
                    false_skip_rate = skip_qual.get("false_skip_rate", 0)
                    lines.append("\n<b>Prescreen Skip Quality (7d):</b>")
                    lines.append(f"  False Skip Rate: {false_skip_rate:.1f}%")
                    if false_skip_rate > 35:
                        lines.append(
                            "  [PERINGATAN] HIGH FALSE SKIP RATE detected! Local ADX/VIX gates will be auto-disabled to prevent missing good setups."
                        )
            except Exception as e:
                logger.warning(f"Prescreen skip quality check failed: {e}")

            try:
                from monika.application.analytics.analysis_tracker import detect_score_inflation

                inflation_data = await detect_score_inflation(session, days_back=30)
                if not inflation_data.get("insufficient_data") and inflation_data.get("alert"):
                    direction = inflation_data.get("direction", "UNKNOWN")
                    drift = inflation_data.get("drift", 0)
                    first_avg = inflation_data.get("first_half_avg_score", 0)
                    second_avg = inflation_data.get("second_half_avg_score", 0)
                    lines.append("\n<b>[PERINGATAN] Score Drift Detected:</b>")
                    lines.append(f"  Confluence scores: {first_avg:.1f} (first half) → {second_avg:.1f} (second half)")
                    if direction == "INFLATING":
                        lines.append(
                            f"   INFLATING +{drift:.2f}: Model may be lowering standards. Review recent BUY/SELL rationale quality. Consider raising auto_execute_min_confluence by 1-2 temporarily."
                        )
                    elif direction == "DEFLATING":
                        lines.append(
                            f"  [GRAFIK] DEFLATING {drift:.2f}: Model may be overly conservative. Review whether valid setups are being skipped."
                        )

                    if direction == "INFLATING" and drift > 2.0:
                        correction_threshold = min(int(second_avg) - 1, 12)
                        cfg_key = "score_inflation_correction_threshold"
                        correction_data = json.dumps(
                            {
                                "threshold": correction_threshold,
                                "set_at": datetime.now(timezone.utc).isoformat(),
                                "drift": round(drift, 2),
                                "expires_days": 7,
                            }
                        )
                        await store.upsert_system_config(key=cfg_key, value=correction_data, tx=session)
                        logger.warning(
                            f"Score inflation correction applied: effective threshold raised to {correction_threshold} (drift={drift:.1f} points). Auto-expires in 7 days."
                        )
            except Exception as e:
                logger.debug(f"Score inflation check in daily report failed (non-fatal): {e}")

            lines.append("\n<b> System Health:</b>")
            try:
                from monika.application.scheduler.wall_clock import next_occurrence, parse_time_list

                times = parse_time_list(scheduler.cycle_times_local)
                next_dt = next_occurrence(times, scheduler.timezone_name, now)
                diff_h = max(0.0, (next_dt - now).total_seconds() / 3600)
                lines.append(f"  Next cycle: ~{diff_h:.1f}h from now")
            except Exception:
                lines.append(f"  Next cycle: ~{scheduler.cycle_hours}h from now")
            lines.append(f"  Asset universe: {', '.join(scheduler.asset_universe)}")

            try:
                paper_m15_count = await store.count_price_bars_since(
                    timeframe="M15",
                    since=now - timedelta(hours=24),
                    tx=session,
                )
                if paper_m15_count == 0:
                    lines.append("  [PERINGATAN] M15: No data (paper trade detection using H4 fallback)")
                else:
                    lines.append(
                        f"  [OK] M15: {paper_m15_count} bars (last 24h) - accurate paper trade detection active"
                    )
            except Exception as e:
                logger.debug(f"Failed to check M15 data freshness: {e}")

            try:
                usage_map = await _cs._llm_runtime().get_gemini_rate_usage(tx=session)
                flash_usage = usage_map.get("flash", {})
                lite_usage = usage_map.get("flash_lite", {})
                lines.append(
                    f"  Gemini Flash: {flash_usage.get('used', 0)}/{flash_usage.get('max_rpd', 0)} RPD\n  Gemini Lite: {lite_usage.get('used', 0)}/{lite_usage.get('max_rpd', 0)} RPD"
                )
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

            try:
                from monika.application.analytics.agent_performance_monitor import compute_agent_accuracy_report

                agent_report = await compute_agent_accuracy_report(session, days_back=7)
                stage1_acc = agent_report.get("stage1_bias_accuracy", {})
                if stage1_acc.get("total_checked", 0) >= 10:
                    lines.append("\n<b>Stage 1 Bias Accuracy (7d):</b>")
                    lines.append(
                        f"  Overall: {stage1_acc.get('overall', 0):.1f}% ({stage1_acc.get('total_checked', 0)} checks)"
                    )
                    lines.append(f"  Status: {stage1_acc.get('interpretation', 'N/A')}")
                    for currency, data in stage1_acc.get("by_currency", {}).items():
                        flag = "[PERINGATAN]" if data["accuracy"] < 50 else "[OK]"
                        lines.append(f"  {flag} {currency}: {data['accuracy']:.0f}% ({data['total']} checks)")
            except Exception as e:
                logger.debug(f"Agent performance report failed: {e}")

            try:
                from monika.application.analytics.analysis_tracker import compute_model_source_performance

                model_perf = await compute_model_source_performance(session, days_back=7)
                if model_perf.get("by_source"):
                    lines.append("\n<b>Model Source Performance (7d):</b>")
                    for source, data in model_perf["by_source"].items():
                        win_rate = data.get("win_rate", 0)
                        flag = "[PERINGATAN]" if win_rate < 35 else "[AKTIF]" if win_rate >= 50 else "[WASPADA]"
                        lines.append(
                            f"  {flag} {source}: {win_rate:.0f}% WR ({data['wins']}/{data['total_closed']} closed)"
                        )
            except Exception as e:
                logger.debug(f"Model source performance report failed: {e}")

            try:
                from monika.application.analytics.agent_performance_monitor import get_currency_confidence_ceiling

                cal_cfg_val = await store.get_system_config_value(
                    key="news_tier_calibration_directives",
                    tx=session,
                )

                lines.append("\n<b>System Calibration States:</b>")
                if cal_cfg_val:
                    cal_data = json.loads(cal_cfg_val)
                    if cal_data:
                        lines.append("  News Directives:")
                        for k, v in cal_data.items():
                            lines.append(f"   - {k}: {v}")

                ceilings = await get_currency_confidence_ceiling(session, days_back=30)
                if ceilings:
                    lines.append("  Confidence Ceilings:")
                    for cur, cap in ceilings.items():
                        lines.append(f"   - {cur}: Max {cap}")
            except Exception as e:
                logger.debug(f"Calibration states report failed: {e}")

            try:
                client = _cs._model_provider().resolve_client_for_role("report_synthesizer", scheduler.settings)
                raw_report = "\n".join(lines)
                prompt = (
                    "Summarize the following daily trading agent metrics into a concise executive narrative brief "
                    "(2-3 short bullet points highlighting key risks, P&L/health status, and recommended posture for the next 24h):\n\n"
                    f"{raw_report}"
                )
                summary = (
                    await client.generate_text(prompt, system_prompt="You are the Executive Trading Desk Lead.")
                    if isinstance(client, _cs._TextGenerator)
                    else None
                )
                if summary and summary.strip():
                    lines.insert(1, f"\n<b>Executive Summary:</b>\n{summary.strip()}\n")
            except Exception as llm_err:
                logger.debug(f"LLM daily report synthesis fallback to raw: {llm_err}")

            await _cs._notification_port().send_info("\n".join(lines))
    except Exception as e:
        logger.error(f"Failed to send daily report: {e}")
