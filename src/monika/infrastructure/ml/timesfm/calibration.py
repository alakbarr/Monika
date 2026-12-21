"""Online calibration, hedge pooling, split-tail ACI, and causal expanding WF tracker for TimesFM 3.0."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.risk.timesfm_math import (
    QUANTILE_KEYS,
    TAUS_DECILES,
    Z_NORM_DECILES,
    Z_T6_DECILES,
    compute_yang_zhang_log_vol,
    validate_residual_diagnostics,
)
from monika.infrastructure.database.domain_models.system import SystemConfig

logger = logging.getLogger("TradingAgent.TimesFMCalibration")

_WF_CONFIG_KEY = "timesfm_causal_wf_scores"
_MAX_WF_ENTRIES = 500


def _cal_config_key(symbol: str, timeframe: str) -> str:
    return f"tfm_cal:{symbol}:{timeframe}"[:100]


def _wf_config_key(strategy_id: str | None = None) -> str:
    sid = (strategy_id or "").strip()
    return f"{_WF_CONFIG_KEY}:{sid}"[:100] if sid else _WF_CONFIG_KEY


_TF_STEP_MINUTES: dict[str, int] = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
    "W1": 10080,
}


def timeframe_step_timedelta(timeframe: str) -> timedelta:
    """Return canonical bar duration for a TimesFM timeframe label."""
    return timedelta(minutes=_TF_STEP_MINUTES.get(timeframe.upper().strip(), 60))


def pinball_loss_bps(actual_ret: float, q_ret: Sequence[float] | np.ndarray) -> float:
    """Compute discrete multi-quantile Pinball Loss in basis points."""
    arr = np.asarray(q_ret, dtype=np.float64)
    diff = float(actual_ret) - arr
    taus = np.asarray(TAUS_DECILES, dtype=np.float64)
    return float(np.mean(np.maximum(taus * diff, (taus - 1.0) * diff))) * 10000.0


_DEFAULT_HEDGE_WEIGHTS: tuple[float, float, float, float] = (0.25, 0.25, 0.15, 0.35)


def _expand_hedge_weights(raw: Sequence[float] | None) -> list[float]:
    """Normalize 4-expert weights or expand legacy 3-expert weights onto 4 slots."""
    if not isinstance(raw, (list, tuple)):
        return list(_DEFAULT_HEDGE_WEIGHTS)
    if len(raw) >= 4:
        return [float(x) for x in raw[:4]]
    if len(raw) == 3:
        w3 = [max(0.0, float(x)) for x in raw]
        s3 = sum(w3)
        if s3 > 0.0 and all(math.isfinite(x) for x in w3):
            return [w3[0] * 0.65 / s3, w3[1] * 0.65 / s3, w3[2] * 0.65 / s3, 0.35]
    return list(_DEFAULT_HEDGE_WEIGHTS)


def _compute_jensen_var_steps(q_map: Mapping[str, Sequence[float]], horizon_steps: int) -> np.ndarray:
    """Compute Jensen-corrected log-variance steps from (q10, q50, q90) safely."""
    if horizon_steps <= 0:
        return np.empty(0, dtype=np.float64)
    q50_raw = q_map.get("q50")
    if not q50_raw:
        return np.empty(0, dtype=np.float64)
    q50 = np.asarray(q50_raw[:horizon_steps], dtype=np.float64)
    q10_raw = q_map.get("q10")
    q90_raw = q_map.get("q90")
    if q10_raw is not None and q90_raw is not None and len(q10_raw) >= q50.size and len(q90_raw) >= q50.size:
        q10 = np.asarray(q10_raw[: q50.size], dtype=np.float64)
        q90 = np.asarray(q90_raw[: q50.size], dtype=np.float64)
        if bool(np.all(np.isfinite(q10)) and np.all(np.isfinite(q90))):
            sig_x = np.maximum(0.0, (q90 - q10) / 2.563)
        else:
            sig_x = np.zeros_like(q50)
    else:
        sig_x = np.zeros_like(q50)
    return np.exp(2.0 * q50 + 2.0 * np.minimum(sig_x**2, 1.0))


def _project_capped_simplex(
    vals: Sequence[float],
    *,
    lo: float = 0.05,
    hi: float = 0.70,
    target_sum: float = 1.0,
    max_iter: int = 60,
) -> list[float]:
    """Exact Euclidean projection onto {x in [lo, hi]^n : sum(x) == target_sum} via Lagrange bisection."""
    n = len(vals)
    if n == 0:
        return []
    arr = [float(v) for v in vals]
    if not all(math.isfinite(v) for v in arr):
        return [target_sum / n] * n
    lam_lo = lo - max(arr)
    lam_hi = hi - min(arr)
    for _ in range(max_iter):
        lam_mid = 0.5 * (lam_lo + lam_hi)
        s_mid = sum(min(hi, max(lo, v + lam_mid)) for v in arr)
        if s_mid < target_sum:
            lam_lo = lam_mid
        else:
            lam_hi = lam_mid
    lam = 0.5 * (lam_lo + lam_hi)
    return [min(hi, max(lo, v + lam)) for v in arr]


def build_sota_pool_with_meta(
    *,
    current_price: float,
    log_returns_ctx: np.ndarray,
    log_yz_ctx: np.ndarray,
    q_logret: Mapping[str, Sequence[float]],
    q_yz: Mapping[str, Sequence[float]],
    q_yz_cross: Mapping[str, Sequence[float]] | None,
    horizon_steps: int,
    hedge_weights: Sequence[float] = _DEFAULT_HEDGE_WEIGHTS,
    s_lo: float = 1.0,
    s_hi: float = 1.0,
    use_student_t6: bool = True,
    baseline_atr: float = 0.0,
    generated_at: datetime | None = None,
    timeframe: str = "H1",
    miscoverage_riskoff: bool = False,
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """Combine LogRet + Jensen Yang-Zhang [t6] + CrossYZ + EWMA and emit calibration metadata."""
    z_vec = np.asarray(Z_T6_DECILES if use_student_t6 else Z_NORM_DECILES, dtype=np.float64)
    rms_lr = float(np.sqrt(np.mean(log_returns_ctx**2))) if log_returns_ctx.size > 0 else 0.01
    yz_raw = np.exp(log_yz_ctx)
    rms_yz = max(float(np.sqrt(np.mean(yz_raw**2))), 1e-6) if yz_raw.size > 0 else 0.01
    scale_yz = float(np.clip(rms_lr / rms_yz, 0.45, 2.0))
    ewma_var_bar = float(np.mean(log_returns_ctx[-24:] ** 2)) if log_returns_ctx.size >= 8 else rms_lr**2

    lr_mat = np.asarray([q_logret[k][:horizon_steps] for k in QUANTILE_KEYS], dtype=np.float64).T
    var_yz_step = _compute_jensen_var_steps(q_yz, horizon_steps)
    has_cross = q_yz_cross is not None and "q50" in q_yz_cross
    var_yzc_step = _compute_jensen_var_steps(q_yz_cross, horizon_steps) if (has_cross and q_yz_cross) else var_yz_step

    exp_w = _expand_hedge_weights(hedge_weights)
    w_arr = np.asarray(
        exp_w if has_cross else [exp_w[0], exp_w[1] + exp_w[2], 0.0, exp_w[3]],
        dtype=np.float64,
    )
    w_sum = float(np.sum(w_arr))
    w_arr = (w_arr / w_sum) if w_sum > 0.0 else np.asarray(_DEFAULT_HEDGE_WEIGHTS, dtype=np.float64)

    out: dict[str, list[float]] = {k: [] for k in QUANTILE_KEYS}
    steps = min(horizon_steps, lr_mat.shape[0], var_yz_step.size, var_yzc_step.size)
    last_lr_cum = np.zeros(9, dtype=np.float64)
    last_sig_yz = 0.0
    last_sig_yzc = 0.0
    last_sig_ewma = 0.0
    for idx in range(steps):
        sqrt_t = math.sqrt(idx + 1)
        lr_slice = lr_mat[: idx + 1]
        lr_cum = np.sum(lr_slice - lr_slice[:, 4:5], axis=0) / sqrt_t
        sig_yz = float(np.sqrt(np.sum(var_yz_step[: idx + 1]))) * scale_yz
        sig_yzc = float(np.sqrt(np.sum(var_yzc_step[: idx + 1]))) * scale_yz
        sig_ewma = math.sqrt(max(1e-12, ewma_var_bar * (idx + 1)))
        last_lr_cum = lr_cum
        last_sig_yz = sig_yz
        last_sig_yzc = sig_yzc
        last_sig_ewma = sig_ewma
        mix_ret = (
            w_arr[0] * lr_cum
            + w_arr[1] * (z_vec * sig_yz)
            + w_arr[2] * (z_vec * sig_yzc)
            + w_arr[3] * (z_vec * sig_ewma)
        )
        med = float(mix_ret[4])
        cal = np.array(
            [med + (float(mix_ret[k]) - med) * (s_lo if k < 4 else (s_hi if k > 4 else 1.0)) for k in range(9)],
            dtype=np.float64,
        )
        cal = np.sort(np.clip(cal, -0.8, 0.8))
        px = current_price * np.exp(cal)
        for k, q_name in enumerate(QUANTILE_KEYS):
            out[q_name].append(round(float(px[k]), 5))

    if steps > 0 and current_price > 0.0:
        if log_yz_ctx.size > 0:
            ctx_yz_var = max(1e-12, float(np.mean(np.exp(2.0 * log_yz_ctx[-min(log_yz_ctx.size, steps) :]))))
            pred_yz_var = max(1e-12, float(np.mean(var_yz_step[:steps])))
            h_vr = round(max(0.10, min(5.00, math.sqrt(pred_yz_var / ctx_yz_var))), 4)
        else:
            h_vr = 1.0
        raw_drift = float(np.sum(lr_mat[:steps, 4]))
        raw_q50 = round(float(current_price * math.exp(max(-0.8, min(0.8, raw_drift)))), 5)
        raw_drift_atr = round((raw_q50 - current_price) / baseline_atr, 4) if baseline_atr > 0.0 else 0.0
    else:
        h_vr = 1.0
        raw_q50 = round(float(current_price), 5)
        raw_drift_atr = 0.0

    target_resolve_utc: str | None = None
    if generated_at is not None and steps > 0:
        gen_utc = generated_at if generated_at.tzinfo is not None else generated_at.replace(tzinfo=timezone.utc)
        target_resolve_utc = (gen_utc + timeframe_step_timedelta(timeframe) * steps).isoformat()

    sota_meta: dict[str, Any] = {
        "experts_ret_q50": {
            "logret": round(float(last_lr_cum[4]), 6),
            "yz": 0.0,
            "yz_cross": 0.0 if has_cross else None,
            "ewma": 0.0,
        },
        "experts_ret_deciles": {
            "logret": [round(float(x), 6) for x in last_lr_cum.tolist()],
            "yz": [round(float(x), 6) for x in (z_vec * last_sig_yz).tolist()],
            "yz_cross": [round(float(x), 6) for x in (z_vec * last_sig_yzc).tolist()] if has_cross else None,
            "ewma": [round(float(x), 6) for x in (z_vec * last_sig_ewma).tolist()],
        },
        "scale_yz": round(scale_yz, 6),
        "z_vec": [round(float(x), 5) for x in z_vec.tolist()],
        "raw_q50": raw_q50,
        "horizon_matched_vol_ratio": h_vr,
        "raw_drift_atr": raw_drift_atr,
        "miscoverage_riskoff": bool(miscoverage_riskoff),
        "has_cross": has_cross,
        "target_resolve_utc": target_resolve_utc,
    }
    return out, sota_meta


def build_sota_pool_quantiles(
    *,
    current_price: float,
    log_returns_ctx: np.ndarray,
    log_yz_ctx: np.ndarray,
    q_logret: Mapping[str, Sequence[float]],
    q_yz: Mapping[str, Sequence[float]],
    q_yz_cross: Mapping[str, Sequence[float]] | None,
    horizon_steps: int,
    hedge_weights: Sequence[float] = _DEFAULT_HEDGE_WEIGHTS,
    s_lo: float = 1.0,
    s_hi: float = 1.0,
    use_student_t6: bool = True,
) -> dict[str, list[float]]:
    """Combine LogRet + Jensen Yang-Zhang [t6] + CrossYZ + EWMA into calibrated quantile price paths."""
    quantiles, _ = build_sota_pool_with_meta(
        current_price=current_price,
        log_returns_ctx=log_returns_ctx,
        log_yz_ctx=log_yz_ctx,
        q_logret=q_logret,
        q_yz=q_yz,
        q_yz_cross=q_yz_cross,
        horizon_steps=horizon_steps,
        hedge_weights=hedge_weights,
        s_lo=s_lo,
        s_hi=s_hi,
        use_student_t6=use_student_t6,
    )
    return quantiles


def update_split_tail_and_hedge_state(
    state: Mapping[str, Any] | None,
    *,
    actual_ret: float,
    q_ret_deciles: Sequence[float],
    expert_losses_bps: Sequence[float | None] | None = None,
    alpha_lo: float = 0.10,
    alpha_hi: float = 0.10,
    gamma: float = 0.05,
    min_scale: float = 0.65,
    max_scale: float = 1.75,
    eta: float = 0.012,
) -> dict[str, Any]:
    """Perform one strictly causal Split-Tail Asymmetric ACI + 4-expert Online Hedge update step."""
    cur = dict(state or {})
    s_lo = float(cur.get("s_lo", 1.0))
    s_hi = float(cur.get("s_hi", 1.0))
    raw_w = cur.get("hedge_w")
    w_init = _expand_hedge_weights(raw_w if isinstance(raw_w, (list, tuple)) else None)
    w = _project_capped_simplex(w_init, lo=0.05, hi=0.70, target_sum=1.0, max_iter=60)
    if math.isfinite(actual_ret) and len(q_ret_deciles) >= 9:
        miss_lo = 1.0 if actual_ret < float(q_ret_deciles[0]) else 0.0
        miss_hi = 1.0 if actual_ret > float(q_ret_deciles[8]) else 0.0
        s_lo = float(np.clip(s_lo * math.exp(gamma * (miss_lo - alpha_lo)), min_scale, max_scale))
        s_hi = float(np.clip(s_hi * math.exp(gamma * (miss_hi - alpha_hi)), min_scale, max_scale))
    if expert_losses_bps is not None:
        padded: list[float | None] = list(expert_losses_bps[:4]) + [None] * max(0, 4 - len(expert_losses_bps))
        active_idx: list[int] = []
        active_losses: list[float] = []
        for idx, lv in enumerate(padded):
            if lv is not None and not isinstance(lv, bool):
                fv = float(lv)
                if math.isfinite(fv):
                    active_idx.append(idx)
                    active_losses.append(fv)
        if len(active_idx) >= 2:
            min_loss = min(active_losses)
            inactive_set = {i for i in range(4) if i not in active_idx}
            kept_mass = sum(w[j] for j in inactive_set)
            active_raw = [w[i] * math.exp(-eta * (lv - min_loss)) for i, lv in zip(active_idx, active_losses)]
            active_proj = _project_capped_simplex(
                active_raw, lo=0.05, hi=0.70, target_sum=max(0.0, 1.0 - kept_mass), max_iter=60
            )
            for i, wi in zip(active_idx, active_proj):
                w[i] = wi
    cur["s_lo"] = round(s_lo, 4)
    cur["s_hi"] = round(s_hi, 4)
    cur["hedge_w"] = [round(float(x), 4) for x in w]
    cur["miscoverage_riskoff"] = bool(s_lo >= 1.45 or s_hi >= 1.45)
    return cur


async def load_calibration_state(session: AsyncSession, symbol: str, timeframe: str) -> dict[str, Any]:
    """Load per-(symbol, timeframe) calibration state JSON from SystemConfig."""
    key = _cal_config_key(symbol, timeframe)
    row = (await session.execute(select(SystemConfig.value).where(SystemConfig.key == key))).scalar_one_or_none()
    if isinstance(row, str) and row.strip():
        try:
            parsed = json.loads(row)
            if isinstance(parsed, dict):
                if isinstance(parsed.get("hedge_w"), list) and len(parsed["hedge_w"]) == 3:
                    parsed["hedge_w"] = [round(x, 4) for x in _expand_hedge_weights(parsed["hedge_w"])]
                return parsed
        except ValueError as exc:
            logger.debug("[%s/%s] Ignoring malformed TimesFM calibration state: %s", symbol, timeframe, exc)
    return {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": list(_DEFAULT_HEDGE_WEIGHTS)}


async def save_calibration_state(session: AsyncSession, symbol: str, timeframe: str, state: Mapping[str, Any]) -> None:
    """Atomically upsert per-(symbol, timeframe) calibration state into SystemConfig."""
    await SystemConfig.upsert(
        session,
        key=_cal_config_key(symbol, timeframe),
        value=json.dumps(dict(state), separators=(",", ":")),
        description=f"TimesFM Split-Tail ACI & Hedge Pool state for {symbol} {timeframe}",
    )


def evaluate_and_update_calibration_state(
    state: Mapping[str, Any],
    *,
    actual_closes: Sequence[float],
    predicted_q50s: Sequence[float],
    last_actual_ret: float | None = None,
    last_q_ret_deciles: Sequence[float] | None = None,
    expert_losses_bps: Sequence[float | None] | None = None,
    conformal_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Update Split-Tail ACI, Hedge weights, and Rust residual white-noise diagnostics."""
    cfg = conformal_cfg or {}
    updated = update_split_tail_and_hedge_state(
        state,
        actual_ret=last_actual_ret if last_actual_ret is not None else float("nan"),
        q_ret_deciles=last_q_ret_deciles or (),
        expert_losses_bps=expert_losses_bps,
        alpha_lo=float(cfg.get("alpha_lo", 0.10)),
        alpha_hi=float(cfg.get("alpha_hi", 0.10)),
        gamma=float(cfg.get("aci_gamma", 0.05)),
        min_scale=float(cfg.get("min_scale", 0.65)),
        max_scale=float(cfg.get("max_scale", 1.75)),
        eta=float(cfg.get("hedge_eta", 0.012)),
    )
    min_samples = int(cfg.get("residual_check_min_samples", 15))
    if len(actual_closes) >= min_samples and len(predicted_q50s) == len(actual_closes):
        diag = validate_residual_diagnostics(actual_closes, predicted_q50s)
        updated["residual_ok"] = bool(diag.get("ok", False))
        updated["white_noise"] = bool(diag.get("white_noise", False))
        if "durbin_watson" in diag:
            updated["dw"] = diag["durbin_watson"]
    return updated


