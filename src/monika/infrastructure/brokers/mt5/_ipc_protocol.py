"""Zero-pickle binary-framed IPC codec and C-extension detector for isolated MT5 worker."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import datetime, timezone
import json
import math
import struct
import sys
import types
from typing import Any, Optional

import numpy as np

FRAME_HEADER = struct.Struct(">II")
MAX_FRAME_BYTES = 64 * 1024 * 1024

_NATIVE_MT5_ATTRS: tuple[str, ...] = (
    "initialize",
    "shutdown",
    "account_info",
    "terminal_info",
    "symbol_info",
    "symbol_info_tick",
    "symbol_select",
    "copy_rates_from_pos",
    "copy_rates_range",
    "copy_ticks_range",
    "order_send",
    "order_check",
    "order_calc_margin",
    "positions_get",
    "orders_get",
    "history_deals_get",
    "history_orders_get",
    "market_book_add",
    "market_book_get",
    "market_book_release",
)


class MT5Record:
    """Drop-in proxy for MetaTrader5 PyStructSequence structs across process boundaries."""

    __slots__ = ("_data", "_values")

    def __init__(self, data: dict[str, Any]) -> None:
        object.__setattr__(self, "_data", data)
        object.__setattr__(self, "_values", tuple(data.values()))

    def __getattr__(self, name: str) -> Any:
        data: dict[str, Any] = object.__getattribute__(self, "_data")
        if name in data:
            return data[name]
        raise AttributeError(f"MT5Record has no attribute {name!r}")

    def _asdict(self) -> dict[str, Any]:
        return dict(object.__getattribute__(self, "_data"))

    def __getitem__(self, idx: int | slice) -> Any:
        return object.__getattribute__(self, "_values")[idx]

    def __len__(self) -> int:
        return len(object.__getattribute__(self, "_values"))

    def __iter__(self) -> Iterator[Any]:
        return iter(object.__getattribute__(self, "_values"))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, MT5Record):
            return object.__getattribute__(self, "_data") == object.__getattribute__(other, "_data")
        return NotImplemented

    def __repr__(self) -> str:
        return f"MT5Record({object.__getattribute__(self, '_data')!r})"


def is_native_mt5_c_extension() -> bool:
    """Return True when the active MetaTrader5 module is an unpatched Windows .pyd C extension."""
    if sys.platform != "win32":
        return False
    try:
        import MetaTrader5 as _mt5
    except ImportError:
        return False
    mod: Any = _mt5
    core = getattr(mod, "_core", None)
    core_file = getattr(core, "__file__", None) or getattr(mod, "__file__", None)
    if not isinstance(core_file, str) or not core_file.lower().endswith(".pyd"):
        return False
    return all(isinstance(getattr(mod, attr, None), types.BuiltinFunctionType) for attr in _NATIVE_MT5_ATTRS)


def encode_value(obj: Any, blobs: Optional[list[bytes]] = None) -> Any:
    """Encode Python, datetime, NumPy, and MT5 struct values into JSON + optional binary blobs."""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        if math.isnan(obj):
            return {"__f__": "nan"}
        if math.isinf(obj):
            return {"__f__": "inf" if obj > 0 else "-inf"}
        return obj
    if isinstance(obj, datetime):
        dt = obj.astimezone(timezone.utc) if obj.tzinfo else obj.replace(tzinfo=timezone.utc)
        return {"__dt__": dt.timestamp()}
    if blobs is not None and isinstance(obj, np.ndarray):
        contig = np.ascontiguousarray(obj)
        raw = contig.tobytes()
        blob_idx = len(blobs)
        blobs.append(raw)
        dtype_desc: Any = (
            [[name, contig.dtype.fields[name][0].str] for name in contig.dtype.names]
            if contig.dtype.names
            else contig.dtype.str
        )
        return {"__nd__": blob_idx, "dtype": dtype_desc, "shape": list(contig.shape)}
    if isinstance(obj, np.generic):
        return encode_value(obj.item(), blobs)
    asdict_fn = getattr(obj, "_asdict", None)
    if callable(asdict_fn):
        rec_dict = asdict_fn()
        if isinstance(rec_dict, dict):
            return {"__rec__": {str(k): encode_value(v, blobs) for k, v in rec_dict.items()}}
    if isinstance(obj, types.SimpleNamespace):
        return {"__rec__": {str(k): encode_value(v, blobs) for k, v in vars(obj).items()}}
    if isinstance(obj, tuple):
        return {"__tup__": [encode_value(v, blobs) for v in obj]}
    if isinstance(obj, list):
        return [encode_value(v, blobs) for v in obj]
    if isinstance(obj, dict):
        return {str(k): encode_value(v, blobs) for k, v in obj.items()}
    return str(obj)


def decode_value(obj: Any, blobs: Sequence[bytes] = ()) -> Any:
    """Decode serialized IPC payload values back into native Python, NumPy, and MT5Record objects."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, list):
        return [decode_value(v, blobs) for v in obj]
    if isinstance(obj, dict):
        if "__f__" in obj and len(obj) == 1:
            return float(obj["__f__"])
        if "__dt__" in obj and len(obj) == 1:
            return datetime.fromtimestamp(float(obj["__dt__"]), tz=timezone.utc)
        if "__nd__" in obj:
            raw = blobs[int(obj["__nd__"])]
            dtype_desc = obj["dtype"]
            dt = (
                np.dtype([(str(name), str(fmt)) for name, fmt in dtype_desc])
                if isinstance(dtype_desc, list)
                else np.dtype(str(dtype_desc))
            )
            return np.frombuffer(raw, dtype=dt).reshape(tuple(obj["shape"])).copy()
        if "__rec__" in obj and len(obj) == 1:
            return MT5Record({k: decode_value(v, blobs) for k, v in obj["__rec__"].items()})
        if "__tup__" in obj and len(obj) == 1:
            return tuple(decode_value(v, blobs) for v in obj["__tup__"])
        return {k: decode_value(v, blobs) for k, v in obj.items()}
    return obj


