"""
File: config/config_manager.py
Universal Subsystem Hot-Reload Manager and Event Bus for Monika.
Allows zero-downtime reconfiguration of risk parameters, LLM model roles,
scheduler intervals, and scraping sources across all 18+ async background tasks.
"""

import asyncio
from collections.abc import Callable
import logging
import threading
from typing import Any

from monika.core.config.hot_reload import (
    collect_config_mtimes,
    resolve_watched_config_paths,
    sync_model_catalog_on_reload,
)
from monika.core.container import ContainerSingletonMeta, resolve_container_singleton

logger = logging.getLogger("TradingAgent.ConfigManager")


class ConfigManager(metaclass=ContainerSingletonMeta):
    """Central configuration event bus and hot-reload supervisor."""

    _singleton_key = "singleton:config_manager"
    _subscribers: dict[str, list[Callable[[dict[str, Any]], None]]] = {}
    _subscribers_lock = threading.RLock()
    _last_mtimes: dict[str, float] = {}
    _is_watching: bool = False
    _watch_task: asyncio.Task[Any] | None = None

    def __init__(self, config_paths: list[str] | None = None):
        self._last_mtimes: dict[str, float] = {}
        self._is_watching: bool = False
        self._watch_task: asyncio.Task[Any] | None = None
        self._poll_lock = threading.RLock()
        if config_paths is None:
            from monika.core.config.settings import resolve_config_path
            from monika.core.paths import resolve_models_catalog_path

            self.config_paths = resolve_watched_config_paths(
                resolve_config_path(),
                models_path=str(resolve_models_catalog_path()),
            )
        else:
            self.config_paths = list(config_paths)
        self._record_mtimes()

    @classmethod
    def get_instance(cls, config_paths: list[str] | None = None) -> ConfigManager:
        return resolve_container_singleton("singleton:config_manager", lambda: cls(config_paths))

    def _record_mtimes(self) -> None:
        self._last_mtimes.update(collect_config_mtimes(self.config_paths))

    @classmethod
    def subscribe(cls, topic: str, callback: Callable[[dict[str, Any]], None]) -> None:
        """Subscribes a subsystem callback to a config topic (e.g. 'risk', 'llm', 'scheduler')."""
        with cls._subscribers_lock:
            cls._subscribers.setdefault(topic, []).append(callback)
        logger.debug(f"Subscribed callback to config topic: {topic}")

    @classmethod
    def publish(cls, topic: str, payload: dict[str, Any]) -> None:
        """Notifies all subscribers of a configuration change."""
        with cls._subscribers_lock:
            subscribers = list(cls._subscribers.get(topic, []))
        for cb in subscribers:
            try:
                cb(payload)
            except Exception as err:
                logger.error(f"Error in config subscriber ({topic}): {err}", exc_info=True)

    def check_for_updates(self) -> dict[str, Any]:
        """Checks if any configuration files were modified, reloads, and publishes diffs."""
        from monika.core.config.settings import load_settings

        with self._poll_lock:
            current_mtimes = collect_config_mtimes(self.config_paths)
            changed = any(mtime > self._last_mtimes.get(p, 0.0) for p, mtime in current_mtimes.items())
            if not changed:
                return {}

            logger.info("Configuration file modification detected. Reloading and dispatching events...")
            try:
                new_settings = load_settings(validate=True, return_model=False)
            except Exception as err:
                logger.error(f"Reload failed due to invalid configuration: {err}")
                return {}

            self._last_mtimes.update(current_mtimes)

        # Broadcast domain-specific topics
        if "trading" in new_settings and "risk" in new_settings["trading"]:
            self.publish("risk", new_settings["trading"]["risk"])
        elif "risk" in new_settings:
            self.publish("risk", new_settings["risk"])

        if "trading" in new_settings:
            self.publish("trading", new_settings["trading"])

        if "llm" in new_settings:
            self.publish("llm", new_settings["llm"])

        models_hash = sync_model_catalog_on_reload()
        if models_hash is not None:
            self.publish("models", {"models_catalog_hash": models_hash})

        if "scheduler" in new_settings:
            self.publish("scheduler", new_settings["scheduler"])

        if "scraping" in new_settings:
            self.publish("scraping", new_settings["scraping"])

        self.publish("all", new_settings)
        try:
            from monika.core.config.protocols import notify_config_listeners

            notify_config_listeners(new_settings)
        except Exception as notify_err:
            logger.debug(f"Protocol listeners notification error: {notify_err}")

        return new_settings

    @property
    def is_running(self) -> bool:
        return self._is_watching

    @property
    def _running(self) -> bool:
        return self._is_watching

    async def start_watcher(self, interval_seconds: float = 3.0) -> None:
        """Starts background watcher loop for real-time config reloads."""
        if self._is_watching:
            return
        self._is_watching = True
        self._stop_event = asyncio.Event()
        logger.info(f"ConfigManager file watcher started (poll interval: {interval_seconds}s)")
        try:
            while self._is_watching and not self._stop_event.is_set():
                try:
                    self.check_for_updates()
                except Exception as e:
                    logger.debug(f"Config watcher loop error: {e}")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=interval_seconds)
                except TimeoutError:
                    logger.debug("[ConfigManager] Watcher poll interval elapsed.")
        except asyncio.CancelledError:
            raise
        finally:
            self._is_watching = False

    def stop_watcher(self) -> None:
        """Stops background file watcher."""
        self._is_watching = False
        if hasattr(self, "_stop_event"):
            self._stop_event.set()
        if self._watch_task and not self._watch_task.done():
            self._watch_task.cancel()
            self._watch_task = None
        logger.info("ConfigManager file watcher stopped")

    def stop(self) -> None:
        """Standard lifecycle stop alias."""
        self.stop_watcher()
