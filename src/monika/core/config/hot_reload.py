from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import os
import threading
from collections.abc import Iterable
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.ConfigHotReload")

SPLIT_CONFIG_FILENAMES: tuple[str, ...] = (
    "risk.yaml",
    "llm.yaml",
    "scheduler.yaml",
    "strategies.yaml",
)


def resolve_watched_config_paths(config_path: str, *, models_path: str | None = None) -> list[str]:
    """Resolve main and modular split YAML configuration paths for hot-reload tracking."""
    if not config_path:
        return [config_path]
    cfg_dir = os.path.dirname(os.path.abspath(config_path))
    paths: list[str] = [config_path]
    for filename in SPLIT_CONFIG_FILENAMES:
        paths.append(os.path.join(cfg_dir, filename))
    catalog_path = models_path or os.path.join(cfg_dir, "models.yaml")
    return list(dict.fromkeys([*paths, catalog_path]))


def collect_config_mtimes(paths: Iterable[str]) -> dict[str, float]:
    """Collect modification timestamps for existing readable config files."""
    mtimes: dict[str, float] = {}
    for path in paths:
        if path and os.path.exists(path):
            try:
                mtimes[path] = os.path.getmtime(path)
            except OSError as exc:
                logger.debug("HotReload mtime stat skipped for %s: %s", path, exc)
    return mtimes


def sync_model_catalog_on_reload() -> str | None:
    """Refresh ModelCatalogStore and bump settings version after a validated config reload."""
    try:
        from monika.core.models.store import ModelCatalogStore

        store = ModelCatalogStore.get_instance()
        snap = store.get_snapshot(refresh_if_stale=True)
        store.bump_settings_version()
        return snap.models_catalog_hash
    except Exception as exc:
        logger.debug("[HotReload] ModelCatalogStore sync skipped: %s", exc)
        return None


