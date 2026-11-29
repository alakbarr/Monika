import asyncio
import inspect
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Optional

from monika.application.bootstrap import resolve_port
from monika.application.graph.state import merge_dicts
from monika.application.graph.workflow import build_trading_graph
from monika.application.scheduler import _graph_cycle_helpers, _graph_cycle_maintenance
from monika.application.scheduler.cycle_scheduler import CycleScheduler
from monika.core.primitives.turn_marker import TurnMarker, TurnMarkerManager
from monika.domain.ports.llm_runtime_port import LlmRuntimePort
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort

logger = logging.getLogger("TradingAgent.GraphCycleScheduler")


def _cycle_store() -> SchedulerCycleStorePort:
    return resolve_port("scheduler_cycle_store", SchedulerCycleStorePort)


def _llm_runtime() -> LlmRuntimePort:
    return resolve_port("llm_runtime_port", LlmRuntimePort)


def _notification_port() -> NotificationPort:
    return resolve_port("notification_port", NotificationPort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    return _cycle_store().open_tx(read_only=read_only)


class GraphCycleScheduler(CycleScheduler):
    """
    Pembungkus graf LangGraph agar kompatibel dengan sistem orchestrator (TradingAgent).
    Mewarisi semua helper methods dari CycleScheduler.
    """

    def __init__(
        self,
        settings: dict,
        mt5_client: Optional[Any] = None,
        fundamental_stage: Optional[Any] = None,
        per_asset_stage: Optional[Any] = None,
        dry_run: bool = False,
        recovery_event: Optional[asyncio.Event] = None,
        macro_data_scheduler: Optional[Any] = None,
        execution_service: Optional[Any] = None,
        risk_gate: Optional[Any] = None,
        position_sizer: Optional[Any] = None,
    ):
        super().__init__(
            settings,
            mt5_client,
            fundamental_stage,
            per_asset_stage,
            dry_run=dry_run,
            macro_data_scheduler=macro_data_scheduler,
            risk_gate=risk_gate,
            execution_service=execution_service,
            position_sizer=position_sizer,
        )
        db_url = os.getenv("DATABASE_URL", "").replace("+asyncpg", "")
        if sys.platform == "win32":
            from monika.core.paths import get_checkpoints_db_path

            sqlite_cp_path = str(get_checkpoints_db_path())
            sqlite_cp = _llm_runtime().create_graph_checkpoint_saver(sqlite_cp_path)
            self.graph = build_trading_graph(db_url=db_url, checkpointer=sqlite_cp)
            self._checkpointer_ready = True
        else:
            self.graph = build_trading_graph(db_url=db_url)
            self._checkpointer_ready = False
        self._cycle_lock = asyncio.Lock()
        self._recovery_complete_event = recovery_event or asyncio.Event()
        if recovery_event is None:
            self._recovery_complete_event.set()
        self._first_cycle_done = False
        self._session_trigger_running = False
        self.notifier: Optional[Any] = None

    def stop(self) -> None:
        """Stop scheduler and cleanly close checkpointer connection pool."""
        self._session_trigger_running = False
        super().stop()
        try:
            if hasattr(self.graph, "checkpointer") and self.graph.checkpointer is not None:
                conn = getattr(self.graph.checkpointer, "conn", None)
                if conn and hasattr(conn, "close"):
                    try:
                        loop = asyncio.get_running_loop()
                        if loop.is_running():
                            loop.create_task(conn.close())
                    except RuntimeError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
        except Exception as e:
            logger.debug(f"Checkpointer pool close error (non-fatal): {e}")

    async def aclose(self) -> None:
        """Async teardown method to cleanly close checkpointer connection pool."""
        try:
            if hasattr(self.graph, "checkpointer") and self.graph.checkpointer is not None:
                conn = getattr(self.graph.checkpointer, "conn", None)
                if conn and hasattr(conn, "close"):
                    if inspect.iscoroutinefunction(conn.close):
                        await conn.close()
                    else:
                        conn.close()
        except Exception as e:
            logger.debug(f"Checkpointer pool async close: {e}")

    async def _ensure_checkpointer_setup(self):
        await _graph_cycle_helpers.ensure_checkpointer_setup(self)

    async def _update_adaptive_thresholds_realtime(self, session: Any, closed_trades: list) -> None:
        await _graph_cycle_helpers.update_adaptive_thresholds_realtime(session, closed_trades)

    @staticmethod
    def _get_session_open_utc(tz_name: str, open_hour: int, open_minute: int = 0) -> datetime:
        return _graph_cycle_helpers.get_session_open_utc(tz_name, open_hour, open_minute)

    @staticmethod
    def _is_near_open(now_utc: datetime, open_utc: datetime, before_min: int = 15, after_min: int = 15) -> bool:
        return _graph_cycle_helpers.is_near_open(now_utc, open_utc, before_min, after_min)

    async def _should_run_session_trigger(self) -> tuple[bool, str]:
        return await _graph_cycle_helpers.should_run_session_trigger(self)

    async def run_session_trigger(self) -> dict:
        return await _graph_cycle_helpers.run_session_trigger(self)

    async def run_session_trigger_loop(self) -> None:
        """Deprecated: Market session open trigger loop has been disabled in favor of scheduled LangGraph full cycles."""
        self._session_trigger_running = True
        logger.info("[SessionTrigger] Session trigger loop is disabled (handled by scheduled full cycles).")
        while self._session_trigger_running:
            for _ in range(60):
                if not self._session_trigger_running:
                    break
                await asyncio.sleep(1)

    async def run_once(self, forced: bool = False) -> dict:
        import monika.core.primitives.clock as clock

        decision_mode = str((self.settings or {}).get("trading", {}).get("decision_mode") or "ai_only").lower()
        if decision_mode == "quant_profile" and not forced:
            logger.info("[GraphCycleScheduler] Periodic Stage-2 LLM cycle skipped (decision_mode=quant_profile).")
            return {
                "status": "skipped",
                "reason": "decision_mode_quant_profile",
                "started_at": clock.now().isoformat(),
            }

        await self._ensure_checkpointer_setup()

        if not self._first_cycle_done and not forced:
            if not self._recovery_complete_event.is_set():
                logger.info("[GraphCycleScheduler] Waiting for post-restart recovery to complete before first cycle...")
                try:
                    await asyncio.wait_for(
                        self._recovery_complete_event.wait(),
                        timeout=180.0,
                    )
                    logger.info("[GraphCycleScheduler] Recovery complete. Proceeding with first cycle.")
                except asyncio.TimeoutError:
                    logger.warning("[GraphCycleScheduler] Recovery wait timed out (180s). Proceeding anyway.")
            self._first_cycle_done = True

        if self._cycle_lock.locked():
            logger.info("Graph cycle already running — skipping concurrent invocation")
            return {"status": "skipped", "reason": "cycle_already_running"}

        from monika.core.platform import prevent_system_sleep

        async with self._cycle_lock, prevent_system_sleep():
            start = clock.now()

            setup = await self._pre_cycle_setup(forced)
            if setup["should_skip"]:
                logger.warning(
                    f"[GraphCycleScheduler] Analysis cycle SKIPPED. Reason: {setup.get('skip_reason', 'unknown')}"
                )
                return {"status": "skipped", "reason": setup["skip_reason"], "started_at": start.isoformat()}

            weekend_symbols_override = setup["weekend_symbols_override"]

            if setup["effective_auto_execute"] != self.settings.get("trading", {}).get("auto_execute", False):
                self.settings = dict(self.settings)
                self.settings["trading"] = dict(self.settings.get("trading", {}))
                self.settings["trading"]["auto_execute"] = setup["effective_auto_execute"]

            if not forced:
                await self._handle_weekend_positions()

            try:
                await self._update_analysis_ground_truth()
            except Exception as e:
                logger.debug(f"Ground truth update failed (non-fatal): {e}")

            try:
                from monika.application.analytics.edge_tracker import compute_edge_status

                async with get_session() as session:
                    edge_data = await compute_edge_status(session)
                    if edge_data.get("status") == "no_edge" and edge_data.get("total_trades", 0) >= 50:
                        logger.critical(
                            f"EDGE DETECTION: System shows NO statistical edge after {edge_data['total_trades']} trades. Win rate: {edge_data['win_rate']}%"
                        )
                        try:
                            await _notification_port().send_critical(
                                f"[DARURAT] <b>EDGE DETECTION ALERT</b>\nNo statistical edge after {edge_data['total_trades']} trades\n"
                                f"Win Rate: {edge_data['win_rate']}% (need >{edge_data['breakeven_win_rate_pct']}%)\n"
                                f"95% CI: [{edge_data['ci_lower']}% - {edge_data['ci_upper']}%]\n\n{edge_data['action']}"
                            )
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
            except Exception as e:
                logger.debug(f"Edge tracking failed (non-fatal): {e}")

            if not hasattr(self, "_last_pattern_check"):
                self._last_pattern_check = datetime.now(timezone.utc)

            hours_since_pattern_check = (datetime.now(timezone.utc) - self._last_pattern_check).total_seconds() / 3600

            if hours_since_pattern_check >= 12:
                self._last_pattern_check = datetime.now(timezone.utc)
                try:
                    from monika.application.analytics.trade_autopsy import summarize_recent_patterns

                    async with get_session() as session:
                        pattern_summary = await summarize_recent_patterns(session, hours_back=24)
                        if pattern_summary.get("has_critical_patterns"):
                            logger.warning(f"Critical patterns detected in last 24h: {pattern_summary}")
                            await _notification_port().send_warning(
                                f"[LAPORAN] <b>Pattern Alert (24h)</b>\n{pattern_summary.get('summary', '')}"
                            )
                except Exception as e:
                    logger.debug(f"Pattern summary check failed: {e}")

            logger.info(f"=== Graph Analysis Cycle Started at {start.strftime('%Y-%m-%d %H:%M UTC')} ===")

            summary = {
                "started_at": start.isoformat(),
                "scraping": {},
                "price_fetch": {},
                "indicators": {},
                "structure": {},
                "data_refresh": {},
                "fundamental": {},
                "per_asset": {},
            }

            cycle_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{os.urandom(4).hex()}"
            from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager
            from monika.application.validation.data_validator import is_crypto_symbol, is_forex_market_closed

            resolved_weekend_override = weekend_symbols_override
            if resolved_weekend_override is None and not forced and is_forex_market_closed(start):
                resolved_weekend_override = [s for s in self.asset_universe if is_crypto_symbol(s)]
                logger.info(
                    f"[Graph] Forex market closed for weekend. Restricting lease & execution symbols to crypto 24/7: {resolved_weekend_override}"
                )

            lease_mgr = SymbolTurnLeaseManager.get_instance()
            cycle_holder_id = f"cycle_{cycle_id}"
            target_symbols = list(
                resolved_weekend_override if resolved_weekend_override is not None else self.asset_universe
            )
            leased_symbols = []
            for sym in target_symbols:
                if await lease_mgr.acquire_lease(sym, holder_id=cycle_holder_id, ttl_seconds=1800.0):
                    leased_symbols.append(sym)

            try:
                config = {
                    "configurable": {
                        "scheduler": self,
                        "forced": forced,
                        "thread_id": cycle_id,
                    }
                }
                try:
                    from monika.application.analysis.event_broadcaster import emit_analysis_event

                    emit_analysis_event(
                        "analysis_cycle_start",
                        {
                            "cycle_id": cycle_id,
                            "symbol": "PORTFOLIO",
                            "symbols": self.asset_universe,
                            "forced": forced,
                        },
                    )
                    _llm_runtime().reset_context_tracker(cycle_id=cycle_id)
                except Exception as e:
                    logger.debug(f"Failed emitting analysis_cycle_start: {e}")

                store = _cycle_store()
                try:
                    async with get_session() as start_session:
                        await store.emit_trading_event(
                            event_type="cycle.started",
                            payload={"cycle_id": cycle_id, "forced": forced, "symbols": self.asset_universe},
                            correlation_id=cycle_id,
                            actor="graph_cycle_scheduler",
                            tx=start_session,
                        )
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

                prior_insights = {}
                try:
                    async with get_session() as session:
                        cfg_val = await store.get_system_config_value(key="prior_cycle_state", tx=session)
                        if cfg_val:
                            prior_insights = json.loads(cfg_val)
                            logger.info(
                                f"Loaded prior cycle state: consecutive_wait={prior_insights.get('consecutive_wait_count', 0)}"
                            )
                except Exception as e:
                    logger.warning(f"Failed to load prior cycle state: {e}")

                base_symbols = (
                    resolved_weekend_override if resolved_weekend_override is not None else self.asset_universe
                )
                active_symbols = [s for s in base_symbols if s in leased_symbols]
                if not active_symbols:
                    logger.info(
                        "[Graph] No symbols acquired for execution cycle. All symbols actively leased. Skipping."
                    )
                    return {"status": "skipped", "reason": "all_symbols_leased"}

                ai_engine = str((self.settings or {}).get("trading", {}).get("ai_engine") or "").strip().lower()
                if ai_engine == "macro_regime_council":
                    from monika.application.analysis.council.macro_council_dispatch import dispatch_macro_council_cycle

                    return await dispatch_macro_council_cycle(
                        self,
                        active_symbols=active_symbols,
                        start=start,
                        summary=summary,
                        cycle_id=cycle_id,
                    )

                state = {
                    "symbols": active_symbols,
                    "market_regime": "unknown",
                    "vix_level": None,
                    "brief_confidence": None,
                    "asset_analyses": {},
                    "debate_states": {},
                    "risk_debate_states": {},
                    "investment_verdicts": {},
                    "portfolio_decisions": {},
                    "approved_trades": [],
                    "errors": [],
                    "node_errors": {},
                    "data_quality_scores": {},
                    "cycle_id": cycle_id,
                    "fundamental_retry_count": 0,
                    "should_pause": False,
                    "weekend_symbols_override": weekend_symbols_override,
                    "stale_assets": [],
                    "summary": summary,
                    "actionable_trades": [],
                    "reflection_applied": False,
                    "prior_cycle_insights": prior_insights,
                    "consecutive_wait_count": prior_insights.get("consecutive_wait_count", 0),
                    "last_buy_sell_cycle": prior_insights.get("last_buy_sell_cycle"),
                    "ssvp_per_symbol_contexts": {},
                    "ssvp_cds_score": None,
                    "ssvp_blocked": False,
                    "ssvp_reconciliation_context": None,
                    "context_snapshot_id": None,
                    "ssvp_retry_count": 0,
                    "user_market_intel": [],
                    "refinement_count": 0,
                    "rejection_feedback": None,
                    "is_negotiable_rejection": False,
                }

                final_state = dict(state)
                turn_marker_mgr = TurnMarkerManager()
                turn_marker_mgr.record_start(
                    TurnMarker(
                        session_id=cycle_id,
                        task_type="recurring_cycle",
                        symbol=",".join(active_symbols[:5]) if active_symbols else None,
                        stage="graph_execution",
                        started_at=time.time(),
                        context={"forced": forced},
                    )
                )
                try:
                    from monika.core.telemetry.tracing.spans import cycle_span

                    with cycle_span(cycle_id, symbols=self.asset_universe):
                        async for event in self.graph.astream(state, config=config):
                            if not isinstance(event, dict):
                                continue
                            for node_name, node_output in event.items():
                                logger.info(f"[Graph] Node '{node_name}' completed")
                                if not isinstance(node_output, dict):
                                    continue
                                for k, v in node_output.items():
                                    if isinstance(v, dict) and isinstance(final_state.get(k), dict):
                                        final_state[k] = merge_dicts(final_state[k], v)
                                    elif k == "errors" and isinstance(v, list):
                                        existing = final_state.get("errors", [])
                                        final_state[k] = list(dict.fromkeys(existing + v))
                                    elif isinstance(v, list) and k in ("stale_assets", "user_market_intel"):
                                        existing = final_state.get(k, [])
                                        final_state[k] = existing + [x for x in v if x not in existing]
                                    else:
                                        final_state[k] = v

                                if node_output.get("should_pause"):
                                    logger.warning(f"Graph paused at '{node_name}'")
                except Exception as e:
                    logger.error(f"Graph execution failed: {e}")
                    final_state["errors"] = final_state.get("errors", []) + [str(e)]
                finally:
                    turn_marker_mgr.clear()

                try:
                    pa_results = final_state.get("asset_analyses", {})
                    if pa_results:
                        high_cds_symbols = [
                            sym
                            for sym, r in pa_results.items()
                            if r.get("decision") == "wait" and "SSVP" in (r.get("rationale", "") or "")
                        ]
                        if len(high_cds_symbols) >= 3:
                            logger.warning(
                                f"[SSVP] {len(high_cds_symbols)} symbols WAIT due to SSVP this cycle: {high_cds_symbols}. "
                                f"Consider running Stage 1 re-analysis if this persists."
                            )
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

                elapsed = (datetime.now(timezone.utc) - start).total_seconds()
                final_state["summary"]["elapsed_total_s"] = elapsed

                await _graph_cycle_maintenance.run_post_cycle_housekeeping(
                    self, final_state, summary, start, elapsed, cycle_id, prior_insights
                )

                logger.info(f"=== Graph Analysis Cycle Finished in {elapsed:.1f}s ===")
                return final_state.get("summary", summary)
            finally:
                for sym in leased_symbols:
                    try:
                        await lease_mgr.release_lease(sym, holder_id=cycle_holder_id)
                    except Exception as rel_err:
                        logger.debug(f"Failed releasing lease for {sym}: {rel_err}")

    async def _check_system_health_trend(self, session: Any) -> None:
        await _graph_cycle_maintenance.check_system_health_trend(self, session)

    async def cleanup_user_market_intel(self, cycle_id: str) -> dict:
        return await _graph_cycle_maintenance.cleanup_user_market_intel(cycle_id)

    async def run_memory_lifecycle_gc(self) -> dict:
        return await _graph_cycle_maintenance.run_memory_lifecycle_gc()

    async def run_weekend_harness_recursion(self) -> dict:
        return await _graph_cycle_maintenance.run_weekend_harness_recursion(self)

    async def run_prompt_evolution_cycle(self, force: bool = False) -> Optional[dict]:
        return await _graph_cycle_maintenance.run_prompt_evolution_cycle(self, force=force)
