"""Scalar/boolean parsing and uncertainty statistics for Decision Model primitives."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import math
import re
from typing import TYPE_CHECKING, Any, Protocol

import msgspec
from typesafe_sdk import Answer, NoulAnswer, SystemOneResponse as DecisionResponse, Usage

_VALID_KEY_CHARS_RE = re.compile(r"[^A-Za-z0-9_-]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")
_MAX_DECISION_KEY_LEN = 64


def safe_finite_float(value: Any) -> float | None:
    """Return finite float for numeric/string scalars while rejecting bool/NaN/Inf."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except TypeError, ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def extract_binary_prob(
    result: Mapping[str, Any] | None,
    key: str,
    *,
    default_if_true: float = 0.85,
    default_if_false: float = 0.15,
) -> float | None:
    """Extract scalar probability for `key` from `_noul_probs` or fall back to boolean encoding."""
    if not isinstance(result, Mapping):
        return None
    noul_probs = result.get("_noul_probs")
    if isinstance(noul_probs, Mapping) and key in noul_probs:
        rp = noul_probs[key]
        if not isinstance(rp, bool) and isinstance(rp, (int, float)) and math.isfinite(float(rp)):
            return max(0.0, min(1.0, float(rp)))
    if key not in result or result.get(key) is None:
        return None
    val = result.get(key)
    if isinstance(val, str) and val.strip().lower() == "indeterminate":
        return 0.5
    if not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val)):
        return max(0.0, min(1.0, float(val)))
    return default_if_true if parse_noul_bool(val, default=False) else default_if_false


def parse_noul_bool(val: Any, default: bool = False) -> bool:
    """Safely parse boolean/Noul values without treating string 'NO' as truthy."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        f_val = float(val)
        return (f_val >= 0.5) if math.isfinite(f_val) else default
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "yes", "1", "y"):
            return True
        if low in ("false", "no", "0", "n", ""):
            return False
    return default


def shannon_entropy(probs: Sequence[float] | Mapping[Any, float]) -> float:
    """Compute base-2 Shannon entropy (bits) over a probability distribution."""
    raw_vals = list(probs.values()) if isinstance(probs, Mapping) else list(probs)
    clean_vals: list[float] = []
    for p in raw_vals:
        if isinstance(p, (int, float)) and not isinstance(p, bool) and math.isfinite(float(p)) and float(p) > 0.0:
            clean_vals.append(float(p))
    total = sum(clean_vals)
    if total <= 0.0:
        return 0.0
    h = 0.0
    for p in clean_vals:
        pn = p / total
        if pn > 1e-12:
            h -= pn * math.log2(pn)
    return h


def score_distribution_stats(probs_map: Mapping[Any, float] | None) -> tuple[float, float, bool]:
    """Compute (expected_score, std_dev, is_bimodal) from a Score probabilities map."""
    if not probs_map:
        return 0.0, 0.0, False
    items: list[tuple[float, float]] = []
    for k, v in probs_map.items():
        if isinstance(k, bool) or isinstance(v, bool):
            continue
        try:
            kf = float(k)
            vf = float(v)
        except ValueError, TypeError:
            continue
        if math.isfinite(kf) and math.isfinite(vf) and vf > 0.0:
            items.append((kf, vf))
    total = sum(p for _, p in items)
    if total <= 0.0:
        return 0.0, 0.0, False
    norm = [(x, p / total) for x, p in items]
    mean = sum(x * p for x, p in norm)
    var = sum(((x - mean) ** 2) * p for x, p in norm)
    std = math.sqrt(max(0.0, var))
    xs = [x for x, _ in norm]
    lo_x, hi_x = min(xs), max(xs)
    span = hi_x - lo_x
    p_low = sum(p for x, p in norm if x <= lo_x + 0.25 * span)
    p_high = sum(p for x, p in norm if x >= hi_x - 0.25 * span)
    is_bimodal = span >= 2.0 and p_low >= 0.25 and p_high >= 0.25
    return mean, std, is_bimodal


def sanitize_decision_question_key(raw_key: str, used: set[str]) -> str:
    """Normalize a question key to unique 1..64 ASCII `[A-Za-z0-9_-]+` characters."""
    text = str(raw_key or "")
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", _VALID_KEY_CHARS_RE.sub("_", text)).strip("_-")
    if not cleaned:
        cleaned = "q_key"
    if len(cleaned) <= _MAX_DECISION_KEY_LEN and cleaned not in used:
        used.add(cleaned)
        return cleaned
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    candidate = f"{cleaned[:55]}_{digest}"
    counter = 1
    while candidate in used:
        suffix = f"_{digest}_{counter}"
        candidate = f"{cleaned[: max(1, _MAX_DECISION_KEY_LEN - len(suffix))]}{suffix}"
        counter += 1
    used.add(candidate)
    return candidate


def sanitize_decision_question_map(questions: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Sanitize all question keys to wire-safe identifiers and return `(sanitized_map, wire_to_orig)`."""
    used: set[str] = set()
    sanitized: dict[str, Any] = {}
    wire_to_orig: dict[str, str] = {}
    for orig_key, q_val in questions.items():
        orig_str = str(orig_key)
        wire_key = sanitize_decision_question_key(orig_str, used)
        sanitized[wire_key] = q_val
        wire_to_orig[wire_key] = orig_str
    return sanitized, wire_to_orig


