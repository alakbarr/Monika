import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import pandas as pd

import monika.core.primitives.clock as clock
from monika.core.calibration.cot_thresholds import cot_extreme_score
from monika.domain.market.instrument_identity import SYMBOL_TO_COT_MAP, get_cot_code_for_symbol
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.ConfluenceCalculator")

SYMBOL_TO_COT_CODE = dict(SYMBOL_TO_COT_MAP)


async def _get_cot_alignment_value(session: Any, symbol: str, as_of: Optional[datetime] = None):
    """Return cot_extreme_score() result (-1 extreme_long, 0 normal, +1 extreme_short)
    if COT data is fresh (<=10 days), else None (unknown -> tidak dinilai, fail-neutral)."""
    cot_code = get_cot_code_for_symbol(symbol) or SYMBOL_TO_COT_CODE.get(symbol)
    if not cot_code:
        return None
    macro = get_macro_data_port(session)
    rows = await macro.get_cot_reports(cot_code, limit=1, as_of=as_of) if macro is not None else []
    cot_row = rows[0] if rows else None
    if not cot_row or not cot_row.get("report_date"):
        return None
    now = as_of or clock.now()
    report_date = cot_row["report_date"]
    if isinstance(report_date, datetime):
        if report_date.tzinfo is None:
            report_date = report_date.replace(tzinfo=timezone.utc)
    else:
        report_date = datetime(report_date.year, report_date.month, report_date.day, tzinfo=timezone.utc)
    if (now - report_date).days > 10:
        return None
    total = (cot_row.get("leveraged_long") or 0) + (cot_row.get("leveraged_short") or 0)
    if total <= 0:
        return None
    percentile = cot_row["leveraged_long"] / total * 100
    return cot_extreme_score(symbol, percentile)


async def calculate_priced_in_subscores(session: Any, symbol: str, as_of: Optional[datetime] = None) -> dict:
    """
    Hitung otomatis Method 1 (FedWatch), Method 2 (COT extreme), Method 3 (price momentum vs ATR).
    Mengembalikan sub-skor.
    """
    as_of = as_of or clock.get_simulated_now() or clock.now()
    scores = {"fedwatch": 0, "cot": 0, "momentum": 0, "total_auto": 0}
    macro = get_macro_data_port(session)
    repo = get_analysis_data_port(session)

    # 1. FedWatch (0-3)
    fw_rows = await macro.get_fedwatch_probabilities(limit=1, as_of=as_of) if macro is not None else []
    fedwatch_row = fw_rows[0] if fw_rows else None

    if fedwatch_row and fedwatch_row.get("probabilities_json"):
        try:
            probs_data = json.loads(fedwatch_row["probabilities_json"])
            raw_probs = probs_data.get("probabilities", probs_data) if isinstance(probs_data, dict) else {}
            max_prob = 0.0
            for k, v in raw_probs.items():
                if isinstance(v, (int, float)) and v > max_prob:
                    max_prob = float(v)
                elif isinstance(v, dict) and isinstance(v.get("probability"), (int, float)):
                    p_val = float(v["probability"])
                    if p_val > max_prob:
                        max_prob = p_val
            if max_prob > 85:
                scores["fedwatch"] = 3
            elif max_prob > 70:
                scores["fedwatch"] = 2
            elif max_prob > 50:
                scores["fedwatch"] = 1
        except Exception as e:
            logger.debug(f"Confluence fedwatch sub-calculation skipped: {e}")

    # 2. COT Extreme (0-3)
    cot_code = get_cot_code_for_symbol(symbol) or SYMBOL_TO_COT_CODE.get(symbol)

    if cot_code:
        cot_rows = await macro.get_cot_reports(cot_code, limit=1, as_of=as_of) if macro is not None else []
        cot_row = cot_rows[0] if cot_rows else None

        if cot_row and cot_row.get("report_date"):
            # Tambahkan age check — COT > 14 hari tidak reliable untuk priced-in
            now = as_of or clock.now()
            report_date_tz = cot_row["report_date"]
            if isinstance(report_date_tz, datetime):
                if report_date_tz.tzinfo is None:
                    report_date_tz = report_date_tz.replace(tzinfo=timezone.utc)
            else:
                report_date_tz = datetime(
                    report_date_tz.year, report_date_tz.month, report_date_tz.day, tzinfo=timezone.utc
                )
            days_old = (now - report_date_tz).days

            if days_old <= 14:  # COT dirilis mingguan; toleransi hingga 14 hari
                cot_weight = 1.0 if days_old <= 7 else 0.5
                total = (cot_row.get("leveraged_long") or 0) + (cot_row.get("leveraged_short") or 0)
                if total > 0:
                    percentile = (cot_row["leveraged_long"] / total) * 100
                    extreme = cot_extreme_score(symbol, percentile)
                    if extreme != 0:
                        scores["cot"] = int(round(3 * cot_weight))
                    else:
                        ratio = abs(cot_row["leveraged_long"] - cot_row["leveraged_short"]) / total
                        raw_score = 2 if ratio > 0.5 else 1 if ratio > 0.3 else 0
                        scores["cot"] = int(round(raw_score * cot_weight))
            else:
                scores["cot"] = 0  # COT > 14 hari tidak dihitung

    # 3. Price Momentum vs ATR (0-3)
    atr_row = await repo.get_latest_indicator(symbol, "D1", "ATR_14", as_of=as_of) if repo is not None else None
    prices = (
        await repo.get_ohlcv_bars_window(symbol, "D1", as_of=as_of, limit=20, ascending=False)
        if repo is not None
        else []
    )

    if atr_row and len(prices) >= 20:
        try:
            atr_val = 0.0
            raw_atr = atr_row.get("value")
            if isinstance(raw_atr, dict):
                atr_val = float(raw_atr.get("atr", 0) or raw_atr.get("value", 0))
            elif raw_atr is not None:
                atr_val = float(raw_atr)

            if atr_val > 0:
                high_20 = max(p["high"] for p in prices)
                low_20 = min(p["low"] for p in prices)
                run_up = high_20 - low_20
                ratio = run_up / atr_val

                if ratio > 5:
                    scores["momentum"] = 3
                elif ratio > 3:
                    scores["momentum"] = 2
                elif ratio > 2:
                    scores["momentum"] = 1
        except Exception as e:
            logger.debug(f"Confluence momentum sub-calculation skipped: {e}")

    scores["total_auto"] = scores["fedwatch"] + scores["cot"] + scores["momentum"]
    return scores
