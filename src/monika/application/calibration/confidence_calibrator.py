import json
import logging
import math
from typing import Any, Optional

from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS
from monika.domain.ports.calibration_validation_store_port import (
    CalibrationValidationStorePort,
    ConfidenceOutcomeRecord,
)

logger = logging.getLogger("TradingAgent.ConfidenceCalibrator")

_LOGIT_EPS = 0.01
_POSITIVE_EXIT_REASONS = frozenset({"tp_hit", "trailing_stop_win"})


def _resolve_store(store: Optional[CalibrationValidationStorePort] = None) -> CalibrationValidationStorePort:
    from monika.core.container import resolve_port

    return resolve_port("calibration_validation_store", CalibrationValidationStorePort, store)


def _prob_to_logit(prob: float) -> float:
    clamped = max(_LOGIT_EPS, min(1.0 - _LOGIT_EPS, prob))
    return math.log(clamped / (1.0 - clamped))


def _clean_finite_pairs(confidences: list[float], outcomes: list[int]) -> tuple[list[float], list[int]]:
    clean_c: list[float] = []
    clean_y: list[int] = []
    for c, y in zip(confidences, outcomes):
        if (
            isinstance(c, bool)
            or not isinstance(c, (int, float))
            or isinstance(y, bool)
            or not isinstance(y, (int, float))
        ):
            continue
        cf = float(c)
        yf = float(y)
        if not (math.isfinite(cf) and math.isfinite(yf)):
            continue
        clean_c.append(max(0.0, min(1.0, cf)))
        clean_y.append(1 if yf >= 0.5 else 0)
    return clean_c, clean_y


def _record_is_win(rec: ConfidenceOutcomeRecord) -> int:
    pnl = getattr(rec, "pnl_pct", None)
    if isinstance(pnl, (int, float)) and not isinstance(pnl, bool) and math.isfinite(float(pnl)):
        return 1 if float(pnl) > 0.0 else 0
    return 1 if rec.exit_reason in _POSITIVE_EXIT_REASONS else 0


def fit_platt_scaling(confidences: list[float], outcomes: list[int], max_iter: int = 100) -> tuple[float, float]:
    """
    Fit monotonic logit-space Platt scaling parameters A >= 0 and B using damped Newton-Raphson.
    Formula: P(Y=1 | p) = 1 / (1 + exp(-(A * logit(clamp(p, 0.01, 0.99)) + B))).
    """
    probs, outs = _clean_finite_pairs(confidences, outcomes)
    n = len(probs)
    if n < 5:
        return 1.0, 0.0

    from monika.core.native.rust_bridge import fit_platt_scaling_f64

    rust_platt = fit_platt_scaling_f64(probs, outs, max_iter=max_iter)
    if rust_platt is not None:
        return rust_platt

    mean_p = sum(probs) / n
    var_p = sum((p - mean_p) ** 2 for p in probs) / n
    logits = [_prob_to_logit(p) for p in probs]
    mean_z = sum(logits) / n
    var_z = sum((z - mean_z) ** 2 for z in logits) / n
    n_pos = sum(outs)
    n_neg = n - n_pos

    if var_p < 1e-6 or var_z < 1e-6:
        b_intercept = math.log((n_pos + 1.0) / (n_neg + 1.0))
        return 0.0, round(b_intercept, 4)

    t_pos = (n_pos + 1.0) / (n_pos + 2.0)
    t_neg = 1.0 / (n_neg + 2.0)
    targets = [t_pos if y == 1 else t_neg for y in outs]

    a = 0.0
    b = math.log((n_pos + 1.0) / (n_neg + 1.0))

    for _ in range(max_iter):
        g1 = 0.0
        g2 = 0.0
        h11 = 1e-9
        h22 = 1e-9
        h12 = 0.0

        for z, t in zip(logits, targets):
            val = max(-30.0, min(30.0, a * z + b))
            p = 1.0 / (1.0 + math.exp(-val))
            d1 = p - t
            d2 = max(1e-15, p * (1.0 - p))
            g1 += z * d1
            g2 += d1
            h11 += z * z * d2
            h22 += d2
            h12 += z * d2

        det = h11 * h22 - h12 * h12
        delta_a = max(-5.0, min(5.0, -(g1 * h22 - g2 * h12) / det))
        delta_b = max(-5.0, min(5.0, -(g2 * h11 - g1 * h12) / det))

        prev_a, prev_b = a, b
        a = max(0.0, min(20.0, a + delta_a))
        b = max(-20.0, min(20.0, b + delta_b))

        if abs(a - prev_a) < 1e-5 and abs(b - prev_b) < 1e-5:
            break

    return round(a, 4), round(b, 4)