def _remap_keyed_collection(container: Any, wire_to_orig: Mapping[str, str]) -> Any:
    if isinstance(container, Mapping):
        return {wire_to_orig.get(str(k), str(k)): v for k, v in container.items()}
    if isinstance(container, list):
        return [wire_to_orig.get(str(item), str(item)) for item in container]
    return container


def remap_sanitized_decision_answers(parsed: Any, wire_to_orig: Mapping[str, str]) -> Any:
    """Restore original caller keys from wire-sanitized keys on DecisionResponse or dict payloads."""
    if not wire_to_orig or all(k == v for k, v in wire_to_orig.items()):
        return parsed
    if isinstance(parsed, Mapping):
        remapped: dict[str, Any] = {}
        meta_keys = {
            "_noul_probs",
            "_confidences",
            "_probabilities",
            "_score_spread_confidences",
            "_score_stds",
            "_entropies",
            "_bimodal_questions",
            "_indeterminate_questions",
        }
        for k, v in parsed.items():
            ks = str(k)
            if ks in meta_keys:
                remapped[ks] = _remap_keyed_collection(v, wire_to_orig)
            elif ks.startswith("_"):
                remapped[ks] = v
            else:
                remapped[wire_to_orig.get(ks, ks)] = v
        return remapped
    answers = getattr(parsed, "answers", None)
    if isinstance(answers, Mapping):
        remapped_ans = {wire_to_orig.get(str(k), str(k)): v for k, v in answers.items()}
        boxes = getattr(parsed, "boxes", None)
        kwargs: dict[str, Any] = {
            "model": getattr(parsed, "model", ""),
            "answers": remapped_ans,
            "usage": getattr(parsed, "usage", None),
        }
        if isinstance(boxes, Mapping) and boxes:
            kwargs["boxes"] = {wire_to_orig.get(str(k), str(k)): v for k, v in boxes.items()}
        return type(parsed)(**kwargs)
    return parsed


def is_score_uncertain(
    result: Mapping[str, Any] | None,
    key: str,
    *,
    min_spread_confidence: float = 0.50,
    missing_is_uncertain: bool = True,
) -> bool:
    """Return True when a Score answer is missing, bimodal, or below `min_spread_confidence`."""
    if not isinstance(result, Mapping):
        return True
    bimodal = result.get("_bimodal_questions")
    if isinstance(bimodal, Sequence) and not isinstance(bimodal, (str, bytes)) and key in bimodal:
        return True
    spread_map = result.get("_score_spread_confidences")
    conf_map = spread_map if isinstance(spread_map, Mapping) and key in spread_map else result.get("_confidences")
    if not isinstance(conf_map, Mapping):
        return bool(missing_is_uncertain)
    conf = safe_finite_float(conf_map.get(key))
    if conf is None:
        return bool(missing_is_uncertain)
    return conf < float(min_spread_confidence)


