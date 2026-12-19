"""SOTA TimesFM 3.0 orchestration pipeline (Hedge Pool, closed-loop calibration, 3-frame batch gate)."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Awaitable, Callable
from datetime import datetime
import json
import logging
import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.domain.risk.timesfm_math import (
    compute_3frame_composite_score,
    compute_ols_beta_causal,
    compute_trade_tail_metrics,
    evaluate_causal_wf_decision,
)
from monika.infrastructure.database.domain_models.market import PriceOHLCV
from monika.infrastructure.database.models import TimesFMForecast
from monika.infrastructure.ml.timesfm.calibration import (
    CausalExpandingScoreTracker,
    build_sota_pool_quantiles,
    compute_context_log_returns_and_yz,
    evaluate_and_update_calibration_state,
    load_calibration_state,
    pinball_loss_bps,
    save_calibration_state,
    utc_date_iso,
)
from monika.infrastructure.ml.timesfm.repository import fetch_cross_asset_yz_covariates
from monika.infrastructure.ml.timesfm.sidecar import is_sidecar_circuit_open

logger = logging.getLogger("TradingAgent.TimesFMEngine")

BatchPredictFn = Callable[..., Awaitable[Optional[List[Dict[str, List[float]]]]]]


async def compute_sota_pool_via_sidecar(
    engine: Any,
    session: AsyncSession,
    symbol: str,
    target_df: pd.DataFrame,
    timeframe: str,
    horizon_steps: int,
    *,
    batch_predict_fn: BatchPredictFn,
    as_of: Optional[datetime] = None,
) -> Optional[Dict[str, List[float]]]:
    """Run Pure-TimesFM Online Hedge Pool (LogRet + Yang-Zhang [t6] + CrossYZ) via `/predict_batch`."""
    if not isinstance(target_df, pd.DataFrame) or len(target_df) < 32:
        return None
    if not all(col in target_df.columns for col in ("open", "high", "low", "close")):
        return None
    lr_ctx, yz_ctx = compute_context_log_returns_and_yz(target_df, engine.context_length)
    if lr_ctx.size < 16 or yz_ctx.size < 16:
        return None

    items: List[Dict[str, Any]] = [
        {"context": [float(v) for v in lr_ctx], "horizon": horizon_steps, "use_linear_detrending": False},
        {"context": [float(v) for v in yz_ctx], "horizon": horizon_steps, "use_linear_detrending": False},
    ]
    if engine.cross_asset_vol_covariates and isinstance(session, AsyncSession):
        cross_yz = await fetch_cross_asset_yz_covariates(
            session,
            symbol,
            target_df.index,
            timeframe,
            max(len(target_df) + 16, int(yz_ctx.size) + 16),
            as_of=as_of,
        )
        if cross_yz:
            cov_payload = {
                k: [float(v) for v in s.to_numpy(dtype=np.float64)[-yz_ctx.size :]] for k, s in cross_yz.items()
            }
            if all(len(vals) == yz_ctx.size and all(np.isfinite(vals)) for vals in cov_payload.values()):
                items.append(
                    {
                        "context": [float(v) for v in yz_ctx],
                        "horizon": horizon_steps,
                        "past_only_covariates": cov_payload,
                        "use_linear_detrending": False,
                        "use_znorm": True,
                    }
                )

    batch_out = await batch_predict_fn(engine.sidecar_url, engine.sidecar_timeout, items)
    if not batch_out or len(batch_out) < 2:
        return None

    cal_state = (
        await load_calibration_state(session, symbol, timeframe)
        if isinstance(session, AsyncSession) and engine.conformal_cfg.get("enabled", True)
        else {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [0.45, 0.25, 0.30]}
    )
    return build_sota_pool_quantiles(
        current_price=float(target_df["close"].iloc[-1]),
        log_returns_ctx=lr_ctx,
        log_yz_ctx=yz_ctx,
        q_logret=batch_out[0],
        q_yz=batch_out[1],
        q_yz_cross=batch_out[2] if len(batch_out) >= 3 else None,
        horizon_steps=horizon_steps,
        hedge_weights=cal_state.get("hedge_w", [0.45, 0.25, 0.30]),
        s_lo=float(cal_state.get("s_lo", 1.0)),
        s_hi=float(cal_state.get("s_hi", 1.0)),
        use_student_t6=bool(engine.conformal_cfg.get("use_student_t6", True)),
    )


async def update_realized_calibration(
    engine: Any,
    session: AsyncSession,
    symbol: str,
    timeframe: str,
    horizon_steps: int,
) -> None:
    """Strictly causal closed-loop Split-Tail ACI + Rust residual update from realized DB bars."""
    if not (isinstance(session, AsyncSession) and engine.conformal_cfg.get("enabled", True)):
        return
    try:
        now = clock.now()
        fc_stmt = (
            select(TimesFMForecast)
            .where(
                TimesFMForecast.symbol == symbol,
                TimesFMForecast.timeframe == timeframe,
                TimesFMForecast.is_fallback.is_(False),
            )
            .order_by(TimesFMForecast.generated_at.desc())
            .limit(30)
        )
        fc_rows = list(reversed((await session.execute(fc_stmt)).scalars().all()))
        if not fc_rows:
            return
        bar_stmt = (
            select(PriceOHLCV.timestamp, PriceOHLCV.close)
            .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe, PriceOHLCV.timestamp <= now)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(max(60, horizon_steps * 4))
        )
        bars = list(reversed((await session.execute(bar_stmt)).all()))
        if len(bars) < horizon_steps + 2:
            return
        bar_ts = pd.to_datetime([b[0] for b in bars], utc=True)
        bar_epochs = [float(ts.timestamp()) for ts in bar_ts]
        bar_closes = np.asarray([float(b[1]) for b in bars], dtype=np.float64)
        actuals: List[float] = []
        preds: List[float] = []
        last_ret: Optional[float] = None
        last_q_ret: Optional[List[float]] = None
        for fc in fc_rows:
            gen = pd.Timestamp(fc.generated_at)
            if not isinstance(gen, pd.Timestamp):
                continue
            if gen.tzinfo is None:
                gen = gen.tz_localize("UTC")
            pos = bisect_right(bar_epochs, float(gen.timestamp())) - 1
            if pos < 0 or pos + int(fc.horizon_steps) >= bar_closes.size:
                continue
            cur_c = float(bar_closes[pos])
            real_c = float(bar_closes[pos + int(fc.horizon_steps)])
            if cur_c <= 0.0:
                continue
            q_dict = json.loads(fc.quantiles_json)
            q_end = [float(q_dict[f"q{k * 10}"][-1]) for k in range(1, 10)]
            actuals.append(real_c)
            preds.append(q_end[4])
            last_ret = math.log(real_c / cur_c)
            last_q_ret = [math.log(max(1e-9, v) / cur_c) for v in q_end]
        if last_ret is None or last_q_ret is None:
            return
        cur_state = await load_calibration_state(session, symbol, timeframe)
        pb_bps = pinball_loss_bps(last_ret, last_q_ret)
        updated = evaluate_and_update_calibration_state(
            cur_state,
            actual_closes=actuals,
            predicted_q50s=preds,
            last_actual_ret=last_ret,
            last_q_ret_deciles=last_q_ret,
            expert_losses_bps=None,
            conformal_cfg=engine.conformal_cfg,
        )
        updated["last_pinball_bps"] = round(pb_bps, 2)
        await save_calibration_state(session, symbol, timeframe, updated)
    except Exception as cal_err:
        logger.debug("[%s/%s] Closed-loop calibration update skipped: %s", symbol, timeframe, cal_err)


def _normalize_close_series(rows: List[Any]) -> pd.Series:
    raw_idx = pd.to_datetime([r[0] for r in rows], utc=True)
    idx = pd.DatetimeIndex([ts.replace(hour=0, minute=0, second=0, microsecond=0) for ts in raw_idx])
    return pd.Series([float(r[1]) for r in rows], index=idx).groupby(level=0).last().sort_index()


async def evaluate_equity_candidates_3frame_batch(
    engine: Any,
    session: AsyncSession,
    candidates: List[Dict[str, Any]],
    *,
    batch_predict_fn: BatchPredictFn,
    benchmark_symbol: str = "US500",
    beta_window_bars: int = 60,
    horizon_steps: int = 5,
) -> Dict[str, Dict[str, Any]]:
    """Evaluate 09:30 ET equity candidates across 3 market-neutral TimesFM frames in 1 batch."""
    if not (engine.enabled and engine.mode == "sidecar" and candidates):
        return {}
    if is_sidecar_circuit_open(engine.sidecar_url):
        return {}
    engine.trigger_autospawn_async()

    spx_stmt = (
        select(PriceOHLCV.timestamp, PriceOHLCV.close)
        .where(PriceOHLCV.symbol == benchmark_symbol, PriceOHLCV.timeframe == "D1")
        .order_by(PriceOHLCV.timestamp.desc())
        .limit(160)
    )
    spx_rows = list(reversed((await session.execute(spx_stmt)).all()))
    spx_ser = _normalize_close_series(spx_rows) if len(spx_rows) >= 40 else None

    items: List[Dict[str, Any]] = []
    meta_plan: List[Tuple[str, float, float, float, float, bool]] = []
    for cand in candidates:
        sym = str(cand["symbol"])
        entry_px = float(cand["entry_price"])
        sl_px = float(cand["stop_loss"])
        atr_val = float(cand["atr"])
        eq_stmt = (
            select(PriceOHLCV.timestamp, PriceOHLCV.close)
            .where(PriceOHLCV.symbol == sym, PriceOHLCV.timeframe == "D1")
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(160)
        )
        eq_rows = list(reversed((await session.execute(eq_stmt)).all()))
        if len(eq_rows) < 40:
            continue
        eq_ser = _normalize_close_series(eq_rows)
        closes = eq_ser.to_numpy(dtype=np.float64)
        if entry_px > 0.0:
            closes = np.append(closes, entry_px)[-128:]
        lp_stock = np.log(np.maximum(closes, 1e-9))

        has_bench = False
        if spx_ser is not None:
            spx_al = spx_ser.reindex(eq_ser.index, method="ffill").dropna()
            common = eq_ser.index.intersection(spx_al.index)[-127:]
            if len(common) >= 30:
                lp_s_c = np.log(np.maximum(eq_ser.loc[common].to_numpy(dtype=np.float64), 1e-9))
                lp_b_c = np.log(np.maximum(spx_al.loc[common].to_numpy(dtype=np.float64), 1e-9))
                beta = compute_ols_beta_causal(lp_s_c, lp_b_c, window=beta_window_bars)
                lp_s_full = np.append(lp_s_c, math.log(max(entry_px, 1e-9)))
                lp_b_full = np.append(lp_b_c, float(lp_b_c[-1]))
                idio_lp = lp_s_full - beta * lp_b_full
                items.append(
                    {"context": [float(v) for v in lp_s_full], "horizon": horizon_steps, "use_linear_detrending": False}
                )
                items.append(
                    {"context": [float(v) for v in idio_lp], "horizon": horizon_steps, "use_linear_detrending": False}
                )
                items.append(
                    {
                        "target_2d": [[float(v) for v in lp_s_full], [float(v) for v in lp_b_full]],
                        "horizon": horizon_steps,
                        "use_linear_detrending": False,
                    }
                )
                meta_plan.append((sym, entry_px, sl_px, atr_val, beta, True))
                has_bench = True
        if not has_bench:
            items.append(
                {"context": [float(v) for v in lp_stock], "horizon": horizon_steps, "use_linear_detrending": False}
            )
            meta_plan.append((sym, entry_px, sl_px, atr_val, 0.0, False))

    if not items:
        return {}
    raw_results = await batch_predict_fn(engine.sidecar_url, min(engine.sidecar_timeout, 8.0), items)
    if not raw_results or len(raw_results) != len(items):
        return {}

    out_map: Dict[str, Dict[str, Any]] = {}
    cursor = 0
    for sym, entry_px, sl_px, atr_val, beta, has_bench in meta_plan:
        lp_q_log = raw_results[cursor]
        lp_q_px = {k: [math.exp(float(v)) for v in lp_q_log[k]] for k in lp_q_log}
        lp_m = compute_trade_tail_metrics(lp_q_px, entry_px, sl_px, atr_val)
        if has_bench:
            idio_q_log = raw_results[cursor + 1]
            joint_q_log = raw_results[cursor + 2]
            cursor += 3
            lp_s_end = float(items[cursor - 3]["context"][-1])
            idio_end = float(items[cursor - 2]["context"][-1])
            idio_q_px = {k: [entry_px * math.exp(float(v) - idio_end) for v in idio_q_log[k]] for k in idio_q_log}
            joint_q_px = {k: [entry_px * math.exp(float(v) - lp_s_end) for v in joint_q_log[k]] for k in joint_q_log}
            idio_m = compute_trade_tail_metrics(idio_q_px, entry_px, sl_px, atr_val)
            joint_m = compute_trade_tail_metrics(joint_q_px, entry_px, sl_px, atr_val)
        else:
            cursor += 1
            idio_m = lp_m
            joint_m = lp_m
        comp = compute_3frame_composite_score(lp_m, joint_m, idio_m)
        out_map[sym] = {
            **comp,
            "lp": lp_m,
            "joint": joint_m,
            "idio": idio_m,
            "beta": round(beta, 3),
            "has_benchmark": has_bench,
        }
    return out_map


async def apply_equity_3frame_gate_and_rerank(
    engine: Any,
    session: AsyncSession,
    pending_routes: List[Tuple[float, float, str, List[Any], float, Any]],
    *,
    batch_predict_fn: BatchPredictFn,
    trade_date: Optional[datetime] = None,
) -> List[Tuple[float, float, str, List[Any], float, Any]]:
    """Apply 3-frame market-neutral causal WF gate & 50/50 blend slot re-ranking."""
    from monika.core.config.settings import get_timesfm_config

    tfm_cfg = get_timesfm_config(engine.settings)
    raw_mr = tfm_cfg.get("mean_reversion_gate")
    mr_cfg: Dict[str, Any] = raw_mr if isinstance(raw_mr, dict) else {}
    raw_sz = tfm_cfg.get("sizing")
    sizing_cfg: Dict[str, Any] = raw_sz if isinstance(raw_sz, dict) else {}
    if not (engine.enabled and mr_cfg.get("enabled", False) and pending_routes):
        return pending_routes

    applicable = set(mr_cfg.get("applicable_strategies") or ("connors_rsi2_equity", "equity_intraday_gap_fade"))
    defensive = set(sizing_cfg.get("defensive_only_strategies") or ("index_ibs_pullback",))
    eval_set = applicable | defensive
    blend_w = float(mr_cfg.get("slot_rerank_blend_weight", 0.50))

    batch_cands: List[Dict[str, Any]] = []
    for _rank, _conf, sym, cands, _ts, _reg in pending_routes:
        lead = cands[0]
        if getattr(lead, "strategy_id", "") in eval_set:
            meta = getattr(lead, "meta", None) or {}
            batch_cands.append(
                {
                    "symbol": sym,
                    "entry_price": float(getattr(lead, "entry_price", 0.0) or 0.0),
                    "stop_loss": float(getattr(lead, "stop_loss", 0.0) or 0.0),
                    "atr": float(meta.get("atr", 0.0) or 0.0),
                }
            )
    if not batch_cands:
        return pending_routes

    frame_map = await evaluate_equity_candidates_3frame_batch(
        engine,
        session,
        batch_cands,
        batch_predict_fn=batch_predict_fn,
        benchmark_symbol=str(mr_cfg.get("benchmark_symbol", "US500")),
        beta_window_bars=int(mr_cfg.get("beta_window_bars", 60)),
    )
    if not frame_map:
        if mr_cfg.get("fail_closed_on_unavailable", False):
            return [item for item in pending_routes if getattr(item[3][0], "strategy_id", "") not in applicable]
        return pending_routes

    now_dt = trade_date or clock.now()
    day_iso = utc_date_iso(now_dt)
    tracker = await CausalExpandingScoreTracker.load(session)
    prior_scores = tracker.prior_scores(day_iso)

    kept_routes: List[Tuple[float, float, str, List[Any], float, Any]] = []
    today_scores: List[float] = []
    for rank_sc, conf, sym, cands, ts_v, reg in pending_routes:
        f_info = frame_map.get(sym)
        if f_info is None:
            kept_routes.append((rank_sc, conf, sym, cands, ts_v, reg))
            continue
        lead_sid = str(getattr(cands[0], "strategy_id", ""))
        approved, mult, reason = evaluate_causal_wf_decision(
            strategy_id=lead_sid,
            frame_metrics=f_info,
            prior_scores=prior_scores,
            gate_cfg=mr_cfg,
            sizing_cfg=sizing_cfg,
        )
        if lead_sid in applicable:
            today_scores.append(float(f_info.get("clean_sota_score", 0.0)))
        if not approved:
            logger.info("[%s/%s] TimesFM 3-frame MR gate rejected candidate: %s", lead_sid, sym, reason)
            continue
        tfm_payload = {**f_info, "risk_multiplier": mult, "gate_reason": reason}
        for cand in cands:
            c_meta = getattr(cand, "meta", None)
            if isinstance(c_meta, dict):
                c_meta["timesfm_3frame"] = tfm_payload
                c_meta["timesfm_risk_multiplier"] = mult
        new_rank = (1.0 - blend_w) * float(rank_sc) + blend_w * float(f_info.get("clean_sota_score", 0.0))
        kept_routes.append((new_rank, conf, sym, cands, ts_v, reg))

    if today_scores:
        tracker.record_batch(day_iso, today_scores)
        await tracker.save(session)
    return kept_routes


__all__ = [
    "apply_equity_3frame_gate_and_rerank",
    "compute_sota_pool_via_sidecar",
    "evaluate_equity_candidates_3frame_batch",
    "update_realized_calibration",
]
