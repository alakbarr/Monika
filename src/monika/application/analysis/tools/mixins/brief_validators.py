# ==============================================================================
# File: application/analysis/tools/mixins/brief_validators.py
# ==============================================================================

"""
Completeness, anchoring, empirical data point, and cross-currency priced-in
validation functions for Stage 1 Fundamental Brief submission.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, List

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.mixins.base import logger
from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort


def _default_get_tool_submission_store() -> ToolSubmissionStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_submission_store", ToolSubmissionStorePort)


async def validate_fundamental_brief_completeness(
    executor: Any,
    inp: dict,
    store_getter: Callable[[], ToolSubmissionStorePort] = _default_get_tool_submission_store,
) -> list[str]:
    """Check if fundamental brief contains all required analysis components."""
    errors = []
    narrative = inp.get("macro_narrative", "").lower()

    # Check DXY explicitly
    if "dxy" not in narrative and "dollar index" not in narrative and "usd" not in narrative:
        errors.append("MISSING_DXY_ANALYSIS: You must explicitly mention DXY and its implications.")
    if "get_dxy" not in executor.effective_called_tools:
        dxy_uncertain = (
            "dxy uncertain" in narrative or "dxy unavailable" in narrative or "dollar uncertain" in narrative
        )
        if not dxy_uncertain:
            errors.append("MISSING_TOOL: You MUST call 'get_dxy' before submitting the fundamental brief.")

    # Check VIX explicitly
    if (
        "vix" not in narrative
        and "risk sentiment" not in narrative
        and "risk-on" not in narrative
        and "risk-off" not in narrative
    ):
        errors.append("MISSING_VIX_ANALYSIS: You must explicitly mention VIX or Risk Sentiment.")
    if "get_vix" not in executor.effective_called_tools:
        vix_uncertain = (
            "vix uncertain" in narrative or "vix unavailable" in narrative or "sentiment uncertain" in narrative
        )
        if not vix_uncertain:
            errors.append("MISSING_TOOL: You MUST call 'get_vix' before submitting the fundamental brief.")

    # Check Currency Bias completeness
    bias = inp.get("currency_bias", {})
    required = ["USD", "EUR", "GBP", "JPY", "AUD", "XAU"]
    asset_universe = executor.settings.get("trading", {}).get("asset_universe", [])
    if "XTIUSD" in asset_universe:
        required.append("OIL")
    if "BTCUSD" in asset_universe:
        required.append("BTC")
    missing_bias = [c for c in required if c not in bias]
    if missing_bias:
        errors.append(
            f"MISSING_CURRENCY_BIAS: Parameter 'currency_bias' must be a JSON object with explicit "
            f"'bullish', 'bearish', or 'neutral' values for all 8 single-code keys. "
            f"Missing keys: {', '.join(missing_bias)}."
        )

    non_neutral_currencies = [c for c, b in bias.items() if b != "neutral"]
    neutral_currencies = [c for c, b in bias.items() if b == "neutral"]
    invalidation_map = inp.get("invalidation_conditions", {})
    missing_invalidation = [c for c in non_neutral_currencies if c not in invalidation_map]
    if missing_invalidation:
        errors.append(
            f"MISSING_INVALIDATION: Directional currencies (non-neutral) MUST specify explicit invalidation_conditions. Missing conditions for: {missing_invalidation}."
        )
    is_weekend_now = clock.now().weekday() >= 5
    if not is_weekend_now and len(neutral_currencies) >= 6:
        missing_neutral_inv = [c for c in neutral_currencies if c not in invalidation_map]
        if len(missing_neutral_inv) > 2:
            errors.append(
                f"LAZY_NEUTRAL_BIAS_EVASION: Classified >= 6 currencies as 'neutral' ({neutral_currencies}) "
                f"without specifying invalidation_conditions (range breakout thresholds) for {missing_neutral_inv}. "
                f"A neutral stance is not a shortcut to bypass boundary validation: provide explicit range parameters in invalidation_conditions."
            )

    weak_invalidation = []
    for c in non_neutral_currencies:
        cond_text = str(invalidation_map.get(c, ""))
        has_number = any(ch.isdigit() for ch in cond_text)
        if cond_text and (len(cond_text) < 40 or not has_number):
            weak_invalidation.append(c)
    if weak_invalidation:
        errors.append(
            f"WEAK_INVALIDATION: invalidation_conditions for {weak_invalidation} are too generic "
            f"or lack specific price levels/numerical data (REQUIRED: >= 40 characters with concrete numerical anchors). "
            f"Institutional standard example: 'Bearish {weak_invalidation[0]} bias invalidated if price breaks above 78.50 OR inventory draw exceeds 3.5M barrels'."
        )

    # Semantic price validation for both per_asset_macro_matrix AND invalidation_conditions
    items_to_check: List[tuple[str, str, str]] = []  # (source_label, asset_key, text)
    matrix = inp.get("per_asset_macro_matrix", {})
    if isinstance(matrix, dict):
        for sym, sym_info in matrix.items():
            if isinstance(sym_info, dict):
                inv_text = str(sym_info.get("invalidation_level", ""))
                if inv_text:
                    items_to_check.append(("per_asset_macro_matrix", sym, inv_text))

    inv_conditions = inp.get("invalidation_conditions", {})
    if isinstance(inv_conditions, dict):
        for ccy_key, ccy_text in inv_conditions.items():
            if isinstance(ccy_text, str) and ccy_text.strip():
                items_to_check.append(("invalidation_conditions", ccy_key, ccy_text))

    if items_to_check:
        ccy_to_pair = {
            "XAU": "XAUUSD",
            "GOLD": "XAUUSD",
            "OIL": "XTIUSD",
            "WTI": "XTIUSD",
            "BRENT": "XTIUSD",
            "BTC": "BTCUSD",
            "EUR": "EURUSD",
            "GBP": "GBPUSD",
            "AUD": "AUDUSD",
            "JPY": "USDJPY",
        }

        NON_PRICE_UNITS = re.compile(
            r"^(?:%|pct\b|percent\b|bps\b|bp\b|basis\s+points?\b|"
            r"vix\b|mn\b|m\b|b\b|billion\b|million\b|barrels?\b|bpd\b|mbpd\b|"
            r"contracts?\b|lots?\b|odds\b|prob\b|probability\b|shares?\b|"
            r"outflows?\b|inflows?\b|days?\b|hours?\b|h\b|d\b|mo\b|yr\b|years?\b|"
            r"rsi\b|points?\b|pts\b)",
            re.IGNORECASE,
        )

        EXTERNAL_METRIC_KEYWORDS = {
            "vix",
            "dxy",
            "us10y",
            "10y",
            "yield",
            "rate",
            "rates",
            "spread",
            "rsi",
            "ma",
            "ema",
            "odds",
            "prob",
            "probability",
            "inventory",
            "barrel",
            "barrels",
            "bpd",
            "mbpd",
            "draw",
            "build",
            "flows",
            "cme",
            "fedwatch",
            "outflows",
            "inflows",
        }

        PRICE_REGEX = re.compile(
            r"(?:(?:price|spot|level|closes?|breaks?|trades?|crosses?|drops?|falls?|rises?|d1\s+close|h4\s+close|h1\s+close)"
            r"\s*(?:at|of|above|below|>\s*|<\s*)?\s*|\$)"
            r"([0-9]{1,6}(?:,[0-9]{3})*(?:\.[0-9]+)?)",
            re.IGNORECASE,
        )

        for source_label, key, text in items_to_check:
            lookup_sym = ccy_to_pair.get(key.upper(), key.upper())
            if key.upper() == "USD" and lookup_sym == "USD":
                continue
            text_lower = text.lower()
            if any(kw in text_lower for kw in ("dxy", "dollar index", "yield", "bps", "fed funds", "cut rates")):
                continue

            candidate_prices: List[float] = []

            clean_text = text.strip()
            if re.match(r"^\$?[0-9]{1,6}(?:,[0-9]{3})*(?:\.[0-9]+)?$", clean_text):
                cand = float(clean_text.replace("$", "").replace(",", ""))
                if cand > 0:
                    candidate_prices.append(cand)

            if not candidate_prices:
                for m in PRICE_REGEX.finditer(text):
                    raw_val = m.group(1).replace(",", "")
                    val = float(raw_val)

                    suffix = text[m.end() : m.end() + 25].strip()
                    if NON_PRICE_UNITS.match(suffix):
                        continue

                    prefix_start = max(0, m.start() - 35)
                    prefix_words = set(re.findall(r"\b[a-z0-9]+\b", text_lower[prefix_start : m.start()]))
                    if prefix_words & EXTERNAL_METRIC_KEYWORDS:
                        if any(
                            w in prefix_words
                            for w in (
                                "vix",
                                "us10y",
                                "yield",
                                "rsi",
                                "odds",
                                "prob",
                                "inventory",
                                "barrel",
                                "draw",
                                "build",
                                "outflows",
                            )
                        ):
                            continue

                    if val > 0:
                        candidate_prices.append(val)

            if not candidate_prices:
                continue

            last_px_row = await store_getter().get_latest_symbol_close(symbol=lookup_sym, tx=executor.session)
            if last_px_row and last_px_row > 0:
                last_px = float(last_px_row)
                has_grounded = any(
                    (abs(clean_px - last_px) / last_px) <= 0.25
                    for clean_px in candidate_prices
                    if not (clean_px <= 50.0 and last_px > 500)
                )
                if not has_grounded:
                    for clean_px in candidate_prices:
                        if clean_px <= 0 or (clean_px <= 50.0 and last_px > 500):
                            continue
                        deviation = abs(clean_px - last_px) / last_px
                        errors.append(
                            f"INVALIDATION_PRICE_HALLUCINATION: {source_label} for {key} ({lookup_sym}) cites "
                            f"price {clean_px:.2f}, which deviates {deviation:.1%} (>25%) from current "
                            f"spot price {last_px:.2f}. Ground your invalidation on actual market quotes."
                        )
                        break

    confidence_map = inp.get("currency_confidence", {})
    missing_conf = [c for c in non_neutral_currencies if c not in confidence_map]
    if missing_conf:
        errors.append(
            f"MISSING_CONFIDENCE: Directional currencies MUST specify currency_confidence (0.0-1.0). Missing for: {missing_conf}."
        )

    if not inp.get("strongest_counter_thesis"):
        errors.append("MISSING_COUNTER_THESIS: A substantiated strongest_counter_thesis is REQUIRED.")
    elif len(inp.get("strongest_counter_thesis", "")) < 50:
        errors.append(
            "WEAK_COUNTER_THESIS: strongest_counter_thesis is too brief (REQUIRED: >= 50 characters). Detail specific macro data catalysts and falsifiable risk scenarios that would invalidate your thesis."
        )

    # Check priced_in_assessment completeness
    pi = inp.get("priced_in_assessment", {})
    if not pi:
        errors.append(
            "MISSING_PRICED_IN: Parameter 'priced_in_assessment' cannot be empty. Ground analysis in empirical data from get_cot_report and get_fedwatch_probabilities."
        )
    else:
        is_weekend = clock.now().weekday() >= 5
        has_cot = pi.get("cot_positioning_percentile") is not None
        has_retail = pi.get("retail_sentiment_percentile") is not None
        has_crypto_sentiment = (
            pi.get("funding_rate") is not None
            or pi.get("fear_greed_score") is not None
            or pi.get("crypto_sentiment") is not None
        )

        if not has_cot and not has_retail and not (is_weekend and (has_crypto_sentiment or pi.get("dominant_driver"))):
            try:
                from monika.application.analysis.calculators.macro_priced_in_calculator import (
                    calculate_macro_priced_in_baseline,
                )

                baseline = await calculate_macro_priced_in_baseline(executor.session)
                if baseline.get("cot_positioning_percentile") is not None:
                    pi["cot_positioning_percentile"] = baseline["cot_positioning_percentile"]
                    has_cot = True
                    logger.info(
                        f"Auto-filled cot_positioning_percentile={baseline['cot_positioning_percentile']} from baseline"
                    )
            except Exception as _pi_err:
                logger.debug(f"Auto-fill baseline failed: {_pi_err}")

        if not has_cot and not has_retail and not (is_weekend and (has_crypto_sentiment or pi.get("dominant_driver"))):
            errors.append(
                "INCOMPLETE_PRICED_IN: Must include verified quantitative positioning metrics (e.g. cot_positioning_percentile or retail_sentiment_percentile) retrieved from analytical tools."
            )
        if not pi.get("sell_the_news_risk"):
            errors.append(
                "INCOMPLETE_PRICED_IN: Parameter 'sell_the_news_risk' is required ('high', 'medium', 'low', or 'not_applicable')."
            )

        if pi.get("priced_in_score", 0) >= 8:
            dominant_driver_text = (pi.get("dominant_driver") or "").upper()
            currency_conf = inp.get("currency_confidence", {})
            for cur, conf in currency_conf.items():
                if cur in dominant_driver_text and conf > 0.65:
                    errors.append(
                        f"PRICED_IN_CONFIDENCE_MISMATCH: priced_in_score={pi.get('priced_in_score')} (fully priced in) for driver citing {cur}, but currency_confidence[{cur}]={conf} remains elevated. When market expectations are largely priced in, directional conviction must be tempered (<= 0.60) UNLESS explicitly justified by an unpriced catalyst in macro_narrative."
                    )

    return errors


async def check_anchoring_and_require_justification(
    executor: Any, current_bias: dict, justification_map: dict
) -> list[str]:
    from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

    sticky_currencies = await BriefContaminationGuard.get_sticky_currencies(executor.session)
    if not sticky_currencies:
        return []

    is_weekend = clock.now().weekday() >= 5
    errors = []
    justification_map = justification_map or {}
    sticky_summary = ", ".join(f"{c}='{b}'" for c, b in sorted(sticky_currencies.items()))
    for currency, sticky_bias in sticky_currencies.items():
        current = current_bias.get(currency)
        if current and current == sticky_bias:
            just = justification_map.get(currency, "")
            has_number = any(ch.isdigit() for ch in just)
            weekend_ref = is_weekend and any(
                w in just.lower() for w in ["weekend", "tutup", "closed", "jumat", "friday"]
            )
            if currency not in justification_map or len(just) < 15 or (not has_number and not weekend_ref):
                errors.append(
                    f"ANCHORING_RISK: {currency} bias ('{sticky_bias}') has persisted across >= 4 consecutive cycles. "
                    f"bias_continuity_justification['{currency}'] is missing, too brief, or lacks updated numerical evidence "
                    f"(REQUIRED: >= 15 characters citing live price levels, %, dates, or yield basis points). "
                    f"All active sticky biases requiring justification if maintained: [{sticky_summary}]."
                )
    return errors


async def validate_key_data_points(
    executor: Any,
    inp: dict,
    store_getter: Callable[[], ToolSubmissionStorePort] = _default_get_tool_submission_store,
) -> list[str]:
    """Cross-checks quantitative figures restated by the model against empirical tool outputs."""
    errors = []
    kdp = inp.get("key_data_points_used", {})
    if not kdp:
        return ["MISSING_DATA_ANCHORS: key_data_points_used is required."]
    try:
        real_dxy = await executor.execute("get_dxy", {"force_refresh": True})
        real_trend = str(real_dxy.get("trend_5d", "unknown")).lower()
        claimed_trend = str(kdp.get("dxy_trend_5d", "")).lower()
        if real_trend != "unknown":
            BULLISH_SET = {"bullish", "bull", "upward", "up", "uptrend", "strengthening", "rising", "positive"}
            BEARISH_SET = {"bearish", "bear", "downward", "down", "downtrend", "weakening", "falling", "negative"}
            NEUTRAL_SET = {"neutral", "flat", "sideways", "choppy", "mixed", "ranging"}

            real_is_bull = any(w in real_trend for w in BULLISH_SET)
            claimed_is_bull = any(w in claimed_trend for w in BULLISH_SET)
            real_is_bear = any(w in real_trend for w in BEARISH_SET)
            claimed_is_bear = any(w in claimed_trend for w in BEARISH_SET)
            real_is_neutral = any(w in real_trend for w in NEUTRAL_SET)
            claimed_is_neutral = any(w in claimed_trend for w in NEUTRAL_SET)

            match = (
                (real_is_bull and claimed_is_bull)
                or (real_is_bear and claimed_is_bear)
                or (real_is_neutral and claimed_is_neutral)
                or real_is_neutral
                or (real_trend in claimed_trend)
            )
            if not match:
                errors.append(
                    f"DATA_MISMATCH: Restated DXY trend='{kdp.get('dxy_trend_5d')}', but verified empirical tool "
                    f"output indicates trend_5d='{real_trend}'. Re-verify get_dxy() output before resubmission."
                )
    except Exception as exc:
        logger.debug("Empirical DXY drift check skipped: %s", exc)
    try:
        real_vix = await executor.execute("get_vix", {"force_refresh": True})
        if not real_vix.get("error"):
            real_close = (real_vix.get("latest") or {}).get("close")
            claimed_close = kdp.get("vix_close")
            if real_close is not None and claimed_close is not None:
                try:
                    rc = float(real_close)
                    cc = float(claimed_close)
                    if rc > 5.0 and abs(cc - rc) > 1.0:
                        errors.append(
                            f"DATA_MISMATCH: Claimed VIX={claimed_close}, but latest verified VIX "
                            f"close={real_close}. Re-verify reading from get_vix()."
                        )
                except (TypeError, ValueError) as exc:
                    logger.debug("VIX numeric comparison skipped: %s", exc)
    except Exception as exc:
        logger.debug("Empirical VIX check skipped: %s", exc)
    try:
        if kdp.get("fedwatch_dominant_pct") is not None:
            real_fw = await executor.execute("get_fedwatch_probabilities", {"force_refresh": True})
            meetings = real_fw.get("meetings", [])
            if meetings:
                all_meeting_dominant_probs = []
                for m in meetings:
                    probs_raw = m.get("probabilities", {})
                    if isinstance(probs_raw, dict) and "probabilities" in probs_raw:
                        probs = probs_raw.get("probabilities", {})
                    elif isinstance(probs_raw, dict):
                        probs = probs_raw
                    else:
                        probs = {}

                    m_max = max(
                        (
                            float(v.get("probability", 0))
                            for v in probs.values()
                            if isinstance(v, dict) and "probability" in v
                        ),
                        default=None,
                    )
                    if m_max is not None:
                        all_meeting_dominant_probs.append(m_max)

                try:
                    cb_exp = await executor.execute("get_central_bank_expectations", {})
                    fed_exp = (cb_exp.get("expectations") or {}).get("FED") or {}
                    fed_dom = fed_exp.get("dominant_probability_pct")
                    if fed_dom is not None:
                        all_meeting_dominant_probs.append(float(fed_dom))
                except Exception as exc:
                    logger.debug("FedWatch expectation probability parse skipped: %s", exc)

                if all_meeting_dominant_probs:
                    claimed = float(kdp.get("fedwatch_dominant_pct"))
                    min_diff = min(abs(claimed - p) for p in all_meeting_dominant_probs)
                    closest_prob = min(all_meeting_dominant_probs, key=lambda p: abs(claimed - p))
                    if min_diff > 8.0:
                        errors.append(
                            f"DATA_MISMATCH: Kamu menyatakan FedWatch dominant={claimed}% (Claimed FedWatch dominant={claimed}%), "
                            f"but nearest verified empirical probability terdekat={closest_prob}%. Re-verify get_fedwatch_probabilities() output."
                        )
    except Exception as exc:
        logger.debug("Empirical FedWatch check skipped: %s", exc)
    try:
        if kdp.get("fedwatch_repricing_delta_pct") is not None:
            real_fw_comp = await executor.execute(
                "get_fedwatch_probabilities", {"compare_hours_ago": 24, "force_refresh": True}
            )
            comparisons = real_fw_comp.get("comparisons", [])
            all_deltas = []
            for c in comparisons:
                for d_val in (c.get("deltas_pct") or {}).values():
                    try:
                        all_deltas.append(float(d_val))
                    except Exception as exc:
                        logger.debug("Skipping non-numeric deltas_pct entry: %s", exc)
                for k in ("deltas", "deltas_pct", "prior_1d", "prior_1w", "prior_1m"):
                    val_dict = c.get(k)
                    if isinstance(val_dict, dict):
                        for v in val_dict.values():
                            try:
                                all_deltas.append(float(v))
                            except Exception as exc:
                                logger.debug("Skipping non-numeric fedwatch delta dict value: %s", exc)
                    elif isinstance(val_dict, (int, float)):
                        all_deltas.append(float(val_dict))

            for m in real_fw_comp.get("meetings", []):
                for k in ("deltas", "deltas_pct", "prior_1d", "prior_1w", "prior_1m"):
                    val_dict = m.get(k) or (
                        m.get("probabilities", {}) if isinstance(m.get("probabilities"), dict) else {}
                    ).get(k)
                    if isinstance(val_dict, dict):
                        for v in val_dict.values():
                            try:
                                all_deltas.append(float(v))
                            except Exception as exc:
                                logger.debug("Skipping non-numeric fedwatch delta dict value: %s", exc)
                    elif isinstance(val_dict, (int, float)):
                        all_deltas.append(float(val_dict))

            if all_deltas:
                claimed_delta = float(kdp.get("fedwatch_repricing_delta_pct"))
                min_diff = min(abs(claimed_delta - d) for d in all_deltas)
                if min_diff > 8.0:
                    errors.append(
                        f"DATA_MISMATCH: Claimed fedwatch_repricing_delta_pct={claimed_delta}%, but nearest empirical delta={min(all_deltas, key=lambda d: abs(claimed_delta - d))}%. Re-verify output from fedwatch.comparisons."
                    )
    except Exception as exc:
        logger.debug("Empirical FedWatch repricing delta check skipped: %s", exc)
    try:
        tol_yield_bp = (
            executor.settings.get("data_quality", {}).get("key_data_tolerance", {}).get("treasury_10y_yield_bp", 15.0)
        )
        if tol_yield_bp is not None and kdp.get("treasury_10y_yield_pct") is not None:
            real_yields = await executor.execute("get_treasury_yields", {"force_refresh": True})
            real_10y_list = real_yields.get("yields_by_tenor", {}).get("10Y", [])
            if real_10y_list:
                real_10y = real_10y_list[0].get("yield_pct")
                claimed_10y = float(kdp.get("treasury_10y_yield_pct"))
                if real_10y is not None and abs(claimed_10y - real_10y) * 100 > float(tol_yield_bp):
                    errors.append(
                        f"DATA_MISMATCH: Claimed 10Y yield={claimed_10y}%, but verified empirical yield={real_10y}%. "
                        f"Re-verify reading from get_treasury_yields()."
                    )
    except Exception as exc:
        logger.debug("Empirical 10Y yield check skipped: %s", exc)
    try:
        tol_cot_pct = executor.settings.get("data_quality", {}).get("key_data_tolerance", {}).get("cot_leveraged_pct")
        if tol_cot_pct is not None and kdp.get("cot_leveraged_long_pct") is not None:
            claimed_cot = float(kdp["cot_leveraged_long_pct"])
            CURRENCY_COT_MAP = {
                "EUR": "099741",
                "GBP": "096742",
                "JPY": "097741",
                "AUD": "232741",
                "CAD": "090741",
                "CHF": "092741",
                "NZD": "112741",
                "XAU": "088691",
                "GOLD": "088691",
                "XAG": "084691",
                "SILVER": "084691",
                "OIL": "067651",
                "WTI": "067651",
                "XTI": "067651",
                "BTC": "133741",
                "SPX": "13874A",
                "US500": "13874A",
                "USD": "099741",
            }
            target_code = kdp.get("cot_market_code")
            if not target_code and kdp.get("cot_currency"):
                target_code = CURRENCY_COT_MAP.get(str(kdp["cot_currency"]).upper())
            if not target_code:
                target_code = "099741"

            as_of = clock.now() if clock.is_simulated() else None
            latest_cot = await store_getter().get_latest_cot_report(
                market_code=str(target_code),
                tx=executor.session,
                as_of=as_of,
            )
            if latest_cot:
                tot = latest_cot.leveraged_long + latest_cot.leveraged_short
                if tot > 0:
                    actual_long_pct = (latest_cot.leveraged_long / tot) * 100.0
                    if abs(claimed_cot - actual_long_pct) > tol_cot_pct:
                        target_label = (
                            f"{target_code} ({kdp['cot_currency']})" if kdp.get("cot_currency") else str(target_code)
                        )
                        errors.append(
                            f"Key data point 'cot_leveraged_long_pct' claimed {claimed_cot:.1f}%, "
                            f"but latest COT report for {target_label} shows {actual_long_pct:.1f}% "
                            f"(diff > tolerance {tol_cot_pct}%). Set 'cot_currency'/'cot_market_code' to match "
                            f"the quoted asset and use leveraged_long_pct (not percentile_rank)."
                        )
    except Exception as exc:
        logger.debug("Empirical COT positioning check skipped: %s", exc)
    return errors


async def cross_check_all_currencies_priced_in(
    executor: Any,
    inp: dict,
    store_getter: Callable[[], ToolSubmissionStorePort] = _default_get_tool_submission_store,
) -> list[str]:
    from monika.application.analysis.calculators.stage1_priced_in import calculate_stage1_priced_in_baseline

    warnings = []
    fedwatch_res = await executor.execute(
        "get_fedwatch_probabilities", {"compare_hours_ago": 24, "force_refresh": True}
    )
    fedwatch_prob = None
    fedwatch_delta = None
    if isinstance(fedwatch_res, dict) and fedwatch_res.get("meetings"):
        try:
            probs = fedwatch_res["meetings"][0]["probabilities"].get("probabilities", {})
            fedwatch_prob = max((v.get("probability", 0) for v in probs.values() if isinstance(v, dict)), default=None)
        except Exception as exc:
            logger.debug("FedWatch dominant prob extract skipped: %s", exc)
        if fedwatch_res.get("comparisons"):
            try:
                c0 = fedwatch_res["comparisons"][0]
                deltas = c0.get("deltas_pct", {})
                if deltas:
                    max_k = max(deltas.keys(), key=lambda k: abs(deltas[k]))
                    fedwatch_delta = deltas[max_k]
            except Exception as exc:
                logger.debug("FedWatch comparison delta extract skipped: %s", exc)

    CURRENCY_COT_MAP = {"EUR": "099741", "GBP": "096742", "JPY": "097741", "AUD": "232741", "XAU": "088691"}
    CURRENCY_PROXY_SYMBOL = {"EUR": "EURUSD", "GBP": "GBPUSD", "JPY": "USDJPY", "AUD": "AUDUSD", "XAU": "XAUUSD"}

    store = store_getter()
    as_of = clock.now() if clock.is_simulated() else None
    for ccy, cot_code in CURRENCY_COT_MAP.items():
        cot_row = await store.get_latest_cot_report(market_code=cot_code, tx=executor.session, as_of=as_of)
        if not cot_row or (cot_row.leveraged_long + cot_row.leveraged_short) <= 0:
            continue
        total = cot_row.leveraged_long + cot_row.leveraged_short
        percentile = cot_row.leveraged_long / total * 100
        proxy_symbol = CURRENCY_PROXY_SYMBOL.get(ccy)
        mom_res = (
            await executor.execute(
                "get_price_momentum",
                {"symbol": proxy_symbol, "timeframe": "H4", "period": 20, "force_refresh": True},
            )
            if proxy_symbol
            else {}
        )
        run_up = mom_res.get("run_up_vs_atr") if isinstance(mom_res, dict) else None
        baseline = calculate_stage1_priced_in_baseline(
            ccy,
            percentile,
            fedwatch_dominant_prob=fedwatch_prob,
            eurusd_run_up_vs_atr=run_up,
            fedwatch_repricing_delta=fedwatch_delta,
        )
        declared_bias = (inp.get("currency_bias", {}) or {}).get(ccy, "neutral")
        declared_pi = (inp.get("priced_in_assessment", {}) or {}).get("priced_in_score", 5)
        if baseline["is_priced_in"] and declared_pi <= 3 and declared_bias != "neutral":
            warnings.append(
                f"[{ccy}] Quantitative baseline indicates priced-in condition ({'; '.join(baseline['reasons'])}), but declared priced_in_score={declared_pi} is subdued."
            )
    return warnings
