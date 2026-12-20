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


def build_sota_pool_with_meta(
    *,
    current_price: float,
    log_returns_ctx: np.ndarray,
    log_yz_ctx: np.ndarray,
    q_logret: Mapping[str, Sequence[float]],
    q_yz: Mapping[str, Sequence[float]],
    q_yz_cross: Mapping[str, Sequence[float]] | None,
    horizon_steps: int,
    hedge_weights: Sequence[float] = (0.45, 0.25, 0.30),
    s_lo: float = 1.0,
    s_hi: float = 1.0,
    use_student_t6: bool = True,
    baseline_atr: float = 0.0,
    generated_at: datetime | None = None,
    timeframe: str = "H1",
    miscoverage_riskoff: bool = False,
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """Combine LogRet + Yang-Zhang NeuralVol [t6] + CrossYZ and emit calibration metadata."""
    z_vec = np.asarray(Z_T6_DECILES if use_student_t6 else Z_NORM_DECILES, dtype=np.float64)
    rms_lr = float(np.sqrt(np.mean(log_returns_ctx**2))) if log_returns_ctx.size > 0 else 0.01
    yz_raw = np.exp(log_yz_ctx)
    rms_yz = max(float(np.sqrt(np.mean(yz_raw**2))), 1e-6) if yz_raw.size > 0 else 0.01
    scale_yz = float(np.clip(rms_lr / rms_yz, 0.45, 2.0))

    lr_mat = np.asarray([q_logret[k][:horizon_steps] for k in QUANTILE_KEYS], dtype=np.float64).T
    yz_q50 = np.asarray(q_yz["q50"][:horizon_steps], dtype=np.float64)
    has_cross = q_yz_cross is not None and "q50" in q_yz_cross
    yzc_q50 = np.asarray(q_yz_cross["q50"][:horizon_steps], dtype=np.float64) if has_cross and q_yz_cross else yz_q50

    w_arr = np.asarray(
        list(hedge_weights[:3]) if has_cross else [hedge_weights[0], hedge_weights[1] + hedge_weights[2], 0.0],
        dtype=np.float64,
    )
    w_sum = float(np.sum(w_arr))
    w_arr = (w_arr / w_sum) if w_sum > 0.0 else np.asarray([0.5, 0.5, 0.0], dtype=np.float64)

    out: dict[str, list[float]] = {k: [] for k in QUANTILE_KEYS}
    steps = min(horizon_steps, lr_mat.shape[0], yz_q50.size, yzc_q50.size)
    last_lr_cum = np.zeros(9, dtype=np.float64)
    last_sig_yz = 0.0
    last_sig_yzc = 0.0
    for idx in range(steps):
        sqrt_t = math.sqrt(idx + 1)
        lr_slice = lr_mat[: idx + 1]
        lr_cum = np.sum(lr_slice - lr_slice[:, 4:5], axis=0) / sqrt_t
        sig_yz = float(np.sqrt(np.sum(np.exp(2.0 * yz_q50[: idx + 1])))) * scale_yz
        sig_yzc = float(np.sqrt(np.sum(np.exp(2.0 * yzc_q50[: idx + 1])))) * scale_yz
        last_lr_cum = lr_cum
        last_sig_yz = sig_yz
        last_sig_yzc = sig_yzc
        mix_ret = w_arr[0] * lr_cum + w_arr[1] * (z_vec * sig_yz) + w_arr[2] * (z_vec * sig_yzc)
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
        q90_ret = math.log(max(1e-9, out["q90"][-1]) / current_price)
        q10_ret = math.log(max(1e-9, out["q10"][-1]) / current_price)
        sigma_bar = max(rms_lr, 1e-6)
        h_vr = round(max(0.10, min(5.00, (q90_ret - q10_ret) / (2.880 * sigma_bar * math.sqrt(steps)))), 4)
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
        },
        "experts_ret_deciles": {
            "logret": [round(float(x), 6) for x in last_lr_cum.tolist()],
            "yz": [round(float(x), 6) for x in (z_vec * last_sig_yz).tolist()],
            "yz_cross": [round(float(x), 6) for x in (z_vec * last_sig_yzc).tolist()] if has_cross else None,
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
    hedge_weights: Sequence[float] = (0.45, 0.25, 0.30),
    s_lo: float = 1.0,
    s_hi: float = 1.0,
    use_student_t6: bool = True,
) -> dict[str, list[float]]:
    """Combine LogRet + Yang-Zhang NeuralVol [t6] + CrossYZ into calibrated quantile price paths."""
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
    """Perform one strictly causal Split-Tail Asymmetric ACI + Online Hedge update step."""
    cur = dict(state or {})
    s_lo = float(cur.get("s_lo", 1.0))
    s_hi = float(cur.get("s_hi", 1.0))
    raw_w = cur.get("hedge_w")
    w = (
        np.asarray([float(x) for x in raw_w[:3]], dtype=np.float64)
        if isinstance(raw_w, list) and len(raw_w) >= 3
        else np.asarray([0.45, 0.25, 0.30], dtype=np.float64)
    )
    if math.isfinite(actual_ret) and len(q_ret_deciles) >= 9:
        miss_lo = 1.0 if actual_ret < float(q_ret_deciles[0]) else 0.0
        miss_hi = 1.0 if actual_ret > float(q_ret_deciles[8]) else 0.0
        s_lo = float(np.clip(s_lo * math.exp(gamma * (miss_lo - alpha_lo)), min_scale, max_scale))
        s_hi = float(np.clip(s_hi * math.exp(gamma * (miss_hi - alpha_hi)), min_scale, max_scale))
    if expert_losses_bps is not None and len(expert_losses_bps) >= 2:
        l0, l1 = expert_losses_bps[0], expert_losses_bps[1]
        l2 = expert_losses_bps[2] if len(expert_losses_bps) >= 3 else None
        if l0 is not None and l1 is not None:
            if l2 is not None and math.isfinite(float(l2)):
                losses3 = np.asarray([float(l0), float(l1), float(l2)], dtype=np.float64)
                if np.all(np.isfinite(losses3)):
                    losses3 = losses3 - float(np.min(losses3))
                    w = w * np.exp(-eta * losses3)
                    w = np.maximum(w, 0.05)
                    w = w / float(np.sum(w))
            else:
                losses2 = np.asarray([float(l0), float(l1)], dtype=np.float64)
                if np.all(np.isfinite(losses2)):
                    losses2 = losses2 - float(np.min(losses2))
                    kept_w2 = float(max(0.05, min(0.90, w[2])))
                    active_mass = 1.0 - kept_w2
                    w_active = w[:2] * np.exp(-eta * losses2)
                    w_active = np.maximum(w_active, 0.05)
                    w_active = w_active * (active_mass / float(np.sum(w_active)))
                    w = np.asarray([float(w_active[0]), float(w_active[1]), kept_w2], dtype=np.float64)
                    w = w / float(np.sum(w))
    cur["s_lo"] = round(s_lo, 4)
    cur["s_hi"] = round(s_hi, 4)
    cur["hedge_w"] = [round(float(x), 4) for x in w.tolist()]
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
                return parsed
        except ValueError as exc:
            logger.debug("[%s/%s] Ignoring malformed TimesFM calibration state: %s", symbol, timeframe, exc)
    return {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [0.45, 0.25, 0.30]}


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
