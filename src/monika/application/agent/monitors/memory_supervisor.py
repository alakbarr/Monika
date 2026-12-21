# ==============================================================================
# Package: monika.application.agent.monitors
# File: memory_supervisor.py
# Description: 24/7 Process RSS Memory Supervisor & Progressive Compactor
# ==============================================================================

from __future__ import annotations

import asyncio
import gc
import logging
import sys
import time
from typing import Any, Optional

import psutil

from monika.core.primitives.event_bus import get_event_bus
from monika.core.primitives.memory_guard import get_host_memory_snapshot

logger = logging.getLogger("TradingAgent.MemorySupervisor")

# Thresholds in Megabytes (adapted for PyTorch + TimesFM 3.0 Foundation Model footprint ~2.0-2.1 GB baseline)
DEFAULT_WARN_MB: float = 2400.0
DEFAULT_COMPACT_MB: float = 2800.0
DEFAULT_HARD_LIMIT_MB: float = 3400.0
DEFAULT_COOLDOWN_SECONDS: float = 300.0
DEFAULT_SYSTEM_LOW_RAM_MB: float = 512.0
DEFAULT_SYSTEM_CRITICAL_RAM_MB: float = 128.0
DEFAULT_SYSTEM_LOW_COMMIT_MB: float = 1024.0
DEFAULT_SYSTEM_WARN_COMMIT_PCT: float = 85.0


