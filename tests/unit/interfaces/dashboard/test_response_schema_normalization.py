# ==============================================================================
# File: tests/unit/interfaces/dashboard/test_response_schema_normalization.py
# ==============================================================================

"""Comprehensive contract & fuzz tests across all dashboard ResponseSchema models."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Union, get_args, get_origin

import numpy as np
import orjson
from pydantic import BaseModel, Field, ValidationError
from pydantic_core import PydanticUndefined
import pytest

from monika.interfaces.dashboard import schemas as all_dash_schemas
from monika.interfaces.dashboard.schemas import (
    BaseSchema,
    BriefHistoryResponse,
    BriefItem,
    BriefStructuredPayload,
    ResponseSchema,
    SessionRenameRequest,
    SkillCatalogItem,
    TimesFMConeItem,
    TimesFMQuantiles,
)
from monika.interfaces.dashboard.schemas.system import _annotation_allows_none


class _SampleResponseModel(ResponseSchema):
    aliased_text: str = Field(default="ok", alias="aliasedKey")
    default_list: List[str] = Field(default_factory=list)
    nullable_float: Optional[float] = None
    default_float: float = 2.5
    required_float: float
    pipe_opt: str | None = None
    union_num: Union[int, float]
    iso_str: str = ""
    any_val: Any = None
    flag: bool = False


def test_response_schema_normalizer_branches() -> None:
    """Exercise all branches of _annotation_allows_none and ResponseSchema normalizer."""
    assert _annotation_allows_none(Any) is True
    assert _annotation_allows_none(type(None)) is True
    assert _annotation_allows_none(Optional[str]) is True
    assert _annotation_allows_none(str | None) is True
    assert _annotation_allows_none(str) is False

    # Non-mapping short-circuits to ValidationError cleanly
    with pytest.raises(ValidationError):
        _SampleResponseModel.model_validate("not-a-dict")

    now_dt = datetime(2026, 12, 9, 10, 30, tzinfo=timezone.utc)
    # Multi-field payload hits mut initialization + subsequent mut updates + alias + date + finite/nonfinite floats
    m1 = _SampleResponseModel.model_validate(
        {
            "aliasedKey": None,
            "default_list": None,
            "nullable_float": np.float32("nan"),
            "default_float": float("inf"),
            "required_float": float("-inf"),
            "pipe_opt": "present",
            "union_num": float("nan"),
            "iso_str": now_dt,
            "flag": True,
        }
    )
    assert m1.aliased_text == "ok"
    assert m1.default_list == []
    assert m1.nullable_float is None
    assert m1.default_float == 2.5
    assert m1.required_float == 0.0
    assert m1.iso_str == now_dt.isoformat()

    # Single-field triggers starting from date/float branches (covers independent mut is None checks)
    m2 = _SampleResponseModel.model_validate(
        {
            "required_float": float("nan"),
            "union_num": 5,
            "iso_str": date(2026, 12, 9),
        }
    )
    assert m2.required_float == 0.0
    assert m2.iso_str == "2026-12-09"

    m3 = _SampleResponseModel.model_validate(
        {
            "required_float": 1.25,
            "union_num": 3,
            "iso_str": date(2026, 12, 9),
        }
    )
    assert m3.required_float == 1.25 and m3.iso_str == "2026-12-09"


def test_brief_timesfm_and_skill_catalog_validators() -> None:
    """Exercise domain-specific response validators on Brief, TimesFM, and SkillCatalog."""
    with pytest.raises(ValidationError):
        BriefStructuredPayload.model_validate("not-a-mapping")

    # Pathological legacy BriefHistoryResponse matching and exceeding issue#1.md
    hist = BriefHistoryResponse.model_validate(
        {
            "total": None,
            "items": [
                {
                    "id": 1,
                    "content_markdown": None,
                    "structured": {
                        "key_upcoming_risks": None,
                        "currency_bias": None,
                        "confidence": float("nan"),
                    },
                    "confidence": float("nan"),
                },
                {
                    "id": 2,
                    "content_markdown": "Non-dict array structured",
                    "structured": [],
                    "confidence": 0.65,
                },
                {
                    "id": 3,
                    "content_markdown": "String risks & legacy risk_events",
                    "structured": {"key_upcoming_risks": "CPI", "risk_events": ["NFP"]},
                },
            ],
        }
    )
    assert hist.total == 0
    assert hist.items[0].content_markdown == ""
    assert hist.items[0].structured is not None
    assert hist.items[0].structured.key_upcoming_risks == []
    assert hist.items[0].structured.currency_bias == {}
    assert hist.items[0].confidence is None
    assert hist.items[1].structured is None
    assert hist.items[2].structured is not None
    assert hist.items[2].structured.key_upcoming_risks == [{"event": "CPI"}]

    # BriefStructuredPayload constructed from empty dict directly
    empty_b = BriefStructuredPayload.model_validate({})
    assert empty_b.currency_bias == {} and empty_b.key_upcoming_risks == []

    # TimesFMQuantiles & TimesFMConeItem
    q_bad = TimesFMQuantiles.model_validate({"q10": "not-list", "q50": [1.0, float("nan"), None, 2.0], "q90": None})
    assert q_bad.q10 == [] and q_bad.q50 == [1.0, 2.0] and q_bad.q90 == []
    cone = TimesFMConeItem.model_validate({"quantiles": "bad", "drift": np.float32("nan"), "horizon_steps": None})
    assert cone.quantiles is None and cone.drift == 0.0 and cone.horizon_steps == 12

    # SkillCatalogItem
    sk = SkillCatalogItem.model_validate(
        {
            "name": "macro_guard",
            "description": None,
            "tags": ["macro", None, "vix"],
            "markets": None,
            "requires_tools": "get_vix",
            "fallback_for_tools": [None, "get_dxy"],
            "consumers": "stage1",
        }
    )
    assert sk.description == ""
    assert sk.tags == ["macro", "vix"]
    assert sk.markets == []
    assert sk.requires_tools == ["get_vix"]
    assert sk.fallback_for_tools == ["get_dxy"]
    assert sk.consumers == ["stage1"]


def _dummy_required_value(ann: Any, depth: int = 0) -> Any:
    if depth > 4 or _annotation_allows_none(ann):
        return None
    origin = get_origin(ann)
    if origin is Literal:
        args = get_args(ann)
        return args[0] if args else "x"
    if origin is Union or type(ann).__name__ == "UnionType":
        for arg in get_args(ann):
            if arg is not type(None):
                return _dummy_required_value(arg, depth=depth + 1)
    if origin is list:
        return []
    if origin is dict:
        return {}
    if origin is tuple:
        return ()
    if ann is str:
        return "x"
    if ann is int:
        return 1
    if ann is float:
        return np.float32("nan")
    if ann is bool:
        return False
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        return _build_fuzz_payload(ann, depth=depth + 1)
    return None


def _build_fuzz_payload(model_cls: type[BaseModel], depth: int = 0) -> Dict[str, Any]:
    payload: Dict[str, Any] = {}
    for fname, finfo in model_cls.model_fields.items():
        key = finfo.alias or fname
        has_def = finfo.default is not PydanticUndefined or finfo.default_factory is not None
        if finfo.annotation in (float, Optional[float]):
            payload[key] = np.float32("nan")
        elif has_def:
            payload[key] = None
        else:
            payload[key] = _dummy_required_value(finfo.annotation, depth=depth + 1)
    return payload


def test_all_dashboard_response_schemas_inherit_and_fuzz_clean() -> None:
    """Every non-Request schema inherits ResponseSchema, leaves Request models strict, and serializes clean JSON."""
    checked_responses = 0
    for name in sorted(dir(all_dash_schemas)):
        obj = getattr(all_dash_schemas, name)
        if not (isinstance(obj, type) and issubclass(obj, BaseSchema) and obj not in (BaseSchema, ResponseSchema)):
            continue
        if name.endswith("Request"):
            assert not issubclass(obj, ResponseSchema), f"Request schema {name} must stay strict BaseSchema!"
            continue
        assert issubclass(obj, ResponseSchema), f"Response/Item schema {name} must inherit ResponseSchema!"
        payload = _build_fuzz_payload(obj)
        validated = obj.model_validate(payload)
        raw_bytes = orjson.dumps(validated.model_dump())
        assert b"NaN" not in raw_bytes and b"Infinity" not in raw_bytes
        checked_responses += 1

    assert checked_responses >= 230
    with pytest.raises(ValidationError):
        SessionRenameRequest.model_validate({"title": None})
