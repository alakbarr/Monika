"""
Batch News Classification with Decision Models.
"""

import asyncio
import logging
import re
import time
from typing import Any, Union

from typesafe_sdk import Choice, Noul, Score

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


def _evaluate_impact_confidence(
    impact_val: str,
    impact_conf: float,
    probabilities: Any,
    min_confidence: float,
    *,
    allow_urgent_tail_veto: bool = True,
) -> tuple[bool, float, str]:
    """Evaluate Decision Model impact confidence with asymmetric fail-closed safety.

    BREAKING/HIGH always require raw confidence >= min_confidence, and any
    non-urgent prediction carrying >=0.25 combined HIGH+BREAKING probability mass
    fails closed for Generation Model escalation (unless explicitly capped by a
    LOW calendar prior). Clear LOW/NONE tails with P(LOW)+P(NONE) >= 0.80 and
    P(HIGH)+P(BREAKING) < 0.10 are accepted directly.
    """
    probs_upper: dict[str, float] = {}
    if isinstance(probabilities, dict):
        for k, v in probabilities.items():
            try:
                probs_upper[str(k).upper()] = float(v)
            except TypeError, ValueError:
                continue

    p_urgent = probs_upper.get("HIGH", 0.0) + probs_upper.get("BREAKING", 0.0)
    if allow_urgent_tail_veto and impact_val not in ("BREAKING", "HIGH") and p_urgent >= 0.25:
        return (False, impact_conf, f"{impact_val}@{impact_conf:.2f}(urgent_tail={p_urgent:.2f})")

    if impact_conf >= min_confidence:
        return (True, impact_conf, "")

    if impact_val in ("LOW", "NONE") and probs_upper:
        p_low_none = probs_upper.get("LOW", 0.0) + probs_upper.get("NONE", 0.0)
        if p_low_none >= 0.80 and p_urgent < 0.10:
            effective_conf = max(impact_conf, min(1.0, p_low_none))
            return (True, effective_conf, f"tail_low_none={p_low_none:.2f}, raw_conf={impact_conf:.2f}")

    return (False, impact_conf, f"{impact_val}@{impact_conf:.2f}")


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
) -> list[dict[str, Any]] | None:
    """
    Classifies a batch of NewsItem instances using a Decision Model in parallel.
    Hybrid Decision Model triage + Generation Model escalation.
    Returns list of dicts conforming to NEWS_CLASSIFICATION_SCHEMA for items meeting min_confidence.
    Returns None only if Decision Model is unavailable or 0 items pass (triggering full Generation Model fallback).
    Partial successes (e.g. 8/10 items) are returned directly so Monika micro-retry escalates
    only the omitted items to a fast Generation Model.
    """
    calendar_priors = calendar_priors or {}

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

    async def _classify_item(idx: int, item: Any) -> tuple[str, dict[str, Any] | None, str]:
        try:
            t_sys = (
                round((now_utc - item.fetched_at).total_seconds() / 60) if getattr(item, "fetched_at", None) else None
            )
            prior = calendar_priors.get(idx)

            full_text = f"{item.title or ''} {item.summary or ''}"
            tags_str = extract_currency_tags(full_text)
            detected_assets = []
            if tags_str:
                for t in tags_str.split(","):
                    c_clean = t.strip().upper()
                    if c_clean in _MONIKA_ASSETS and c_clean not in detected_assets:
                        detected_assets.append(c_clean)

            currencies = detected_assets if detected_assets else ["NON"]

            state = {
                "news_id": getattr(item, "id", idx),
                "source": str(getattr(item, "source", "") or "")[:60],
                "title": str(item.title or "")[:300],
                "summary": str(item.summary or "")[:1000],
                "time_in_system_minutes": t_sys,
                "calendar_prior_impact": str(prior) if prior else None,
                "macro_context": macro_context[:500] if macro_context else None,
            }

            questions: dict[str, Union[Choice, Score, Noul]] = {
                "impact": Choice(
                    instructions="Classify the market impact level for financial trading (FX, Gold, Oil, Crypto, Equities):",
                    criteria={
                        "BREAKING": "Immediate market-moving shock: war ultimatums/threats, unexpected rate decision, major geopolitical escalation, flash crash, emergency policy announcement",
                        "HIGH": "Important scheduled data release (CPI, NFP, GDP), major policy speech with new guidance, significant multi-asset market catalyst",
                        "MEDIUM": "Notable development within expected range: routine economic statistics, corporate earnings, single-sector/stock updates (e.g. Boeing glitch, BofA sentiment)",
                        "LOW": "Minor updates with limited market impact: minor administrative meetings, diplomatic talk without binding policy, secondary statistics",
                        "NONE": "Noise, commentary without data, procedural scheduling (e.g. remarks ended), social media banter, clickbait",
                    },
                ),
                "surprise_magnitude": Choice(
                    instructions="For economic data releases only, estimate actual vs forecast surprise. For non-data news, choose none:",
                    criteria={
                        "none": "Non-data news (speeches, geopolitical, opinions) OR release matching expectations",
                        "small": "Minor deviation from consensus",
                        "moderate": "Notable deviation from consensus",
                        "large": "Major surprise deviation from consensus (>2 sigma)",
                    },
                ),
                "cb_stance": Choice(
                    instructions="What central bank monetary policy stance is conveyed by this item?",
                    criteria={
                        "hawkish": "Hawkish bias: tighter policy, interest rate hike, delayed rate cuts, fighting inflation, QT",
                        "dovish": "Dovish bias: looser policy, interest rate cut, economic stimulus, easing, QE",
                        "none": "Neutral, mixed, or not related to central bank policy decisions",
                    },
                ),
                "inflation_impact": Choice(
                    instructions="What is the direct impact on inflation expectations?",
                    criteria={
                        "inflationary": "Increases inflation pressure: CPI/PPI beat, rising wage growth, energy shock",
                        "disinflationary": "Decreases inflation pressure: CPI/PPI miss, cooling wages, falling commodities",
                        "none": "Neutral, mixed, or not related to inflation data",
                    },
                ),
                "is_fresh_catalyst": Noul(
                    instructions="Does this news introduce a genuinely new market catalyst not already priced in?"
                ),
                "is_deescalation": Noul(
                    instructions="Does this news represent de-escalation of active market/geopolitical tension?"
                ),
                "is_risk_off": Noul(instructions="Does this news trigger risk-off flight to safety sentiment?"),
                "is_risk_on": Noul(instructions="Does this news trigger risk-on optimism in financial markets?"),
                "is_geopolitical_risk": Noul(
                    instructions="Does this news indicate active geopolitical conflict, war, sanctions, or heightened geopolitical risk?"
                ),
                "key_asset_classes": Choice(
                    instructions="Which asset class is MOST directly impacted by this news?",
                    criteria={
                        "forex": "Major/minor currency pair directly affected — central bank, employment, inflation data",
                        "commodity": "Oil, gold, or other commodity directly mentioned or impacted",
                        "index": "Equity index directly affected — tech earnings, sector rotation, risk appetite shift",
                        "crypto": "Bitcoin or cryptocurrency markets directly affected",
                        "cross_asset": "Multiple asset classes equally impacted — e.g. broad risk-off event",
                        "none": "No clear asset class directly impacted",
                    },
                ),
            }

            for asset in detected_assets[:5]:
                questions[f"bias_{asset}"] = Choice(
                    instructions=f"What is the directional price/strength impact on {asset} from this news?",
                    criteria={
                        "bullish": f"Bullish / Strengthening {asset}",
                        "bearish": f"Bearish / Weakening {asset}",
                        "neutral": f"Neutral, mixed, or negligible directional bias on {asset}",
                    },
                )

            resp = await raw_decision_client.decide(state=state, questions=questions, timeout=per_item_timeout)
            if resp is None or not getattr(resp, "answers", None):
                return ("empty", None, f"item_{idx}_empty_response")

            impact_ans = resp.answers.get("impact")
            surprise_ans = resp.answers.get("surprise_magnitude")
            cb_ans = resp.answers.get("cb_stance")
            inf_ans = resp.answers.get("inflation_impact")
            fresh_ans = resp.answers.get("is_fresh_catalyst")
            deesc_ans = resp.answers.get("is_deescalation")
            risk_off_ans = resp.answers.get("is_risk_off")
            risk_on_ans = resp.answers.get("is_risk_on")
            geo_ans = resp.answers.get("is_geopolitical_risk")
            asset_class_ans = resp.answers.get("key_asset_classes")

            if not (impact_ans and surprise_ans):
                return ("empty", None, f"item_{idx}_missing_required_answers")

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
            )
            if not passed_conf:
                return ("low_conf", None, conf_note)

            sentiments: list[str] = []

            for asset in detected_assets[:5]:
                bias_ans = resp.answers.get(f"bias_{asset}")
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
        except Exception as e:
            err_msg = f"{type(e).__name__}: {str(e)[:120]}"
            logger.debug(f"[DecisionNewsBatch] Item {idx} classification error: {err_msg}")
            return ("error", None, err_msg)

    eff_concurrency = max(1, min(int(max_concurrency or 2), 10))
    sem = asyncio.Semaphore(eff_concurrency)
    eff_pacing = max(0.0, float(pacing_seconds or 0.0))
    pace_lock = asyncio.Lock()
    last_dispatch_mono = 0.0

    async def _guarded_classify(j: int, itm: Any) -> tuple[str, dict[str, Any] | None, str]:
        nonlocal last_dispatch_mono
        async with sem:
            if eff_pacing > 0.0:
                async with pace_lock:
                    now_m = time.monotonic()
                    wait_for = eff_pacing - (now_m - last_dispatch_mono)
                    if last_dispatch_mono > 0.0 and wait_for > 0.0:
                        await asyncio.sleep(wait_for)
                    last_dispatch_mono = time.monotonic()
            return await _classify_item(j, itm)

    tasks = [_guarded_classify(j + 1, item) for j, item in enumerate(batch)]
    if batch_timeout_seconds is not None and batch_timeout_seconds > 0:
        try:
            async with asyncio.timeout(batch_timeout_seconds):
                results = await asyncio.gather(*tasks)
        except TimeoutError:
            logger.warning(
                f"[DecisionNewsBatch] Batch decision pass exceeded {batch_timeout_seconds:.1f}s timeout; "
                "falling back to Generation Model chain"
            )
            return None
    else:
        results = await asyncio.gather(*tasks)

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
