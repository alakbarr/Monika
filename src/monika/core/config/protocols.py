"""
Configuration Protocols and Decoupled Extensibility Hooks.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Protocol, runtime_checkable
from collections.abc import Callable

logger = logging.getLogger("TradingAgent.ConfigProtocols")


@runtime_checkable
class CredentialResolver(Protocol):
    """Protocol for resolving and updating credentials without hard-coupling to infrastructure."""

    base_cooldown_seconds: float
    max_cooldown_seconds: float


# Registry for decoupled configuration lifecycle listeners
_CONFIG_LISTENERS: list[Callable[[dict[str, Any]], None]] = []
_LISTENERS_LOCK = threading.RLock()


def register_config_listener(listener: Callable[[dict[str, Any]], None]) -> None:
    """Register a callback that receives configuration updates."""
    with _LISTENERS_LOCK:
        if listener not in _CONFIG_LISTENERS:
            _CONFIG_LISTENERS.append(listener)


def unregister_config_listener(listener: Callable[[dict[str, Any]], None]) -> None:
    """Remove a previously registered configuration listener."""
    with _LISTENERS_LOCK:
        if listener in _CONFIG_LISTENERS:
            _CONFIG_LISTENERS.remove(listener)


def notify_config_listeners(config: dict[str, Any]) -> None:
    """Notify all registered listeners about updated configuration."""
    with _LISTENERS_LOCK:
        listeners = list(_CONFIG_LISTENERS)
    for listener in listeners:
        try:
            listener(config)
        except Exception as exc:
            logger.warning(f"[ConfigProtocols] Listener {getattr(listener, '__name__', listener)} failed: {exc}")
