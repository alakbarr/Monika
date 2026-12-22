"""
PostReleaseAnalyzer: Event-driven re-analysis after economic data releases.

Solves the core design flaw: 19:00 WIB cycle clamps confidence (news within 2h),
19:30 WIB data releases with opportunity, system waits until next cycle = hours wasted.

This component:
1. Polls DB every 2 min for high-impact events with actual != null (last 30 min)
2. Waits 15 min for price settlement
3. Runs Stage 2 ONLY for affected symbols (NOT Stage 1)
4. Injects surprise context so LLM knows event already happened
5. Executes actionable trades immediately
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.core.config.strategy_profiles import is_classic_stage2_disabled
from monika.domain.market.currency_utils import (
    CURRENCY_TO_SYMBOLS,
    _build_currency_to_symbols as _build_currency_to_symbols,
)

logger = logging.getLogger("TradingAgent.PostReleaseAnalyzer")


class _AwaitableNone:
    """Helper enabling stop() to be called both synchronously and awaited without warning."""

    def __await__(self):
        async def _noop():
            return None

        return _noop().__await__()


class PostReleaseAnalyzer:
    """
    Monitors economic calendar for freshly-released high-impact data
    and triggers immediate targeted Stage 2 re-analysis for affected symbols.

    Unlike NewsWatcher (pseudo-news -> classification -> re-analysis),
    this acts directly on calendar events with actual values,
    bypassing the classification pipeline entirely.
    """

    def __init__(
        self,
        settings: dict,
        per_asset_stage: Any = None,
        fundamental_stage: Any = None,
        execution_service: Any = None,
        mt5_client: Any = None,
        dry_run: bool = False,
        cycle_scheduler: Any = None,
    ):
        self.settings = settings
        self._per_asset = per_asset_stage
        self._fundamental = fundamental_stage
        self._exec_svc = execution_service
        self._mt5 = mt5_client
        self._dry_run = dry_run
        self._cycle_scheduler = cycle_scheduler
        self._running = False
        self._stop_event = asyncio.Event()
        self._processed_events: set[int] = set()
        self._poll_seconds = 120  # Check every 2 min
        self._settle_seconds = 900  # 15 min settle delay
        self._max_reruns_per_day = 8
        self._today_reruns = 0
        self._today_date: Optional[str] = None
        self._rerun_lock = asyncio.Lock()
        self._background_tasks: set[asyncio.Task] = set()

        universe = settings.get("trading", {}).get("asset_universe", [])
        self._universe = (
            universe if universe else ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XTIUSD", "BTCUSD", "XBRUSD"]
        )

    async def _compute_next_sleep_seconds(self) -> float:
        now = clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        try:
            from monika.core.container import resolve_port
            from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

            store = resolve_port("scheduler_market_store", SchedulerMarketStorePort)
            async with store.open_tx(read_only=True) as session:
                next_event = await store.get_next_high_impact_calendar_time(
                    now=now, lookback_seconds=1800.0, include_released=True, tx=session
                )
        except Exception:
            return float(self._poll_seconds)
        if next_event is None:
            return 900.0
        if next_event.tzinfo is None:
            next_event = next_event.replace(tzinfo=timezone.utc)
        delta = (next_event - now).total_seconds()
        if delta <= 900.0:
            return float(self._poll_seconds)
        return min(max(delta - 60.0, float(self._poll_seconds)), 900.0)

    async def start(self):
        """Main loop — polls for released calendar events."""
        self._running = True
        logger.info(
            "[PostReleaseAnalyzer] Started — polling dynamically (base %ds), settle delay %ds, max %d reruns/day",
            self._poll_seconds,
            self._settle_seconds,
            self._max_reruns_per_day,
        )
        while self._running:
            try:
                await self._check_releases()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[PostReleaseAnalyzer] Error in check loop: {e}")
            sleep_seconds = await self._compute_next_sleep_seconds()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_seconds)
                break
            except asyncio.TimeoutError:
                logger.debug("PostReleaseAnalyzer %ss sleep elapsed.", sleep_seconds)
            except asyncio.CancelledError:
                break

    def stop(self) -> Any:
        self._running = False
        self._stop_event.set()
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        logger.info("[PostReleaseAnalyzer] Stopped")
        return _AwaitableNone()

    async def _wait_and_reanalyze(
        self,
        affected_symbols: list[str],
        surprise_context: str,
        events: list,
        remaining_wait: float,
        target_analysis_time: datetime,
    ):
        """Wait for price settlement non-blockingly, then trigger Stage 2 re-analysis."""
        if remaining_wait > 0:
            logger.info(
                f"[PostReleaseAnalyzer] Background waiting {remaining_wait:.0f}s "
                f"for price settlement (target: {target_analysis_time.strftime('%H:%M:%S UTC')})"
            )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=remaining_wait)
                return
            except asyncio.TimeoutError:
                logger.debug("PostReleaseAnalyzer remaining %ss delay elapsed.", remaining_wait)
            except asyncio.CancelledError:
                return

        # Reserve daily rerun slot atomically under lock BEFORE awaiting reanalysis
        async with self._rerun_lock:
            now_dt = clock.now()
            if now_dt.tzinfo is None:
                now_dt = now_dt.replace(tzinfo=timezone.utc)
            today_str = now_dt.strftime("%Y-%m-%d")
            if self._today_date != today_str:
                self._today_date = today_str
                self._today_reruns = 0
            if self._today_reruns >= self._max_reruns_per_day:
                logger.warning(
                    "[PostReleaseAnalyzer] Daily rerun limit (%d/%d) reached; skipping delayed reanalysis.",
                    self._today_reruns,
                    self._max_reruns_per_day,
                )
                return
            self._today_reruns += 1
        await self._run_targeted_reanalysis(affected_symbols, surprise_context, events)

    async def _check_releases(self):
        """Check for recently-released high-impact events and trigger re-analysis."""
        from monika.core.container import resolve_port
        from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

        store = resolve_port("scheduler_market_store", SchedulerMarketStorePort)
        now = clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        async with self._rerun_lock:
            today_str = now.strftime("%Y-%m-%d")
            if self._today_date != today_str:
                self._today_date = today_str
                self._today_reruns = 0

            if self._today_reruns >= self._max_reruns_per_day:
                return

        # Find high-impact events released in last 30 minutes with actual data
        window_start = now - timedelta(minutes=30)

        async with store.open_tx(read_only=True) as session:
            events = await store.list_released_high_impact_calendar(
                window_start=window_start,
                window_end=now,
                tx=session,
            )

        new_events = [e for e in events if e.id not in self._processed_events]
        if not new_events:
            return

        # Mark all as processed immediately to prevent re-triggering
        for event in new_events:
            self._processed_events.add(event.id)
        if len(self._processed_events) > 500:
            self._processed_events = set(list(self._processed_events)[-250:])

        # Determine affected symbols (efficient: only affected currencies)
        affected_currencies = set()
        for event in new_events:
            if event.currency:
                affected_currencies.add(event.currency.upper())

        affected_symbols = []
        for curr in affected_currencies:
            for sym in CURRENCY_TO_SYMBOLS.get(curr, []):
                if sym in self._universe and sym not in affected_symbols:
                    affected_symbols.append(sym)

        if not affected_symbols:
            logger.debug(
                f"[PostReleaseAnalyzer] Events found but no matching symbols for currencies: {affected_currencies}"
            )
            return

        event_names = ", ".join(str(e.event_name)[:40] for e in new_events[:3])
        logger.info(
            f"[PostReleaseAnalyzer] {len(new_events)} high-impact release(s): "
            f"{event_names} | Currencies: {affected_currencies} | "
            f"Symbols: {affected_symbols}"
        )

        # Build surprise context for LLM
        cb_diff_summary = await self._fetch_cb_redline_summary(new_events)
        surprise_context = self._build_surprise_context(new_events, cb_diff_summary=cb_diff_summary)

        # Calculate price settlement target time (15 min from event time)
        valid_times: list[datetime] = []
        for e in new_events:
            ev_time = getattr(e, "event_time", None)
            if ev_time is not None:
                if ev_time.tzinfo is None:
                    valid_times.append(ev_time.replace(tzinfo=timezone.utc))
                else:
                    valid_times.append(ev_time)
        latest_event_time = max(valid_times) if valid_times else now
        target_analysis_time = latest_event_time + timedelta(seconds=self._settle_seconds)
        remaining_wait = (target_analysis_time - now).total_seconds()

        # Execute directly if settlement already reached (or in test mode with 0s wait),
        # otherwise spawn non-blocking background task so polling loop is not frozen for 15 minutes.
        if remaining_wait <= 0:
            await self._wait_and_reanalyze(
                affected_symbols=affected_symbols,
                surprise_context=surprise_context,
                events=new_events,
                remaining_wait=0.0,
                target_analysis_time=target_analysis_time,
            )
        else:
            task = asyncio.create_task(
                self._wait_and_reanalyze(
                    affected_symbols=affected_symbols,
                    surprise_context=surprise_context,
                    events=new_events,
                    remaining_wait=remaining_wait,
                    target_analysis_time=target_analysis_time,
                )
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

    async def _fetch_cb_redline_summary(self, events: list[Any]) -> Optional[str]:
        """Fetch central bank redline statement delta if any event is a monetary decision."""
        cb_map = {"USD": "FED", "EUR": "ECB", "GBP": "BOE", "JPY": "BOJ"}
        target_banks: set[str] = set()
        for e in events:
            ev_name = str(getattr(e, "event_name", "")).lower()
            ev_curr = str(getattr(e, "currency", "")).upper()
            if any(
                kw in ev_name
                for kw in ("interest rate", "rate decision", "fomc", "monetary policy", "statement", "fed funds")
            ):
                bank = cb_map.get(ev_curr)
                if bank:
                    target_banks.add(bank)

        if not target_banks:
            from monika.core.primitives._decision_calendar import classify_calendar_events_batch_with_decision_model
            from monika.domain.ports.runtime_ports import resolve_native_decision_client

            dec_cli = resolve_native_decision_client(
                settings=getattr(self, "settings", None),
                gateway_role="news_classification",
                task_role="news_classification",
            )
            if dec_cli is not None:
                cats = await classify_calendar_events_batch_with_decision_model(events, client=dec_cli)
                for idx_ev, cat in cats.items():
                    if cat in ("CB_RATE_DECISION", "CB_COMMUNICATION"):
                        ev_curr = str(getattr(events[idx_ev], "currency", "")).upper()
                        bank = cb_map.get(ev_curr)
                        if bank:
                            target_banks.add(bank)

        if not target_banks:
            return None

        from monika.application.analysis.calculators.universal_cb_differ import UniversalCentralBankDiffer
        from monika.core.container import resolve_port
        from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

        diff_summaries: list[str] = []
        try:
            async with resolve_port("scheduler_market_store", SchedulerMarketStorePort).open_tx(
                read_only=True
            ) as session:
                session_tx: Any = session
                differ = UniversalCentralBankDiffer(session_tx)
                for bank in target_banks:
                    res = await differ.diff_cb_documents(bank=bank, doc_type="STATEMENT")
                    if res.get("status") == "success":
                        shift = res.get("monetary_tone_shift", {})
                        mods = res.get("redline_modifications", {})
                        additions = mods.get("key_additions", [])[:3]
                        deletions = mods.get("key_deletions", [])[:3]
                        block = [
                            f"• {bank} Statement Stance: {shift.get('classification')} (Delta: {shift.get('delta_score', 0.0):+.2f})",
                            f"  Summary: {shift.get('summary', '')}",
                        ]
                        if additions:
                            block.append("  Key Additions: " + " | ".join(additions))
                        if deletions:
                            block.append("  Key Deletions: " + " | ".join(deletions))
                        diff_summaries.append("\n".join(block))
        except Exception as ex:
            logger.debug(f"[PostReleaseAnalyzer] CB diff fetch non-fatal: {ex}")

        return "\n[CENTRAL BANK STATEMENT REDLINE DELTA]\n" + "\n\n".join(diff_summaries) if diff_summaries else None

    def _build_surprise_context(self, events: list, cb_diff_summary: Optional[str] = None) -> str:
        """Build rich context about the data release for LLM injection."""
        lines = [
            "\n[POST-RELEASE ANALYSIS — ECONOMIC DATA JUST RELEASED]",
            "High-impact economic data has been released. Price has had time to settle.",
            "Analyze the ACTUAL data impact on affected pairs:\n",
        ]
        for e in events:
            line = f"• {e.event_name}: Actual = {e.actual}"
            if e.forecast:
                line += f" | Forecast = {e.forecast}"
            if e.previous:
                line += f" | Previous = {e.previous}"
            # Calculate surprise direction
            try:
                from monika.application.analysis.calculators.economic_surprise import _parse_numeric

                act_val = _parse_numeric(e.actual)
                fc_val = _parse_numeric(e.forecast)
                if act_val is not None and fc_val is not None:
                    diff = act_val - fc_val
                    direction = "ABOVE" if diff > 0 else "BELOW"
                    magnitude = abs(diff)
                    line += f" → [{direction} forecast by {magnitude:.2f}]"
            except Exception as exc:
                logger.debug("PostReleaseAnalyzer forecast diff formatting skipped: %s", exc)
            lines.append(line)

        if cb_diff_summary:
            lines.append(cb_diff_summary)

        lines.extend(
            [
                "",
                "CRITICAL INSTRUCTIONS FOR POST-RELEASE ANALYSIS:",
                "1. The event has ALREADY occurred. Do NOT apply pre-event confidence penalty.",
                "2. The 15-minute price settlement window has passed. Analyze the ESTABLISHED reaction.",
                "3. Focus on: surprise magnitude, initial market reaction direction, continuation potential.",
                "4. If data clearly supports a directional move with good R:R, recommend BUY/SELL.",
                "5. Only WAIT if the reaction is ambiguous or price has already moved to exhaustion.",
            ]
        )
        return "\n".join(lines)

    async def _run_targeted_reanalysis(self, symbols: list[str], context: str, events: list):
        """Execute Stage 2 analysis for affected symbols under cycle_lock if available."""
        cycle_lock = getattr(self._cycle_scheduler, "_cycle_lock", None) if self._cycle_scheduler else None
        if cycle_lock:
            async with cycle_lock:
                await self._do_targeted_reanalysis(symbols, context, events)
        else:
            await self._do_targeted_reanalysis(symbols, context, events)

    async def _do_targeted_reanalysis(self, symbols: list[str], context: str, events: list):
        """Execute Stage 2 analysis for affected symbols only (or Tier-1 brief delta patch when Stage 2 disabled)."""
        stage2_disabled = is_classic_stage2_disabled(self.settings)
        if not self._per_asset and not stage2_disabled:
            logger.warning("[PostReleaseAnalyzer] No PerAssetStage — cannot re-analyze")
            return

        from monika.core.container import resolve_port
        from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

        _gs = resolve_port("scheduler_market_store", SchedulerMarketStorePort).open_tx

        try:
            # Per Option C: Refresh Stage 1 FundamentalBrief first ONLY if release is genuine Tier-1 (Rate decision, NFP, CPI)
            tier1_patterns = (
                "interest rate",
                "rate decision",
                "fomc",
                "federal funds",
                "ecb",
                "boe",
                "bank rate",
                "boj",
                "rba",
                "cash rate",
                "non-farm",
                "nonfarm",
                "nfp",
                "unemployment rate",
                "consumer price",
                "cpi",
                "hicp",
                "core pce",
            )
            is_tier1 = any(
                any(
                    p
                    in (getattr(e, "event_name", "") or getattr(e, "name", "") or getattr(e, "event", "") or "").lower()
                    for p in tier1_patterns
                )
                for e in (events or [])
            )
            if not is_tier1 and events:
                from monika.core.primitives._decision_calendar import classify_calendar_events_batch_with_decision_model
                from monika.domain.ports.runtime_ports import resolve_native_decision_client

                dec_cli = resolve_native_decision_client(
                    settings=self.settings,
                    gateway_role="news_classification",
                    task_role="news_classification",
                )
                if dec_cli is not None:
                    cats = await classify_calendar_events_batch_with_decision_model(events, client=dec_cli)
                    is_tier1 = any(
                        c
                        in (
                            "US_INFLATION",
                            "EU_INFLATION",
                            "JP_INFLATION",
                            "US_LABOR",
                            "CB_RATE_DECISION",
                            "ENERGY_INVENTORY",
                        )
                        for c in cats.values()
                    )
            if is_tier1 and self._fundamental:
                try:
                    logger.info(
                        "[PostReleaseAnalyzer] Tier-1 catalyst detected. Patching Stage 1 FundamentalBrief with delta revision before Stage 2..."
                    )
                    affected_ccys = list(
                        {getattr(e, "currency", "") for e in (events or []) if getattr(e, "currency", "")}
                        | {sym[:3] for sym in symbols}
                        | {sym[3:6] for sym in symbols if len(sym) >= 6}
                    )
                    async with _gs() as f_session:
                        if hasattr(self._fundamental, "patch_brief"):
                            patched = await self._fundamental.patch_brief(
                                f_session,
                                catalyst_text=context,
                                catalyst_type="economic_release",
                                affected_currencies=affected_ccys,
                            )
                            if patched:
                                logger.info("[PostReleaseAnalyzer] Stage 1 patched successfully with delta revision.")
                            else:
                                logger.info(
                                    "[PostReleaseAnalyzer] Stage 1 delta patch produced no revision, using current brief."
                                )
                        else:
                            await self._fundamental.run(f_session, forced=True)
                            logger.info("[PostReleaseAnalyzer] Stage 1 refreshed successfully.")
                except Exception as fe:
                    logger.warning(
                        f"[PostReleaseAnalyzer] Stage 1 delta patch failed, proceeding with current brief: {fe}"
                    )

            if stage2_disabled:
                logger.info(
                    "[PostReleaseAnalyzer] Classic Stage 2 disabled for active profile/engine — "
                    "skipping PerAssetStage reanalysis (Tier-1 brief delta patch preserved)."
                )
                return

            from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager

            lease_mgr = SymbolTurnLeaseManager.get_instance()
            holder_id = f"post_release_{id(events)}"
            acquired_symbols: list[str] = []
            try:
                for sym in symbols:
                    if await lease_mgr.acquire_lease(sym, holder_id=holder_id, track_mode="ai"):
                        acquired_symbols.append(sym)
                    else:
                        await lease_mgr.coalesce_event(
                            sym,
                            event_text=context[:500],
                            sender=holder_id,
                            track_mode="ai",
                        )
                        logger.info(f"[PostReleaseAnalyzer] Coalesced release event for {sym}; active AI lease held.")
                if not acquired_symbols:
                    logger.info("[PostReleaseAnalyzer] All affected symbols currently leased; skipping duplicate run.")
                    return

                pa_results = await self._per_asset.run_all(
                    session_factory=_gs,
                    symbols=acquired_symbols,  # Only leased symbols
                    is_secondary=True,
                    use_session_trigger_client=True,
                    extra_context=context,
                    skip_cooldown=True,
                )
            finally:
                for sym in acquired_symbols:
                    await lease_mgr.release_lease(sym, holder_id=holder_id, track_mode="ai")

            actionable = [
                (sym, r)
                for sym, r in pa_results.items()
                if r.get("decision") in ("buy", "sell") and r.get("analysis_id")
            ]

            # Execute actionable trades safely via ReactiveStateGraph or auto_execute check
            if actionable:
                auto_execute = self.settings.get("trading", {}).get("auto_execute", False)
                if not auto_execute:
                    logger.info(
                        f"[PostReleaseAnalyzer] Found {len(actionable)} actionable trade(s) from post-release reanalysis, "
                        f"but auto_execute is disabled. Orders not placed."
                    )
                else:
                    # Route through LangGraph ReactiveStateGraph (CRITICAL-01 architecture mandate)
                    try:
                        from monika.application.graph.reactive_graph import get_reactive_graph

                        reactive_graph = get_reactive_graph()
                        scheduler_ctx = getattr(self, "_cycle_scheduler", None) or self
                        reactive_state = {
                            "symbols": symbols,
                            "actionable_trades": actionable,
                            "event_type": "post_release_news",
                            "extra_context": f"Post-release analysis for {len(events)} economic events",
                            "event_data": {"source": "post_release_analyzer", "symbols": symbols},
                            "market_regime": "normal",
                            "summary": {},
                            "errors": [],
                            "should_pause": False,
                        }
                        config = {"configurable": {"scheduler": scheduler_ctx}}
                        logger.info(
                            "[PostReleaseAnalyzer] Routing actionable trades through LangGraph ReactiveStateGraph..."
                        )
                        await asyncio.wait_for(reactive_graph.ainvoke(reactive_state, config=config), timeout=180.0)
                    except Exception as g_err:
                        g_detail = f"{type(g_err).__name__}: {g_err}" if str(g_err) else type(g_err).__name__
                        logger.error(
                            f"[PostReleaseAnalyzer] LangGraph reactive execution failed (fail-closed, no bypass): {g_detail}",
                            exc_info=True,
                        )

            # Log activity
            ev_names = ", ".join(str(e.event_name)[:30] for e in events[:3])
            logger.info(
                f"[PostReleaseAnalyzer] Complete. Events: {ev_names} | "
                f"Analyzed: {len(pa_results)} symbols | "
                f"Actionable: {len(actionable)} | "
                f"Today reruns: {self._today_reruns}/{self._max_reruns_per_day}"
            )

            # Notify via Telegram if actionable
            if actionable:
                try:
                    from monika.core.container import resolve_port
                    from monika.domain.ports.notification_port import NotificationPort

                    notifier: Any = resolve_port("notification_port", NotificationPort).notifier
                    trade_summary = ", ".join(f"{s}: {r['decision'].upper()}" for s, r in actionable)
                    await asyncio.wait_for(
                        notifier.send(
                            f"[LAPORAN] <b>Post-Release Trade Opportunity</b>\nEvents: {ev_names}\nTrades: {trade_summary}"
                        ),
                        timeout=10.0,
                    )
                except Exception as exc:
                    logger.debug("PostReleaseAnalyzer post-release notification skipped: %s", exc)

        except Exception as e:
            logger.error(f"[PostReleaseAnalyzer] Re-analysis failed: {e}")

    def is_event_handled(self, event_id: int) -> bool:
        """Check if an event was already processed (for NewsWatcher dedup)."""
        return event_id in self._processed_events
