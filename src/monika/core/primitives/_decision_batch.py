"""
Batch News Classification with Decision Models.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import logging
import re
import time
from typing import Any, Union

from typesafe_sdk import Choice, Noul, Score

from monika.core.primitives.async_locks import LoopBoundAsyncLock
from monika.core.primitives.currency_tags import extract_currency_tags

logger = logging.getLogger("TradingAgent.DecisionPrimitives")

_DATA_POINT_REGEX = re.compile(
    r"(?:"
    r"(?:(?:actual|reported)\s*)?[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?:\s*(?:bps|bp|points|[kKmMbBtT]))?"
    r"\s*(?:vs\.?|against)\s*"
    r"(?:(?:forecast|expected|consensus|prior|exp)\s*)?"
    r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?:\s*(?:bps|bp|points|[kKmMbBtT]))?(?:\s*(?:expected|forecast|consensus|prior|exp))?"
    r"|"
    r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?:\s*(?:bps|bp|points|[kKmMbBtT]))?\s*(?:expected|exp)\b"
    r"|"
    r"(?:beats|misses)(?:\s*by)?\s*[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?:\s*(?:bps|bp|points|[kKmMbBtT]))?"
    r")",
    re.IGNORECASE,
)

_MONIKA_ASSETS = ["USD", "EUR", "GBP", "JPY", "AUD", "XAU", "XTI", "BTC"]

_SHARED_NEWS_RUBRIC = (
    "Impact: BREAKING=immediate shock/war threat/emergency CB move/flash crash; "
    "HIGH=Tier-1 data(CPI/NFP/GDP)/major CB guidance shift/multi-asset catalyst; "
    "MEDIUM=routine or in-line data/earnings/single-stock update; "
    "LOW=minor administrative/secondary stat; NONE=noise/commentary/recap. "
    "Surprise: actual vs consensus forecast (non-data=none)."
)

_IMPACT_CRITERIA = {
    "BREAKING": "Immediate shock: war threat, emergency rate move, flash crash, major geopolitical escalation",
    "HIGH": "Tier-1/2 scheduled macro data (CPI/NFP/GDP), major CB guidance shift, multi-asset catalyst",
    "MEDIUM": "Routine or in-line data, corporate earnings, single-stock/sector update",
    "LOW": "Minor update, diplomatic talk without binding policy, secondary stat",
    "NONE": "Noise, commentary without data, scheduling/recap, clickbait",
}
_SURPRISE_CRITERIA = {
    "none": "Non-data news or data matching forecast",
    "small": "Minor deviation from consensus",
    "moderate": "Notable deviation from consensus",
    "large": "Major surprise (>2 sigma)",
}
_CB_CRITERIA = {
    "hawkish": "Tighter policy, rate hike, delayed cuts, QT",
    "dovish": "Looser policy, rate cut, stimulus, easing, QE",
    "none": "Neutral or unrelated to central bank policy",
}
_INFLATION_CRITERIA = {
    "inflationary": "Raises inflation pressure (hot CPI/wages/energy)",
    "disinflationary": "Lowers inflation pressure (cool CPI/wages/oil)",
    "none": "Neutral or unrelated to inflation",
}
_ASSET_CLASS_CRITERIA = {
    "forex": "FX pair / central bank / labor / inflation",
    "commodity": "Oil, gold, metals, energy",
    "index": "Equity index / sector rotation",
    "crypto": "Bitcoin / cryptocurrency",
    "cross_asset": "Broad multi-asset risk move",
    "none": "No clear asset class",
}


def _evaluate_impact_confidence(
    impact_val: str,
    impact_conf: float,
    probabilities: Any,
    min_confidence: float,
    *,
    allow_urgent_tail_veto: bool = True,
    urgent_tail_threshold: float = 0.20,
) -> tuple[bool, float, str]:
    """Evaluate Decision Model impact confidence with asymmetric fail-closed safety.

    BREAKING/HIGH always require raw confidence >= min_confidence, and any
    non-urgent prediction carrying >= urgent_tail_threshold (default 0.20)
    combined HIGH+BREAKING probability mass fails closed for Generation Model
    escalation (unless explicitly capped by a LOW calendar prior). Clear LOW/NONE
    tails with P(LOW)+P(NONE) >= 0.80 and P(HIGH)+P(BREAKING) < 0.10 are accepted directly.
    """
    probs_upper: dict[str, float] = {}
    if isinstance(probabilities, dict):
        for k, v in probabilities.items():
            try:
                probs_upper[str(k).upper()] = float(v)
            except TypeError, ValueError:
                continue

    eff_urgent_thresh = max(0.05, min(0.50, float(urgent_tail_threshold)))
    p_urgent = probs_upper.get("HIGH", 0.0) + probs_upper.get("BREAKING", 0.0)
    if allow_urgent_tail_veto and impact_val not in ("BREAKING", "HIGH") and p_urgent >= eff_urgent_thresh:
        return (False, impact_conf, f"{impact_val}@{impact_conf:.2f}(urgent_tail={p_urgent:.2f})")

    if impact_conf >= min_confidence:
        return (True, impact_conf, "")

    if impact_val in ("LOW", "NONE") and probs_upper:
        p_low_none = probs_upper.get("LOW", 0.0) + probs_upper.get("NONE", 0.0)
        if p_low_none >= 0.80 and p_urgent < 0.10:
            effective_conf = max(impact_conf, min(1.0, p_low_none))
            return (True, effective_conf, f"tail_low_none={p_low_none:.2f}, raw_conf={impact_conf:.2f}")

    return (False, impact_conf, f"{impact_val}@{impact_conf:.2f}")


def _extract_item_context(
    idx: int,
    item: Any,
    now_utc: Any,
    calendar_priors: dict[int, str],
) -> tuple[list[str], list[str], str, int | None, str | None]:
    """Extract asset tags, currencies, full text, age in minutes, and calendar prior for one item."""
    t_sys = round((now_utc - item.fetched_at).total_seconds() / 60) if getattr(item, "fetched_at", None) else None
    prior = calendar_priors.get(idx)
    full_text = f"{item.title or ''} {item.summary or ''}"
    tags_str = extract_currency_tags(full_text)
    detected_assets: list[str] = []
    if tags_str:
        for t in tags_str.split(","):
            c_clean = t.strip().upper()
            if c_clean in _MONIKA_ASSETS and c_clean not in detected_assets:
                detected_assets.append(c_clean)
    currencies = detected_assets if detected_assets else ["NON"]
    return detected_assets, currencies, full_text, t_sys, (str(prior) if prior else None)


def _noul(inst: str, t: str, f: str) -> Noul:
    return Noul(instructions=inst, criteria={"true": t, "false": f})


def _build_news_item_questions(
    prefix: str,
    item_anchor: str,
    detected_assets: list[str],
) -> dict[str, Union[Choice, Score, Noul]]:
    """Build typed closed-set questions for one news item, optionally prefixed and anchored."""
    anchor_pfx = f"[{item_anchor}] " if item_anchor else ""
    questions: dict[str, Union[Choice, Score, Noul]] = {
        f"{prefix}impact": Choice(
            instructions=f"{anchor_pfx}Classify market impact level (FX, Gold, Oil, Crypto, Equities):",
            criteria=_IMPACT_CRITERIA,
        ),
        f"{prefix}surprise_magnitude": Choice(
            instructions=f"{anchor_pfx}Estimate data surprise vs forecast (non-data=none):",
            criteria=_SURPRISE_CRITERIA,
        ),
        f"{prefix}cb_stance": Choice(
            instructions=f"{anchor_pfx}Central bank monetary policy stance:",
            criteria=_CB_CRITERIA,
        ),
        f"{prefix}inflation_impact": Choice(
            instructions=f"{anchor_pfx}Direct impact on inflation expectations:",
            criteria=_INFLATION_CRITERIA,
        ),
        f"{prefix}is_fresh_catalyst": _noul(
            f"{anchor_pfx}Does this introduce a genuinely new unpriced market catalyst?",
            "New unpriced surprise/shift.",
            "Recap, preview, or priced-in.",
        ),
        f"{prefix}is_deescalation": _noul(
            f"{anchor_pfx}Does this signal de-escalation of active market/geopolitical tension?",
            "Ceasefire, rollback, or relief.",
            "Ongoing tension or routine.",
        ),
        f"{prefix}is_risk_off": _noul(
            f"{anchor_pfx}Does this trigger risk-off flight to safety?",
            "Flight into USD/JPY/Gold/Treasuries.",
            "Neutral, routine, or risk-on.",
        ),
        f"{prefix}is_risk_on": _noul(
            f"{anchor_pfx}Does this trigger risk-on market optimism?",
            "Stimulus/relief lifting risk assets.",
            "Neutral, routine, or risk-off.",
        ),
        f"{prefix}is_geopolitical_risk": _noul(
            f"{anchor_pfx}Does this indicate active war, sanctions, or heightened geopolitical risk?",
            "Conflict, chokepoint, or sanctions.",
            "Routine diplomacy or macro data.",
        ),
        f"{prefix}key_asset_classes": Choice(
            instructions=f"{anchor_pfx}Primary asset class directly impacted:",
            criteria=_ASSET_CLASS_CRITERIA,
        ),
    }
    for asset in detected_assets[:5]:
        questions[f"{prefix}bias_{asset}"] = Choice(
            instructions=f"{anchor_pfx}Directional impact on {asset}:",
            criteria={
                "bullish": f"Bullish / Strengthening {asset}",
                "bearish": f"Bearish / Weakening {asset}",
                "neutral": f"Neutral or negligible bias on {asset}",
            },
        )
    return questions


def _score_item_answers(
    *,
    idx: int,
    item: Any,
    answers: dict[str, Any],
    prefix: str,
    detected_assets: list[str],
    currencies: list[str],
    full_text: str,
    t_sys: int | None,
    prior: str | None,
    min_confidence: float,
    urgent_tail_threshold: float = 0.20,
) -> tuple[str, dict[str, Any] | None, str]:
    """Validate and normalize DecisionResponse answers for a single news item (fail-closed)."""
    impact_ans = answers.get(f"{prefix}impact")
    surprise_ans = answers.get(f"{prefix}surprise_magnitude")
    if not (impact_ans and surprise_ans):
        return ("empty", None, f"item_{idx}_missing_required_answers")

    cb_ans = answers.get(f"{prefix}cb_stance")
    inf_ans = answers.get(f"{prefix}inflation_impact")
    fresh_ans = answers.get(f"{prefix}is_fresh_catalyst")
    deesc_ans = answers.get(f"{prefix}is_deescalation")
    risk_off_ans = answers.get(f"{prefix}is_risk_off")
    risk_on_ans = answers.get(f"{prefix}is_risk_on")
    geo_ans = answers.get(f"{prefix}is_geopolitical_risk")
    asset_class_ans = answers.get(f"{prefix}key_asset_classes")

    raw_impact_val = getattr(impact_ans, "choice", "LOW")
    impact_val = raw_impact_val
    impact_conf = float(getattr(impact_ans, "confidence", 1.0))
    impact_probs = getattr(impact_ans, "probabilities", None)
    surprise_val = getattr(surprise_ans, "choice", "none")
    asset_class_val = getattr(asset_class_ans, "choice", "none") if asset_class_ans else "none"

    if impact_val == "BREAKING" and t_sys is not None and t_sys > 90:
        impact_val = "HIGH"

    if prior and prior.upper() == "HIGH" and impact_val in ("MEDIUM", "LOW", "NONE"):
        impact_val = "HIGH"
    elif prior and prior.upper() == "LOW" and impact_val in ("BREAKING", "HIGH"):
        impact_val = "MEDIUM"

    prior_low_capped = bool(prior and prior.upper() == "LOW" and raw_impact_val in ("BREAKING", "HIGH"))
    passed_conf, effective_conf, conf_note = _evaluate_impact_confidence(
        impact_val,
        impact_conf,
        impact_probs,
        min_confidence,
        allow_urgent_tail_veto=not prior_low_capped,
        urgent_tail_threshold=urgent_tail_threshold,
    )
    if not passed_conf:
        return ("low_conf", None, conf_note)

    sentiments: list[str] = []
    for asset in detected_assets[:5]:
        bias_ans = answers.get(f"{prefix}bias_{asset}")
        if bias_ans:
            b_choice = getattr(bias_ans, "choice", "").lower()
            b_conf = float(getattr(bias_ans, "confidence", 1.0))
            if b_conf >= 0.50:
                if b_choice == "bullish":
                    sentiments.append(f"BULLISH_{asset}")
                elif b_choice == "bearish":
                    sentiments.append(f"BEARISH_{asset}")

    if cb_ans:
        cb_choice = getattr(cb_ans, "choice", "").lower()
        if cb_choice == "hawkish":
            sentiments.append("HAWKISH")
        elif cb_choice == "dovish":
            sentiments.append("DOVISH")

    if inf_ans:
        inf_choice = getattr(inf_ans, "choice", "").lower()
        if inf_choice == "inflationary":
            sentiments.append("INFLATIONARY")
        elif inf_choice == "disinflationary":
            sentiments.append("DISINFLATIONARY")

    if geo_ans and getattr(geo_ans, "noul", 0.0) > 0.65:
        sentiments.append("GEOPOLITICAL_RISK")
    if fresh_ans and getattr(fresh_ans, "noul", 0.0) > 0.65:
        sentiments.append("FRESH_CATALYST")
    if deesc_ans and getattr(deesc_ans, "noul", 0.0) > 0.65:
        sentiments.append("DEESCALATION_RELIEF")

    r_off = getattr(risk_off_ans, "noul", 0.0) if risk_off_ans else 0.0
    r_on = getattr(risk_on_ans, "noul", 0.0) if risk_on_ans else 0.0
    if r_off > 0.65 and r_off >= r_on:
        sentiments.append("RISK_OFF")
    elif r_on > 0.65 and r_on > r_off:
        sentiments.append("RISK_ON")

    if not sentiments:
        sentiments.append("NEUTRAL")

    key_data = ""
    if surprise_val in ("small", "moderate", "large") and impact_val in ("BREAKING", "HIGH", "MEDIUM"):
        match = _DATA_POINT_REGEX.search(full_text)
        if match:
            key_data = match.group(0).strip()[:200]

    conf_detail = f"conf={effective_conf:.2f}, {conf_note}" if conf_note else f"conf={effective_conf:.2f}"
    reasoning = (
        f"Decision Model: impact={impact_val} ({conf_detail}), "
        f"surprise={surprise_val}, sentiments=[{', '.join(sentiments)}]"
    )
    if key_data:
        reasoning += f", data_point='{key_data}'"

    return (
        "passed",
        {
            "index": idx,
            "news_id": getattr(item, "id", idx),
            "reasoning": reasoning,
            "impact": impact_val,
            "confidence": round(effective_conf, 2),
            "surprise_magnitude": surprise_val,
            "key_asset_class": asset_class_val,
            "currencies": currencies,
            "sentiments": sentiments,
            "key_data_point": key_data,
            "_is_decision_model": True,
        },
        "",
    )


def _is_fatal_rate_limit_error(exc: Exception) -> bool:
    """Return True when an exception signals upstream pool exhaustion / QPS burst."""
    if bool(getattr(exc, "all_keys_exhausted", False)):
        return True
    status = getattr(exc, "status", None) or getattr(exc, "status_code", None)
    if status == 429:
        return True
    msg = str(exc).lower()
    return any(tok in msg for tok in ("qps_burst", "query-per-second", "qps limit"))


def _resolve_raw_decision_client(client: Any) -> Any | None:
    """Unwrap FallbackClientWrapper/factory wrappers to a client implementing decide()."""
    client_dict = getattr(client, "__dict__", {})
    if "classify_json" in client_dict and "decide" not in client_dict:
        return None
    if getattr(client, "supports_native_decisions", None) is False:
        return None

    raw_decision_client = client
    is_double = hasattr(client, "_mock_children") or hasattr(client, "_mock_return_value")
    use_wrapper_directly = (
        not is_double and hasattr(client, "decide") and getattr(client, "supports_native_decisions", False) is True
    )
    if not is_double and not use_wrapper_directly:
        try:
            if hasattr(type(client), "_get_client"):
                resolved_c = client._get_client()
                if resolved_c is not None:
                    raw_decision_client = resolved_c
                    if not hasattr(raw_decision_client, "decide") and hasattr(type(raw_decision_client), "_get_client"):
                        further = raw_decision_client._get_client()
                        if further is not None:
                            raw_decision_client = further
            elif hasattr(client, "factory") and hasattr(client, "primary"):
                inst = client.factory._create_client_instance(
                    client.primary,
                    client.role_config,
                    slot_name="primary",
                    task_role=getattr(client, "task_role", None),
                )
                if inst:
                    raw_decision_client = (
                        inst if hasattr(inst, "decide") else (getattr(inst, "_get_client", lambda: inst)() or inst)
                    )
        except Exception as res_err:
            logger.debug(f"[classify_news_batch_with_decision_model] Client unwrapping bypassed: {res_err}")

    if (
        not hasattr(raw_decision_client, "decide")
        or getattr(raw_decision_client, "supports_native_decisions", None) is False
    ):
        return None
    return raw_decision_client


def _effective_news_chunk_size(raw_decision_client: Any, requested_chunk_size: int) -> int:
    """Resolve optimal news batch chunk size: 12 on Gemini D1, auto-capped <= 3 on Jev/TypeSafe."""
    req = max(1, min(int(requested_chunk_size or 12), 20))
    model_str = str(
        getattr(raw_decision_client, "resolved_model", None) or getattr(raw_decision_client, "model", None) or ""
    ).lower()
    prov_str = str(getattr(raw_decision_client, "provider_name", None) or "").lower()
    if any(tok in model_str for tok in ("jev", "opencode", "typesafe")) or prov_str in ("typesafe", "opencode"):
        return min(req, 3)
    return req


async def _run_multi_item_chunks(
    *,
    raw_decision_client: Any,
    batch: list[Any],
    now_utc: Any,
    calendar_priors: dict[int, str],
    macro_context: str,
    min_confidence: float,
    per_item_timeout: float,
    eff_pacing: float,
    chunk_size: int,
    urgent_tail_threshold: float = 0.20,
) -> list[tuple[str, dict[str, Any] | None, str]]:
    """Classify news items in grouped multi-item decision payloads to prevent QPS_BURST."""
    all_results: list[tuple[str, dict[str, Any] | None, str]] = []
    eff_chunk = _effective_news_chunk_size(raw_decision_client, chunk_size)
    call_timeout = max(per_item_timeout, 25.0)

    for chunk_start in range(0, len(batch), eff_chunk):
        if chunk_start > 0 and eff_pacing > 0.0:
            await asyncio.sleep(eff_pacing)

        chunk = batch[chunk_start : chunk_start + eff_chunk]
        items_payload: list[dict[str, Any]] = []
        questions: dict[str, Union[Choice, Score, Noul]] = {}
        item_meta: list[tuple[int, Any, list[str], list[str], str, int | None, str | None]] = []

        try:
            for pos, item in enumerate(chunk, start=1):
                global_idx = chunk_start + pos
                detected_assets, currencies, full_text, t_sys, prior = _extract_item_context(
                    global_idx, item, now_utc, calendar_priors
                )
                title_clean = str(item.title or "")[:300]
                items_payload.append(
                    {
                        "item_num": pos,
                        "news_id": getattr(item, "id", global_idx),
                        "source": str(getattr(item, "source", "") or "")[:60],
                        "title": title_clean,
                        "summary": str(item.summary or "")[:600],
                        "time_in_system_minutes": t_sys,
                        "calendar_prior_impact": prior,
                    }
                )
                anchor = f"Item #{pos}: {title_clean[:70]}" if title_clean else f"Item #{pos}"
                questions.update(_build_news_item_questions(f"i{pos}_", anchor, detected_assets))
                item_meta.append((global_idx, item, detected_assets, currencies, full_text, t_sys, prior))

            state: dict[str, Any] = {
                "rubric": _SHARED_NEWS_RUBRIC,
                "batch_size": len(chunk),
                "items": items_payload,
            }
            if macro_context:
                state["macro_context"] = macro_context[:300]

            resp = await raw_decision_client.decide(state=state, questions=questions, timeout=call_timeout)
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {str(exc)[:120]}"
            logger.debug(f"[DecisionNewsBatch] Multi-item chunk error: {err_msg}")
            for _ in chunk:
                all_results.append(("error", None, err_msg))
            if _is_fatal_rate_limit_error(exc):
                break
            continue

        answers = getattr(resp, "answers", None) if resp is not None else None
        if not answers or not isinstance(answers, dict):
            for pos in range(1, len(chunk) + 1):
                all_results.append(("empty", None, f"item_{chunk_start + pos}_empty_response"))
            continue

        for pos, (global_idx, item, detected_assets, currencies, full_text, t_sys, prior) in enumerate(
            item_meta, start=1
        ):
            all_results.append(
                _score_item_answers(
                    idx=global_idx,
                    item=item,
                    answers=answers,
                    prefix=f"i{pos}_",
                    detected_assets=detected_assets,
                    currencies=currencies,
                    full_text=full_text,
                    t_sys=t_sys,
                    prior=prior,
                    min_confidence=min_confidence,
                    urgent_tail_threshold=urgent_tail_threshold,
                )
            )

    return all_results


async def classify_news_batch_with_decision_model(
    client: Any,
    batch: list,
    now_utc: Any,
    calendar_priors: dict | None = None,
    macro_context: str = "",
    min_confidence: float = 0.60,
    max_concurrency: int = 2,
    per_item_timeout: float = 20.0,
    batch_timeout_seconds: float | None = None,
    pacing_seconds: float = 0.0,
    *,
    multi_item_batch: bool = False,
    multi_item_chunk_size: int = 12,
    urgent_tail_threshold: float = 0.20,
) -> list[dict[str, Any]] | None:
    """
    Classifies a batch of NewsItem instances using a Decision Model in parallel.
    Hybrid Decision Model triage + Generation Model escalation.
    Returns list of dicts conforming to NEWS_CLASSIFICATION_SCHEMA for items meeting min_confidence.
    Returns None only if Decision Model is unavailable or 0 items pass (triggering full Generation Model fallback).
    Partial successes (e.g. 8/10 items) are returned directly so Monika micro-retry escalates
    only the omitted items to a fast Generation Model.
    """
    priors_map = calendar_priors or {}
    raw_decision_client = _resolve_raw_decision_client(client)
    if raw_decision_client is None:
        return None
    if not batch:
        return None

    eff_pacing = max(0.0, float(pacing_seconds or 0.0))

    async def _execute_pass() -> list[tuple[str, dict[str, Any] | None, str]]:
        if multi_item_batch and len(batch) > 1:
            return await _run_multi_item_chunks(
                raw_decision_client=raw_decision_client,
                batch=batch,
                now_utc=now_utc,
                calendar_priors=priors_map,
                macro_context=macro_context,
                min_confidence=min_confidence,
                per_item_timeout=per_item_timeout,
                eff_pacing=eff_pacing,
                chunk_size=multi_item_chunk_size,
                urgent_tail_threshold=urgent_tail_threshold,
            )

        abort_event = asyncio.Event()

        async def _classify_item(idx: int, item: Any) -> tuple[str, dict[str, Any] | None, str]:
            try:
                detected_assets, currencies, full_text, t_sys, prior = _extract_item_context(
                    idx, item, now_utc, priors_map
                )
                title_clean = str(item.title or "")[:300]
                state = {
                    "news_id": getattr(item, "id", idx),
                    "source": str(getattr(item, "source", "") or "")[:60],
                    "title": title_clean,
                    "summary": str(item.summary or "")[:1000],
                    "time_in_system_minutes": t_sys,
                    "calendar_prior_impact": prior,
                    "macro_context": macro_context[:500] if macro_context else None,
                }
                anchor = title_clean[:70] if title_clean else ""
                questions = _build_news_item_questions("", anchor, detected_assets)
                resp = await raw_decision_client.decide(state=state, questions=questions, timeout=per_item_timeout)
                if resp is None or not getattr(resp, "answers", None):
                    return ("empty", None, f"item_{idx}_empty_response")
                return _score_item_answers(
                    idx=idx,
                    item=item,
                    answers=resp.answers,
                    prefix="",
                    detected_assets=detected_assets,
                    currencies=currencies,
                    full_text=full_text,
                    t_sys=t_sys,
                    prior=prior,
                    min_confidence=min_confidence,
                    urgent_tail_threshold=urgent_tail_threshold,
                )
            except Exception as e:
                err_msg = f"{type(e).__name__}: {str(e)[:120]}"
                logger.debug(f"[DecisionNewsBatch] Item {idx} classification error: {err_msg}")
                if _is_fatal_rate_limit_error(e):
                    abort_event.set()
                return ("error", None, err_msg)

        eff_concurrency = max(1, min(int(max_concurrency or 2), 10))
        sem = asyncio.Semaphore(eff_concurrency)
        pace_lock = asyncio.Lock()
        last_dispatch_mono = 0.0

        async def _guarded_classify(j: int, itm: Any) -> tuple[str, dict[str, Any] | None, str]:
            nonlocal last_dispatch_mono
            if abort_event.is_set():
                return ("error", None, "aborted_rate_limit")
            async with sem:
                if abort_event.is_set():
                    return ("error", None, "aborted_rate_limit")
                if eff_pacing > 0.0:
                    async with pace_lock:
                        now_m = time.monotonic()
                        wait_for = eff_pacing - (now_m - last_dispatch_mono)
                        if last_dispatch_mono > 0.0 and wait_for > 0.0:
                            await asyncio.sleep(wait_for)
                        last_dispatch_mono = time.monotonic()
                    if abort_event.is_set():
                        return ("error", None, "aborted_rate_limit")
                return await _classify_item(j, itm)

        return list(await asyncio.gather(*[_guarded_classify(j + 1, item) for j, item in enumerate(batch)]))

    if batch_timeout_seconds is not None and batch_timeout_seconds > 0:
        try:
            async with asyncio.timeout(batch_timeout_seconds):
                results = await _execute_pass()
        except TimeoutError:
            logger.warning(
                f"[DecisionNewsBatch] Batch decision pass exceeded {batch_timeout_seconds:.1f}s timeout; "
                "falling back to Generation Model chain"
            )
            return None
    else:
        results = await _execute_pass()

    classified_items: list[dict[str, Any]] = []
    low_conf_reasons: list[str] = []
    error_reasons: list[str] = []
    empty_count = 0
    for status, payload, detail in results:
        if status == "passed" and payload is not None:
            classified_items.append(payload)
        elif status == "low_conf":
            low_conf_reasons.append(detail)
        elif status == "error":
            error_reasons.append(detail)
        else:
            empty_count += 1

    if error_reasons:
        logger.warning(
            f"[DecisionNewsBatch] {len(error_reasons)}/{len(batch)} item decision call(s) failed: {error_reasons[0]}"
        )

    if not classified_items:
        low_summary = f" [{', '.join(low_conf_reasons[:3])}]" if low_conf_reasons else ""
        logger.info(
            f"[DecisionNewsBatch] 0/{len(batch)} items passed "
            f"(low_conf={len(low_conf_reasons)}{low_summary}, errors={len(error_reasons)}, "
            f"empty={empty_count}, min_conf={min_confidence:.2f}) — falling back to Generation Model chain"
        )
        return None

    if len(classified_items) < len(batch):
        logger.info(
            f"[DecisionNewsBatch] Partial Decision Model classification: {len(classified_items)}/{len(batch)} items passed "
            f"(low_conf={len(low_conf_reasons)}, errors={len(error_reasons)}, empty={empty_count}; "
            f"remaining {len(batch) - len(classified_items)} will escalate to fast Generation Model micro-retry)"
        )

    return classified_items


@dataclass(frozen=True)
class BatchedDecisionResult:
    """Result container emitted by `run_batched_decision_items`."""

    items: list[dict[str, Any]]
    errors: list[str]


_BATCH_META_DICT_KEYS: tuple[str, ...] = (
    "_noul_probs",
    "_confidences",
    "_probabilities",
    "_score_spread_confidences",
    "_score_stds",
    "_entropies",
)
_BATCH_META_LIST_KEYS: tuple[str, ...] = ("_bimodal_questions", "_indeterminate_questions")


def _slice_item_decision_dict(raw_dict: Mapping[str, Any], wire_to_local: Mapping[str, str]) -> dict[str, Any]:
    """Extract per-item answer keys and probability/confidence metadata from a batched response dict."""
    out: dict[str, Any] = {}
    for wire_k, local_k in wire_to_local.items():
        if wire_k in raw_dict:
            out[local_k] = raw_dict[wire_k]
    for m_key in _BATCH_META_DICT_KEYS:
        sub = raw_dict.get(m_key)
        if isinstance(sub, Mapping):
            sliced = {wire_to_local[k]: v for k, v in sub.items() if k in wire_to_local}
            if sliced:
                out[m_key] = sliced
    for l_key in _BATCH_META_LIST_KEYS:
        raw_list = raw_dict.get(l_key)
        if isinstance(raw_list, (list, tuple, set)):
            remapped = [wire_to_local[k] for k in raw_list if k in wire_to_local]
            if remapped:
                out[l_key] = remapped
    return out


_BATCH_PACE_LOCK = LoopBoundAsyncLock()
_BATCH_LAST_TS: list[float] = [0.0]


async def run_batched_decision_items(
    *,
    items: Sequence[Any],
    client: Any,
    build_item_questions: Callable[[int, Any], Mapping[str, Any]],
    build_batch_state: Callable[[Sequence[Any]], Any],
    task_role: str,
    chunk_size: int = 12,
    timeout_seconds: float = 20.0,
    max_concurrency: int = 2,
    pacing_seconds: float = 0.0,
) -> BatchedDecisionResult:
    """SSOT batched multi-item Decision Model runner using `classify_json` with chunking and slicing."""
    total = len(items)
    if total == 0:
        return BatchedDecisionResult(items=[], errors=[])
    if client is None or not callable(getattr(client, "classify_json", None)):
        return BatchedDecisionResult(items=[{} for _ in range(total)], errors=["no_classify_json_client"])

    eff_chunk = _effective_news_chunk_size(client, chunk_size)
    chunks: list[tuple[int, Sequence[Any]]] = [
        (start, items[start : start + eff_chunk]) for start in range(0, total, eff_chunk)
    ]
    per_item: list[dict[str, Any]] = [{} for _ in range(total)]
    errors: list[str] = []
    sem = asyncio.Semaphore(max(1, int(max_concurrency)))
    eff_timeout = max(0.5, float(timeout_seconds))

    async def _run_chunk(start_idx: int, chunk_items: Sequence[Any]) -> None:
        questions: dict[str, Any] = {}
        item_key_maps: list[dict[str, str]] = []
        for local_offset, item in enumerate(chunk_items):
            local_num = local_offset + 1
            raw_qs = build_item_questions(local_num, item)
            w_to_l: dict[str, str] = {}
            prefixes = (f"i{local_num}_", f"c{local_num}_")
            for local_k, q_obj in raw_qs.items():
                lk = str(local_k)
                wire_k = lk if lk.startswith(prefixes) else f"i{local_num}__{lk}"
                questions[wire_k] = q_obj
                w_to_l[wire_k] = lk
            item_key_maps.append(w_to_l)

        state = build_batch_state(chunk_items)
        try:
            async with sem:
                if pacing_seconds > 0.0:
                    async with _BATCH_PACE_LOCK:
                        now_m = time.monotonic()
                        wait_s = max(0.0, _BATCH_LAST_TS[0] + pacing_seconds - now_m)
                        _BATCH_LAST_TS[0] = now_m + wait_s
                    if wait_s > 0.0:
                        await asyncio.sleep(wait_s)
                async with asyncio.timeout(eff_timeout):
                    raw_res = await client.classify_json(
                        prompt="",
                        state=state,
                        decision_questions=questions,
                        task_role=task_role,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors.append(f"chunk_{start_idx}:{type(exc).__name__}: {exc}")
            return

        if not isinstance(raw_res, Mapping) or not raw_res:
            errors.append(f"chunk_{start_idx}:empty_decision_response")
            return
        for local_offset, w_to_l in enumerate(item_key_maps):
            per_item[start_idx + local_offset] = _slice_item_decision_dict(raw_res, w_to_l)

    if len(chunks) == 1:
        await _run_chunk(chunks[0][0], chunks[0][1])
    else:
        async with asyncio.TaskGroup() as tg:
            for start_idx, chunk_items in chunks:
                tg.create_task(_run_chunk(start_idx, chunk_items))

    return BatchedDecisionResult(items=per_item, errors=errors)
