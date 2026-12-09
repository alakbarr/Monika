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
from monika.core.serialization.safe_json import (
    coerce_optional_str,
    coerce_risk_event_list,
    coerce_str_dict,
    coerce_str_list,
    finite_float_or_none,
    normalize_brief_structured_dict,
    safe_json_loads,
    sanitize_nonfinite_nested,
)

__all__ = [
    "JSONDecodeError",
    "coerce_optional_str",
    "coerce_risk_event_list",
    "coerce_str_dict",
    "coerce_str_list",
    "default_serializer",
    "dumps",
    "dumps_bytes",
    "finite_float_or_none",
    "is_orjson_available",
    "loads",
    "normalize_brief_structured_dict",
    "safe_json_loads",
    "sanitize_nonfinite_nested",
]