class CausalExpandingScoreTracker:
    """Persists daily 3-frame composite scores in SystemConfig with strict `< today` reads."""

    def __init__(self, entries: list[tuple[str, float]] | None = None) -> None:
        self._entries: list[tuple[str, float]] = list(entries or [])

    def prior_scores(self, trade_date_iso: str) -> list[float]:
        """Return all finite scores strictly earlier than `trade_date_iso` (YYYY-MM-DD)."""
        cutoff = str(trade_date_iso)[:10]
        return [score for dt_s, score in self._entries if dt_s < cutoff and math.isfinite(score)]

    def record_batch(self, trade_date_iso: str, scores: Sequence[float]) -> None:
        """Append today's evaluated scores AFTER all same-day decisions finish."""
        day = str(trade_date_iso)[:10]
        for raw in scores:
            f_val = float(raw)
            if math.isfinite(f_val):
                self._entries.append((day, round(f_val, 4)))
        if len(self._entries) > _MAX_WF_ENTRIES:
            self._entries = self._entries[-_MAX_WF_ENTRIES:]

    def to_json(self) -> str:
        return json.dumps(
            {"version": 1, "entries": [[d, s] for d, s in self._entries]},
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str | None) -> CausalExpandingScoreTracker:
        if not raw or not raw.strip():
            return cls([])
        try:
            payload = json.loads(raw)
            raw_entries = payload.get("entries") if isinstance(payload, dict) else None
            parsed: list[tuple[str, float]] = []
            if isinstance(raw_entries, list):
                for item in raw_entries:
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        dt_s = str(item[0])[:10]
                        sc = float(item[1])
                        if math.isfinite(sc):
                            parsed.append((dt_s, sc))
            return cls(parsed)
        except (ValueError, TypeError) as exc:
            logger.debug("Ignoring malformed CausalExpandingScoreTracker payload: %s", exc)
            return cls([])

    @classmethod
    async def load(cls, session: AsyncSession, strategy_id: str | None = None) -> CausalExpandingScoreTracker:
        key = _wf_config_key(strategy_id)
        row = (await session.execute(select(SystemConfig.value).where(SystemConfig.key == key))).scalar_one_or_none()
        if (not isinstance(row, str) or not row.strip()) and strategy_id:
            row = (
                await session.execute(select(SystemConfig.value).where(SystemConfig.key == _WF_CONFIG_KEY))
            ).scalar_one_or_none()
        return cls.from_json(row if isinstance(row, str) else None)

    async def save(self, session: AsyncSession, strategy_id: str | None = None) -> None:
        key = _wf_config_key(strategy_id)
        await SystemConfig.upsert(
            session,
            key=key,
            value=self.to_json(),
            description=f"TimesFM 3-frame causal expanding walk-forward composite scores ({strategy_id or 'global'})",
        )