def fit_isotonic_pav(confidences: list[float], outcomes: list[int]) -> list[dict[str, float]]:
    """
    Pool-Adjacent-Violators (PAV) algorithm for non-parametric isotonic regression.
    Produces piecewise constant, monotonically non-decreasing calibrated probability bins.
    """
    probs, outs = _clean_finite_pairs(confidences, outcomes)
    if not probs:
        return []

    from monika.core.native.rust_bridge import fit_isotonic_pav_f64

    rust_pav = fit_isotonic_pav_f64(probs, outs)
    if rust_pav is not None:
        return rust_pav
    pairs = sorted(zip(probs, outs), key=lambda x: x[0])

    blocks = [{"w": 1.0, "sum_y": float(y), "min_x": float(x), "max_x": float(x), "mean_y": float(y)} for x, y in pairs]

    i = 0
    while i < len(blocks) - 1:
        if blocks[i]["mean_y"] > blocks[i + 1]["mean_y"]:
            b1 = blocks[i]
            b2 = blocks[i + 1]
            new_w = b1["w"] + b2["w"]
            new_sum = b1["sum_y"] + b2["sum_y"]
            blocks[i] = {
                "w": new_w,
                "sum_y": new_sum,
                "min_x": min(b1["min_x"], b2["min_x"]),
                "max_x": max(b1["max_x"], b2["max_x"]),
                "mean_y": new_sum / new_w,
            }
            blocks.pop(i + 1)
            if i > 0:
                i -= 1
        else:
            i += 1

    return [
        {"min_x": round(b["min_x"], 4), "max_x": round(b["max_x"], 4), "calibrated_prob": round(b["mean_y"], 4)}
        for b in blocks
    ]


def calibrate_probability(
    raw_conf: float,
    platt_params: tuple[float, float] | None = None,
    pav_bins: list[dict[str, float]] | None = None,
    *,
    space: str = "logit",
) -> float:
    """
    Evaluate calibrated probability using logit-space Platt Scaling or monotonic linear-interpolated PAV.
    Fails closed to 0.0 on non-finite or non-numeric confidence inputs.
    """
    if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
        return 0.0
    rc = float(raw_conf)
    if not math.isfinite(rc):
        return 0.0
    rc = max(0.0, min(1.0, rc))

    if platt_params is not None:
        a, b = float(platt_params[0]), float(platt_params[1])
        x = rc if space == "linear" else _prob_to_logit(rc)
        val = max(-30.0, min(30.0, a * x + b))
        return round(1.0 / (1.0 + math.exp(-val)), 4)

    if pav_bins:
        cleaned: list[dict[str, float]] = []
        for item in sorted(pav_bins, key=lambda bin_item: float(bin_item["min_x"])):
            p_cal = float(item["calibrated_prob"])
            if cleaned:
                p_cal = max(cleaned[-1]["calibrated_prob"], p_cal)
            cleaned.append(
                {
                    "min_x": float(item["min_x"]),
                    "max_x": float(item["max_x"]),
                    "calibrated_prob": max(0.0, min(1.0, p_cal)),
                }
            )
        for b in cleaned:
            if b["min_x"] <= rc <= b["max_x"]:
                return round(b["calibrated_prob"], 4)
        if rc < cleaned[0]["min_x"]:
            return round(cleaned[0]["calibrated_prob"], 4)
        for i in range(len(cleaned) - 1):
            left, right = cleaned[i], cleaned[i + 1]
            if left["max_x"] < rc < right["min_x"]:
                span = right["min_x"] - left["max_x"]
                frac = (rc - left["max_x"]) / span
                interp = left["calibrated_prob"] + frac * (right["calibrated_prob"] - left["calibrated_prob"])
                return round(interp, 4)
        return round(cleaned[-1]["calibrated_prob"], 4)

    return rc


