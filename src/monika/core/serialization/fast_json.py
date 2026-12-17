"""
High-throughput JSON serialization utilities powered by orjson with standard library fallback.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import json
import math
from pathlib import Path
from typing import Any, Callable, Optional, Union
from uuid import UUID

try:
    import orjson
except ImportError:
    orjson = None

JSONDecodeError = json.JSONDecodeError


def _normalize_json_value(val: Any) -> Any:
    """Normalize non-finite floats to None for parity with orjson null serialization."""
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, dict):
        return {k: _normalize_json_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_normalize_json_value(v) for v in val]
    if isinstance(val, tuple):
        return [_normalize_json_value(v) for v in val]
    return val


def is_orjson_available() -> bool:
    """Return True if orjson backend is installed and active."""
    return orjson is not None


def default_serializer(obj: Any) -> Any:
    """Default serializer for types not natively handled by orjson."""
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (set, frozenset)):
        return list(obj)
    if isinstance(obj, UUID):
        return str(obj)
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return obj.to_dict()
    if hasattr(obj, "dict") and callable(obj.dict):
        return obj.dict()
    raise TypeError(f"Type {type(obj)} not serializable")


def dumps_bytes(
    obj: Any,
    *,
    default: Optional[Callable[[Any], Any]] = default_serializer,
    option: Optional[int] = None,
    sort_keys: bool = False,
    indent: Optional[int] = None,
) -> bytes:
    """
    Serialize an object to JSON bytes.
    Zero-copy UTF-8 output powered by orjson.
    """
    if orjson is not None:
        opt = option
        if opt is None:
            opt = orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_UTC_Z
        if sort_keys:
            opt |= orjson.OPT_SORT_KEYS
        if indent:
            opt |= orjson.OPT_INDENT_2
        try:
            return orjson.dumps(obj, default=default, option=opt)
        except Exception as exc:
            # Fall back to stdlib json if edge case unsupported by orjson occurs
            import logging as _logging

            _logging.getLogger(__name__).debug("orjson.dumps fallback to stdlib json: %s", exc)

    sanitized = _normalize_json_value(obj)
    return json.dumps(sanitized, default=default, sort_keys=sort_keys, indent=indent, allow_nan=False).encode("utf-8")


def dumps(
    obj: Any,
    *,
    default: Optional[Callable[[Any], Any]] = default_serializer,
    option: Optional[int] = None,
    sort_keys: bool = False,
    indent: Optional[int] = None,
) -> str:
    """
    Serialize an object to JSON str.
    Decodes fast from orjson UTF-8 bytes.
    """
    return dumps_bytes(obj, default=default, option=option, sort_keys=sort_keys, indent=indent).decode("utf-8")


def loads(s: Union[str, bytes, bytearray]) -> Any:
    """
    Deserialize JSON from str or bytes into Python objects.
    """
    if orjson is not None:
        try:
            return orjson.loads(s)
        except Exception as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("orjson.loads fallback to stdlib json: %s", exc)
    if isinstance(s, (bytes, bytearray)):
        return json.loads(s.decode("utf-8"))
    return json.loads(s)


__all__ = [
    "JSONDecodeError",
    "default_serializer",
    "dumps",
    "dumps_bytes",
    "is_orjson_available",
    "loads",
]
