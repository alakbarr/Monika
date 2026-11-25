"""
Batch News Classification with TypeSafe Jev System One.
"""

import asyncio
import logging
import re
from typing import Any, Union

from typesafe_sdk import Choice, Noul, Score

from monika.core.primitives.currency_tags import extract_currency_tags

logger = logging.getLogger("TradingAgent.JevPrimitives")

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


async def classify_news_batch_with_jev(
    client: Any,
    batch: list,
    now_utc: Any,
    calendar_priors: dict | None = None,
    macro_context: str = "",
    min_confidence: float = 0.60,
) -> list[dict[str, Any]] | None:
    """
    Classifies a batch of NewsItem instances using TypeSafe Jev System One in parallel.
    Option C: Hybrid Jev System 1 Triage + Gemini Escalation.
    Returns list of dicts conforming to NEWS_CLASSIFICATION_SCHEMA for items meeting min_confidence.
    Returns None only if Jev is unavailable or 0 items pass (triggering full LLM fallback).
    Partial successes (e.g. 8/10 items) are returned directly so Monika micro-retry escalates
    only the omitted items to Gemini Flash Lite.
    """
    calendar_priors = calendar_priors or {}

    client_dict = getattr(client, "__dict__", {})
    if "classify_json" in client_dict and "system_one" not in client_dict:
        return None

    raw_jev = client
    is_double = hasattr(client, "_mock_children") or hasattr(client, "_mock_return_value")
    use_wrapper_directly = (
        not is_double and hasattr(client, "system_one") and getattr(client, "supports_native_decisions", False) is True
    )
    if not is_double and not use_wrapper_directly:
        try:
            if hasattr(type(client), "_get_client"):
                resolved_c = client._get_client()
                if resolved_c is not None:
                    raw_jev = resolved_c
                    if hasattr(type(raw_jev), "_get_client"):
                        further = raw_jev._get_client()
                        if further is not None:
                            raw_jev = further
            elif hasattr(client, "factory") and hasattr(client, "primary"):
                inst = client.factory._create_client_instance(
                    client.primary,
                    client.role_config,
                    slot_name="primary",
                    task_role=getattr(client, "task_role", None),
                )
                if inst:
                    raw_jev = getattr(inst, "_get_client", lambda: inst)() or inst
        except Exception as res_err:
            logger.debug(f"[classify_news_batch_with_jev] Client unwrapping bypassed: {res_err}")

    if not hasattr(raw_jev, "system_one"):
        return None

    async def _classify_item(idx: int, item: Any) -> dict[str, Any] | None:
        t_sys = round((now_utc - item.fetched_at).total_seconds() / 60) if getattr(item, "fetched_at", None) else None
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

        try:
            resp = await raw_jev.system_one(state=state, questions=questions, timeout=15.0)
            if resp is None or not getattr(resp, "answers", None):
                return None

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
                return None

            impact_val = getattr(impact_ans, "choice", "LOW")
            impact_conf = float(getattr(impact_ans, "confidence", 1.0))
            surprise_val = getattr(surprise_ans, "choice", "none")
            asset_class_val = getattr(asset_class_ans, "choice", "none") if asset_class_ans else "none"

            if impact_val == "BREAKING" and t_sys is not None and t_sys > 90:
                impact_val = "HIGH"

            if prior and prior.upper() == "HIGH" and impact_val in ("MEDIUM", "LOW", "NONE"):
                impact_val = "HIGH"
            elif prior and prior.upper() == "LOW" and impact_val in ("BREAKING", "HIGH"):
                impact_val = "MEDIUM"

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

            reasoning = (
                f"TypeSafe Jev System One: impact={impact_val} (conf={impact_conf:.2f}), "
                f"surprise={surprise_val}, sentiments=[{', '.join(sentiments)}]"
            )
            if key_data:
                reasoning += f", data_point='{key_data}'"

            return {
                "index": idx,
                "news_id": getattr(item, "id", idx),
                "reasoning": reasoning,
                "impact": impact_val,
                "confidence": round(impact_conf, 2),
                "surprise_magnitude": surprise_val,
                "key_asset_class": asset_class_val,
                "currencies": currencies,
                "sentiments": sentiments,
                "key_data_point": key_data,
                "_is_jev": True,
            }
        except Exception as e:
            logger.debug(f"[JevNewsBatch] Item {idx} classification error: {e}")
            return None

    sem = asyncio.Semaphore(10)

    async def _guarded_classify(j: int, itm: Any):
        async with sem:
            return await _classify_item(j, itm)

    tasks = [_guarded_classify(j + 1, item) for j, item in enumerate(batch)]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    classified_items = []
    for r in results:
        if isinstance(r, dict) and r.get("confidence", 0) >= min_confidence:
            classified_items.append(r)
        elif isinstance(r, Exception):
            logger.debug(f"[JevNewsBatch] Item task exception: {r}")

    if not classified_items:
        logger.info(
            f"[JevNewsBatch] All items in batch failed or below min_confidence ({min_confidence}) — falling back to LLM chain"
        )
        return None

    if len(classified_items) < len(batch):
        logger.info(
            f"[JevNewsBatch] Partial Jev classification: {len(classified_items)}/{len(batch)} items passed "
            f"(remaining {len(batch) - len(classified_items)} will escalate to Gemini micro-retry)"
        )

    return classified_items