def evaluate_oos_brier_gate(
    confidences: list[float],
    outcomes: list[int],
    *,
    min_oos: int = 10,
) -> dict[str, Any]:
    """Chronological 60/40 out-of-sample Brier check gating calibration activation."""
    confs, outs = _clean_finite_pairs(confidences, outcomes)
    split_idx = int(len(confs) * 0.6)
    oos_c, oos_y = confs[split_idx:], outs[split_idx:]
    if len(confs) < 20 or len(oos_c) < min_oos:
        return {
            "calibration_active": False,
            "active_method": "conservative_fallback",
            "baseline_brier": None,
            "platt_oos_brier": None,
            "pav_oos_brier": None,
        }

    train_c, train_y = confs[:split_idx], outs[:split_idx]
    t_a, t_b = fit_platt_scaling(train_c, train_y)
    t_pav = fit_isotonic_pav(train_c, train_y)

    n_oos = len(oos_c)
    baseline_brier = round(sum((c - float(y)) ** 2 for c, y in zip(oos_c, oos_y)) / n_oos, 6)
    platt_oos_brier = round(
        sum((calibrate_probability(c, platt_params=(t_a, t_b)) - float(y)) ** 2 for c, y in zip(oos_c, oos_y)) / n_oos,
        6,
    )
    pav_oos_brier = round(
        sum((calibrate_probability(c, pav_bins=t_pav) - float(y)) ** 2 for c, y in zip(oos_c, oos_y)) / n_oos,
        6,
    )
    best_method, best_brier = min(
        (("isotonic_pav", pav_oos_brier), ("platt", platt_oos_brier)),
        key=lambda kv: kv[1],
    )
    active = best_brier < baseline_brier
    return {
        "calibration_active": active,
        "active_method": best_method if active else "conservative_fallback",
        "baseline_brier": baseline_brier,
        "platt_oos_brier": platt_oos_brier,
        "pav_oos_brier": pav_oos_brier,
    }


def _evaluate_cal_entry(rc: float, entry: dict[str, Any], *, default_space: str = "logit") -> float | None:
    space = str(entry.get("platt_space", default_space))
    method = entry.get("active_method")
    pav = entry.get("isotonic_pav_bins")
    platt = entry.get("platt_scaling")
    if method == "isotonic_pav" and isinstance(pav, list) and pav:
        return calibrate_probability(rc, pav_bins=pav)
    if isinstance(platt, dict) and "a" in platt and "b" in platt:
        return calibrate_probability(rc, platt_params=(float(platt["a"]), float(platt["b"])), space=space)
    if isinstance(pav, list) and pav:
        return calibrate_probability(rc, pav_bins=pav)
    return None


def _build_regime_model(confs: list[float], outcomes: list[int]) -> dict[str, Any]:
    r_a, r_b = fit_platt_scaling(confs, outcomes)
    r_pav = fit_isotonic_pav(confs, outcomes)
    r_oos = evaluate_oos_brier_gate(confs, outcomes, min_oos=8)
    return {
        "platt_scaling": {"a": r_a, "b": r_b},
        "isotonic_pav_bins": r_pav,
        "platt_space": "logit",
        "sample_size": len(confs),
        "calibration_active": r_oos["calibration_active"],
        "active_method": r_oos["active_method"],
        "oos_validation": r_oos,
    }