def compute_context_log_returns_and_yz(df: Any, max_len: int) -> tuple[np.ndarray, np.ndarray]:
    """Extract aligned causal log-returns and Yang-Zhang log-vol arrays from an OHLCV DataFrame."""
    closes = np.maximum(df["close"].to_numpy(dtype=np.float64), 1e-9)
    opens = np.maximum(df["open"].to_numpy(dtype=np.float64), 1e-9)
    highs = np.maximum(df["high"].to_numpy(dtype=np.float64), 1e-9)
    lows = np.maximum(df["low"].to_numpy(dtype=np.float64), 1e-9)
    n = min(int(closes.size), int(max_len))
    if closes.size > n:
        lr = np.diff(np.log(closes[-(n + 1) :]))
    else:
        lr = np.diff(np.log(closes))
    yz = compute_yang_zhang_log_vol(opens[-n:], highs[-n:], lows[-n:], closes[-n:])
    return lr, yz


def utc_date_iso(dt: datetime) -> str:
    """Format a datetime into canonical YYYY-MM-DD UTC date string."""
    return dt.strftime("%Y-%m-%d")


__all__ = [
    "CausalExpandingScoreTracker",
    "build_sota_pool_quantiles",
    "build_sota_pool_with_meta",
    "compute_context_log_returns_and_yz",
    "evaluate_and_update_calibration_state",
    "load_calibration_state",
    "pinball_loss_bps",
    "save_calibration_state",
    "timeframe_step_timedelta",
    "update_split_tail_and_hedge_state",
    "utc_date_iso",
]
