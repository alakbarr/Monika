import json
import logging
from datetime import datetime
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.core.calibration.cot_thresholds import cot_extreme_score
from monika.domain.market.usd_strength_proxy import compute_usd_strength_proxy
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.MacroPricedInCalculator")


async def calculate_macro_priced_in_baseline(session: Any, as_of: Optional[datetime] = None) -> dict[str, Any]:
    """
    Mirror dari calculate_priced_in_subscores() di Stage 2, tapi untuk level MACRO.
    Menggabungkan Method 1-4 dari market_dynamics_framework.md secara deterministik,
    sehingga Stage 1 tidak perlu menghitung manual dari raw tool output.
    """
    sim_time = as_of or clock.now()
    scores: dict[str, Any] = {"fedwatch": 0, "cot": 0, "usd_momentum": 0, "news_saturation": 0, "total_auto": 0}
    notes = []
    macro = get_macro_data_port(session)

    # Method 1: FedWatch dominant probability
    fw_rows = await macro.get_fedwatch_probabilities(limit=1, as_of=sim_time) if macro is not None else []
    fw_row = fw_rows[0] if fw_rows else None
    if fw_row and fw_row.get("probabilities_json"):
        try:
            raw_data = json.loads(fw_row["probabilities_json"])
            probs = raw_data.get("probabilities", raw_data) if isinstance(raw_data, dict) else {}
            prob_values = []
            if isinstance(probs, dict):
                for v in probs.values():
                    if isinstance(v, dict):
                        prob_values.append(float(v.get("probability", 0) or 0))
                    elif isinstance(v, (int, float)):
                        prob_values.append(float(v))
            max_prob = max(prob_values, default=0)
            if max_prob > 95:
                scores["fedwatch"] = 3
            elif max_prob > 88:
                scores["fedwatch"] = 2
            elif max_prob > 75:
                scores["fedwatch"] = 1
            notes.append(f"FedWatch dominant probability: {max_prob:.1f}%")
        except Exception as e:
            logger.debug(f"FedWatch parse failed: {e}")

    # Method 2: COT extreme (pakai EUR sebagai proxy USD positioning terbesar)
    cot_rows = await macro.get_cot_reports("099741", limit=52, as_of=sim_time) if macro is not None else []
    percentile = None
    long_pct = None
    if cot_rows:
        cot_row = cot_rows[0]
        l_long = cot_row.get("leveraged_long")
        l_short = cot_row.get("leveraged_short")
        if isinstance(l_long, (int, float)) and isinstance(l_short, (int, float)):
            total = l_long + l_short
            if total > 0:
                long_pct = l_long / total * 100
                hist_ratios = []
                for r in cot_rows:
                    rl = r.get("leveraged_long")
                    rs = r.get("leveraged_short")
                    if isinstance(rl, (int, float)) and isinstance(rs, (int, float)) and (rl + rs) > 0:
                        hist_ratios.append(rl / (rl + rs) * 100)

                if len(hist_ratios) >= 5:
                    percentile = sum(1 for h in hist_ratios if h <= long_pct) / len(hist_ratios) * 100.0
                else:
                    percentile = long_pct

                extreme = cot_extreme_score("EURUSD", long_pct, hist_ratios if len(hist_ratios) >= 10 else None)
                if extreme != 0:
                    scores["cot"] = 3
                    notes.append(
                        f"COT EUR leveraged funds EXTREME positioning ({long_pct:.1f}% long, {percentile:.1f}th percentile)"
                    )
                else:
                    ratio = abs(l_long - l_short) / total
                    scores["cot"] = 2 if ratio > 0.5 else 1 if ratio > 0.3 else 0

    scores["cot_long_pct"] = round(long_pct, 1) if long_pct is not None else None
    scores["cot_positioning_percentile"] = round(percentile, 1) if percentile is not None else None

    # Method 3: USD momentum via synthetic basket
    proxy = await compute_usd_strength_proxy(session, lookback_bars=20, timeframe="H4", as_of=sim_time)
    if "error" not in proxy:
        change_pct = abs(proxy.get("weighted_usd_change_pct", 0))
        if change_pct > 3.0:
            scores["usd_momentum"] = 3
        elif change_pct > 2.0:
            scores["usd_momentum"] = 2
        elif change_pct > 1.0:
            scores["usd_momentum"] = 1
        notes.append(f"USD basket momentum: {proxy.get('weighted_usd_change_pct', 0):+.2f}% ({proxy.get('direction')})")

    # Method 4: News saturation — baca dari digest_metadata yang sudah dihitung news_digest.py
    eff_sim_time = sim_time or clock.now()
    digests = await macro.get_news_digests(limit=1, as_of=eff_sim_time) if macro is not None else []
    digest = digests[0] if digests else None
    digest_text = digest.get("digest_text") if digest else None
    if digest_text and "digest_metadata" in digest_text:
        try:
            start = digest_text.index("```digest_metadata") + len("```digest_metadata")
            end = digest_text.index("```", start)
            metadata = json.loads(digest_text[start:end].strip())
            saturation = metadata.get("priced_in_signal", {}).get("saturation_risk", "LOW")
            scores["news_saturation"] = {"HIGH": 2, "MEDIUM": 1, "LOW": 0}.get(saturation, 0)
            notes.append(f"News saturation risk: {saturation}")
        except Exception as e:
            logger.debug(f"Digest metadata parse failed: {e}")

    scores["total_auto"] = sum([scores["fedwatch"], scores["cot"], scores["usd_momentum"], scores["news_saturation"]])
    scores["notes"] = notes
    scores["computed_at"] = clock.now().isoformat()
    scores["interpretation"] = (
        "FULLY_PRICED_IN"
        if scores["total_auto"] >= 8
        else "LARGELY_PRICED_IN"
        if scores["total_auto"] >= 5
        else "PARTIALLY_PRICED_IN"
        if scores["total_auto"] >= 3
        else "NOT_PRICED_IN"
    )
    return scores