class BoxAnswer(msgspec.Struct, frozen=True, kw_only=True):
    """Spatial/interval bounding-box answer emitted by Jev 1.14 `box` primitive."""

    box: Any
    confidence: float = 1.0
    label: str = ""


def _build_rich_decision_models(
    noul_base: type[object],
    response_base: type[object],
) -> tuple[type[object], type[object]]:
    """Build RichNoulAnswer and RichDecisionResponse for msgspec (0.6.x) or pydantic (0.7.x+) SDK bases."""
    if issubclass(noul_base, msgspec.Struct) and issubclass(response_base, msgspec.Struct):

        class _MsgspecRichNoulAnswer(noul_base, frozen=True, kw_only=True):
            confidence: float | None = None

        class _MsgspecRichDecisionResponse(response_base, frozen=True, kw_only=True):
            boxes: dict[str, BoxAnswer] = msgspec.field(default_factory=dict)

        _MsgspecRichNoulAnswer.__name__ = "RichNoulAnswer"
        _MsgspecRichNoulAnswer.__qualname__ = "RichNoulAnswer"
        _MsgspecRichDecisionResponse.__name__ = "RichDecisionResponse"
        _MsgspecRichDecisionResponse.__qualname__ = "RichDecisionResponse"
        return _MsgspecRichNoulAnswer, _MsgspecRichDecisionResponse

    from pydantic import BaseModel, ConfigDict, PrivateAttr

    if not (issubclass(noul_base, BaseModel) and issubclass(response_base, BaseModel)):
        raise TypeError("Decision SDK bases must subclass msgspec.Struct or pydantic.BaseModel.")

    class _PydanticRichNoulAnswer(noul_base):
        model_config = ConfigDict(frozen=True)
        confidence: float | None = None

    class _PydanticRichDecisionResponse(response_base):
        model_config = ConfigDict(frozen=True)
        _extra_boxes: dict[str, BoxAnswer] = PrivateAttr(default_factory=dict)

        def __init__(self, *, boxes: dict[str, BoxAnswer] | None = None, **data: Any) -> None:
            super().__init__(**data)
            object.__setattr__(self, "_extra_boxes", dict(boxes) if boxes is not None else {})

        def get_boxes(self) -> dict[str, BoxAnswer]:
            return self._extra_boxes

    setattr(_PydanticRichDecisionResponse, "boxes", property(_PydanticRichDecisionResponse.get_boxes))
    _PydanticRichNoulAnswer.__name__ = "RichNoulAnswer"
    _PydanticRichNoulAnswer.__qualname__ = "RichNoulAnswer"
    _PydanticRichDecisionResponse.__name__ = "RichDecisionResponse"
    _PydanticRichDecisionResponse.__qualname__ = "RichDecisionResponse"
    return _PydanticRichNoulAnswer, _PydanticRichDecisionResponse


if TYPE_CHECKING:

    class _RichNoulCtor(Protocol):
        def __call__(self, *, noul: float, confidence: float | None = None) -> NoulAnswer:
            raise AssertionError("TYPE_CHECKING only")

    class _RichDecisionResponseCtor(Protocol):
        def __call__(
            self,
            *,
            model: str,
            answers: Mapping[str, Answer],
            usage: Usage,
            boxes: dict[str, BoxAnswer] | None = None,
        ) -> DecisionResponse:
            raise AssertionError("TYPE_CHECKING only")

    RichNoulAnswer: _RichNoulCtor
    RichDecisionResponse: _RichDecisionResponseCtor

else:
    RichNoulAnswer, RichDecisionResponse = _build_rich_decision_models(NoulAnswer, DecisionResponse)


__all__ = [
    "BoxAnswer",
    "RichDecisionResponse",
    "RichNoulAnswer",
    "_build_rich_decision_models",
    "extract_binary_prob",
    "is_score_uncertain",
    "parse_noul_bool",
    "remap_sanitized_decision_answers",
    "safe_finite_float",
    "sanitize_decision_question_key",
    "sanitize_decision_question_map",
    "score_distribution_stats",
    "shannon_entropy",
]
