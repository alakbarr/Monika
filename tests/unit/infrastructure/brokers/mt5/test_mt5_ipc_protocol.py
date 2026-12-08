"""Unit tests for zero-pickle MT5 IPC framing codec and native C-extension detection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import math
import struct
import sys
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from monika.infrastructure.brokers.mt5 import _ipc_protocol as proto


def test_mt5_record_protocol() -> None:
    rec = proto.MT5Record({"login": 123, "server": "FBS-Demo", "connected": True})
    assert rec.login == 123
    assert rec.server == "FBS-Demo"
    assert rec[0] == 123
    assert rec[1:] == ("FBS-Demo", True)
    assert len(rec) == 3
    assert list(rec) == [123, "FBS-Demo", True]
    assert rec._asdict() == {"login": 123, "server": "FBS-Demo", "connected": True}
    assert rec == proto.MT5Record({"login": 123, "server": "FBS-Demo", "connected": True})
    assert rec != proto.MT5Record({"login": 999, "server": "FBS-Demo", "connected": True})
    assert rec.__eq__({"login": 123}) is NotImplemented
    assert "MT5Record(" in repr(rec)
    with pytest.raises(AttributeError, match="missing"):
        _ = rec.missing


def test_encode_decode_roundtrip_all_types() -> None:
    class _AsDictObj:
        def _asdict(self) -> dict[str, Any]:
            return {"bid": 1.25, "ask": 1.26}

    class _BadAsDictObj:
        def _asdict(self) -> str:
            return "not-a-dict"

        def __str__(self) -> str:
            return "bad-asdict-str"

    class _CustomObj:
        def __str__(self) -> str:
            return "custom-str"

    rate_dtype = np.dtype([("time", "<i8"), ("close", "<f8")])
    structured = np.array([(1700000000, 2650.5), (1700000900, 2651.25)], dtype=rate_dtype)
    plain = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float64)

    naive_dt = datetime(2026, 12, 9, 1, 13, 30)
    aware_dt = datetime(2026, 12, 9, 3, 13, 30, tzinfo=timezone(timedelta(hours=2)))

    payload = {
        "none": None,
        "flag": True,
        "num": 42,
        "text": "XAUUSD",
        "flt": 1.5,
        "nan": float("nan"),
        "inf": float("inf"),
        "ninf": float("-inf"),
        "naive_dt": naive_dt,
        "aware_dt": aware_dt,
        "structured": structured,
        "plain": plain,
        "np_int": np.int64(7),
        "np_flt": np.float64(2.5),
        "rec": _AsDictObj(),
        "ns": SimpleNamespace(x=10, y="ok"),
        "tup": (1, "two"),
        "lst": [1, 2],
        "bad_rec": _BadAsDictObj(),
        "custom": _CustomObj(),
    }
    blobs: list[bytes] = []
    encoded = proto.encode_value(payload, blobs)
    assert len(blobs) == 2

    # Encoding ndarray without blobs falls back cleanly to string repr
    assert isinstance(proto.encode_value(plain, None), str)

    wire = io.BytesIO()
    proto.write_frame(wire, {"ok": True, "result": encoded, "blob_sizes": [len(b) for b in blobs]}, blobs)
    wire.seek(0)
    parsed, rx_blobs = proto.read_frame(wire)
    decoded = proto.decode_value(parsed["result"], rx_blobs)

    assert decoded["none"] is None
    assert decoded["flag"] is True
    assert decoded["num"] == 42
    assert decoded["text"] == "XAUUSD"
    assert decoded["flt"] == 1.5
    assert math.isnan(decoded["nan"])
    assert math.isinf(decoded["inf"]) and decoded["inf"] > 0
    assert math.isinf(decoded["ninf"]) and decoded["ninf"] < 0
    assert decoded["naive_dt"] == datetime(2026, 12, 9, 1, 13, 30, tzinfo=timezone.utc)
    assert decoded["aware_dt"] == datetime(2026, 12, 9, 1, 13, 30, tzinfo=timezone.utc)
    assert np.array_equal(decoded["structured"], structured)
    assert np.array_equal(decoded["plain"], plain)
    assert decoded["np_int"] == 7 and isinstance(decoded["np_int"], int)
    assert decoded["np_flt"] == 2.5 and isinstance(decoded["np_flt"], float)
    assert decoded["rec"] == proto.MT5Record({"bid": 1.25, "ask": 1.26})
    assert decoded["ns"] == proto.MT5Record({"x": 10, "y": "ok"})
    assert decoded["tup"] == (1, "two")
    assert decoded["lst"] == [1, 2]
    assert decoded["bad_rec"] == "bad-asdict-str"
    assert decoded["custom"] == "custom-str"
    # decode_value handles unknown non-scalar/dict/list object cleanly
    sentinel = object()
    assert proto.decode_value(sentinel) is sentinel


def test_frame_io_error_and_edge_cases() -> None:
    class _ChunkedStream:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._pos = 0

        def read(self, n: int) -> bytes:
            if self._pos >= len(self._data):
                return b""
            take = min(1, n, len(self._data) - self._pos)
            chunk = self._data[self._pos : self._pos + take]
            self._pos += take
            return chunk

    assert proto.read_exact(_ChunkedStream(b""), 0) == b""
    assert proto.read_exact(_ChunkedStream(b"abcd"), 4) == b"abcd"
    with pytest.raises(EOFError, match="closed"):
        proto.read_exact(_ChunkedStream(b"ab"), 4)

    class _ChunkedWriter:
        def __init__(self) -> None:
            self.buf = bytearray()

        def write(self, mv: memoryview) -> int:
            self.buf.append(mv[0])
            return 1

    cw = _ChunkedWriter()
    proto.write_all(cw, b"xyz")
    assert bytes(cw.buf) == b"xyz"

    class _BrokenWriter:
        def write(self, _mv: memoryview) -> int:
            return 0

    with pytest.raises(BrokenPipeError, match="failed"):
        proto.write_all(_BrokenWriter(), b"abc")

    # Oversized frame rejected on write
    with pytest.raises(ValueError, match="exceeds limit"):
        proto.write_frame(io.BytesIO(), {"ok": True}, [b"x" * (proto.MAX_FRAME_BYTES + 1)])

    # Invalid header (json_len == 0 or exceeds MAX_FRAME_BYTES)
    bad_hdr = io.BytesIO(proto.FRAME_HEADER.pack(0, 0))
    with pytest.raises(ValueError, match="Invalid MT5 IPC frame header"):
        proto.read_frame(bad_hdr)

    over_hdr = io.BytesIO(proto.FRAME_HEADER.pack(10, proto.MAX_FRAME_BYTES))
    with pytest.raises(ValueError, match="Invalid MT5 IPC frame header"):
        proto.read_frame(over_hdr)

    # Non-dict JSON payload rejected
    list_raw = json.dumps([1, 2, 3]).encode("utf-8")
    non_dict = io.BytesIO(proto.FRAME_HEADER.pack(len(list_raw), 0) + list_raw)
    with pytest.raises(ValueError, match="Invalid MT5 IPC frame payload type"):
        proto.read_frame(non_dict)


def test_is_native_mt5_c_extension_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proto.sys, "platform", "linux")
    assert proto.is_native_mt5_c_extension() is False

    monkeypatch.setattr(proto.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "MetaTrader5", None)
    assert proto.is_native_mt5_c_extension() is False

    monkeypatch.setitem(sys.modules, "MetaTrader5", SimpleNamespace(_core=SimpleNamespace(__file__="fake.py")))
    assert proto.is_native_mt5_c_extension() is False

    # .pyd path with mocked attribute (not BuiltinFunctionType) -> False
    fake_pyd_mod = SimpleNamespace(_core=SimpleNamespace(__file__="C:/mt5/_core.cp314-win_amd64.pyd"))
    for attr in proto._NATIVE_MT5_ATTRS:
        setattr(fake_pyd_mod, attr, len)  # builtin len
    fake_pyd_mod.copy_rates_from_pos = lambda *_a: None
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_pyd_mod)
    assert proto.is_native_mt5_c_extension() is False

    # .pyd path with all BuiltinFunctionType attrs -> True
    fake_pyd_mod.copy_rates_from_pos = len
    assert proto.is_native_mt5_c_extension() is True