class MemorySupervisor:
    """
    24/7 Process Health & RSS Memory Supervisor.
    Monitors process memory footprint, prevents OOM risks, and executes
    progressive compaction (progressive multi-generational GC and EventBus task purge).
    OS-level working set paging (EmptyWorkingSet) is deliberately omitted to prevent
    hard page faults and execution jitter on Windows.
    """

    def __init__(
        self,
        interval_seconds: float = 30.0,
        warn_mb: float = DEFAULT_WARN_MB,
        compact_mb: float = DEFAULT_COMPACT_MB,
        hard_limit_mb: float = DEFAULT_HARD_LIMIT_MB,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        system_low_ram_mb: float = DEFAULT_SYSTEM_LOW_RAM_MB,
        system_critical_ram_mb: float = DEFAULT_SYSTEM_CRITICAL_RAM_MB,
        system_low_commit_mb: float = DEFAULT_SYSTEM_LOW_COMMIT_MB,
        system_warn_commit_pct: float = DEFAULT_SYSTEM_WARN_COMMIT_PCT,
    ):
        self.interval_seconds = interval_seconds
        self.warn_mb = warn_mb
        self.compact_mb = compact_mb
        self.hard_limit_mb = hard_limit_mb
        self.cooldown_seconds = cooldown_seconds
        self.system_low_ram_mb = system_low_ram_mb
        self.system_critical_ram_mb = system_critical_ram_mb
        self.system_low_commit_mb = system_low_commit_mb
        self.system_warn_commit_pct = system_warn_commit_pct
        self._running: bool = False
        self._task: Optional[asyncio.Task] = None
        self._process = psutil.Process()
        self._cycle_count: int = 0
        self._last_critical_log_time: float = 0.0
        self._last_critical_rss: float = 0.0
        self._last_warn_log_time: float = 0.0
        self._last_compact_log_time: float = 0.0
        self._last_low_ram_log_time: float = 0.0
        self._last_commit_warn_log_time: float = 0.0

    def get_rss_mb(self) -> float:
        """Get current process Resident Set Size (RSS) in Megabytes."""
        try:
            return float(self._process.memory_info().rss) / (1024.0 * 1024.0)
        except Exception:
            return 0.0

    def get_system_available_ram_mb(self) -> float:
        """Get host-wide available RAM in Megabytes (returns +inf if unavailable)."""
        try:
            return float(psutil.virtual_memory().available) / (1024.0 * 1024.0)
        except Exception:
            return float("inf")

    def get_system_commit_status(self) -> tuple[float, float]:
        """Get host OS `(commit_free_mb, commit_percent)` via core memory guard."""
        snap = get_host_memory_snapshot()
        return snap.commit_free_mb, snap.commit_percent

    @staticmethod
    def get_process_commit_breakdown(limit: int = 3) -> str:
        """Summarize top host processes by RSS/VMS commit footprint for leak triage."""
        entries: list[tuple[float, float, str, int]] = []
        try:
            for proc in psutil.process_iter(["pid", "name", "memory_info"]):
                try:
                    info = proc.info.get("memory_info") if isinstance(proc.info, dict) else None
                    if info is None:
                        continue
                    vms_mb = float(getattr(info, "vms", 0) or 0) / (1024.0 * 1024.0)
                    rss_mb = float(getattr(info, "rss", 0) or 0) / (1024.0 * 1024.0)
                    name = str(proc.info.get("name") or "unknown")
                    pid = int(proc.info.get("pid") or 0)
                    entries.append((vms_mb, rss_mb, name, pid))
                except Exception as proc_err:
                    logger.debug("[MemorySupervisor] Process inspection skipped: %s", proc_err)
                    continue
        except Exception as iter_err:
            logger.debug("[MemorySupervisor] Process iterator unavailable: %s", iter_err)
            return "unavailable"
        if not entries:
            return "none"
        entries.sort(reverse=True)
        return ", ".join(f"{n}(pid={p}: vms={v:.0f}MB rss={r:.0f}MB)" for v, r, n, p in entries[: max(1, limit)])

    async def _recycle_idle_browser(self) -> bool:
        """Best-effort prune of any idle Playwright browser via AgentRuntimeOpsPort."""
        try:
            from monika.core.container import resolve_port
            from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

            return bool(
                await resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).arecycle_idle_browser_runtime()
            )
        except Exception as exc:
            logger.debug(f"[MemorySupervisor] Idle browser recycle skipped: {exc}")
            return False

    def compact_memory(self, reason: str = "manual", tier: int = 1) -> dict[str, Any]:
        """
        Executes progressive memory compaction:
        1. CompactionRegistry target execution across registered targets for tier.
        2. Python progressive garbage collection based on tier.
        3. PyTorch tensor cache release if torch is loaded.
        4. EventBus finished task cleanup.
        """
        rss_before = self.get_rss_mb()

        # 0. Compaction targets from registry
        registry_freed = 0
        try:
            from monika.core.primitives.compaction import get_compaction_registry

            registry_freed = get_compaction_registry().compact_all(tier=tier)
        except Exception as reg_err:
            logger.debug(f"[MemorySupervisor] Compaction registry error: {reg_err}")

        # 0b. In-memory indicator hot cache trim
        try:
            from monika.application.services.technical_indicator_service import TechnicalIndicatorService

            max_items = 15 if tier >= 3 else (25 if tier >= 2 else 35)
            hot_cache_freed = TechnicalIndicatorService.trim_hot_cache(max_items=max_items)
            registry_freed += hot_cache_freed
        except Exception as exc:
            logger.debug("MemorySupervisor hot cache trim skipped: %s", exc)

        # 0c. SQLite connection page-cache release (Tier 2 & 3) via PersistencePort
        if tier >= 2:
            try:
                from monika.core.container import resolve_port
                from monika.domain.ports.persistence_port import PersistencePort

                resolve_port("persistence_port", PersistencePort).maintenance.compact_memory_sync()
            except Exception as shrink_err:
                logger.debug(f"[MemorySupervisor] SQLite shrink_memory failed: {shrink_err}")

        # 1. Python GC (progressive multi-generational collection)
        c0 = gc.collect(0)
        c1 = gc.collect(1) if tier >= 2 else 0
        c2 = gc.collect(2) if tier >= 3 else 0
        collected = c0 + c1 + c2

        # 2. PyTorch tensor memory sanitation if loaded
        if "torch" in sys.modules:
            try:
                import importlib

                torch_mod = importlib.import_module("torch")
                if hasattr(torch_mod, "cuda") and torch_mod.cuda.is_available():
                    torch_mod.cuda.empty_cache()
            except Exception as exc:
                logger.debug("MemorySupervisor CUDA empty_cache skipped: %s", exc)

        # 3. EventBus task prune
        pruned_tasks = 0
        try:
            pruned_tasks = get_event_bus().clean_finished_tasks()
        except Exception as exc:
            logger.debug("MemorySupervisor event bus task cleanup skipped: %s", exc)

        # 4. OS Working Set trimming is intentionally omitted (prevents Win32 hard page-fault jitter)
        os_trimmed = False

        rss_after = self.get_rss_mb()
        delta = rss_before - rss_after

        logger.info(
            f"[MemorySupervisor] Compaction tier {tier} complete ({reason}): "
            f"RSS {rss_before:.1f} MB -> {rss_after:.1f} MB (freed {delta:.1f} MB, "
            f"registry_freed={registry_freed}, gc_collected={collected}, pruned_tasks={pruned_tasks})"
        )
        return {
            "rss_before_mb": rss_before,
            "rss_after_mb": rss_after,
            "freed_mb": delta,
            "tier": tier,
            "registry_freed": registry_freed,
            "gc_collected": collected,
            "pruned_tasks": pruned_tasks,
            "os_trimmed": os_trimmed,
        }

    async def run_loop(self, stop_event: Optional[asyncio.Event] = None) -> None:
        """Continuous background monitoring loop."""
        self._running = True
        logger.info(
            f"[MemorySupervisor] Started 24/7 Memory Supervisor "
            f"(interval={self.interval_seconds}s, warn={self.warn_mb}MB, compact={self.compact_mb}MB, hard_limit={self.hard_limit_mb}MB)"
        )
        while self._running:
            try:
                if stop_event is not None:
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=self.interval_seconds)
                        break
                    except asyncio.TimeoutError:
                        logger.debug("MemorySupervisor %ss sleep interval elapsed.", self.interval_seconds)
                else:
                    await asyncio.sleep(self.interval_seconds)
                if not self._running:
                    break

                self._cycle_count += 1
                if self._cycle_count % 10 == 0:
                    gc.collect(1)

                rss = self.get_rss_mb()
                now = time.monotonic()

                compacted_tier = 0
                if rss >= self.hard_limit_mb:
                    should_log = (
                        (self._last_critical_log_time == 0.0)
                        or (now - self._last_critical_log_time >= self.cooldown_seconds)
                        or (rss - self._last_critical_rss >= 100.0)
                    )
                    if should_log:
                        logger.critical(
                            f"[MemorySupervisor] CRITICAL MEMORY USAGE: {rss:.1f} MB exceeds hard limit {self.hard_limit_mb} MB!"
                        )
                        self._last_critical_log_time = now
                        self._last_critical_rss = rss

                    await asyncio.to_thread(self.compact_memory, reason=f"hard_limit_exceeded_{rss:.1f}mb", tier=3)
                    compacted_tier = 3
                elif rss >= self.compact_mb:
                    should_log = (self._last_compact_log_time == 0.0) or (
                        now - self._last_compact_log_time >= self.cooldown_seconds
                    )
                    if should_log:
                        logger.warning(
                            f"[MemorySupervisor] Elevated memory usage: {rss:.1f} MB exceeds compact threshold {self.compact_mb} MB. Initiating compaction."
                        )
                        self._last_compact_log_time = now

                    await asyncio.to_thread(self.compact_memory, reason=f"compact_threshold_{rss:.1f}mb", tier=2)
                    compacted_tier = 2
                elif rss >= self.warn_mb:
                    should_log = (self._last_warn_log_time == 0.0) or (
                        now - self._last_warn_log_time >= self.cooldown_seconds
                    )
                    if should_log:
                        logger.warning(
                            f"[MemorySupervisor] Memory warning: {rss:.1f} MB exceeds warning threshold {self.warn_mb} MB."
                        )
                        self._last_warn_log_time = now

                avail_mb = self.get_system_available_ram_mb()
                commit_free_mb, commit_pct = self.get_system_commit_status()
                is_host_critical = avail_mb < self.system_critical_ram_mb or commit_free_mb < self.system_low_commit_mb
                if is_host_critical:
                    should_log = (self._last_low_ram_log_time == 0.0) or (
                        now - self._last_low_ram_log_time >= self.cooldown_seconds
                    )
                    if should_log:
                        logger.critical(
                            f"[MemorySupervisor] CRITICAL host memory pressure: avail_ram={avail_mb:.0f} MB "
                            f"(critical<{self.system_critical_ram_mb:.0f} MB), commit_free={commit_free_mb:.0f} MB "
                            f"({commit_pct:.0f}% used). Recycling idle browser and running tier-3 compaction."
                        )
                        self._last_low_ram_log_time = now
                    await self._recycle_idle_browser()
                    if compacted_tier < 3:
                        await asyncio.to_thread(
                            self.compact_memory, reason=f"critical_host_mem_{avail_mb:.0f}mb", tier=3
                        )
                elif avail_mb < self.system_low_ram_mb:
                    should_log = (self._last_low_ram_log_time == 0.0) or (
                        now - self._last_low_ram_log_time >= self.cooldown_seconds
                    )
                    if should_log:
                        logger.warning(
                            f"[MemorySupervisor] Low host available RAM: {avail_mb:.0f} MB < {self.system_low_ram_mb:.0f} MB "
                            f"(commit_free={commit_free_mb:.0f} MB, {commit_pct:.0f}% used). "
                            "Recycling idle browser and compacting caches."
                        )
                        self._last_low_ram_log_time = now
                    await self._recycle_idle_browser()
                    if compacted_tier < 2:
                        await asyncio.to_thread(self.compact_memory, reason=f"low_host_ram_{avail_mb:.0f}mb", tier=2)
                elif commit_pct >= self.system_warn_commit_pct:
                    should_log = (self._last_commit_warn_log_time == 0.0) or (
                        now - self._last_commit_warn_log_time >= self.cooldown_seconds
                    )
                    if should_log:
                        top_procs = self.get_process_commit_breakdown(limit=3)
                        logger.warning(
                            f"[MemorySupervisor] Elevated OS commit usage: {commit_pct:.0f}% >= "
                            f"{self.system_warn_commit_pct:.0f}% (commit_free={commit_free_mb:.0f} MB, top=[{top_procs}]). "
                            "Check for host OS/driver handle leaks to preserve 24/7 headroom."
                        )
                        self._last_commit_warn_log_time = now
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[MemorySupervisor] Unexpected error in monitor loop: {e}", exc_info=True)

        logger.info("[MemorySupervisor] Monitor loop stopped.")

    def start(self) -> asyncio.Task:
        """Start the background monitor task."""
        if self._task is not None and not self._task.done():
            return self._task
        loop = asyncio.get_running_loop()
        self._task = loop.create_task(self.run_loop(), name="memory_supervisor_loop")
        return self._task

    def stop(self) -> None:
        """Stop the background monitor task."""
        self._running = False
        if self._task is not None and not self._task.done():
            self._task.cancel()


