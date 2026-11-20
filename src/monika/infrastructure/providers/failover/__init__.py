"""Modular failover wrapper package."""

from monika.infrastructure.providers.failover.cooldown_state import (
    _FallbackLoggerProxy,
    _safe_clone,
    proxy_logger as logger,
)
from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper

__all__ = ["FallbackClientWrapper", "_FallbackLoggerProxy", "_safe_clone", "logger"]
