# ==============================================================================
# File: infrastructure/providers/fallback_wrapper.py
# ==============================================================================

"""
Fallback Client Wrapper facade.
Delegates slot selection, payload adaptation, and failover execution to
`monika.infrastructure.providers.failover`.
"""

from monika.infrastructure.providers.failover import (
    FallbackClientWrapper,
    _FallbackLoggerProxy,
    _safe_clone,
    logger,
)

__all__ = ["FallbackClientWrapper", "_FallbackLoggerProxy", "_safe_clone", "logger"]