def read_exact(stream: Any, n: int) -> bytes:
    """Read exactly n bytes from a binary stream or raise EOFError on premature close."""
    if n <= 0:
        return b""
    buf = bytearray(n)
    mv = memoryview(buf)
    pos = 0
    while pos < n:
        chunk = stream.read(n - pos)
        if not chunk:
            raise EOFError("MT5 IPC stream closed")
        mv[pos : pos + len(chunk)] = chunk
        pos += len(chunk)
    return bytes(buf)


def write_all(stream: Any, data: bytes) -> None:
    """Write all bytes completely to a binary stream and flush."""
    mv = memoryview(data)
    pos = 0
    while pos < len(data):
        written = stream.write(mv[pos:])
        if not written:
            raise BrokenPipeError("MT5 IPC stream write failed")
        pos += written
    flush_fn = getattr(stream, "flush", None)
    if callable(flush_fn):
        flush_fn()


def write_frame(stream: Any, payload: dict[str, Any], blobs: Sequence[bytes] = ()) -> None:
    """Write a binary-framed JSON + trailing NumPy blob packet to a stream."""
    json_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    bin_bytes = b"".join(blobs)
    total = len(json_bytes) + len(bin_bytes)
    if total > MAX_FRAME_BYTES:
        raise ValueError(f"MT5 IPC frame size {total} exceeds limit {MAX_FRAME_BYTES}")
    write_all(stream, FRAME_HEADER.pack(len(json_bytes), len(bin_bytes)))
    write_all(stream, json_bytes)
    if bin_bytes:
        write_all(stream, bin_bytes)


def read_frame(stream: Any) -> tuple[dict[str, Any], list[bytes]]:
    """Read and validate a binary-framed JSON + trailing NumPy blob packet from a stream."""
    hdr = read_exact(stream, FRAME_HEADER.size)
    json_len, bin_len = FRAME_HEADER.unpack(hdr)
    if json_len <= 0 or (json_len + bin_len) > MAX_FRAME_BYTES:
        raise ValueError(f"Invalid MT5 IPC frame header: json={json_len}, bin={bin_len}")
    json_raw = read_exact(stream, json_len)
    bin_raw = read_exact(stream, bin_len) if bin_len > 0 else b""
    payload = json.loads(json_raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Invalid MT5 IPC frame payload type")
    blobs: list[bytes] = []
    offset = 0
    for sz in payload.get("blob_sizes") or ():
        size_int = int(sz)
        blobs.append(bin_raw[offset : offset + size_int])
        offset += size_int
    return payload, blobs