class ConfigReloader:
    """Watches configuration files (main + modular splits) and updates subscribing components dynamically."""

    def __init__(
        self,
        config_path: str,
        risk_gate: Any = None,
        notifier: Any = None,
        check_interval_seconds: float = 10.0,
        subscribers: list[Any] | None = None,
    ):
        self.config_path = config_path
        self.risk_gate = risk_gate
        self.notifier = notifier
        self.check_interval_seconds = check_interval_seconds
        self._lock = threading.RLock()
        self.subscribers: list[Any] = list(subscribers or [])
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.last_mtime: float | None = None
        self._watched_mtimes: dict[str, float] = self._collect_mtimes()
        if self.config_path in self._watched_mtimes:
            self.last_mtime = self._watched_mtimes[self.config_path]

    def _watched_paths(self) -> list[str]:
        return resolve_watched_config_paths(self.config_path)

    def _collect_mtimes(self) -> dict[str, float]:
        return collect_config_mtimes(self._watched_paths())

    def subscribe(self, callback: Any) -> None:
        """Register a subscriber callback or object with on_config_reloaded."""
        with self._lock:
            if callback not in self.subscribers:
                self.subscribers.append(callback)

    def check_and_reload(self) -> bool:
        """Check if main or split config files were modified and reload safely. Returns True if reloaded."""
        if not os.path.exists(self.config_path):
            return False

        with self._lock:
            current_mtimes = self._collect_mtimes()
            changed = current_mtimes != self._watched_mtimes
            if not changed:
                return False

            try:
                from monika.core.config.settings import load_settings

                new_config = load_settings(self.config_path, validate=True)
            except Exception as load_err:
                logger.warning(
                    f"[HotReload] Failed to load validated settings from {self.config_path}; "
                    f"failing closed and keeping previous config: {load_err}"
                )
                return False

            if not (new_config and isinstance(new_config, dict)):
                return False

            config_snapshot = copy.deepcopy(new_config)

            if self.risk_gate is not None:
                trading_sec = config_snapshot.get("trading")
                risk_dict = trading_sec.get("risk") if isinstance(trading_sec, dict) else config_snapshot.get("risk")

                if isinstance(risk_dict, dict) and risk_dict:
                    try:
                        from monika.core.config.schemas import RiskConfig

                        RiskConfig.model_validate(risk_dict)
                    except Exception as val_err:
                        logger.warning(
                            f"[HotReload] Validation failed for new risk config in {self.config_path}, "
                            f"rejecting reload: {val_err}"
                        )
                        return False

                    self.risk_gate.update_parameters(config_snapshot)
                    if hasattr(self.risk_gate, "settings") and isinstance(self.risk_gate.settings, dict):
                        updated_settings = copy.deepcopy(self.risk_gate.settings)
                        if "agent_architecture" in config_snapshot and isinstance(
                            config_snapshot.get("agent_architecture"), dict
                        ):
                            updated_settings.setdefault("agent_architecture", {}).update(
                                config_snapshot["agent_architecture"]
                            )
                        if "trading" in config_snapshot and isinstance(config_snapshot.get("trading"), dict):
                            updated_settings.setdefault("trading", {}).update(config_snapshot["trading"])
                        if "risk" in config_snapshot and isinstance(config_snapshot.get("risk"), dict):
                            updated_settings.setdefault("risk", {}).update(config_snapshot["risk"])
                        self.risk_gate.settings.clear()
                        self.risk_gate.settings.update(updated_settings)

            self._watched_mtimes = current_mtimes
            self.last_mtime = current_mtimes.get(self.config_path)
            subs_snapshot = list(self.subscribers)

        sync_model_catalog_on_reload()

        # Notify subscriber snapshot outside state lock to prevent lock inversion
        for sub in subs_snapshot:
            try:
                if callable(sub):
                    sub(copy.deepcopy(config_snapshot))
                elif hasattr(sub, "on_config_reloaded"):
                    sub.on_config_reloaded(copy.deepcopy(config_snapshot))
            except Exception as sub_err:
                logger.warning(f"[HotReload] Subscriber notification error: {sub_err}")

        logger.info(f"[HotReload] Reloaded configuration from {self.config_path}")
        self._dispatch_notification("Configuration hot-reloaded.")
        return True

    def _dispatch_notification(self, message: str) -> None:
        """Schedule notifier.send_info safely from either an event-loop thread or a worker thread."""
        send_info_fn = getattr(self.notifier, "send_info", None)
        if not callable(send_info_fn):
            return

        def _schedule_on_loop() -> None:
            try:
                res = send_info_fn(message)
                if asyncio.iscoroutine(res):
                    task = asyncio.create_task(res)
                    self._background_tasks.add(task)
                    task.add_done_callback(self._background_tasks.discard)
            except Exception as err:
                logger.debug(f"[HotReload] Notification dispatch error: {err}")

        try:
            asyncio.get_running_loop()
            _schedule_on_loop()
            return
        except RuntimeError as exc:
            logger.debug("HotReload direct running loop unavailable, trying cached loop: %s", exc)

        if self._loop is not None and self._loop.is_running():
            try:
                self._loop.call_soon_threadsafe(_schedule_on_loop)
                return
            except RuntimeError as exc:
                logger.debug("HotReload cached loop unavailable, closing unused notification coro: %s", exc)

        if not inspect.iscoroutinefunction(send_info_fn):
            try:
                res = send_info_fn(message)
                if asyncio.iscoroutine(res):
                    res.close()
            except Exception as exc:
                logger.debug("HotReload fallback send_info notification failed: %s", exc)

    async def watch_and_reload(self, shutdown_event: asyncio.Event | None = None) -> None:
        """Continuous background task watching config files."""
        self._loop = asyncio.get_running_loop()
        while shutdown_event is None or not shutdown_event.is_set():
            try:
                await asyncio.to_thread(self.check_and_reload)
            except Exception as e:
                logger.debug(f"[HotReload] Watcher cycle error: {e}")

            try:
                await asyncio.sleep(self.check_interval_seconds)
            except asyncio.CancelledError:
                break


class RiskParameterReloader(ConfigReloader):
    """Backward-compatible alias for ConfigReloader focusing on RiskGate."""


__all__ = [
    "ConfigReloader",
    "RiskParameterReloader",
    "SPLIT_CONFIG_FILENAMES",
    "collect_config_mtimes",
    "resolve_watched_config_paths",
    "sync_model_catalog_on_reload",
]