async def compute_confidence_calibration(
    session: Any,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
    settings: Optional[dict[str, Any]] = None,
) -> dict:
    repo = _resolve_store(store)
    cal_cfg = settings.get("confidence_calibration") if isinstance(settings, dict) else None
    min_trades = max(1, int(cal_cfg.get("min_trades_for_calibration", 20))) if isinstance(cal_cfg, dict) else 20
    records = await repo.list_confidence_calibration_outcomes(
        exit_reasons=list(MARKET_OUTCOME_EXIT_REASONS),
        tx=session,
    )

    if len(records) < min_trades:
        return {"status": "insufficient_data", "count": len(records), "total_analyzed": len(records)}

    raw_confs: list[float] = []
    raw_outs: list[int] = []
    trending_confs: list[float] = []
    trending_outcomes: list[int] = []
    ranging_confs: list[float] = []
    ranging_outcomes: list[int] = []

    for rec in records:
        if (
            isinstance(rec.confidence, bool)
            or not isinstance(rec.confidence, (int, float))
            or not math.isfinite(float(rec.confidence))
        ):
            continue
        conf = max(0.0, min(1.0, float(rec.confidence)))
        is_win = _record_is_win(rec)
        raw_confs.append(conf)
        raw_outs.append(is_win)
        regime_str = (rec.market_regime or "").lower()
        if any(k in regime_str for k in ("trend", "donchian", "momentum", "expansion")):
            trending_confs.append(conf)
            trending_outcomes.append(is_win)
        elif any(k in regime_str for k in ("range", "reversion", "chop", "ranging")):
            ranging_confs.append(conf)
            ranging_outcomes.append(is_win)

    if len(raw_confs) < min_trades:
        return {"status": "insufficient_data", "count": len(raw_confs), "total_analyzed": len(raw_confs)}

    bands = {
        "0.60-0.65": {"wins": 0, "total": 0},
        "0.65-0.70": {"wins": 0, "total": 0},
        "0.70-0.75": {"wins": 0, "total": 0},
        "0.75-0.80": {"wins": 0, "total": 0},
        "0.80+": {"wins": 0, "total": 0},
    }
    for conf, is_win in zip(raw_confs, raw_outs):
        if conf < 0.65:
            key = "0.60-0.65"
        elif conf < 0.7:
            key = "0.65-0.70"
        elif conf < 0.75:
            key = "0.70-0.75"
        elif conf < 0.8:
            key = "0.75-0.80"
        else:
            key = "0.80+"
        bands[key]["total"] += 1
        bands[key]["wins"] += is_win

    platt_a, platt_b = fit_platt_scaling(raw_confs, raw_outs)
    pav_bins = fit_isotonic_pav(raw_confs, raw_outs)
    oos_eval = evaluate_oos_brier_gate(raw_confs, raw_outs, min_oos=10)

    regime_models: dict[str, Any] = {}
    if len(trending_confs) >= 25:
        regime_models["trending"] = _build_regime_model(trending_confs, trending_outcomes)
    if len(ranging_confs) >= 25:
        regime_models["ranging"] = _build_regime_model(ranging_confs, ranging_outcomes)

    total_valid = len(raw_confs)
    brier_score = round(sum((c - float(o)) ** 2 for c, o in zip(raw_confs, raw_outs)) / total_valid, 4)

    band_midpoints = {
        "0.60-0.65": 0.625,
        "0.65-0.70": 0.675,
        "0.70-0.75": 0.725,
        "0.75-0.80": 0.775,
        "0.80+": 0.850,
    }
    result: dict[str, Any] = {}
    ece_weighted_diff = 0.0
    for band, data in bands.items():
        if data["total"] > 0:
            wr = data["wins"] / data["total"] * 100
            acc = data["wins"] / data["total"]
            conf_mid = band_midpoints[band]
            ece_weighted_diff += (data["total"] / total_valid) * abs(acc - conf_mid)
            result[band] = {
                "win_rate": round(wr, 1),
                "total": data["total"],
                "calibrated": wr >= 40.0 and data["total"] >= 5,
            }

    ece_score = round(ece_weighted_diff, 4)
    bands_with_data = [(k, v) for k, v in result.items() if v["total"] >= 3]
    is_monotonic = (
        all(
            bands_with_data[i][1]["win_rate"] <= bands_with_data[i + 1][1]["win_rate"]
            for i in range(len(bands_with_data) - 1)
        )
        if len(bands_with_data) > 1
        else False
    )

    if len(bands_with_data) < 2:
        status = "insufficient_data"
        recommendation = "MAINTAIN"
    elif is_monotonic:
        status = "calibrated"
        recommendation = "MAINTAIN"
    else:
        status = "uncalibrated"
        highest_band = bands_with_data[-1]
        lowest_band = bands_with_data[0]
        recommendation = (
            "RAISE_THRESHOLD" if highest_band[1]["win_rate"] < lowest_band[1]["win_rate"] else "REVIEW_ONLY"
        )

    return {
        "status": status,
        "bands": result,
        "ece": ece_score,
        "brier_score": brier_score,
        "platt_scaling": {"a": platt_a, "b": platt_b},
        "platt_space": "logit",
        "isotonic_pav_bins": pav_bins,
        "regime_models": regime_models,
        "calibration_active": oos_eval["calibration_active"],
        "active_method": oos_eval["active_method"],
        "oos_validation": oos_eval,
        "confidence_is_calibrated": is_monotonic,
        "recommendation": recommendation,
        "total_analyzed": total_valid,
    }


