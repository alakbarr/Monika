import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import monika.core.primitives.clock as clock
from monika.core.streaming.sanitizer import (
    format_grouped_universe,
    format_human_utc,
    format_instrument_price,
    format_signed_usd,
    render_unicode_table,
    sanitize_telegram_html,
)

logger = logging.getLogger("TradingAgent.CycleScheduler")


def _format_calibration_directives_html(cal_data: dict[str, Any], *, now: datetime) -> list[str]:
    """Render news_tier_calibration_directives JSON into clean, human-readable HTML lines."""
    lines: list[str] = []
    directives = cal_data.get("directives")
    if isinstance(directives, list) and directives:
        for item in directives:
            lines.append(f"• {html.escape(str(item))}")
    else:
        lines.append("• All news impact tiers calibrated — no active overrides.")
    computed_at = cal_data.get("computed_at")
    if computed_at:
        lines.append(f"<i>Updated: {html.escape(format_human_utc(computed_at, now=now))}</i>")
    return lines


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
                            "[AdversarialCalib] Flagged trades did not underperform clean trades -> "
                            "expanding alert scope (alert_on_extreme_only=false)"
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

            # IMP-8: Regenerate Stage 1 Fundamental Performance Notes when trigger criteria met
            try:
                from monika.application.analytics.performance_reviewer import (
                    generate_fundamental_performance_review,
                    should_regenerate_fundamental_notes,
                )

                should_regen_fund, fund_reason = await should_regenerate_fundamental_notes(session)
                if should_regen_fund:
                    fund_content = await generate_fundamental_performance_review(session)
                    if fund_content:
                        now_iso = clock.now().isoformat()
                        await store.upsert_system_config(key="fundamental_notes_last_gen", value=now_iso, tx=session)
                        logger.info(f"Fundamental performance notes regenerated in daily cycle (Reason: {fund_reason})")
            except Exception as e:
                logger.error(f"Fundamental performance review failed: {e}")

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

        metric_rows: list[list[str]] = [
            ["Paper Win Rate", f"{stats.get('win_rate_pct', 0)}% ({stats.get('total_trades', 0)} trades)"],
        ]
        try:
            from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

            if all_paper:
                ts_res = QuantTearsheetGenerator.generate_from_trades(all_paper)
                metric_rows.extend(
                    [
                        [
                            "Sharpe / Sortino / Calmar",
                            f"{ts_res.annualized_sharpe:.2f} / {ts_res.annualized_sortino:.2f} / {ts_res.calmar_ratio:.2f}",
                        ],
                        [
                            "Max DD / Daily Vol",
                            f"{ts_res.max_drawdown_pct:.2f}% ({ts_res.max_drawdown_duration_days:.1f}d) / {ts_res.daily_std_pct:.2f}%",
                        ],
                        [
                            "PF / Payoff / Expectancy",
                            f"{ts_res.profit_factor:.2f} / {ts_res.payoff_ratio:.2f} / {ts_res.expectancy_r:+.2f}R",
                        ],
                    ]
                )
        except Exception as e:
            logger.debug(f"Weekly tearsheet generation failed: {e}")

        if "direction_accuracy_4h" in dir_acc:
            metric_rows.append(["4H Direction Accuracy", f"{dir_acc['direction_accuracy_4h']}%"])
        if debate_impact and not debate_impact.get("insufficient_data"):
            mod_s = debate_impact.get("debate_modified")
            orig_s = debate_impact.get("original_unmodified")
            if "judge_alignment_pct" in debate_impact:
                metric_rows.append(["Judge Alignment", f"{debate_impact.get('judge_alignment_pct', 0)}%"])
            elif isinstance(mod_s, dict) and isinstance(orig_s, dict):
                metric_rows.append(
                    [
                        "Debate Impact (Mod vs Orig WR)",
                        f"{mod_s.get('win_rate', 0.0)}% ({mod_s.get('total', 0)}) vs {orig_s.get('win_rate', 0.0)}% ({orig_s.get('total', 0)})",
                    ]
                )
        if coherence_impact and not coherence_impact.get("insufficient_data"):
            metric_rows.append(["Coherence Override", str(coherence_impact.get("recommendation", ""))[:26]])

        body_parts: list[str] = [
            f"<pre>{html.escape(render_unicode_table(['Edge Metric', 'Reading'], metric_rows, align=['l', 'r']))}</pre>"
        ]

        if edge_data["status"] != "insufficient_data":
            status_label = {
                "positive_edge": "● POSITIVE EDGE",
                "uncertain": "▲ UNCERTAIN",
                "no_edge": "▼ NO EDGE",
            }.get(edge_data["status"], "○ PENDING")
            body_parts.append(
                f"\n<b>Statistical Edge ({status_label})</b>\n"
                f"• Z-Score: <code>{edge_data['z_score']}</code> "
                f"(95% CI: {edge_data['ci_lower']}%–{edge_data['ci_upper']}%)\n"
                f"• {html.escape(str(edge_data['action']))}"
            )

        nested_fac = factors.get("factor_effectiveness") if isinstance(factors, dict) else None
        fac_source = nested_fac if isinstance(nested_fac, dict) else (factors if isinstance(factors, dict) else {})
        factor_items: list[tuple[str, dict[str, Any]]] = [
            (str(k), dict(v)) for k, v in fac_source.items() if isinstance(v, dict)
        ]
        top_factors = sorted(factor_items, key=lambda x: x[1].get("win_rate", 0), reverse=True)[:3]
        if top_factors:
            factor_rows = [[factor.upper(), f"{data.get('win_rate', 0)}%"] for factor, data in top_factors]
            body_parts.append(
                "\n<b>Top Edge Factors</b>\n"
                f"<pre>{html.escape(render_unicode_table(['Factor', 'Win Rate'], factor_rows, align=['l', 'r']))}</pre>"
            )

        if spec_qual.get("alerts"):
            alert_lines = "\n".join(f"• {html.escape(str(a))}" for a in spec_qual["alerts"])
            body_parts.append(f"\n<b>▲ SPECIALIST ALERTS</b>\n{alert_lines}")

        header = "<b>● WEEKLY EDGE ASSESSMENT</b>"
        body_text = "\n".join(body_parts)
        msg = f"{header}\n\n{body_text}"

        try:
            client: Any = _cs._model_provider().resolve_client_for_role("report_synthesizer", scheduler.settings)
            prompt = (
                "Write a concise, natural 2-3 sentence executive synthesis for a trading desk owner summarizing "
                "edge health, top drivers, and risk posture for the upcoming week. Write plain prose without "
                "markdown bullets, headings, or introductory filler like 'Here is the summary:':\n\n"
                f"{msg}"
            )
            summary = await client.generate_text(
                prompt, system_prompt="You are the Chief Risk Officer for an institutional trading desk."
            )
            if summary and summary.strip():
                clean_sum = sanitize_telegram_html(summary.strip())
                msg = f"{header}\n\n<b>Executive Synthesis:</b>\n<blockquote>{clean_sum}</blockquote>\n\n{body_text}"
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
            except Exception as exc:
                logger.debug("Cycle report token budget health check skipped: %s", exc)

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

            try:
                from monika.application.scheduler.wall_clock import next_occurrence, parse_time_list

                times = parse_time_list(scheduler.cycle_times_local)
                next_dt = next_occurrence(times, scheduler.timezone_name, now)
                diff_h = max(0.0, (next_dt - now).total_seconds() / 3600)
                next_cycle_str = f"~{diff_h:.1f}h"
            except Exception:
                next_cycle_str = f"~{scheduler.cycle_hours}h"

            if closed_today:
                live_wr_str = f"{len(wins)}/{len(closed_today)} ({len(wins) / len(closed_today) * 100:.0f}%)"
            else:
                live_wr_str = "N/A (0 closed)"

            vix_cell = "N/A"
            if vix:
                risk_cfg = scheduler.settings.get("trading", {}).get("risk", {})
                vix_thresholds = risk_cfg.get("vix_thresholds", {})
                vix_pause = vix_thresholds.get("pause", 30)
                vix_defensive = vix_thresholds.get("defensive", 25)
                if vix.close >= vix_pause:
                    vix_cell = f"{vix.close:.2f} · BLOCKED (>{vix_pause})"
                elif vix.close >= vix_defensive:
                    vix_cell = f"{vix.close:.2f} · Defensive (>{vix_defensive})"
                else:
                    vix_cell = f"{vix.close:.2f} · Normal"

            snapshot_rows = [
                ["System Health", f"{health_score}/10"],
                ["Live Realized (24h)", f"{format_signed_usd(total_pnl)} ({len(closed_today)} closed)"],
                ["Live Win Rate", live_wr_str],
                ["Paper WR (7d)", f"{wr_7d:.1f}% ({len(paper_7d)}t)"],
                ["Prescreen Skip (24h)", f"{skip_rate:.1f}%"],
                ["VIX Regime", vix_cell],
                ["Next Cycle", next_cycle_str],
            ]

            lines: list[str] = [
                f"<b>DAILY DESK REPORT · {now.strftime('%d %b %Y · %H:%M UTC')}</b>",
                f"<pre>{html.escape(render_unicode_table(['Desk Metric', 'Status'], snapshot_rows, align=['l', 'r']))}</pre>",
            ]

            try:
                from monika.application.analytics.analysis_tracker import get_confluence_calibration_status

                calib = await get_confluence_calibration_status(session)
                if not calib.get("insufficient_data"):
                    rec = calib.get("recommendation", "MAINTAIN")
                    if rec != "MAINTAIN":
                        lines.insert(
                            1,
                            f"<b>▲ Calibration Alert:</b> threshold {calib['current_threshold']} → "
                            f"{calib['optimal_threshold_from_data']} ({html.escape(str(rec))})",
                        )
            except Exception as exc:
                logger.debug("Cycle report calibration alert check skipped: %s", exc)

            if open_pos:
                pos_rows = [
                    [
                        str(pos.symbol),
                        str(pos.direction).upper(),
                        f"{pos.volume}L",
                        format_instrument_price(str(pos.symbol), pos.entry_price),
                        format_instrument_price(str(pos.symbol), pos.sl),
                    ]
                    for pos in open_pos
                ]
                pos_tbl = render_unicode_table(
                    ["Asset", "Side", "Size", "Entry", "Stop Loss"], pos_rows, align=["l", "l", "r", "r", "r"]
                )
                lines.append(f"\n<b>Open Positions ({len(open_pos)})</b>\n<pre>{html.escape(pos_tbl)}</pre>")
            else:
                lines.append("\n<b>Open Positions (0)</b>\n<i>No active open positions.</i>")

            if recent_analyses:
                setup_rows = [
                    [str(a.symbol), str(a.decision).upper(), f"{getattr(a, 'confidence', 0):.0%}"]
                    for a in recent_analyses
                ]
                setup_tbl = render_unicode_table(["Asset", "Action", "Conf"], setup_rows, align=["l", "l", "r"])
                lines.append(f"\n<b>Top Recent Setups</b>\n<pre>{html.escape(setup_tbl)}</pre>")
            else:
                lines.append("\n<b>Top Recent Setups</b>\n<i>No recent actionable setups.</i>")

            if events:
                deduped_events = []
                seen_ev_keys: set[tuple[str, str, str]] = set()
                for ev in events:
                    t_key = ev.event_time.strftime("%H:%M") if ev.event_time else "TBD"
                    c_key = str(ev.currency or "").strip().upper()
                    n_key = " ".join(re.sub(r"[^a-z0-9]+", " ", str(ev.event_name or "").lower()).split())
                    ev_key = (t_key, c_key, n_key)
                    if ev_key in seen_ev_keys:
                        continue
                    seen_ev_keys.add(ev_key)
                    deduped_events.append(ev)
                    if len(deduped_events) >= 5:
                        break
                ev_rows = [
                    [
                        ev.event_time.strftime("%H:%M") if ev.event_time else "TBD",
                        str(ev.currency or ""),
                        str(ev.event_name or "")[:30],
                    ]
                    for ev in deduped_events
                ]
                ev_tbl = render_unicode_table(["UTC", "CCY", "High-Impact Event"], ev_rows, align=["l", "l", "l"])
                lines.append(f"\n<b>Today's High-Impact Calendar</b>\n<pre>{html.escape(ev_tbl)}</pre>")

            try:
                stats = paper_stats
                if stats.get("total_trades", 0) >= 3:
                    wr = stats.get("win_rate_pct", 0)
                    wr_marker = "▼" if wr < 35 else ("▲" if wr < 50 else "●")
                    lines.append(
                        f"\n<b>Paper Trading (All-Time · {stats['total_trades']} trades)</b>\n"
                        f"• Win Rate: {wr_marker} <code>{wr:.1f}%</code> · Avg P&amp;L: <code>{stats.get('avg_pnl_pct', 0):.3f}%</code>\n"
                        f"• Cumulative PnL: <code>{stats.get('total_pnl_pct', 0):+.3f}%</code>"
                    )
                    by_sym = stats.get("by_symbol", {})
                    worst_symbols = sorted(
                        [
                            (s, d)
                            for s, d in by_sym.items()
                            if d.get("trades", 0) >= 3 and float(d.get("win_rate", 50) or 0) < 50.0
                        ],
                        key=lambda x: x[1].get("win_rate", 50),
                    )[:3]
                    if worst_symbols:
                        lines.append("• Lagging instruments:")
                        for sym, data in worst_symbols:
                            lines.append(
                                f"  ▸ {html.escape(str(sym))}: {data.get('win_rate', 0):.0f}% WR ({data.get('trades', 0)} trades)"
                            )
            except Exception as e:
                logger.warning(f"Paper stats in report failed: {e}")

            try:
                from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

                if paper_7d and len(paper_7d) >= 3:
                    ts_res = QuantTearsheetGenerator.generate_from_trades(paper_7d)
                    lines.append(
                        "\n<b>Quant Tearsheet (7d)</b>\n"
                        f"• Sharpe: <code>{ts_res.annualized_sharpe:.2f}</code> · Sortino: <code>{ts_res.annualized_sortino:.2f}</code>\n"
                        f"• Max DD: <code>{ts_res.max_drawdown_pct:.2f}%</code> · Profit Factor: <code>{ts_res.profit_factor:.2f}</code>\n"
                        f"• Expectancy: <code>{ts_res.expectancy_r:+.2f}R</code> ({format_signed_usd(ts_res.expectancy_usd)})"
                    )
            except Exception as e:
                logger.debug(f"Quant tearsheet in daily report failed: {e}")

            try:
                from monika.application.analytics.analysis_tracker import compute_analysis_quality_report

                quality_report = await compute_analysis_quality_report(session, days_back=30)
                if quality_report.get("total_outcomes", 0) >= 5:
                    lines.append(f"\n<b>Analysis Quality (30d · {quality_report['total_outcomes']} trades)</b>")
                    lines.append(f"• Overall Win Rate: <code>{quality_report.get('overall_win_rate', 0)}%</code>")
                    for sym, data in quality_report.get("by_symbol", {}).items():
                        sym_total = data.get("total", data.get("trades", 0))
                        sym_wr = data.get("win_rate", 100)
                        if sym_total >= 3 and sym_wr < 35:
                            lines.append(f"• ▲ {html.escape(str(sym))}: {sym_wr:.0f}% WR — below breakeven")
            except Exception as e:
                logger.warning(f"Analysis quality report failed: {e}")

            try:
                from monika.application.calibration.prescreen_calibrator import compute_prescreen_skip_quality

                skip_qual = await compute_prescreen_skip_quality(session)
                if not skip_qual.get("insufficient_data"):
                    false_skip_rate = skip_qual.get("false_skip_rate", 0)
                    lines.append("\n<b>Prescreen Skip Quality (7d)</b>")
                    lines.append(f"• False Skip Rate: <code>{false_skip_rate:.1f}%</code>")
                    if false_skip_rate > 35:
                        lines.append(
                            "• ▲ High false skip rate detected — local ADX/VIX gates will auto-relax to avoid missing valid setups."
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
                    lines.append("\n<b>▲ Score Drift Detected</b>")
                    lines.append(f"• Confluence scores: {first_avg:.1f} (first half) → {second_avg:.1f} (second half)")
                    if direction == "INFLATING":
                        lines.append(
                            f"• Inflating +{drift:.2f}: Review recent BUY/SELL rationale quality; consider raising auto_execute_min_confluence."
                        )
                    elif direction == "DEFLATING":
                        lines.append(
                            f"• Deflating {drift:.2f}: Scoring may be overly conservative; verify valid setups are not skipped."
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

            health_lines: list[str] = []
            try:
                paper_m15_count = await store.count_price_bars_since(
                    timeframe="M15",
                    since=now - timedelta(hours=24),
                    tx=session,
                )
                if paper_m15_count == 0:
                    health_lines.append("• ▲ M15 Feed: No bars (paper trade detection using H4 fallback)")
                else:
                    health_lines.append(f"• ● M15 Feed: <code>{paper_m15_count:,}</code> bars (24h) — active")
            except Exception as e:
                logger.debug(f"Failed to check M15 data freshness: {e}")

            try:
                quota_info = await _cs._llm_runtime().get_llm_quota_usage(tx=session)
                raw_slots = quota_info.get("slots") if isinstance(quota_info, dict) else None
                raw_providers = quota_info.get("active_providers") if isinstance(quota_info, dict) else None
                slot_parts: list[str] = []
                if isinstance(raw_slots, dict):
                    for slot_label, slot_data in raw_slots.items():
                        if isinstance(slot_data, dict):
                            slot_parts.append(
                                f"{html.escape(str(slot_label))} "
                                f"<code>{slot_data.get('used', 0)}/{slot_data.get('max_rpd', 0)}</code> RPD"
                            )
                if slot_parts:
                    health_lines.append("• LLM Quota: " + " · ".join(slot_parts))
                elif isinstance(raw_providers, list) and raw_providers:
                    prov_str = ", ".join(html.escape(str(p).title()) for p in raw_providers)
                    health_lines.append(f"• LLM Providers: <code>{prov_str}</code> (active)")
            except Exception as exc:
                logger.debug("Cycle report provider status probe skipped: %s", exc)

            if health_lines:
                lines.append("\n<b>System Telemetry</b>\n" + "\n".join(health_lines))

            try:
                from monika.application.analytics.agent_performance_monitor import compute_agent_accuracy_report

                agent_report = await compute_agent_accuracy_report(session, days_back=7)
                stage1_acc = agent_report.get("stage1_bias_accuracy", {})
                if stage1_acc.get("total_checked", 0) >= 10:
                    lines.append("\n<b>Stage 1 Bias Accuracy (7d)</b>")
                    lines.append(
                        f"• Overall: <code>{stage1_acc.get('overall', 0):.1f}%</code> ({stage1_acc.get('total_checked', 0)} checks) · "
                        f"{html.escape(str(stage1_acc.get('interpretation', 'N/A')))}"
                    )
                    for currency, data in stage1_acc.get("by_currency", {}).items():
                        flag = "▲" if data["accuracy"] < 50 else "●"
                        lines.append(
                            f"• {flag} {html.escape(str(currency))}: {data['accuracy']:.0f}% ({data['total']} checks)"
                        )
            except Exception as e:
                logger.debug(f"Agent performance report failed: {e}")

            try:
                from monika.application.analytics.analysis_tracker import compute_model_source_performance

                model_perf = await compute_model_source_performance(session, days_back=7)
                if model_perf.get("by_source"):
                    lines.append("\n<b>Model Source Performance (7d)</b>")
                    for source, data in model_perf["by_source"].items():
                        win_rate = data.get("win_rate", 0)
                        flag = "▼" if win_rate < 35 else ("●" if win_rate >= 50 else "▲")
                        lines.append(
                            f"• {flag} {html.escape(str(source))}: {win_rate:.0f}% WR ({data['wins']}/{data['total_closed']} closed)"
                        )
            except Exception as e:
                logger.debug(f"Model source performance report failed: {e}")

            grouped_universe = format_grouped_universe(scheduler.asset_universe)
            if grouped_universe:
                lines.append(
                    f"\n<b>Asset Universe ({len(scheduler.asset_universe)} instruments)</b>\n"
                    f"<blockquote expandable>{grouped_universe}</blockquote>"
                )

            try:
                from monika.application.analytics.agent_performance_monitor import get_currency_confidence_ceiling

                cal_cfg_val = await store.get_system_config_value(
                    key="news_tier_calibration_directives",
                    tx=session,
                )
                cal_parts: list[str] = []
                if cal_cfg_val:
                    cal_data = json.loads(cal_cfg_val)
                    if isinstance(cal_data, dict) and cal_data:
                        cal_parts.append("<b>News Impact Directives</b>")
                        cal_parts.extend(_format_calibration_directives_html(cal_data, now=now))

                ceilings = await get_currency_confidence_ceiling(session, days_back=30)
                if ceilings:
                    cap_items = [
                        f"{html.escape(str(cur))} <code>{cap}</code>{' (capped)' if float(cap) < 0.90 else ''}"
                        for cur, cap in ceilings.items()
                    ]
                    cal_parts.append("<b>Confidence Ceilings:</b> " + " · ".join(cap_items))

                if cal_parts:
                    lines.append(
                        "\n<b>System Calibration States</b>\n<blockquote expandable>"
                        + "\n".join(cal_parts)
                        + "</blockquote>"
                    )
            except Exception as e:
                logger.debug(f"Calibration states report failed: {e}")

            try:
                client = _cs._model_provider().resolve_client_for_role("report_synthesizer", scheduler.settings)
                raw_report = "\n".join(lines)
                prompt = (
                    "Write a crisp, natural 2-3 sentence executive desk brief for the portfolio owner covering "
                    "(1) session health and active exposure, (2) the single highest macro or calibration risk over "
                    "the next 24h, and (3) recommended risk posture. Use plain, confident human prose — do NOT "
                    "include introductory filler like 'Here is the brief:', do NOT use markdown bullets or bold "
                    "asterisks, and do NOT restate every number already shown in the tables:\n\n"
                    f"{raw_report}"
                )
                summary = (
                    await client.generate_text(prompt, system_prompt="You are the Executive Trading Desk Lead.")
                    if isinstance(client, _cs._TextGenerator)
                    else None
                )
                if summary and summary.strip():
                    clean_summary = sanitize_telegram_html(summary.strip())
                    lines.insert(1, f"\n<b>Executive Summary:</b>\n<blockquote>{clean_summary}</blockquote>\n")
            except Exception as llm_err:
                logger.debug(f"LLM daily report synthesis fallback to raw: {llm_err}")

            await _cs._notification_port().send_info("\n".join(lines))
    except Exception as e:
        logger.error(f"Failed to send daily report: {e}")
