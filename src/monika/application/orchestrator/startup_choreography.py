"""Staged boot choreography and graceful browser shutdown helpers for TradingAgent."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.StartupChoreography")

DEFAULT_RECOVERY_BARRIER_TIMEOUT_SECONDS = 30.0

STAGED_BOOT_DELAYS_SECONDS: dict[str, float] = {
    "market_data_scheduler": 5.0,
    "scraper_loop": 20.0,
    "active_calendar_poller": 35.0,
    "digest_slice_scheduler": 50.0,
}


def _active_stop_events(stop_events: tuple[Optional[Any], ...]) -> tuple[Any, ...]:
    return tuple(ev for ev in stop_events if ev is not None)


def _any_stop_set(stop_events: tuple[Any, ...]) -> bool:
    return any(bool(ev.is_set()) for ev in stop_events)


async def wait_cancellable_event(
    event: asyncio.Event,
    *,
    timeout: float,
    stop_events: tuple[Optional[Any], ...] = (),
) -> bool:
    """Wait for `event` up to `timeout` seconds unless any stop event fires.

    Returns True when startup may proceed (event fired or timed out) and False
    if any shutdown/stop event became set.
    """
    stops = _active_stop_events(stop_events)
    if _any_stop_set(stops):
        return False
    if event.is_set() or timeout <= 0:
        return True
    if not stops:
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return True
        return True

    ev_task = asyncio.create_task(event.wait())
    stop_tasks = [asyncio.create_task(ev.wait()) for ev in stops]
    all_tasks: list[asyncio.Task[Any]] = [ev_task, *stop_tasks]
    try:
        _, pending = await asyncio.wait(
            all_tasks,
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        for task in all_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)
    return not _any_stop_set(stops)


async def wait_cancellable_sleep(
    delay_seconds: float,
    *,
    stop_events: tuple[Optional[Any], ...] = (),
) -> bool:
    """Sleep `delay_seconds` while aborting immediately when a stop event sets."""
    stops = _active_stop_events(stop_events)
    if _any_stop_set(stops):
        return False
    if delay_seconds <= 0:
        return True
    if not stops:
        await asyncio.sleep(delay_seconds)
        return True
    if len(stops) == 1:
        try:
            await asyncio.wait_for(stops[0].wait(), timeout=delay_seconds)
            return False
        except asyncio.TimeoutError:
            return True

    stop_tasks = [asyncio.create_task(ev.wait()) for ev in stops]
    try:
        await asyncio.wait(
            stop_tasks,
            timeout=delay_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        for task in stop_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*stop_tasks, return_exceptions=True)
    return not _any_stop_set(stops)


async def await_staged_boot_gate(
    *,
    name: str,
    recovery_event: Optional[asyncio.Event] = None,
    recovery_timeout_seconds: float = DEFAULT_RECOVERY_BARRIER_TIMEOUT_SECONDS,
    startup_delay_seconds: float = 0.0,
    stop_events: tuple[Optional[Any], ...] = (),
) -> bool:
    """Wait for `_recovery_complete` (capped) then a staggered startup delay."""
    stops = _active_stop_events(stop_events)
    if _any_stop_set(stops):
        return False

    if recovery_event is not None and not recovery_event.is_set():
        logger.debug("[StartupChoreography] %s waiting on recovery barrier (cap=%.1fs)", name, recovery_timeout_seconds)
        if not await wait_cancellable_event(
            recovery_event,
            timeout=recovery_timeout_seconds,
            stop_events=stops,
        ):
            return False
        if not recovery_event.is_set():
            logger.warning(
                "[StartupChoreography] %s recovery barrier timed out after %.1fs; proceeding with stagger",
                name,
                recovery_timeout_seconds,
            )

    if startup_delay_seconds > 0:
        logger.debug("[StartupChoreography] %s waiting stagger delay (%.1fs)", name, startup_delay_seconds)
        if not await wait_cancellable_sleep(startup_delay_seconds, stop_events=stops):
            return False

    return not _any_stop_set(stops)


def make_staged_boot_runner(
    name: str,
    runner: Callable[[], Awaitable[Any]],
    *,
    recovery_event: Optional[asyncio.Event] = None,
    recovery_timeout_seconds: float = DEFAULT_RECOVERY_BARRIER_TIMEOUT_SECONDS,
    startup_delay_seconds: float = 0.0,
    stop_events: tuple[Optional[Any], ...] = (),
) -> Callable[[], Awaitable[Any]]:
    """Wrap a Tier-2 background scheduler runner in the staged boot barrier."""

    async def _staged_runner() -> Any:
        should_start = await await_staged_boot_gate(
            name=name,
            recovery_event=recovery_event,
            recovery_timeout_seconds=recovery_timeout_seconds,
            startup_delay_seconds=startup_delay_seconds,
            stop_events=stop_events,
        )
        if not should_start:
            return None
        return await runner()

    return _staged_runner


async def generate_startup_run_manifest(orchestrator: Any) -> None:
    """Generate the content-addressed RunManifest off the event loop during orchestrator startup."""
    try:
        from monika.application.analysis import strategies as _registered_strategies
        from monika.application.governance.run_manifest import RunManifestGenerator

        _ = _registered_strategies
        manifest = await asyncio.to_thread(RunManifestGenerator.generate, settings=orchestrator.settings)
        orchestrator.run_manifest = manifest
        logger.info(
            f"[Governance] Generated RunManifest fingerprint: {manifest.manifest_id[:16]} "
            f"(git: {manifest.git_commit_hash or 'unknown'}, "
            f"strategies: {len(manifest.registered_strategies)}, "
            f"skills: {len(manifest.active_skills)})"
        )
    except Exception as e:
        logger.warning(f"[Governance] Failed to generate RunManifest at startup: {e}")


async def close_browser_runtime_on_shutdown() -> None:
    """Gracefully shut down any dormant or active Playwright browser runtime."""
    try:
        from monika.core.container import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)
        await runtime_ops.aclose_browser_runtime()
        logger.info("  [OK] Browser runtime closed cleanly")
    except Exception as browser_err:
        logger.warning(f"  [WARN] Browser runtime close error: {browser_err}")


__all__ = [
    "DEFAULT_RECOVERY_BARRIER_TIMEOUT_SECONDS",
    "STAGED_BOOT_DELAYS_SECONDS",
    "await_staged_boot_gate",
    "close_browser_runtime_on_shutdown",
    "generate_startup_run_manifest",
    "make_staged_boot_runner",
    "wait_cancellable_event",
    "wait_cancellable_sleep",
]
