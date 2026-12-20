"""Zero-migration Decision confidence & model metadata persistence helper for news classification."""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
from typing import Any


def resolve_classifier_model_name(classifier: Any) -> str:
    """Resolve canonical model name from classifier client without assuming attribute presence."""
    for attr in ("resolved_model", "model", "model_name"):
        val = getattr(classifier, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "gemini-decision-2"


def attach_decision_classification_metadata(
    news_item: Any,
    item_result: Mapping[str, Any],
    classifier: Any,
) -> None:
    """Merge decision_confidence and decision_model into NewsItem.metadata_json without clobbering existing keys."""
    existing_raw = getattr(news_item, "metadata_json", None)
    meta: dict[str, Any] = {}
    if isinstance(existing_raw, str) and existing_raw.strip():
        try:
            parsed = json.loads(existing_raw)
            if isinstance(parsed, dict):
                meta = dict(parsed)
        except ValueError, TypeError:
            meta = {}

    raw_conf = item_result.get("confidence")
    if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool) and math.isfinite(float(raw_conf)):
        meta["decision_confidence"] = round(max(0.0, min(1.0, float(raw_conf))), 4)
    raw_model = item_result.get("decision_model")
    meta["decision_model"] = (
        raw_model.strip()
        if isinstance(raw_model, str) and raw_model.strip()
        else resolve_classifier_model_name(classifier)
    )
    news_item.metadata_json = json.dumps(meta, ensure_ascii=False)


def apply_resolved_classification_item(
    news_item: Any,
    item_result: Mapping[str, Any],
    classifier: Any,
) -> bool:
    """Apply validated classification fields and calibrator metadata to a NewsItem. Returns False if NONE."""
    impact = str(item_result.get("impact", "LOW") or "LOW")
    if impact == "NONE":
        news_item.impact = "NONE"
        return False

    news_item.impact = impact
    sentiments = list(item_result.get("sentiments") or [])
    mag = str(item_result.get("surprise_magnitude", "none") or "none")
    if mag != "none":
        sentiments.append(f"SURPRISE_{mag.upper()}")
    if sentiments:
        news_item.sentiment = ",".join(str(s) for s in sentiments)

    classified_currencies = item_result.get("currencies") or []
    if classified_currencies:
        existing = set((news_item.currency_tags or "").split(","))
        merged = existing | {str(c) for c in classified_currencies}
        news_item.currency_tags = ",".join(c for c in merged if c)

    key_dp = item_result.get("key_data_point")
    if isinstance(key_dp, str) and key_dp:
        news_item.key_data_point = key_dp[:300]

    attach_decision_classification_metadata(news_item, item_result, classifier)
    return True


__all__ = [
    "apply_resolved_classification_item",
    "attach_decision_classification_metadata",
    "resolve_classifier_model_name",
]
