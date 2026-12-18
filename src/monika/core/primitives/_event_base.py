# ==============================================================================
# File: core/primitives/_event_base.py
# ==============================================================================

"""Base dataclass for typed application events."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from monika.core.primitives.clock import clock


@dataclass(frozen=True, slots=True)
class AppEvent:
    """Base class for all application domain events."""

    timestamp: datetime = field(default_factory=clock.now)


__all__ = ["AppEvent"]
