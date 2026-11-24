"""Full statement and branch coverage tests for monika.core.serialization.fast_json."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

import monika.core.serialization.fast_json as fast_json


def test_fast_json_normalization_serializers_and_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(fast_json.is_orjson_available(), bool)

    normalized = fast_json._normalize_json_value(
        {
            "nan": float("nan"),
            "inf": float("inf"),
            "ok": 1.5,
            "lst": [1, float("-inf"), (2, float("nan"), "x")],
        }
    )
    assert normalized == {"nan": None, "inf": None, "ok": 1.5, "lst": [1, None, [2, None, "x"]]}

    class HasToDict:
        def to_dict(self) -> dict[str, int]:
            return {"td": 1}

    class HasDict:
        def dict(self) -> dict[str, int]:
            return {"d": 2}

    uid = UUID("12345678-1234-5678-1234-567812345678")
    assert fast_json.default_serializer(datetime(2026, 1, 1, 12, 0)) == "2026-01-01T12:00:00"
    assert fast_json.default_serializer(date(2026, 1, 2)) == "2026-01-02"
    assert fast_json.default_serializer(Path("foo/bar")) == str(Path("foo/bar"))
    assert fast_json.default_serializer(Decimal("12.34")) == "12.34"
    assert set(fast_json.default_serializer({"a", "b"})) == {"a", "b"}
    assert fast_json.default_serializer(uid) == str(uid)
    assert fast_json.default_serializer(HasToDict()) == {"td": 1}
    assert fast_json.default_serializer(HasDict()) == {"d": 2}
    with pytest.raises(TypeError, match="not serializable"):
        fast_json.default_serializer(object())

    # orjson path with sort_keys & indent & NaN fallback & bytes/str loads
    raw = fast_json.dumps({"b": 1, "a": HasToDict()}, sort_keys=True, indent=2)
    assert fast_json.loads(raw) == {"a": {"td": 1}, "b": 1}
    assert fast_json.loads(raw.encode("utf-8")) == {"a": {"td": 1}, "b": 1}

    # Force stdlib json fallback on dumps_bytes and loads (even when orjson is None or raises)
    monkeypatch.setattr(fast_json, "orjson", None)
    b = fast_json.dumps_bytes({"x": float("nan"), "p": Path("abc")}, sort_keys=True, indent=2)
    assert b'"x": null' in b
    assert fast_json.loads('{"k": 1}') == {"k": 1}
    assert fast_json.loads(b'{"k": 2}') == {"k": 2}

    monkeypatch.undo()

    # Force orjson.dumps / orjson.loads raising exception to test fallback suppression branch
    class FailingOrjson:
        OPT_NON_STR_KEYS = 1
        OPT_SERIALIZE_NUMPY = 2
        OPT_UTC_Z = 4
        OPT_SORT_KEYS = 8
        OPT_INDENT_2 = 16

        def dumps(self, *_a: object, **_kw: object) -> bytes:
            raise ValueError("orjson dumps error")

        def loads(self, *_a: object, **_kw: object) -> object:
            raise ValueError("orjson loads error")

    monkeypatch.setattr(fast_json, "orjson", FailingOrjson())
    assert fast_json.dumps_bytes({"a": 1}, option=0) == b'{"a": 1}'
    fb = fast_json.dumps_bytes({"x": float("inf")}, sort_keys=False, indent=None)
    assert fb == b'{"x": null}'
    assert fast_json.loads('{"z": 3}') == {"z": 3}
    assert fast_json.loads(b'{"z": 4}') == {"z": 4}
    monkeypatch.undo()

    import importlib
    import sys

    monkeypatch.setitem(sys.modules, "orjson", None)
    try:
        reloaded = importlib.reload(fast_json)
        assert reloaded.is_orjson_available() is False
    finally:
        monkeypatch.undo()
        importlib.reload(fast_json)
