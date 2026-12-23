# ==============================================================================
# File: application/execution/service/executors/_analysis_preflight_checks.py
# ==============================================================================

"""
Eligibility, ESTOP, paper graduation, analysis/brief staleness, duplicate guard,
MT5 connectivity, and news blackout preflight checks for AssetAnalysis execution.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Optional

from monika.core.risk.quant_scorecard import is_macro_council_source
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort

if TYPE_CHECKING:
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


async def _evaluate_dual_track_paper_gate(
    *,
    settings: dict[str, Any],
    symbol: str,
    analysis: Any,
    order_store: ExecutionOrderStorePort,
    session: object,
    profile_strat_ids: tuple[str, ...],
    scope_to_profile: bool,
    min_paper_trades: int,
    min_win_rate: float,
) -> tuple[str, str] | None:
    """Fetch verified paper counts (track-scoped in hybrid) and enforce FR-5.3 + per-sleeve sample."""
    from monika.domain.risk.evaluators.dual_track import (
        TRACK_QUANT,
        classify_track,
        evaluate_sleeve_readiness,
        is_hybrid_mode,
    )

    ana_strat_id = getattr(analysis, "source_strategy_id", None)
    ana_dec_src = getattr(analysis, "decision_source", None)
    cand_track = classify_track(ana_strat_id, ana_dec_src) if is_hybrid_mode(settings) else None
    counts_kw: dict[str, Any] = {"strategy_ids": profile_strat_ids if scope_to_profile else None, "tx": session}
    if cand_track is not None:
        counts_kw["track"] = cand_track
    counts = await order_store.get_paper_trade_counts(**counts_kw)
    paper_trades_count, closed_count, win_count = counts.total, counts.closed, counts.wins
    win_rate = (float(win_count) / float(closed_count)) if closed_count > 0 else 0.0
    if paper_trades_count < min_paper_trades:
        logger.warning(
            f"Execution REJECTED for {symbol}: Cannot execute live. "
            f"Paper trades count ({paper_trades_count}) < min_paper_trades_before_live ({min_paper_trades})."
        )
        return (
            "insufficient_paper_trades",
            f"Cannot execute live: Need {min_paper_trades} paper trades, currently have {paper_trades_count}.",
        )
    if min_paper_trades > 0 and (closed_count < min_paper_trades or win_rate < min_win_rate):
        logger.warning(
            f"Execution REJECTED for {symbol}: Cannot execute live. "
            f"Paper closed trades ({closed_count}) or win rate ({win_rate:.1%}) below graduation threshold (min {min_win_rate:.1%})."
        )
        return (
            "insufficient_paper_win_rate",
            f"Cannot execute live: Paper win rate {win_rate:.1%} < {min_win_rate:.1%} required across at least {min_paper_trades} closed trades (currently {closed_count}).",
        )
    if (
        min_paper_trades > 0
        and isinstance(ana_strat_id, str)
        and ana_strat_id.strip()
        and len(profile_strat_ids) > 1
        and (cand_track == TRACK_QUANT or (cand_track is None and scope_to_profile))
        and closed_count >= min_paper_trades
    ):
        sleeve_sid = ana_strat_id.strip()
        sl_kw: dict[str, Any] = {"strategy_ids": (sleeve_sid,), "tx": session}
        if cand_track is not None:
            sl_kw["track"] = cand_track
        sl_counts = await order_store.get_paper_trade_counts(**sl_kw)
        sl_ok, sl_reason = evaluate_sleeve_readiness(sl_counts.closed, min_paper_trades, sleeve_sid)
        if not sl_ok:
            logger.warning(f"Execution REJECTED for {symbol}: {sl_reason}")
            return ("insufficient_sleeve_paper_trades", f"Cannot execute live: {sl_reason}")
    return None


async def run_preflight_eligibility_checks(
    self: Any,
    *,
    session: object,
    analysis: Any,
    start: datetime,
    symbol: str,
    decision: str,
    is_post_release: bool,
    get_session: Any,
    order_store: ExecutionOrderStorePort,
    broker_gateway: BrokerGatewayPort,
) -> Optional[ExecutionResult]:
    """Run pre-sizing eligibility and staleness gates; return failure ExecutionResult or None."""
    from monika.application.execution.service.order_executor import (
        ExecutionResult,
        _prune_executed_analysis_ids,
        is_analysis_executed,
        mark_analysis_executed,
    )

    logger.info(f"ExecutionService: processing {symbol} → {decision.upper()}")

    # Abaikan keputusan non-tradeable (avoid/wait)
    if decision not in ("buy", "sell"):
        logger.info(f"Decision '{decision}' for {symbol} — no execution needed")
        return ExecutionResult(
            symbol=symbol,
            analysis_id=analysis.id,
            decision=decision,
            sizing=None,
            risk_approved=False,
            risk_checks_passed=[],
            risk_checks_failed=["not_tradeable"],
            risk_rejection_reasons=[f"Decision is '{decision}' — no order placed"],
            executed=False,
            mt5_ticket=None,
            executed_price=None,
            executed_lots=None,
            mt5_error=None,
            position_id=None,
            timestamp=start,
            elapsed_ms=0,
        )

    # Check ESTOP (Emergency Stop Sentinel)
    from monika.application.agent.estop import get_estop_details, is_estop_active

    if is_estop_active():
        estop_info = get_estop_details() or {}
        reason = estop_info.get("reason", "ESTOP sentinel active")
        logger.critical(f"[ESTOP] Order execution blocked for {symbol}: {reason}")
        return ExecutionResult(
            symbol=symbol,
            analysis_id=analysis.id,
            decision=decision,
            sizing=None,
            risk_approved=False,
            risk_checks_passed=[],
            risk_checks_failed=["estop_active"],
            risk_rejection_reasons=[f"ESTOP is active: {reason}"],
            executed=False,
            mt5_ticket=None,
            executed_price=None,
            executed_lots=None,
            mt5_error="ESTOP_ACTIVE",
            position_id=None,
            timestamp=start,
            elapsed_ms=0,
        )

    # Check live execution requirements (Phase 0)
    if not self.dry_run:
        from monika.core.config.settings import get_paper_graduation_thresholds

        thresholds = get_paper_graduation_thresholds(self.settings)
        min_paper_trades = thresholds.min_trades
        min_win_rate = thresholds.min_win_rate_ratio
        # FIX 4.10: allow explicit force_live_override
        if self.settings.get("trading", {}).get("force_live_override", False) or self.settings.get("execution", {}).get(
            "force_live_override", False
        ):
            min_paper_trades = 0

        try:
            from monika.core.config.custom_strategy_profiles import (
                load_custom_profiles,
                verify_profile_certification_signature,
            )
            from monika.core.config.strategy_profiles import get_profile_graduation_strategy_ids

            profile_strat_ids = get_profile_graduation_strategy_ids(self.settings)
            ana_strat_id = getattr(analysis, "source_strategy_id", None)
            active_prof = str(self.settings.get("trading", {}).get("strategy_profile") or "").strip().lower()
            active_mode = str(self.settings.get("trading", {}).get("decision_mode") or "").strip().lower()
            scope_to_profile = isinstance(ana_strat_id, str) and (
                ana_strat_id in profile_strat_ids or active_mode == "quant_profile"
            )

            custom_profiles = load_custom_profiles()
            if active_prof in custom_profiles:
                from monika.application.analysis.strategies.custom_adapter import compute_custom_strategy_code_hash
                from monika.application.analysis.strategies.registry import StrategyRegistry
                from monika.core.security.credential_vault import get_secret

                cspec = custom_profiles[active_prof]
                raw_sec = get_secret("MONIKA_CUSTOM_PROFILE_HMAC_SECRET") or ""
                raw_prev = get_secret("MONIKA_CUSTOM_PROFILE_HMAC_PREV_SECRET") or ""
                active_secret = raw_sec.encode("utf-8")
                prev_secret = raw_prev.encode("utf-8") if raw_prev else None
                code_hashes: dict[str, str] = {}
                for cid in cspec.custom_strategy_ids:
                    strat_cls = StrategyRegistry._registry.get(cid)
                    raw_spec = getattr(strat_cls, "_custom_spec", None) if strat_cls is not None else None
                    if isinstance(raw_spec, dict):
                        code_hashes[cid] = compute_custom_strategy_code_hash(
                            str(raw_spec.get("mode") or "visual"),
                            raw_spec.get("visual_rules"),
                            raw_spec.get("python_code") or raw_spec.get("compiled_code"),
                        )
                cert_ok, cert_reason = (
                    verify_profile_certification_signature(
                        cspec,
                        active_secret=active_secret,
                        previous_secret=prev_secret,
                        current_strategy_code_hashes=code_hashes,
                    )
                    if active_secret
                    else (False, "Missing MONIKA_CUSTOM_PROFILE_HMAC_SECRET for live custom profile verification")
                )
                if not cert_ok:
                    logger.warning(f"Execution REJECTED for {symbol}: {cert_reason}")
                    return ExecutionResult(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=None,
                        risk_approved=False,
                        risk_checks_passed=[],
                        risk_checks_failed=["custom_profile_certification_failed"],
                        risk_rejection_reasons=[cert_reason],
                        executed=False,
                        mt5_ticket=None,
                        executed_price=None,
                        executed_lots=None,
                        mt5_error=None,
                        position_id=None,
                        timestamp=start,
                        elapsed_ms=0,
                    )
                scope_to_profile = False

            paper_gate_rejection = await _evaluate_dual_track_paper_gate(
                settings=self.settings,
                symbol=symbol,
                analysis=analysis,
                order_store=order_store,
                session=session,
                profile_strat_ids=profile_strat_ids,
                scope_to_profile=scope_to_profile,
                min_paper_trades=min_paper_trades,
                min_win_rate=min_win_rate,
            )
            if paper_gate_rejection is not None:
                fail_code, fail_reason = paper_gate_rejection
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=[fail_code],
                    risk_rejection_reasons=[fail_reason],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=0,
                )
        except Exception as pt_err:
            logger.exception(f"Failed to check paper trades count (fail-closed): {pt_err}")
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["paper_trade_check_error"],
                risk_rejection_reasons=[f"Paper trade prerequisite check failed (fail-closed): {pt_err}"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=0,
            )
    # Cek umur analisis — tolak jika sudah terlalu lama (basi)
    max_execute_age_minutes = self.settings.get("execution", {}).get(
        "max_analysis_age_for_execute_minutes",
        20,  # 20 menit default — conservative
    )
    if analysis.generated_at:
        gen_at = analysis.generated_at
        if gen_at.tzinfo is None:
            gen_at = gen_at.replace(tzinfo=timezone.utc)
        # Re-check dengan waktu sekarang (setelah lock diperoleh)
        current_age_minutes = (start - gen_at).total_seconds() / 60.0

        if current_age_minutes > max_execute_age_minutes:
            logger.warning(
                f"Execution REJECTED post-lock for {symbol}: analysis is "
                f"{current_age_minutes:.1f}m old (limit={max_execute_age_minutes}m). "
                f"Analysis became stale while waiting for execution lock."
            )
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["analysis_stale_post_lock"],
                risk_rejection_reasons=[
                    f"Analysis became stale ({current_age_minutes:.1f}m) while waiting "
                    f"for execution lock (limit={max_execute_age_minutes}m)."
                ],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=0,
            )

    # Check fundamental brief age — don't execute on outdated macro thesis
    # (observational brief_id linkage on macro_regime_council trades is exempt from brief staleness gate)
    if analysis.brief_id and not is_macro_council_source(
        getattr(analysis, "source_strategy_id", None),
        getattr(analysis, "decision_source", None),
    ):
        try:
            async with get_session() as brief_session:
                brief = await order_store.get_brief_summary(int(analysis.brief_id), tx=brief_session)
                if brief and brief.generated_at:
                    gen_at = brief.generated_at
                    if gen_at.tzinfo is None:
                        gen_at = gen_at.replace(tzinfo=timezone.utc)
                    brief_age_hours = (start - gen_at).total_seconds() / 3600
                    max_brief_age = self.settings.get("data_quality", {}).get("max_brief_age_execution_hours", 12.0)
                    if brief_age_hours > max_brief_age:
                        logger.warning(
                            f"Execution REJECTED for {symbol}: fundamental brief is "
                            f"{brief_age_hours:.1f}h old (limit={max_brief_age}h). "
                            f"Macro thesis may be outdated. Re-run analysis cycle first."
                        )
                        return ExecutionResult(
                            symbol=symbol,
                            analysis_id=analysis.id,
                            decision=decision,
                            sizing=None,
                            risk_approved=False,
                            risk_checks_passed=[],
                            risk_checks_failed=["stale_fundamental_brief"],
                            risk_rejection_reasons=[
                                f"Fundamental brief is {brief_age_hours:.1f}h old "
                                f"(limit={max_brief_age}h). Run /run to refresh."
                            ],
                            executed=False,
                            mt5_ticket=None,
                            executed_price=None,
                            executed_lots=None,
                            mt5_error=None,
                            position_id=None,
                            timestamp=start,
                            elapsed_ms=0,
                        )

                    # Check jika ada high-impact event terjadi setelah brief dibuat
                    from monika.domain.market.currency_utils import get_symbol_currencies

                    sym_currencies = get_symbol_currencies(symbol)
                    brief_created = (
                        brief.generated_at.replace(tzinfo=timezone.utc)
                        if brief.generated_at.tzinfo is None
                        else brief.generated_at
                    )
                    # Only block if the high-impact event occurred very recently (within 30 mins) post-brief
                    recent_threshold = max(brief_created, start - timedelta(minutes=30))
                    post_brief_list = await order_store.find_high_impact_events(
                        list(sym_currencies),
                        start_time=recent_threshold,
                        end_time=start,
                        strict_after=True,
                        limit=1,
                        tx=brief_session,
                    )
                    post_brief_events = post_brief_list[0] if post_brief_list else None

                    if post_brief_events:
                        logger.warning(
                            f'Execution BLOCKED for {symbol}: Recent high-impact event "{post_brief_events.event_name}" '
                            f"occurred at {post_brief_events.event_time} (within 30m of execution). Brief may be stale for current conditions."
                        )
                        return ExecutionResult(
                            symbol=symbol,
                            analysis_id=analysis.id,
                            decision=decision,
                            sizing=None,
                            risk_approved=False,
                            risk_checks_passed=[],
                            risk_checks_failed=["stale_fundamental_brief_post_event"],
                            risk_rejection_reasons=[
                                f"Post-brief high-impact event detected: {post_brief_events.event_name} "
                                f"at {post_brief_events.event_time}. Re-run analysis cycle first."
                            ],
                            executed=False,
                            mt5_ticket=None,
                            executed_price=None,
                            executed_lots=None,
                            mt5_error=None,
                            position_id=None,
                            timestamp=start,
                            elapsed_ms=0,
                        )

                    try:
                        from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

                        is_stale_mag, stale_reason = await BriefContaminationGuard.check_magnitude_based_staleness(
                            brief_session, symbol, gen_at, self.settings
                        )
                        if is_stale_mag:
                            logger.warning(f"Execution BLOCKED for {symbol}: {stale_reason}")
                            return ExecutionResult(
                                symbol=symbol,
                                analysis_id=analysis.id,
                                decision=decision,
                                sizing=None,
                                risk_approved=False,
                                risk_checks_passed=[],
                                risk_checks_failed=["magnitude_staleness"],
                                risk_rejection_reasons=[stale_reason],
                                executed=False,
                                mt5_ticket=None,
                                executed_price=None,
                                executed_lots=None,
                                mt5_error=None,
                                position_id=None,
                                timestamp=start,
                                elapsed_ms=0,
                            )
                    except Exception as e:
                        logger.exception(f"Magnitude staleness check failed (fail-closed): {e}")
                        return ExecutionResult(
                            symbol=symbol,
                            analysis_id=analysis.id,
                            decision=decision,
                            sizing=None,
                            risk_approved=False,
                            risk_checks_passed=[],
                            risk_checks_failed=["magnitude_staleness_check_error"],
                            risk_rejection_reasons=[f"Magnitude staleness check failed (fail-closed): {e}"],
                            executed=False,
                            mt5_ticket=None,
                            executed_price=None,
                            executed_lots=None,
                            mt5_error=None,
                            position_id=None,
                            timestamp=start,
                            elapsed_ms=0,
                        )

        except Exception as brief_err:
            logger.exception(f"Brief age check failed (fail-closed): {brief_err}")
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["brief_age_check_error"],
                risk_rejection_reasons=[f"Brief age check failed (fail-closed): {brief_err}"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=0,
            )

    # Cegah eksekusi order duplikat (Phase 5)
    # Memory cache check to prevent race conditions (partitioned by paper vs live mode)
    _prune_executed_analysis_ids()
    eff_is_paper = bool(getattr(self, "dry_run", True))
    if is_analysis_executed(analysis.id, eff_is_paper):
        logger.warning(
            f"Execution REJECTED for {symbol}: Position already exists in memory cache for analysis_id {analysis.id} (duplicate_analysis_execution)"
        )
        return ExecutionResult(
            symbol=symbol,
            analysis_id=analysis.id,
            decision=decision,
            sizing=None,
            risk_approved=False,
            risk_checks_passed=[],
            risk_checks_failed=["duplicate_analysis_execution"],
            risk_rejection_reasons=[f"Position already exists for this analysis (id={analysis.id})."],
            executed=False,
            mt5_ticket=None,
            executed_price=None,
            executed_lots=None,
            mt5_error=None,
            position_id=None,
            timestamp=start,
            elapsed_ms=0,
        )

    is_duplicate = (
        await order_store.has_position_for_analysis(int(analysis.id), is_paper=eff_is_paper, tx=session)
        if analysis.id is not None
        else False
    )

    # Cache-Before-Commit pattern:
    # Update mode-partitioned executed cache if position already exists in DB (duplicate).
    # For new executions, cache is updated only after MT5 order placement succeeds.
    if is_duplicate:
        mark_analysis_executed(analysis.id, eff_is_paper)
        logger.warning(
            f"Execution REJECTED for {symbol}: Position already exists in DB for analysis_id {analysis.id} (duplicate_analysis_execution)"
        )
        return ExecutionResult(
            symbol=symbol,
            analysis_id=analysis.id,
            decision=decision,
            sizing=None,
            risk_approved=False,
            risk_checks_passed=[],
            risk_checks_failed=["duplicate_analysis_execution"],
            risk_rejection_reasons=[f"Position already exists for this analysis (id={analysis.id})."],
            executed=False,
            mt5_ticket=None,
            executed_price=None,
            executed_lots=None,
            mt5_error=None,
            position_id=None,
            timestamp=start,
            elapsed_ms=0,
        )

    # NOTE: _EXECUTED_ANALYSIS_IDS[analysis.id] TIDAK di-set di sini.
    # Validasi Koneksi MT5 (Task 1.4)
    if not self.dry_run and broker_gateway.is_live_terminal_broker(self.broker_adapter):
        is_connected = await self.mt5.ensure_connected()
        if not is_connected:
            logger.error(f"Execution ABORTED for {symbol}: MT5 is not connected.")
            elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["mt5_disconnected"],
                risk_rejection_reasons=["MT5 connection is dead. Cannot place order safely."],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error="MT5 Disconnected",
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

    # News Blackout Check (is_post_release must ONLY be passed explicitly by PostReleaseAnalyzer)
    from monika.domain.market.currency_utils import get_symbol_currencies

    news_window_minutes = self.settings.get("trading", {}).get("risk", {}).get("news_window_minutes", 30)
    blackout_window = timedelta(minutes=news_window_minutes)
    sym_currencies = get_symbol_currencies(symbol)

    upcoming = await order_store.find_high_impact_events(
        list(sym_currencies),
        start_time=start - blackout_window,
        end_time=start + blackout_window,
        strict_after=False,
        tx=session,
    )

    if upcoming and not is_post_release:
        logger.warning(
            f"Execution REJECTED for {symbol}: News blackout circuit breaker triggered by {upcoming[0].event_name}"
        )
        elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
        return ExecutionResult(
            symbol=symbol,
            analysis_id=analysis.id,
            decision=decision,
            sizing=None,
            risk_approved=False,
            risk_checks_passed=[],
            risk_checks_failed=["news_blackout"],
            risk_rejection_reasons=[f"Trading blocked: Near high-impact news ({upcoming[0].event_name})"],
            executed=False,
            mt5_ticket=None,
            executed_price=None,
            executed_lots=None,
            mt5_error=None,
            position_id=None,
            timestamp=start,
            elapsed_ms=elapsed,
        )
    elif upcoming and is_post_release:
        logger.info(
            f"Execution ALLOWED for {symbol}: Post-release analysis exempt from news blackout ({upcoming[0].event_name})."
        )
    # Priced-in score gating is centralized upstream in risk_gate.py
    return None
