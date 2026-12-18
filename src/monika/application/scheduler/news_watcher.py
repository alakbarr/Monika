# ==============================================================================
# File: scheduler/news_watcher.py
# ==============================================================================

"""
News Watcher: Filter breaking news berbasis kata kunci (minim biaya API).

Fungsi:
1. Memantau berita masuk setiap N menit.
2. Filter awal dengan regex (gratis) sebelum opsi klasifikasi LLM.
3. Memicu re-analisis (Stage 1 & 2) secara selektif jika ada berita berdampak tinggi (High Impact).
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, Optional

from monika.application.scheduler import _news_responder, _news_state_filter
from monika.domain.market.news_impact_keywords import HIGH_IMPACT_KEYWORDS, SHOCK_KEYWORDS
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

logger = logging.getLogger("TradingAgent.NewsWatcher")


def _market_store() -> SchedulerMarketStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_market_store", SchedulerMarketStorePort)


def get_session(*, read_only: bool = False, deferred: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerMarketStorePort."""
    if deferred:
        return _market_store().open_deferred_tx()
    return _market_store().open_tx(read_only=read_only)


# Kata kunci Medium-Impact — dipantau tapi tidak memicu re-analisis instan
MEDIUM_IMPACT_KEYWORDS = [
    "inflation",
    "cpi",
    "pce",
    "jobs report",
    "trade deficit",
    "gdp",
    "retail sales",
    "pmi",
    "ism",
    "housing",
    "fed minutes",
    "fomc minutes",
    "fed speak",
    "hawkish",
    "dovish",
    "yield curve",
    "treasury",
    "bond selloff",
    "risk appetite",
    "geopolitical tension",
    "oil price",
    "gold price",
    "ecb",
    "bank of england",
    "reserve bank",
    "central bank",
]

# Kata kunci Tier-1 systemic macro shock — berdampak luas ke seluruh kelas aset
TIER1_MACRO_KEYWORDS = [
    "federal reserve",
    "fomc",
    "fed rate",
    "powell",
    "non-farm",
    "nonfarm payroll",
    "nfp",
    "cpi",
    "inflation shock",
    "emergency rate",
]

# Pemetaan tag mata uang untuk targeted re-analysis aset
CURRENCY_TO_SYMBOLS: dict[str, list[str]] = {
    "USD": ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"],
    "EUR": ["EURUSD"],
    "GBP": ["GBPUSD"],
    "JPY": ["USDJPY"],
    "AUD": ["AUDUSD"],
    "XAU": ["XAUUSD"],
    "GOLD": ["XAUUSD"],
    "OIL": ["XTIUSD", "XBRUSD"],
    "XTI": ["XTIUSD", "XBRUSD"],
    "XBR": ["XBRUSD", "XTIUSD"],
    "BTC": ["BTCUSD"],
    "CRYPTO": ["BTCUSD"],
}