async def get_calibrated_confidence(
    session: Any,
    raw_conf: float,
    regime: str | None = None,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
) -> float:
    """Read saved calibration parameters from SystemConfig and fail closed on invalid/unvalidated inputs."""
    if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)) or not math.isfinite(float(raw_conf)):
        return 0.0
    rc = max(0.0, min(1.0, float(raw_conf)))
    if not session:
        return round(min(rc - 0.05, 0.65), 4) if rc >= 0.50 else round(max(rc - 0.05, 0.0), 4)
    try:
        repo = _resolve_store(store)
        raw_val = await repo.get_system_config_value("calibration_model_params", tx=session)
        if raw_val:
            params = json.loads(raw_val)
            if isinstance(params, dict) and params.get("calibration_active") is not False:
                space = str(params.get("platt_space", "logit"))
                if regime:
                    reg_key = (
                        "trending"
                        if any(k in regime.lower() for k in ("trend", "momentum", "expansion"))
                        else "ranging"
                    )
                    reg_entry = params.get("regime_models", {}).get(reg_key, {})
                    if isinstance(reg_entry, dict) and reg_entry.get("calibration_active") is not False:
                        reg_val = _evaluate_cal_entry(rc, reg_entry, default_space=space)
                        if reg_val is not None:
                            return reg_val
                glob_val = _evaluate_cal_entry(rc, params, default_space=space)
                if glob_val is not None:
                    return glob_val
    except Exception as exc:
        logger.debug("Confidence calibration lookup skipped: %s", exc)

    if rc >= 0.65:
        return round(min(rc - 0.05, 0.70), 4)
    if rc >= 0.50:
        return round(rc, 4)
    return round(max(rc - 0.05, 0.0), 4)


async def apply_calibration_correction(
    session: Any,
    settings: dict,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
) -> None:
    res = await compute_confidence_calibration(session, store=store)
    if res.get("total_analyzed", 0) < 60:
        logger.info(
            f"[ConfidenceCalibrator] Sample size ({res.get('total_analyzed', 0)}/60) insufficient for auto-correction."
        )
        return

    repo = _resolve_store(store)
    params_payload = json.dumps(
        {
            "platt_scaling": res.get("platt_scaling"),
            "platt_space": res.get("platt_space", "logit"),
            "isotonic_pav_bins": res.get("isotonic_pav_bins"),
            "regime_models": res.get("regime_models", {}),
            "calibration_active": res.get("calibration_active", False),
            "active_method": res.get("active_method", "conservative_fallback"),
            "oos_validation": res.get("oos_validation"),
            "ece": res.get("ece"),
            "brier_score": res.get("brier_score"),
            "total_analyzed": res.get("total_analyzed"),
        }
    )
    await repo.upsert_system_config_value("calibration_model_params", params_payload, tx=session, commit=True)

    if res.get("status") == "uncalibrated" and res.get("recommendation") == "RAISE_THRESHOLD":
        key = "auto_execute_min_confidence_override"
        default_conf = float(settings.get("trading", {}).get("auto_execute_min_confidence", 0.6))
        current, new_val = await repo.bump_float_system_config(
            key,
            default_value=default_conf,
            delta=0.05,
            max_value=0.8,
            tx=session,
        )
        logger.warning(
            f"[ConfidenceCalibrator] Confidence tidak terkalibrasi (ECE={res.get('ece')}, Brier={res.get('brier_score')}). "
            f"auto_execute_min_confidence dinaikkan: {current} -> {new_val}"
        )