async def run_memory_supervisor(
    stop_event: Optional[asyncio.Event] = None,
    interval_seconds: float = 30.0,
    warn_mb: float = DEFAULT_WARN_MB,
    compact_mb: float = DEFAULT_COMPACT_MB,
    hard_limit_mb: float = DEFAULT_HARD_LIMIT_MB,
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
    system_low_ram_mb: float = DEFAULT_SYSTEM_LOW_RAM_MB,
) -> None:
    """Coroutine entrypoint for running the memory supervisor."""
    supervisor = MemorySupervisor(
        interval_seconds=interval_seconds,
        warn_mb=warn_mb,
        compact_mb=compact_mb,
        hard_limit_mb=hard_limit_mb,
        cooldown_seconds=cooldown_seconds,
        system_low_ram_mb=system_low_ram_mb,
    )
    await supervisor.run_loop(stop_event=stop_event)


__all__ = [
    "MemorySupervisor",
    "run_memory_supervisor",
    "DEFAULT_WARN_MB",
    "DEFAULT_COMPACT_MB",
    "DEFAULT_HARD_LIMIT_MB",
    "DEFAULT_COOLDOWN_SECONDS",
    "DEFAULT_SYSTEM_LOW_RAM_MB",
    "DEFAULT_SYSTEM_CRITICAL_RAM_MB",
    "DEFAULT_SYSTEM_LOW_COMMIT_MB",
    "DEFAULT_SYSTEM_WARN_COMMIT_PCT",
]