class NewsWatcher:
    """
    Pemantau `news_items` untuk mendeteksi breaking news dan memicu re-analisis.

    Penggunaan:
        watcher = NewsWatcher(settings, cycle_scheduler)
        await watcher.start()
    """

    def __init__(
        self,
        settings: dict,
        cycle_scheduler=None,
        fundamental_stage=None,
        per_asset_stage=None,
        position_guardian=None,
        execution_service=None,
    ):
        """
        Args:
            settings:           Full settings dict.
            cycle_scheduler:    CycleScheduler — for full cycle re-runs.
            fundamental_stage:  FundamentalStage — for Stage 1 only re-runs.
            per_asset_stage:    PerAssetStage — for targeted per-symbol re-runs.
            position_guardian:  PositionGuardian — for protective emergency actions.
            execution_service:  ExecutionService — for executing trade proposals.
        """
        self.settings = settings
        sched_cfg = settings.get("trading", {}).get("schedule", {})
        self.check_interval_minutes: float = sched_cfg.get("news_check_minutes", 5)

        self._cycle_scheduler = cycle_scheduler
        self._fundamental_stage = fundamental_stage
        self._per_asset_stage = per_asset_stage
        self._position_guardian = position_guardian
        self._execution_service = execution_service
        self._post_release_analyzer: Optional[Any] = None
        self._activity_log: Optional[Any] = None

        self._last_seen_at: Optional[datetime] = None
        self._running = False
        self._stop_event = asyncio.Event()

        self._classify_tick_counter: int = 0
        self._classify_every_n_ticks: int = 3
        self._classify_min_items: int = 3

        self._forced_reruns_today: int = 0
        self._forced_rerun_day: Optional[str] = None
        self._max_forced_reruns: int = int(
            settings.get("trading", {}).get("schedule", {}).get("max_news_reruns_per_day", 3)
        )
        self._background_tasks: set[asyncio.Task] = set()
        self._run_lock = asyncio.Lock()
        self._targeted_reruns_today: int = 0
        self._targeted_rerun_day: Optional[str] = None
        self._max_targeted_reruns: int = int(
            settings.get("news_classification_control", {}).get("max_targeted_reruns_per_day", 10)
        )

        high_pattern = r"\b(?:" + "|".join(re.escape(k) for k in HIGH_IMPACT_KEYWORDS) + r")\b"
        medium_pattern = r"\b(?:" + "|".join(re.escape(k) for k in MEDIUM_IMPACT_KEYWORDS) + r")\b"
        shock_pattern = r"\b(?:" + "|".join(re.escape(k) for k in SHOCK_KEYWORDS) + r")\b"
        self._high_re = re.compile(high_pattern, re.IGNORECASE)
        self._medium_re = re.compile(medium_pattern, re.IGNORECASE)
        self._shock_re = re.compile(shock_pattern, re.IGNORECASE)

        self._last_reanalysis: dict[str, datetime] = {}
        self._min_reanalysis_interval_minutes: int = 45

        from monika.core.paths import get_data_dir

        self._state_file: str = (
            settings.get("trading", {})
            .get("schedule", {})
            .get("news_watcher_state_file", str(get_data_dir() / "news_watcher_state.json"))
        )
        self._load_persistent_state()

    def _track_task(self, coro: Any) -> asyncio.Task[Any]:
        """Track background task strongly to prevent garbage collection."""
        t = asyncio.create_task(coro)
        self._background_tasks.add(t)
        t.add_done_callback(self._background_tasks.discard)
        return t

    def _check_day_rollover(self) -> bool:
        return _news_state_filter.check_day_rollover(self)

    def _load_persistent_state(self) -> None:
        _news_state_filter.load_persistent_state(self)

    def _save_persistent_state(self) -> None:
        _news_state_filter.save_persistent_state(self)

    async def _save_persistent_state_async(self) -> None:
        await asyncio.to_thread(self._save_persistent_state)

    async def run_once(self) -> dict:
        """
        Mengecek berita terbaru, klasifikasi dampaknya, dan memicu re-analisis bila High Impact.

        Returns:
            Dict status pengecekan (jumlah berita, status trigger).
        """
        if self._run_lock.locked():
            logger.debug("NewsWatcher: run_once already in progress, skipping concurrent pass")
            return {
                "new_items": 0,
                "high_impact_found": 0,
                "medium_impact_found": 0,
                "reanalysis_triggered": False,
                "affected_symbols": [],
                "status": "skipped",
                "reason": "already_running",
            }
        async with self._run_lock:
            return await self._run_once_internal()

    async def _run_once_internal(self) -> dict:
        self._check_day_rollover()
        if self._position_guardian:
            try:
                await self._position_guardian.check_and_protect()
            except Exception as e:
                logger.error(f"PositionGuardian error: {e}")

        async with get_session(read_only=True) as session:
            new_items = await self._fetch_new_news(session)

        if not new_items:
            logger.debug("NewsWatcher: no new items since last check")
            return {
                "new_items": 0,
                "high_impact_found": 0,
                "medium_impact_found": 0,
                "reanalysis_triggered": False,
                "affected_symbols": [],
            }

        logger.info(f"NewsWatcher: {len(new_items)} new news items")

        high_items = []
        medium_items = []

        try:
            from monika.application.analysis.prefetch.news_digest import NewsDigestProcessor

            shock_checks = await asyncio.gather(*[self._is_shock_only_strict(n) for n in new_items])
            force_classify = any(shock_checks)

            has_unclassified = any(getattr(n, "impact", None) is None for n in new_items)
            if force_classify or (
                has_unclassified
                or (self._classify_tick_counter % self._classify_every_n_ticks == 0 and len(new_items) >= 1)
            ):
                from monika.application.analysis.prefetch.news_digest.classification import (
                    get_news_classification_lock,
                )

                cls_lock = get_news_classification_lock()
                if cls_lock.locked() and not force_classify:
                    logger.debug(
                        "[NewsWatcher] News classification already in progress in another worker; skipping duplicate pass."
                    )
                else:
                    nc_cfg = self.settings.get("news_classification", {}) or {}
                    max_pass_secs = float(nc_cfg.get("max_pass_seconds", 120.0))
                    classify_timeout = max(
                        float(nc_cfg.get("watcher_timeout_seconds", 150.0)),
                        max_pass_secs + 30.0,
                    )
                    processor = getattr(self, "_news_processor", None) or NewsDigestProcessor(self.settings)
                    self._news_processor = processor
                    async with get_session(deferred=True) as session:
                        budget_paused = False
                        try:
                            budget_paused = await _market_store().is_ai_budget_paused(
                                settings=self.settings,
                                tx=session,
                            )
                        except Exception as budget_err:
                            logger.error(
                                f"[NewsWatcher] CostTracker check failed (failing closed, skipping LLM): {budget_err}"
                            )
                            budget_paused = True

                        if budget_paused:
                            logger.info("[NewsWatcher] Paid AI budget paused; skipping LLM news classification.")
                        else:
                            try:
                                async with asyncio.timeout(classify_timeout):
                                    await processor.classify_unscored_news(session, hours_back=1)
                            except asyncio.TimeoutError:
                                logger.warning(
                                    f"[NewsWatcher] News classification timed out after {classify_timeout:.0f}s"
                                )

            async with get_session(read_only=True) as session:
                item_ids = [int(n.id) for n in new_items if getattr(n, "id", None)]
                urls = [str(n.url) for n in new_items if getattr(n, "url", None)]
                classified: list[Any] = await _market_store().fetch_news_by_ids_or_urls(
                    item_ids=item_ids,
                    urls=urls,
                    tx=session,
                )

                breaking_items = [n for n in classified if n.impact == "BREAKING"]
                high_items = [n for n in classified if n.impact == "HIGH"]
                medium_items = [n for n in classified if n.impact == "MEDIUM"]

        except Exception as e:
            logger.error(
                f"LLM classification pipeline failed — applying conservative SHOCK-only fallback (no full validation layer available): {e}"
            )
            try:
                from monika.core.container import resolve_port

                notif = resolve_port("notification_port", NotificationPort)
                self._track_task(
                    notif.send_warning(
                        "News classification pipeline error. Applying conservative shock-keyword fallback "
                        f"(without standard multi-layer validation) until pipeline recovers.\n{str(e)[:150]}"
                    )
                )
            except Exception as notify_exc:
                logger.debug("NewsWatcher LLM degradation alert delivery skipped: %s", notify_exc)
            breaking_items = [
                n for n in new_items if getattr(n, "impact", None) == "BREAKING" or await self._is_shock_only_strict(n)
            ]
            high_items = [
                n
                for n in new_items
                if n not in breaking_items and (getattr(n, "impact", None) == "HIGH" or self._is_high_impact(n))
            ]
            medium_items = [
                n for n in new_items if n not in breaking_items and n not in high_items and self._is_medium_impact(n)
            ]
            fallback_mode = True
        else:
            fallback_mode = False

        self._classify_tick_counter += 1

        result = {
            "new_items": len(new_items),
            "breaking_items_found": len(breaking_items),
            "high_impact_found": len(breaking_items) + len(high_items),
            "medium_impact_found": len(medium_items),
            "reanalysis_triggered": False,
            "affected_symbols": [],
        }

        actionable_breaking_items = []
        for n in breaking_items:
            sentiments_str = n.sentiment or ""
            if "NARRATIVE_EXHAUSTION" in sentiments_str and "FRESH_CATALYST" not in sentiments_str:
                logger.info(
                    f"NewsWatcher: Suppressing emergency rerun for '{n.title[:60]}' (tagged NARRATIVE_EXHAUSTION)."
                )
            else:
                actionable_breaking_items.append(n)

        if actionable_breaking_items:
            try:
                from monika.application.analysis.prefetch.news_digest.macro_context import (
                    invalidate_global_macro_context_cache,
                )

                invalidate_global_macro_context_cache()
                if getattr(self, "_news_processor", None) is not None:
                    self._news_processor.invalidate_macro_context_cache()
                from monika.application.analysis.prefetch.macro_preprocessor import clear_cache as clear_macro_cache

                clear_macro_cache()
            except Exception as exc:
                logger.debug("NewsWatcher macro cache clear skipped: %s", exc)

            logger.info(
                f"BREAKING NEWS DETECTED ({len(actionable_breaking_items)} items): "
                + " | ".join(n.title[:60] for n in actionable_breaking_items[:3])
            )
            affected = self._get_affected_symbols(actionable_breaking_items)
            result["affected_symbols"] = affected
            result["reanalysis_triggered"] = True

            try:
                from monika.core.container import resolve_port

                top_items_text = "\n".join(
                    [f"• [{n.impact}] {n.title} ({n.source or 'News'})" for n in actionable_breaking_items[:3]]
                )
                symbols_text = f"Affected symbols: {', '.join(affected)}" if affected else "Scope: Multi-asset / Macro"
                notif_msg = (
                    "<b>▲ BREAKING NEWS DETECTED</b>\n"
                    f"{top_items_text}\n"
                    f"{symbols_text}\n"
                    "Automatic risk evaluation and re-analysis triggered."
                )
                self._track_task(resolve_port("notification_port", NotificationPort).send_warning(notif_msg))
            except Exception as notif_err:
                logger.debug(f"Failed to send breaking news notification: {notif_err}")

            async with get_session() as session:
                await self._log(
                    session,
                    f"Breaking news detected: {len(actionable_breaking_items)} breaking items — "
                    f"affected: {affected} | top: {actionable_breaking_items[0].title[:80]}",
                    category="analysis",
                )
                try:
                    await _market_store().emit_trading_event(
                        event_type="trigger.news_shock",
                        payload={
                            "affected_symbols": affected,
                            "items_count": len(actionable_breaking_items),
                            "top_title": actionable_breaking_items[0].title[:100] if actionable_breaking_items else "",
                        },
                        correlation_id=f"news_{int(datetime.now(timezone.utc).timestamp())}",
                        actor="news_watcher",
                        tx=session,
                    )
                except Exception as exc:
                    logger.debug("NewsWatcher audit record persistence skipped: %s", exc)

            t = asyncio.create_task(
                self._trigger_reanalysis(actionable_breaking_items, affected, fallback_mode=fallback_mode)
            )
            self._background_tasks.add(t)
            t.add_done_callback(self._background_tasks.discard)

        elif high_items:
            logger.info(
                f"[NewsWatcher] High-impact news recorded ({len(high_items)} items, no emergency rerun): "
                + high_items[0].title[:70]
            )
            async with get_session() as session:
                await self._log(
                    session,
                    f"High-impact news (informative): {len(high_items)} items — top: {high_items[0].title[:80]}",
                    category="analysis",
                )

        elif medium_items:
            logger.info(f"Medium-impact news: {len(medium_items)} items — " + medium_items[0].title[:60])
            async with get_session() as session:
                await self._log(
                    session,
                    f"Medium-impact news: {len(medium_items)} items — {medium_items[0].title[:80]}",
                )

        if actionable_breaking_items or high_items:
            from monika.application.services.agent_room_service import AgentRoomService

            await AgentRoomService.emit_domain_report_safe(
                group_id="news",
                agent_role="news_digest",
                title="News Impact Dispatch",
                summary=f"breaking={len(actionable_breaking_items)} high={len(high_items)} affected={result['affected_symbols']}",
                status="completed",
            )

        self._last_seen_at = max(n.fetched_at for n in new_items if n.fetched_at is not None)

        self._save_persistent_state()

        return result

    async def start(self) -> None:
        """Memulai loop pemantauan (continuous)."""
        self._running = True
        logger.info(f"NewsWatcher starting (interval: {self.check_interval_minutes}m)")

        if self._last_seen_at is None:
            self._last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=self.check_interval_minutes)

        while self._running:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"NewsWatcher error: {e}")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.check_interval_minutes * 60)
                break
            except asyncio.TimeoutError:
                logger.debug("NewsWatcher %sm sleep interval elapsed.", self.check_interval_minutes)
            except asyncio.CancelledError:
                break

    watch_once = run_once

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        logger.info("NewsWatcher stop requested.")

    async def _fetch_new_news(self, session: Any) -> list[Any]:
        return await _news_state_filter.fetch_new_news(self, session)

    def _text_for_classification(self, news: Any) -> str:
        return _news_state_filter.text_for_classification(news)

    def _is_high_impact(self, news: Any) -> bool:
        return _news_state_filter.is_high_impact(self, news)

    def _is_shock_only(self, news: Any) -> bool:
        return _news_state_filter.is_shock_only(self, news)

    async def _matches_recent_calendar_window(self, news: Any) -> bool:
        return await _news_state_filter.matches_recent_calendar_window(news)

    async def _is_shock_only_strict(self, news: Any) -> bool:
        return await _news_state_filter.is_shock_only_strict(self, news)

    def _is_medium_impact(self, news: Any) -> bool:
        return _news_state_filter.is_medium_impact(self, news)

    def _get_affected_symbols(self, items: list[Any]) -> list[str]:
        return _news_state_filter.get_affected_symbols(self, items)

    async def _trigger_reanalysis(
        self, high_items: list[Any], affected_symbols: list[str], fallback_mode: bool = False
    ) -> None:
        await _news_responder.trigger_reanalysis(self, high_items, affected_symbols, fallback_mode=fallback_mode)

    async def _run_targeted_reanalysis_and_route(self, symbols: list[str], context: str) -> None:
        await _news_responder.run_targeted_reanalysis_and_route(self, symbols, context)

    async def _tighten_sl_on_breaking_news(self, affected_symbols: list[str]) -> None:
        await _news_responder.tighten_sl_on_breaking_news(self, affected_symbols)

    async def evaluate_realtime_news_shock(self, news_item: Any, open_positions: Optional[list] = None) -> dict:
        return await _news_responder.evaluate_realtime_news_shock(self, news_item, open_positions=open_positions)

    async def _log(self, session: Any, description: str, category: str = "analysis") -> None:
        try:
            await _market_store().log_activity(
                category=category,
                description=description,
                actor="news_watcher",
                tx=session,
                commit=True,
            )
        except Exception as e:
            logger.debug(f"Log write failed (non-fatal): {e}")
