# ==============================================================================
# File: application/agent/estop.py
# ==============================================================================

"""
Backward-compatible application facade for :mod:`monika.core.security.estop`.

Canonical OS-level ESTOP sentinel primitives live in ``core.security.estop`` so
both infrastructure and application layers can fail closed without reverse
architectural dependencies.
"""

from __future__ import annotations

import sys
import types
from typing import Any

import monika.core.security.estop as _core_estop
from monika.core.security.estop import (
    ESTOPActiveError,
    arm_estop,
    check_estop_or_raise,
    disarm_estop,
    get_estop_candidate_paths,
    get_estop_details,
    get_estop_file_path,
    is_estop_active,
)

_FORWARDED_NAMES = frozenset(
    {
        "ESTOPActiveError",
        "get_estop_file_path",
        "get_estop_candidate_paths",
        "is_estop_active",
        "get_estop_details",
        "arm_estop",
        "disarm_estop",
        "check_estop_or_raise",
    }
)


class _EstopFacadeModule(types.ModuleType):
    """Module proxy forwarding reads and monkeypatches to ``core.security.estop``."""

    def __getattr__(self, name: str) -> Any:
        return getattr(_core_estop, name)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name in _FORWARDED_NAMES:
            setattr(_core_estop, name, value)

    def __delattr__(self, name: str) -> None:
        if name in _FORWARDED_NAMES and hasattr(_core_estop, name):
            delattr(_core_estop, name)
        super().__delattr__(name)


sys.modules[__name__].__class__ = _EstopFacadeModule

__all__ = [
    "ESTOPActiveError",
    "get_estop_file_path",
    "get_estop_candidate_paths",
    "is_estop_active",
    "get_estop_details",
    "arm_estop",
    "disarm_estop",
    "check_estop_or_raise",
]
