"""Pure domain math primitives for TimesFM 3.0 SOTA calibration, 3-frame scoring, and risk gates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import ROUND_DOWN, Decimal
import math
from typing import Any

import numpy as np
import pandas as pd

from monika.core.native.rust_bridge import durbin_watson_f64, ljung_box_f64

# Standardized unit-variance Student-t (df=6) and Normal decile vectors (Q10..Q90)
Z_NORM_DECILES: tuple[float, ...] = (-1.28155, -0.84162, -0.52440, -0.25335, 0.0, 0.25335, 0.52440, 0.84162, 1.28155)
_T6_RAW: tuple[float, ...] = (-1.43976, -0.90570, -0.55338, -0.26483, 0.0, 0.26483, 0.55338, 0.90570, 1.43976)
_T6_UNIT_SCALE: float = math.sqrt(6.0 / 4.0)
Z_T6_DECILES: tuple[float, ...] = tuple(v / _T6_UNIT_SCALE for v in _T6_RAW)
TAUS_DECILES: tuple[float, ...] = tuple(0.1 * k for k in range(1, 10))
QUANTILE_KEYS: tuple[str, ...] = tuple(f"q{k * 10}" for k in range(1, 10))


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))


def _valid_positive_float(val: object, default: float = 0.0) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float, Decimal)):
        return default
    f_val = float(val)
    return f_val if (math.isfinite(f_val) and f_val > 0.0) else default


def compute_yang_zhang_log_vol(
    open_px: Sequence[float] | np.ndarray,
    high_px: Sequence[float] | np.ndarray,
    low_px: Sequence[float] | np.ndarray,
    close_px: Sequence[float] | np.ndarray,
) -> np.ndarray:
    """Compute causal per-bar Yang-Zhang log-volatility proxy from OHLC arrays."""
    o = np.maximum(np.asarray(open_px, dtype=np.float64), 1e-9)
    h = np.maximum(np.asarray(high_px, dtype=np.float64), 1e-9)
    lo = np.maximum(np.asarray(low_px, dtype=np.float64), 1e-9)
    c = np.maximum(np.asarray(close_px, dtype=np.float64), 1e-9)
    if c.size == 0:
        return np.empty(0, dtype=np.float64)
    prev_c = np.concatenate([[c[0]], c[:-1]])
    oc_jump = np.log(o / prev_c)
    co = np.log(c / o)
    rs_var = np.maximum(
        np.log(np.maximum(h / c, 1e-9)) * np.log(np.maximum(h / o, 1e-9))
        + np.log(np.maximum(lo / c, 1e-9)) * np.log(np.maximum(lo / o, 1e-9)),
        0.0,
    )
    k_yz = 0.136
    yz_var = np.maximum((oc_jump**2) + k_yz * (co**2) + (1.0 - k_yz) * rs_var, 1e-12)
    return 0.5 * np.log(yz_var)


def compute_robust_wilder_atr(df: Any, fallback_atr: float = 0.0) -> float:
    """Compute winsorized Wilder ATR(14) with anti-spike floor from OHLCV DataFrame (safe on mocks)."""
    fb = _valid_positive_float(fallback_atr, default=0.0)
    if not isinstance(df, pd.DataFrame) or df.empty or len(df) < 3:
        return fb
    if not all(col in df.columns for col in ("high", "low", "close")):
        return fb
    h = np.asarray(pd.to_numeric(df["high"], errors="coerce"), dtype=np.float64)
    lo = np.asarray(pd.to_numeric(df["low"], errors="coerce"), dtype=np.float64)
    c = np.asarray(pd.to_numeric(df["close"], errors="coerce"), dtype=np.float64)
    valid = np.isfinite(h) & np.isfinite(lo) & np.isfinite(c) & (c > 0.0) & (h >= lo)
    if int(np.sum(valid)) < 3:
        return fb
    h, lo, c = h[valid], lo[valid], c[valid]
    prev_c = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum.reduce([h - lo, np.abs(h - prev_c), np.abs(lo - prev_c)])
    pos_tr = tr[tr > 0.0]
    med_tr = float(np.median(pos_tr[-50:])) if pos_tr.size > 0 else 0.0
    if med_tr > 0.0:
        tr = np.minimum(tr, 5.0 * med_tr)
    atr14 = float(pd.Series(tr).ewm(alpha=1.0 / 14.0, adjust=False).mean().iloc[-1])
    floor = max(0.50 * med_tr, 0.0002 * float(c[-1]))
    out = max(atr14, floor)
    return float(out) if (math.isfinite(out) and out > 0.0) else fb


def compute_ols_beta_causal(
    stock_lp: Sequence[float] | np.ndarray,
    bench_lp: Sequence[float] | np.ndarray,
    window: int = 60,
) -> float:
    """Compute strictly causal OLS beta of stock log-returns on benchmark, clamped to [0.0, 3.0]."""
    s_arr = np.asarray(stock_lp, dtype=np.float64)
    b_arr = np.asarray(bench_lp, dtype=np.float64)
    n = min(s_arr.size, b_arr.size)
    if n < 10:
        return 1.0
    span = min(n, max(10, int(window) + 1))
    rs = np.diff(s_arr[-span:])
    rb = np.diff(b_arr[-span:])
    mask = np.isfinite(rs) & np.isfinite(rb)
    rs, rb = rs[mask], rb[mask]
    if rs.size < 8:
        return 1.0
    var_b = float(np.var(rb))
    if not math.isfinite(var_b) or var_b <= 1e-10:
        return 1.0
    cov = float(np.mean((rs - np.mean(rs)) * (rb - np.mean(rb))))
    beta = cov / var_b
    if not math.isfinite(beta):
        return 1.0
    return float(max(0.0, min(3.0, beta)))


def compute_trade_tail_metrics(
    quantiles: Mapping[str, Sequence[float]],
    entry_price: float,
    stop_loss: float,
    atr: float,
    *,
    horizon_step: int = -1,
    d1_quantiles: Mapping[str, Sequence[float]] | None = None,
    direction: str = "buy",
) -> dict[str, float]:
    """Compute direction-aware tail/elasticity metrics for mean-reversion gate, sizing, and exits."""
    q10_s = quantiles.get("q10") or ()
    q50_s = quantiles.get("q50") or ()
    q90_s = quantiles.get("q90") or ()
    q20_s = quantiles.get("q20") or ()
    q80_s = quantiles.get("q80") or ()
    if not q10_s or not q50_s or not q90_s or entry_price <= 0.0 or atr <= 0.0:
        return {
            "down_tail_to_sl": 1.0,
            "adverse_tail_to_sl": 1.0,
            "d1_drift_atr": 0.0,
            "vol_ratio": 1.0,
            "tail_asymmetry": 0.0,
            "excursion_ratio": 1.0,
        }
    idx = horizon_step if (-len(q50_s) <= horizon_step < len(q50_s)) else -1
    q10 = float(q10_s[idx])
    q50 = float(q50_s[idx])
    q90 = float(q90_s[idx])
    is_short = str(direction or "buy").strip().lower() in ("sell", "short")
    sl_dist = abs(entry_price - stop_loss) if stop_loss > 0.0 else (atr * 3.0)
    down_tail = max(0.0, entry_price - q10)
    up_tail = max(0.0, q90 - entry_price)
    adverse_tail = up_tail if is_short else down_tail
    favorable_tail = down_tail if is_short else up_tail
    spread = max(1e-9, q90 - q10)
    step_count = max(1, (idx + 1) if idx >= 0 else len(q50_s))
    exp_range = atr * math.sqrt(step_count) * 2.05
    d1_src = d1_quantiles if d1_quantiles else quantiles
    d1_q50_s = d1_src.get("q50") or ()
    d1_q50 = float(d1_q50_s[0]) if d1_q50_s else q50
    result: dict[str, float] = {
        "down_tail_to_sl": round(down_tail / max(1e-9, sl_dist), 4),
        "adverse_tail_to_sl": round(adverse_tail / max(1e-9, sl_dist), 4),
        "d1_drift_atr": round((d1_q50 - entry_price) / max(1e-9, atr), 4),
        "vol_ratio": round(spread / max(1e-9, exp_range), 4),
        "tail_asymmetry": round(((q90 - q50) - (q50 - q10)) / spread, 4),
        "excursion_ratio": round(favorable_tail / max(1e-9, sl_dist), 4),
    }
    if is_short and q80_s:
        q80_idx = horizon_step if (-len(q80_s) <= horizon_step < len(q80_s)) else -1
        result["adverse_inner_tail_to_sl"] = round(
            max(0.0, float(q80_s[q80_idx]) - entry_price) / max(1e-9, sl_dist), 4
        )
    elif not is_short and q20_s:
        q20_idx = horizon_step if (-len(q20_s) <= horizon_step < len(q20_s)) else -1
        result["adverse_inner_tail_to_sl"] = round(
            max(0.0, entry_price - float(q20_s[q20_idx])) / max(1e-9, sl_dist), 4
        )
    return result


def compute_track_a_soft_skew_multiplier(
    quantiles: Mapping[str, Sequence[float]] | None,
    entry_price: float,
    direction: str = "buy",
    *,
    horizon_step: int = -1,
) -> float:
    """Compute Track A soft skew-sizing multiplier strictly clamped in [0.80, 1.15] (fail-safe 1.0)."""
    if not isinstance(quantiles, Mapping) or not isinstance(entry_price, (int, float)) or isinstance(entry_price, bool):
        return 1.0
    ep = float(entry_price)
    if not math.isfinite(ep) or ep <= 0.0:
        return 1.0
    q10_s = quantiles.get("q10") or ()
    q50_s = quantiles.get("q50") or ()
    q90_s = quantiles.get("q90") or ()
    if not q10_s or not q50_s or not q90_s:
        return 1.0
    idx = horizon_step if (-len(q50_s) <= horizon_step < len(q50_s)) else -1
    if not (-len(q10_s) <= idx < len(q10_s)) or not (-len(q90_s) <= idx < len(q90_s)):
        return 1.0
    try:
        q10 = float(q10_s[idx])
        q50 = float(q50_s[idx])
        q90 = float(q90_s[idx])
    except TypeError, ValueError:
        return 1.0
    if not (math.isfinite(q10) and math.isfinite(q50) and math.isfinite(q90)):
        return 1.0
    spread = q90 - q10
    if spread <= 1e-9:
        return 1.0
    raw_skew = ((q90 - q50) - (q50 - q10)) / spread
    is_short = str(direction or "buy").strip().lower() in ("sell", "short")
    aligned_skew = -raw_skew if is_short else raw_skew
    if not math.isfinite(aligned_skew):
        return 1.0
    mult = 1.0 + 0.25 * aligned_skew
    return round(max(0.80, min(1.15, mult)), 4)


def resolve_timesfm_outage_multiplier(
    outage_policy: str | None,
    *,
    strategy_id: str | None = None,
    vix: float | None = None,
) -> float:
    """Resolve sizing multiplier under TimesFM outage; E8 ALWAYS fails closed (0.0)."""
    sid = str(strategy_id or "").strip().lower()
    if sid == "equity_gap_fade_bear_short":
        return 0.0
    policy = str(outage_policy or "defensive_scale").strip().lower()
    if policy == "fail_closed":
        return 0.0
    if policy == "defensive_scale":
        if (
            isinstance(vix, (int, float))
            and not isinstance(vix, bool)
            and math.isfinite(float(vix))
            and float(vix) >= 28.0
        ):
            return 0.0
        return 0.75
    return 0.0


def compute_3frame_composite_score(
    lp_metrics: Mapping[str, float],
    joint_metrics: Mapping[str, float],
    idio_metrics: Mapping[str, float],
) -> dict[str, float]:
    """Fuse Univariate LogPrice, Joint 2D [Stock, US500], and Idiosyncratic Residual metrics."""
    dt_ens3 = (
        float(lp_metrics.get("adverse_tail_to_sl", lp_metrics.get("down_tail_to_sl", 1.0)))
        + float(joint_metrics.get("adverse_tail_to_sl", joint_metrics.get("down_tail_to_sl", 1.0)))
        + float(idio_metrics.get("adverse_tail_to_sl", idio_metrics.get("down_tail_to_sl", 1.0)))
    ) / 3.0
    d1_ens3 = (
        float(lp_metrics.get("d1_drift_atr", 0.0))
        + float(joint_metrics.get("d1_drift_atr", 0.0))
        + float(idio_metrics.get("d1_drift_atr", 0.0))
    ) / 3.0
    vr_ens2 = 0.5 * (float(lp_metrics.get("vol_ratio", 1.0)) + float(idio_metrics.get("vol_ratio", 1.0)))
    z_dt = (dt_ens3 - 0.85) / 0.25
    z_d1 = -d1_ens3 / 0.15
    z_vr = (vr_ens2 - 1.00) / 0.22
    score = (z_dt + z_d1 + z_vr) / 3.0
    return {
        "dt_ens3": round(dt_ens3, 4),
        "d1_ens3": round(d1_ens3, 4),
        "vr_ens2": round(vr_ens2, 4),
        "clean_sota_score": round(score, 4),
    }


def evaluate_causal_wf_decision(
    *,
    strategy_id: str,
    frame_metrics: Mapping[str, float],
    prior_scores: Sequence[float],
    gate_cfg: Mapping[str, Any] | None = None,
    sizing_cfg: Mapping[str, Any] | None = None,
) -> tuple[bool, float, str]:
    """Evaluate strictly causal expanding walk-forward gate & smooth sigmoid multiplier."""
    g_cfg = gate_cfg or {}
    s_cfg = sizing_cfg or {}
    dt = float(frame_metrics.get("dt_ens3", frame_metrics.get("down_tail_to_sl", 1.0)))
    d1 = float(frame_metrics.get("d1_ens3", frame_metrics.get("d1_drift_atr", 0.0)))
    vr = float(frame_metrics.get("vr_ens2", frame_metrics.get("vol_ratio", 1.0)))
    score = float(frame_metrics.get("clean_sota_score", 0.0))
    if not (math.isfinite(dt) and math.isfinite(d1) and math.isfinite(vr) and math.isfinite(score)):
        return False, 0.0, "TimesFM 3-frame metric non-finite (fail-closed)"

    raw_def = s_cfg.get("defensive_only_strategies")
    defensive_strats = set(raw_def) if raw_def is not None else {"index_ibs_pullback"}
    extreme_vr = float(s_cfg.get("extreme_vol_ratio_threshold", 1.80))
    extreme_mult = float(s_cfg.get("extreme_vol_multiplier", 0.70))
    if strategy_id in defensive_strats:
        if vr >= extreme_vr:
            return True, extreme_mult, "defensive_extreme_vol"
        mult = max(0.75, min(1.02, 0.75 + 0.30 * _sigmoid((vr - 0.75) / 0.15)))
        return True, round(mult, 4), "defensive_smooth"

    if strategy_id == "index_ibs_pullback":
        if dt >= 1.85 or vr >= 2.10:
            return True, 0.50, "index_ibs_extreme_vol"
        if vr >= 0.90 and score >= -0.30:
            return True, 1.20, "index_ibs_favorable_vol"
        if score < -0.75:
            return True, 0.80, "index_ibs_weak_score"
        return True, 1.00, "index_ibs_neutral"

    crash_dt = float(g_cfg.get("crash_max_down_tail_to_sl", 1.85))
    crash_vr = float(g_cfg.get("crash_max_vol_ratio", 1.90))
    if dt >= crash_dt or vr >= crash_vr:
        return False, 0.0, f"crash_tail_guard (dt={dt:.2f}, vr={vr:.2f})"

    min_m = float(s_cfg.get("min_multiplier", 0.65))
    max_m = float(s_cfg.get("max_multiplier", 1.20))
    warmup_min = int(g_cfg.get("warmup_min_signals", 20))
    per_strat_q = g_cfg.get("per_strategy_drop_quantile")
    if isinstance(per_strat_q, Mapping) and strategy_id in per_strat_q:
        drop_q = float(per_strat_q[strategy_id])
    else:
        drop_q = float(g_cfg.get("drop_quantile", 0.22))
    max_d1 = float(g_cfg.get("max_d1_drift_atr", 0.25))

    if strategy_id == "connors_rsi2_equity" and drop_q <= 0.0:
        eff_max = max(max_m, 1.25) if "max_multiplier" not in s_cfg else max_m
        mult = min(eff_max, 1.25) if (score >= 0.0 or d1 <= -0.05) else max(min_m, 0.85)
        return True, round(mult, 4), "s1_crash_only_tiered"

    finite_prior = np.asarray([float(x) for x in prior_scores if math.isfinite(float(x))], dtype=np.float64)

    if bool(g_cfg.get("causal_expanding_wf", True)) and finite_prior.size >= warmup_min:
        q_cut = float(np.quantile(finite_prior, drop_q)) if drop_q > 0.0 else float("-inf")
        if score < q_cut or d1 > max_d1:
            return False, 0.0, f"causal_wf_reject (score={score:.3f}<q={q_cut:.3f}, d1={d1:.2f})"
        med_s = float(np.median(finite_prior))
        mad_s = max(float(np.median(np.abs(finite_prior - med_s))) * 1.4826, 0.15)
        z = (score - med_s) / mad_s
        if strategy_id == "equity_intraday_gap_fade":
            mult = max(0.80, min(1.25, 0.80 + 0.45 * _sigmoid(0.9 * z)))
        else:
            mult = max(min_m, min(max_m, 0.72 + 0.48 * _sigmoid(0.9 * z)))
        return True, round(mult, 4), "causal_wf_accept"

    warm_dt = float(g_cfg.get("warmup_min_down_tail_to_sl", 0.65))
    warm_d1 = float(g_cfg.get("warmup_max_d1_drift_atr", 0.20))
    if (drop_q > 0.0 and dt < warm_dt) or d1 > warm_d1:
        return False, 0.0, f"warmup_tail_reject (dt={dt:.2f}, d1={d1:.2f})"
    if strategy_id == "equity_intraday_gap_fade":
        mult = max(0.80, min(1.25, 0.82 + 0.43 * _sigmoid((vr - 0.95) / 0.18)))
    else:
        mult = max(min_m, min(min(1.18, max_m), 0.75 + 0.40 * _sigmoid((vr - 0.95) / 0.18)))
    return True, round(mult, 4), "warmup_accept"


def evaluate_strategy_timesfm_sizing(
    *,
    strategy_id: str | None,
    sota_meta: Mapping[str, Any] | None = None,
    frame_metrics: Mapping[str, Any] | None = None,
    fallback_vol_ratio: float | None = None,
    rule_override: Mapping[str, Any] | None = None,
) -> tuple[float, str] | None:
    """Evaluate deterministic strategy-aware TimesFM sizing multiplier (returns 0.0 on fail-closed veto)."""
    sid = (strategy_id or "").strip().lower()
    if not sid:
        return None
    rule = rule_override if isinstance(rule_override, Mapping) else {}
    meta = sota_meta if isinstance(sota_meta, Mapping) else {}
    fm = frame_metrics if isinstance(frame_metrics, Mapping) else {}

    mode = str(rule.get("mode") or "")
    if not mode:
        default_modes = {
            "connors_rsi2_equity": "equity_mr_crash_only",
            "index_ibs_pullback": "index_ibs_tiered",
            "equity_intraday_gap_fade": "gap_fade_3frame",
            "equity_gap_fade_bear_short": "neutral",
            "fx_yield_carry_jpy": "neutral",
            "crypto_asymmetric_trend": "neutral",
            "metals_donchian_trend": "metals_vol_gate",
            "london_gold_breakout": "neutral",
            "crypto_donchian_h4": "crypto_drift_guard",
        }
        mode = default_modes.get(sid, "")
    if not mode:
        return None

    if mode == "neutral":
        return 1.0, ("london_gold_neutral" if sid == "london_gold_breakout" else f"{sid}_neutral")

    if mode == "metals_vol_gate":
        raw_vr = meta.get("horizon_matched_vol_ratio", fallback_vol_ratio)
        if raw_vr is None:
            return None
        vr = float(raw_vr)
        if not math.isfinite(vr) or vr <= 0.0:
            return 0.0, "metals_nonfinite_vr_veto"
        chop_max = float(rule.get("chop_vr_max", 0.85))
        exp_min = float(rule.get("expand_vr_min", 1.05))
        blow_max = float(rule.get("blowoff_vr_max", 2.40))
        max_m = float(rule.get("max_mult", 1.15))
        miscov_m = float(rule.get("miscov_mult", 0.85))
        if vr >= blow_max:
            return 0.50, f"metals_blowoff_throttle(vr={vr:.3f})"
        if bool(meta.get("miscoverage_riskoff", False)):
            return miscov_m, f"metals_miscoverage_riskoff(vr={vr:.3f})"
        if vr < chop_max:
            tilt = round(max(0.80, 0.80 + 0.20 * (vr / chop_max)), 4)
            return tilt, f"metals_compression_soft_tilt(vr={vr:.3f})"
        if exp_min <= vr < blow_max:
            mult = round(min(max_m, 1.0 + (max_m - 1.0) * (vr - exp_min) / max(blow_max - exp_min, 1e-6)), 4)
            return mult, f"metals_vol_expand_boost(vr={vr:.3f})"
        return 1.0, f"metals_vol_neutral(vr={vr:.3f})"

    if mode == "crypto_drift_guard":
        raw_drift = meta.get("raw_drift_atr")
        if raw_drift is None:
            return None
        drift = float(raw_drift)
        if not math.isfinite(drift):
            return 0.50, "crypto_nonfinite_drift_defensive"
        para_max = float(rule.get("parabolic_drift_max", 0.60))
        min_m = float(rule.get("min_mult", 0.50))
        if drift > para_max:
            return min_m, f"crypto_parabolic_throttle(drift={drift:.3f})"
        if drift <= 0.0:
            return 1.15, f"crypto_fresh_breakout_boost(drift={drift:.3f})"
        return 1.0, f"crypto_drift_neutral(drift={drift:.3f})"

    if not fm:
        return None
    dt = float(fm.get("dt_ens3", fm.get("down_tail_to_sl", 1.0)))
    d1 = float(fm.get("d1_ens3", fm.get("d1_drift_atr", 0.0)))
    vr = float(fm.get("vr_ens2", fm.get("vol_ratio", 1.0)))
    score = float(fm.get("clean_sota_score", 0.0))
    if not (math.isfinite(dt) and math.isfinite(d1) and math.isfinite(vr) and math.isfinite(score)):
        return 0.0, "3frame_nonfinite_veto"

    if mode == "equity_mr_crash_only":
        if dt >= 1.85 or vr >= 1.90:
            return 0.0, f"s1_crash_veto(dt={dt:.2f},vr={vr:.2f})"
        return (1.25, "s1_favorable") if (score >= 0.0 or d1 <= -0.05) else (0.85, "s1_cautious")

    if mode == "index_ibs_tiered":
        if dt >= 1.85 or vr >= 2.10:
            return 0.50, "s2_extreme_vol_throttle"
        if vr >= 0.90 and score >= -0.30:
            return 1.20, "s2_favorable_vol"
        if score < -0.75:
            return 0.80, "s2_weak_score"
        return 1.00, "s2_neutral"

    if mode == "gap_fade_3frame":
        raw_m = fm.get("risk_multiplier")
        if raw_m is not None:
            m_val = float(raw_m)
            if not math.isfinite(m_val) or m_val <= 0.0:
                return 0.0, "s5_veto"
            return max(0.80, min(1.25, m_val)), "s5_3frame_bounded"
        return 1.00, "s5_neutral"
    return None


def compute_cross_asset_vol_shock_multiplier(
    benchmark_vol_ratios: Mapping[str, float],
    shock_cfg: Mapping[str, Any] | None = None,
) -> tuple[float, dict[str, Any]]:
    """Compute portfolio throttle multiplier when benchmark TimesFM volatility ratios spike."""
    cfg = shock_cfg or {}
    if not cfg.get("enabled", True):
        return 1.0, {"active": False, "reason": "disabled"}
    vals = [float(v) for v in benchmark_vol_ratios.values() if isinstance(v, (int, float)) and math.isfinite(float(v))]
    if len(vals) < 2:
        return 1.0, {"active": False, "count": len(vals)}
    med_vr = float(np.median(vals))
    max_vr = float(max(vals))
    med_thr = float(cfg.get("median_vol_ratio_threshold", 1.15))
    max_thr = float(cfg.get("max_vol_ratio_threshold", 1.35))
    triggered = med_vr >= med_thr or max_vr >= max_thr
    throttle = float(cfg.get("heat_throttle_multiplier", 0.75))
    shadow = bool(cfg.get("shadow_only", False))
    eff_mult = 1.0 if (not triggered or shadow) else max(0.3, min(1.0, throttle))
    return eff_mult, {
        "active": triggered,
        "shadow_only": shadow,
        "median_vr": round(med_vr, 3),
        "max_vr": round(max_vr, 3),
        "multiplier": eff_mult,
    }


def compute_safe_partial_lots(total_volume: float, fraction: float, lot_step: float, min_lot: float) -> float:
    """Round partial close lots DOWN to broker lot_step; return 0.0 if either leg drops below min_lot."""
    if not all(
        isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)
        for v in (total_volume, fraction, lot_step, min_lot)
    ):
        return 0.0
    if not (
        math.isfinite(float(total_volume))
        and math.isfinite(float(fraction))
        and math.isfinite(float(lot_step))
        and math.isfinite(float(min_lot))
    ):
        return 0.0
    if (
        float(total_volume) <= 0.0
        or not (0.0 < float(fraction) < 1.0)
        or float(lot_step) <= 0.0
        or float(min_lot) <= 0.0
    ):
        return 0.0
    d_tot = Decimal(str(total_volume))
    d_step = Decimal(str(lot_step))
    d_min = Decimal(str(min_lot))
    d_part = ((d_tot * Decimal(str(fraction))) / d_step).to_integral_value(rounding=ROUND_DOWN) * d_step
    if d_part < d_min or (d_tot - d_part) < d_min:
        return 0.0
    return float(d_part)


def validate_residual_diagnostics(
    actual: Sequence[float] | np.ndarray,
    predicted: Sequence[float] | np.ndarray,
    *,
    lags: tuple[int, ...] = (1, 3, 5, 10),
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Run Rust-accelerated Durbin-Watson & Ljung-Box diagnostics on realized forecast residuals."""
    y_true = np.asarray(actual, dtype=np.float64)
    y_pred = np.asarray(predicted, dtype=np.float64)
    if y_true.size != y_pred.size:
        return {"ok": False, "white_noise": False, "reason": "length_mismatch"}
    mask = np.isfinite(y_true) & np.isfinite(y_pred)
    residuals = y_true[mask] - y_pred[mask]
    n = int(residuals.size)
    if n < 15:
        return {"ok": False, "white_noise": False, "reason": "insufficient_samples", "n": n}
    dw = durbin_watson_f64(residuals)
    valid_lags = [int(lag) for lag in lags if lag < n // 2] or [max(1, min(5, n // 3))]
    lb = ljung_box_f64(residuals, valid_lags)
    if dw is None or not math.isfinite(dw) or lb is None:
        return {"ok": False, "white_noise": False, "reason": "kernel_unavailable", "n": n}
    pvals = {int(lag): round(float(p), 5) for lag, p in zip(valid_lags, lb[1])}
    white_noise = (1.4 <= dw <= 2.6) and all(p >= alpha for p in pvals.values())
    return {
        "ok": True,
        "n": n,
        "durbin_watson": round(float(dw), 4),
        "ljung_box_pvalues": pvals,
        "white_noise": bool(white_noise),
        "mae": round(float(np.mean(np.abs(residuals))), 6),
    }


__all__ = [
    "QUANTILE_KEYS",
    "TAUS_DECILES",
    "Z_NORM_DECILES",
    "Z_T6_DECILES",
    "compute_3frame_composite_score",
    "compute_cross_asset_vol_shock_multiplier",
    "compute_ols_beta_causal",
    "compute_robust_wilder_atr",
    "compute_safe_partial_lots",
    "compute_trade_tail_metrics",
    "compute_yang_zhang_log_vol",
    "evaluate_causal_wf_decision",
    "evaluate_strategy_timesfm_sizing",
    "validate_residual_diagnostics",
]
