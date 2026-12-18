"""
File: src/monika/application/agent/monitors/scraper_loop.py
Scraper background loop and news digest classification.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Any

logger = logging.getLogger("TradingAgent.ScraperLoop")

_NEWS_RESULT_KEYS = ("rss", "telegram_osint", "tradingview", "kitco", "twitter")


async def run_scraper_loop(agent: Any) -> None:
    """Scraper background loop (interval: 1h, Stage 2 every 2h)."""
    logger.info("Scraper background loop started (interval: 1h, Stage 2 every 2h)")
    from monika.core.container import resolve_port
    from monika.application.scheduler.scraper_runner import ScraperRunner
    from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
    from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

    min_interval_minutes = agent.settings.get("scraping", {}).get("min_interval_minutes", 45)
    cycle_count = 0
    runner: Any = None
    first_pass_done = False

    while not agent.shutdown_event.is_set():
        try:
            runtime_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
            runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)
            is_weekend = datetime.now(timezone.utc).weekday() >= 5
            eff_min_interval = 240 if is_weekend else min_interval_minutes
            skip_scrape = False
            last_run_val = await runtime_store.get_system_config_value("last_scraper_run_at")
            if last_run_val:
                try:
                    last_run = datetime.fromisoformat(last_run_val)
                    if last_run.tzinfo is None:
                        last_run = last_run.replace(tzinfo=timezone.utc)
                    minutes_since = (datetime.now(timezone.utc) - last_run).total_seconds() / 60
                    if minutes_since < eff_min_interval:
                        skip_scrape = True
                        logger.info(
                            f"Scraper loop: scrape terakhir {minutes_since:.0f}menit lalu "
                            f"(< {eff_min_interval}menit{' [weekend]' if is_weekend else ''}) — skip scraping pass ini."
                        )
                except Exception as exc:
                    logger.debug("Scraper cooldown timestamp read skipped: %s", exc)

            scrape_results: dict[str, Any] = {}
            if not skip_scrape:
                scrape_timed_out = False
                run_all_timeout = max(
                    60.0,
                    float(agent.settings.get("scraping", {}).get("run_all_timeout_seconds", 540.0)),
                )
                if runner is None or not hasattr(runner, "reset"):
                    runner = ScraperRunner(agent.settings)
                else:
                    runner.reset(agent.settings)
                agent._active_scraper_runner = runner
                try:
                    raw_results = await asyncio.wait_for(runner.run_all(), timeout=run_all_timeout)
                    if isinstance(raw_results, dict):
                        scrape_results = raw_results
                except TimeoutError:
                    scrape_timed_out = True
                    logger.error(f"[ScraperLoop] ScraperRunner.run_all() timed out after {run_all_timeout:.0f}s")
                finally:
                    runner.stop()
                    agent._active_scraper_runner = None
                    try:
                        runtime_ops.prune_browser_profile_caches()
                    except Exception as reap_err:
                        logger.debug(f"ProfileReaper note: {reap_err}")

                if not scrape_timed_out:
                    now_iso = datetime.now(timezone.utc).isoformat()
                    await runtime_store.upsert_system_config(
                        key="last_scraper_run_at",
                        value=now_iso,
                        commit_label="scraper_last_run_at",
                    )

            saved_news = 0
            if isinstance(scrape_results.get("saved"), int):
                saved_news += int(scrape_results["saved"])
            for key in _NEWS_RESULT_KEYS:
                entry = scrape_results.get(key)
                if isinstance(entry, dict) and isinstance(entry.get("saved"), int):
                    saved_news += int(entry["saved"])

            should_wake_digest = saved_news > 0
            if not should_wake_digest:
                now_dt = datetime.now(timezone.utc)
                since_dt = now_dt - timedelta(hours=2)
                async with runtime_store.open_tx(read_only=True) as raw_session:
                    should_wake_digest = await runtime_store.has_unscored_news_items(
                        since=since_dt,
                        until=now_dt,
                        tx=raw_session,
                    )

            if should_wake_digest:
                from monika.application.analysis.prefetch.news_digest import NewsDigestProcessor

                processor = NewsDigestProcessor(agent.settings)
                async with runtime_store.open_tx() as raw_session:
                    session: Any = raw_session
                    await processor.classify_unscored_news(session, hours_back=2)
                cycle_count += 1
                if cycle_count % 2 == 0:
                    logger.info(f"Running Stage 2 News Digest (cycle {cycle_count})")
                    async with runtime_store.open_tx() as digest_session:
                        await processor.create_news_digest(digest_session, hours_back=12)
        except Exception as e:
            logger.error(f"Scraper loop error (non-fatal): {e}")
        finally:
            if not first_pass_done:
                first_pass_done = True
                scrape_evt = getattr(agent, "_initial_scrape_complete", None)
                if scrape_evt is not None and hasattr(scrape_evt, "set"):
                    scrape_evt.set()

        try:
            await asyncio.wait_for(agent.shutdown_event.wait(), timeout=3600)
        except asyncio.TimeoutError:
            logger.debug("Scraper loop 3600s sleep interval elapsed.")
