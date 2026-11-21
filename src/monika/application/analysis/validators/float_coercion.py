from typing import Any

from monika.application.analysis.schemas.common import coerce_float as _common_coerce_float
from monika.application.analysis.schemas.common import coerce_optional_float


def coerce_float(value: Any, default: float = 0.0) -> float:
    """Coerce value to float with a safe fallback default."""
    res = _common_coerce_float(value, default=None)
    return res if res is not None else default


__all__ = ["coerce_float", "coerce_optional_float"]
