"""
High-throughput serialization package.
"""

from monika.core.serialization.fast_json import (
    JSONDecodeError,
    default_serializer,
    dumps,
    dumps_bytes,
    is_orjson_available,
    loads,
)

__all__ = [
    "JSONDecodeError",
    "default_serializer",
    "dumps",
    "dumps_bytes",
    "is_orjson_available",
    "loads",
]
