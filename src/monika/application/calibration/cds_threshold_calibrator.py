"""
CDS Threshold Calibrator

Automatically adjusts CDS thresholds based on empirical outcome data.
If high-CDS trades consistently underperform, thresholds are tightened.
If CDS is not predictive, a flag is raised for manual review.
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.application.analytics.cds_outcome_tracker import is_cds_trade_win
from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS
from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort

logger = logging.getLogger("TradingAgent.CDSThresholdCalibrator")

MIN_TRADES_FOR_CALIBRATION = 20
CALIBRATION_INTERVAL_HOURS = 24
CALIBRATION_KEY = "cds_threshold_calibration"


def _resolve_store(store: Optional[CalibrationValidationStorePort] = None) -> CalibrationValidationStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("calibration_validation_store", CalibrationValidationStorePort, store)


async def run_calibration_if_due(
    session: Any,
    settings: dict,
    as_of: Optional[datetime] = None,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
) -> dict:
    """
    Run CDS threshold calibration if enough data and time have passed.
    Returns calibration result dict.
    """
    repo = _resolve_store(store)
    eff_now = clock.ensure_utc(as_of) or clock.now()
    # Check if calibration is due
    cfg_value = await repo.get_system_config_value(CALIBRATION_KEY, tx=session)

    if cfg_value:
        try:
            data = json.loads(cfg_value)
            last_run = clock.ensure_utc(datetime.fromisoformat(data.get("last_run", "2020-01-01")))
            hours_since = (eff_now - last_run).total_seconds() / 3600 if last_run else float("inf")
            if hours_since < CALIBRATION_INTERVAL_HOURS:
                return {"status": "skipped", "reason": f"Last calibration {hours_since:.1f}h ago"}
        except Exception as exc:
            logger.debug("CDS threshold calibration cooldown lookup skipped: %s", exc)

    # Run calibration
    result = await _compute_cds_calibration(session, settings, as_of=eff_now, store=repo)

    # Save result
    save_data = {"last_run": eff_now.isoformat(), "result": result}
    await repo.upsert_system_config_value(CALIBRATION_KEY, json.dumps(save_data), tx=session, commit=False)

    if result.get("new_thresholds") and result["new_thresholds"] != result.get("current_thresholds"):
        await repo.upsert_system_config_value(
            "dynamic_cds_thresholds",
            json.dumps(result["new_thresholds"]),
            tx=session,
            commit=False,
        )

    await repo.commit_tx(session)

    return result


async def _compute_cds_calibration(
    session: Any,
    settings: dict,
    as_of: Optional[datetime] = None,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
) -> dict:
    """
    Core calibration logic.

    Analyzes relationship between CDS at time of analysis and trade outcomes.
    Adjusts thresholds if CDS is strongly predictive.
    """
    repo = _resolve_store(store)
    eff_now = clock.ensure_utc(as_of) or clock.now()
    since = eff_now - timedelta(days=60)

    records = await repo.list_cds_calibration_outcomes(
        since=since,
        as_of=eff_now,
        exit_reasons=MARKET_OUTCOME_EXIT_REASONS,
        tx=session,
    )

    if len(records) < MIN_TRADES_FOR_CALIBRATION:
        return {"status": "insufficient_data", "count": len(records), "min_required": MIN_TRADES_FOR_CALIBRATION}

    # Bucket trades by CDS level
    buckets = {
        "low": {"min": 0.0, "max": 0.20, "wins": 0, "total": 0},
        "warning": {"min": 0.20, "max": 0.30, "wins": 0, "total": 0},
        "medium": {"min": 0.30, "max": 0.50, "wins": 0, "total": 0},
        "high": {"min": 0.50, "max": 1.0, "wins": 0, "total": 0},
    }

    for rec in records:
        cds = rec.cds_score
        is_win = is_cds_trade_win(rec)

        for bucket_name, bucket in buckets.items():
            in_bucket = (
                (bucket["min"] <= cds <= bucket["max"])
                if bucket["max"] >= 1.0
                else (bucket["min"] <= cds < bucket["max"])
            )
            if in_bucket:
                bucket["total"] += 1
                if is_win:
                    bucket["wins"] += 1
                break

    # Compute win rates per bucket
    for bucket_name, bucket in buckets.items():
        if bucket["total"] > 0:
            bucket["win_rate"] = round(bucket["wins"] / bucket["total"] * 100, 1)
        else:
            bucket["win_rate"] = None

    # Check if CDS is predictive: low CDS should have higher win rate than high CDS
    low_wr = buckets["low"]["win_rate"]
    high_wr = buckets["high"]["win_rate"]

    is_predictive = (
        low_wr is not None
        and high_wr is not None
        and buckets["low"]["total"] >= 15
        and buckets["high"]["total"] >= 10
        and low_wr > high_wr + 12  # Statistically meaningful gap
    )

    # Determine threshold adjustment
    current_thresholds = {
        "warning": settings.get("ssvp", {}).get("cds_thresholds", {}).get("warning", 0.20),
        "sync_trigger": settings.get("ssvp", {}).get("cds_thresholds", {}).get("sync_trigger", 0.30),
        "block_buysell": settings.get("ssvp", {}).get("cds_thresholds", {}).get("block_buysell", 0.50),
    }

    new_thresholds = current_thresholds.copy()
    recommendations = []

    if not is_predictive and sum(b["total"] for b in buckets.values()) >= 25:
        recommendations.append(
            "CDS not yet predictive (sample N>=25). Flagged for manual review; automatic threshold modification suppressed."
        )

    if is_predictive:
        # If high-CDS trades lose significantly with sufficient sample size, tighten block threshold
        if high_wr is not None and high_wr < 25 and buckets["high"]["total"] >= 10:
            recommendations.append(
                f"High-CDS win rate={high_wr:.0f}% < 25% (N={buckets['high']['total']}). "
                f"Consider lowering block_buysell threshold from "
                f"{current_thresholds['block_buysell']:.2f} to 0.40."
            )
            new_thresholds["block_buysell"] = 0.40

        # If warning-zone trades perform like low-CDS, loosen warning
        if (
            buckets["warning"]["win_rate"] is not None
            and low_wr is not None
            and abs(buckets["warning"]["win_rate"] - low_wr) < 5
        ):
            recommendations.append(
                f"Warning-zone win rate ({buckets['warning']['win_rate']:.0f}%) "
                f"similar to low-CDS ({low_wr:.0f}%). "
                f"Consider raising warning threshold from "
                f"{current_thresholds['warning']:.2f} to 0.25."
            )
            new_thresholds["warning"] = 0.25

    # Write recommendations to SystemConfig for monitoring dashboard
    summary = {
        "status": "calibrated",
        "is_cds_predictive": is_predictive,
        "bucket_win_rates": {name: {"win_rate": b["win_rate"], "total": b["total"]} for name, b in buckets.items()},
        "current_thresholds": current_thresholds,
        "new_thresholds": new_thresholds,
        "recommendations": recommendations,
        "computed_at": eff_now.isoformat(),
    }

    if recommendations:
        logger.warning(f"[CDSCalibrator] Threshold adjustment recommended: {recommendations[0]}")
    else:
        logger.info(
            f"[CDSCalibrator] Thresholds optimal. "
            f"CDS predictive: {is_predictive}. "
            f"Low CDS WR: {low_wr}%, High CDS WR: {high_wr}%"
        )

    return summary
