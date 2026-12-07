# ==============================================================================
# File: application/scheduler/model_sync_scheduler.py
# ==============================================================================

"""
Periodic Hybrid Model Catalog Sync & Deprecation Alert Scheduler.

Runs asynchronously in the background (default every 6h) without interrupting
running LLM turns, polling `ModelCatalogService.sync_providers()` into
`discovered_catalog.json` (`discovery_version`), alerting via `NotificationPort`
when active/assigned models vanish upstream, and broadcasting live studio events.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Optional

from monika.application.bootstrap import resolve_port
from monika.application.services.model_catalog_service import ModelCatalogService
from monika.core.models.store import ModelCatalogStore
from monika.core.streaming.live_event_hub import broadcast_live_event
from monika.domain.ports.model_discovery_port import ModelDiscoveryPort
from monika.domain.ports.notification_port import NotificationPort

logger = logging.getLogger("TradingAgent.ModelSyncScheduler")

DEFAULT_MODEL_SYNC_INTERVAL_HOURS = 6.0


def _notification_port() -> NotificationPort:
    return resolve_port("notification_port", NotificationPort)


class ModelSyncScheduler:
    """Periodic background discovery scheduler keeping `discovered_catalog.json` fresh 24/7."""

    def __init__(
        self,
        settings: Optional[dict[str, Any]] = None,
        *,
        discovery_port: Optional[ModelDiscoveryPort] = None,
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
        notification_port: Optional[NotificationPort] = None,
        startup_delay_seconds: float = 15.0,
        min_interval_seconds: float = 60.0,
    ) -> None:
        self.settings = settings if settings is not None else {}
        self._discovery_port = discovery_port
        self._store = store
        self._settings_path = settings_path
        self._notification_port = notification_port
        self._startup_delay_seconds = max(0.0, float(startup_delay_seconds))
        self._min_interval_seconds = max(0.01, float(min_interval_seconds))
        self._sync_lock = asyncio.Lock()
        self._running = False
        self._stop_event = asyncio.Event()

    @property
    def is_running(self) -> bool:
        """Return True while the periodic discovery loop is active."""
        return self._running

    def _discovery_cfg(self) -> dict[str, Any]:
        llm_cfg = self.settings.get("llm") if isinstance(self.settings, dict) else {}
        if not isinstance(llm_cfg, dict):
            return {}
        disc = llm_cfg.get("discovery")
        return dict(disc) if isinstance(disc, dict) else {}

    def is_enabled(self) -> bool:
        cfg = self._discovery_cfg()
        if cfg.get("enabled") is False:
            return False
        raw_hours = cfg.get(
            "auto_sync_interval_hours", cfg.get("sync_interval_hours", DEFAULT_MODEL_SYNC_INTERVAL_HOURS)
        )
        try:
            return float(raw_hours) > 0.0
        except TypeError, ValueError:
            return True

    def interval_seconds(self) -> float:
        cfg = self._discovery_cfg()
        raw_hours = cfg.get(
            "auto_sync_interval_hours", cfg.get("sync_interval_hours", DEFAULT_MODEL_SYNC_INTERVAL_HOURS)
        )
        try:
            hours = float(raw_hours)
        except TypeError, ValueError:
            hours = DEFAULT_MODEL_SYNC_INTERVAL_HOURS
        return max(self._min_interval_seconds, hours * 3600.0)

    async def _dispatch_alerts(self, report: dict[str, Any]) -> None:
        at_risk = report.get("active_at_risk") or []
        added = report.get("added") or {}
        if at_risk:
            lines = []
            for item in at_risk[:10]:
                roles = item.get("roles") or []
                role_txt = ", ".join(f"{r['role']}.{r['slot']}" for r in roles if isinstance(r, dict)) or "catalog_only"
                lines.append(f"- `{item.get('model_id')}` ({item.get('provider')}): {role_txt}")
            msg = "[MODEL CATALOG ALERT] Active models no longer returned by upstream discovery:\n" + "\n".join(lines)
            try:
                await broadcast_live_event("model_deprecation_alert", {"active_at_risk": at_risk})
            except Exception as ws_exc:
                logger.debug("Live deprecation broadcast skipped: %s", ws_exc)
            try:
                notifier = self._notification_port or _notification_port()
                await notifier.send_warning(msg)
            except Exception as notif_exc:
                logger.warning("Model deprecation notification failed: %s", notif_exc)
            return

        notify_new = bool(self._discovery_cfg().get("notify_on_new_models", False))
        if added and notify_new:
            summary_parts = [f"{pid}(+{len(mids)})" for pid, mids in sorted(added.items())]
            try:
                notifier = self._notification_port or _notification_port()
                await notifier.send_info(f"[MODEL DISCOVERY] New upstream models found: {', '.join(summary_parts)}")
            except Exception as notif_exc:
                logger.debug("New model info notification skipped: %s", notif_exc)

    async def run_once(self, *, forced: bool = False, trigger: str = "scheduled") -> dict[str, Any]:
        """Run one non-overlapping hybrid provider sync cycle."""
        if not forced and not self.is_enabled():
            return {"status": "skipped", "reason": "discovery_disabled", "trigger": trigger}
        if self._sync_lock.locked() and not forced:
            return {"status": "skipped", "reason": "sync_in_progress", "trigger": trigger}

        async with self._sync_lock:
            include_cli = bool(self._discovery_cfg().get("include_cli", True))
            timeout = float(self._discovery_cfg().get("timeout_seconds", 15.0) or 15.0)
            report = await ModelCatalogService.sync_providers(
                include_cli=include_cli,
                timeout=timeout,
                discovery_port=self._discovery_port,
                store=self._store,
                settings_path=self._settings_path,
            )
            await self._dispatch_alerts(report)
            return {"status": "ok", "trigger": trigger, **report}

    async def start(self) -> None:
        """Start periodic hybrid model sync loop until `stop()` is signalled."""
        self._stop_event.clear()
        self._running = True
        try:
            if self._startup_delay_seconds > 0:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self._startup_delay_seconds)
                    return
                except asyncio.TimeoutError:
                    logger.debug("ModelSyncScheduler startup delay elapsed")

            while not self._stop_event.is_set():
                try:
                    await self.run_once(trigger="scheduled")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("[ModelSyncScheduler] Scheduled sync cycle error: %s", exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds())
                except asyncio.TimeoutError:
                    continue
        finally:
            self._running = False

    async def stop(self) -> None:
        """Signal scheduler loop to exit cleanly."""
        self._stop_event.set()
        self._running = False


__all__ = ["DEFAULT_MODEL_SYNC_INTERVAL_HOURS", "ModelSyncScheduler"]
