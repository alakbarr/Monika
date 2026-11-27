# ==============================================================================
# Package: monika.core.dataframe
# Description: High-Performance Tabular Interoperability (Pandas, Polars, Arrow)
# ==============================================================================

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from monika.core.dataframe.polars_bridge import (
    PolarsBridge,
    is_polars,
    to_pandas,
    to_polars,
)

if TYPE_CHECKING:
    from monika.core.dataframe.polars_bridge import CANONICAL_OHLCV_SCHEMA as CANONICAL_OHLCV_SCHEMA


def __getattr__(name: str) -> Any:
    if name == "CANONICAL_OHLCV_SCHEMA":
        from monika.core.dataframe.polars_bridge import CANONICAL_OHLCV_SCHEMA as schema

        return schema
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "CANONICAL_OHLCV_SCHEMA",
    "PolarsBridge",
    "is_polars",
    "to_pandas",
    "to_polars",
]
