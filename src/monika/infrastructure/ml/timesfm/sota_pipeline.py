"""SOTA TimesFM 3.0 orchestration pipeline (Hedge Pool, closed-loop calibration, 3-frame batch gate)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timezone
import json
import logging
import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.core.primitives.async_locks import LoopBoundKeyedLocks
from monika.domain.risk.timesfm_math import (
    QUANTILE_KEYS,
    compute_3frame_composite_score,
    compute_ols_beta_causal,
    compute_trade_tail_metrics,
    evaluate_causal_wf_decision,
)
from monika.infrastructure.database.domain_models.market import PriceOHLCV
from monika.infrastructure.database.models import TimesFMForecast
from monika.infrastructure.ml.timesfm.calibration import (
    CausalExpandingScoreTracker,
    build_sota_pool_with_meta,
    compute_context_log_returns_and_yz,
    evaluate_and_update_calibration_state,
    load_calibration_state,
    pinball_loss_bps,
    save_calibration_state,
    timeframe_step_timedelta,
    update_split_tail_and_hedge_state,
    utc_date_iso,
)
from monika.infrastructure.ml.timesfm.quantiles import extract_quantile_series
from monika.infrastructure.ml.timesfm.repository import fetch_cross_asset_yz_covariates
from monika.infrastructure.ml.timesfm.sidecar import is_sidecar_circuit_open

logger = logging.getLogger("TradingAgent.TimesFMEngine")

BatchPredictFn = Callable[..., Awaitable[Optional[List[Dict[str, List[float]]]]]]
_MAX_BENCHMARK_LIVE_AGE_SECONDS = 900.0
_MAX_BENCHMARK_D1_STALE_TRADING_DAYS = 5
_CALIBRATION_LOCKS = LoopBoundKeyedLocks()


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _compute_unit_matched_expert_losses(
    sota_meta: Mapping[str, Any] | None,
    actual_ret: float,
) -> Optional[List[float | None]]:
    """Evaluate causal return-space Pinball Loss (bps) across fixed 4-slot SOTA pool experts."""
    if not isinstance(sota_meta, Mapping) or not math.isfinite(actual_ret):
        return None
    raw_deciles = sota_meta.get("experts_ret_deciles")
    if not isinstance(raw_deciles, Mapping):
        return None
    lr_dec = raw_deciles.get("logret")
    yz_dec = raw_deciles.get("yz")
    if not (isinstance(lr_dec, list) and len(lr_dec) >= 9 and isinstance(yz_dec, list) and len(yz_dec) >= 9):
        return None
    lr_vals = [float(x) for x in lr_dec[:9]]
    yz_vals = [float(x) for x in yz_dec[:9]]
    if not (all(math.isfinite(x) for x in lr_vals) and all(math.isfinite(x) for x in yz_vals)):
        return None
    yzc_loss: float | None = None
    yzc_dec = raw_deciles.get("yz_cross")
    if isinstance(yzc_dec, list) and len(yzc_dec) >= 9:
        yzc_vals = [float(x) for x in yzc_dec[:9]]
        if all(math.isfinite(x) for x in yzc_vals):
            yzc_loss = pinball_loss_bps(actual_ret, yzc_vals)
    ewma_loss: float | None = None
    ewma_dec = raw_deciles.get("ewma")
    if isinstance(ewma_dec, list) and len(ewma_dec) >= 9:
        ewma_vals = [float(x) for x in ewma_dec[:9]]
        if all(math.isfinite(x) for x in ewma_vals):
            ewma_loss = pinball_loss_bps(actual_ret, ewma_vals)
    return [
        pinball_loss_bps(actual_ret, lr_vals),
        pinball_loss_bps(actual_ret, yz_vals),
        yzc_loss,
        ewma_loss,
    ]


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
    baseline_atr: float = 0.0,
    context_length: Optional[int] = None,
) -> Optional[Tuple[Dict[str, List[float]], Dict[str, Any]]]:
    """Run Pure-TimesFM Online Hedge Pool (LogRet + Yang-Zhang [t6] + CrossYZ) via `/predict_batch`."""
    if not isinstance(target_df, pd.DataFrame) or len(target_df) < 32:
        return None
    if not all(col in target_df.columns for col in ("open", "high", "low", "close")):
        return None
    eff_ctx_len = int(context_length or engine.context_length)
    lr_ctx, yz_ctx = compute_context_log_returns_and_yz(target_df, eff_ctx_len)
    if lr_ctx.size < 16 or yz_ctx.size < 16:
        return None

    yz_item: Dict[str, Any] = {
        "context": [float(v) for v in yz_ctx],
        "horizon": horizon_steps,
        "use_linear_detrending": False,
        "use_znorm": True,
        "padding_mode": "edge",
    }
    if isinstance(target_df.index, pd.DatetimeIndex) and timeframe.upper() not in ("D1", "W1"):
        idx_slice = pd.DatetimeIndex(target_df.index[-yz_ctx.size :])
        idx_utc = idx_slice.tz_convert("UTC") if idx_slice.tz is not None else idx_slice
        step_td = timeframe_step_timedelta(timeframe)
        idx_list = idx_utc.tolist()
        last_ts = idx_list[-1]
        future_hours = [int((last_ts + step_td * k).hour) for k in range(1, horizon_steps + 1)]
        all_hours = [int(ts.hour) for ts in idx_list] + future_hours
        yz_item["past_future_covariates"] = [
            [math.sin(2.0 * math.pi * h / 24.0) for h in all_hours],
            [math.cos(2.0 * math.pi * h / 24.0) for h in all_hours],
        ]

    items: List[Dict[str, Any]] = [
        {
            "context": [float(v) for v in lr_ctx],
            "horizon": horizon_steps,
            "use_linear_detrending": False,
            "use_symmetric_averaging": True,
        },
        yz_item,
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
        else {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [0.25, 0.25, 0.15, 0.35]}
    )
    gen_dt = as_of or clock.now()
    return build_sota_pool_with_meta(
        current_price=float(target_df["close"].iloc[-1]),
        log_returns_ctx=lr_ctx,
        log_yz_ctx=yz_ctx,
        q_logret=batch_out[0],
        q_yz=batch_out[1],
        q_yz_cross=batch_out[2] if len(batch_out) >= 3 else None,
        horizon_steps=horizon_steps,
        hedge_weights=cal_state.get("hedge_w", [0.25, 0.25, 0.15, 0.35]),
        s_lo=float(cal_state.get("s_lo", 1.0)),
        s_hi=float(cal_state.get("s_hi", 1.0)),
        use_student_t6=bool(engine.conformal_cfg.get("use_student_t6", True)),
        baseline_atr=baseline_atr,
        generated_at=gen_dt,
        timeframe=timeframe,
        miscoverage_riskoff=bool(cal_state.get("miscoverage_riskoff", False)),
    )


def _resolve_target_bar_index(
    bar_epochs: List[float],
    gen_pos: int,
    horizon_steps: int,
    sota_meta: Mapping[str, Any] | None,
) -> Optional[int]:
    """Resolve realized target bar using timestamp-matched `target_resolve_utc` or legacy bar offset."""
    if isinstance(sota_meta, Mapping):
        raw_target = sota_meta.get("target_resolve_utc")
        if isinstance(raw_target, str) and raw_target.strip():
            try:
                target_dt = _ensure_utc(datetime.fromisoformat(raw_target.replace("Z", "+00:00")))
                idx = bisect_left(bar_epochs, float(target_dt.timestamp()))
                if gen_pos < idx < len(bar_epochs):
                    return idx
                return None
            except ValueError as exc:
                logger.debug("Ignoring invalid target_resolve_utc '%s': %s", raw_target, exc)
    legacy_idx = gen_pos + int(horizon_steps)
    return legacy_idx if (0 <= gen_pos and legacy_idx < len(bar_epochs)) else None


async def update_realized_calibration(
    engine: Any,
    session: AsyncSession,
    symbol: str,
    timeframe: str,
    horizon_steps: int,
) -> None:
    """Strictly causal closed-loop Split-Tail ACI + unit-matched Online Hedge update from realized DB bars."""
    if not (isinstance(session, AsyncSession) and engine.conformal_cfg.get("enabled", True)):
        return
    try:
        async with _CALIBRATION_LOCKS.get(f"{symbol}:{timeframe}"):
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
            cur_state = await load_calibration_state(session, symbol, timeframe)
            raw_seen = cur_state.get("processed_forecast_ids")
            seen_ids: List[int] = (
                [
                    int(x)
                    for x in raw_seen
                    if not isinstance(x, bool) and isinstance(x, (int, str)) and str(x).isdigit()
                ][-200:]
                if isinstance(raw_seen, list)
                else []
            )
            seen_set = set(seen_ids)
            actuals: List[float] = []
            preds: List[float] = []
            new_resolved: List[Tuple[int, float, List[float], Optional[List[float | None]]]] = []
            for fc in fc_rows:
                gen = pd.Timestamp(fc.generated_at)
                if not isinstance(gen, pd.Timestamp):
                    continue
                if gen.tzinfo is None:
                    gen = gen.tz_localize("UTC")
                pos = bisect_right(bar_epochs, float(gen.timestamp())) - 1
                if pos < 0:
                    continue
                raw_q = json.loads(fc.quantiles_json)
                if not isinstance(raw_q, dict):
                    continue
                sota_meta = raw_q.get("_sota_meta") if isinstance(raw_q.get("_sota_meta"), dict) else None
                target_idx = _resolve_target_bar_index(bar_epochs, pos, int(fc.horizon_steps), sota_meta)
                if target_idx is None:
                    continue
                cur_c = float(bar_closes[pos])
                real_c = float(bar_closes[target_idx])
                if not (math.isfinite(cur_c) and cur_c > 0.0 and math.isfinite(real_c) and real_c > 0.0):
                    continue
                q_series = extract_quantile_series(raw_q)
                if not all(k in q_series and len(q_series[k]) > 0 for k in QUANTILE_KEYS):
                    continue
                q_end = [float(q_series[k][-1]) for k in QUANTILE_KEYS]
                if not all(math.isfinite(v) and v > 0.0 for v in q_end):
                    continue
                raw_q50_val = sota_meta.get("raw_q50") if sota_meta is not None else None
                pred_q50 = (
                    float(raw_q50_val)
                    if (
                        isinstance(raw_q50_val, (int, float))
                        and not isinstance(raw_q50_val, bool)
                        and math.isfinite(float(raw_q50_val))
                        and float(raw_q50_val) > 0.0
                    )
                    else q_end[4]
                )
                actuals.append(real_c)
                preds.append(pred_q50)
                fc_id = int(fc.id)
                if fc_id not in seen_set:
                    last_ret = math.log(real_c / cur_c)
                    last_q_ret = [math.log(v / cur_c) for v in q_end]
                    expert_losses = _compute_unit_matched_expert_losses(sota_meta, last_ret)
                    new_resolved.append((fc_id, last_ret, last_q_ret, expert_losses))
            if not new_resolved:
                return
            new_ids = [item[0] for item in new_resolved]
            to_apply = [new_resolved[-1]] if not seen_ids else new_resolved
            cfg = engine.conformal_cfg or {}
            rolling_state: dict[str, Any] = dict(cur_state)
            for _fid, step_ret, step_q_ret, step_losses in to_apply[:-1]:
                rolling_state = update_split_tail_and_hedge_state(
                    rolling_state,
                    actual_ret=step_ret,
                    q_ret_deciles=step_q_ret,
                    expert_losses_bps=step_losses,
                    alpha_lo=float(cfg.get("alpha_lo", 0.10)),
                    alpha_hi=float(cfg.get("alpha_hi", 0.10)),
                    gamma=float(cfg.get("aci_gamma", 0.05)),
                    min_scale=float(cfg.get("min_scale", 0.65)),
                    max_scale=float(cfg.get("max_scale", 1.75)),
                    eta=float(cfg.get("hedge_eta", 0.012)),
                )
            _last_fid, last_ret, last_q_ret, last_expert_losses = to_apply[-1]
            pb_bps = pinball_loss_bps(last_ret, last_q_ret)
            updated = evaluate_and_update_calibration_state(
                rolling_state,
                actual_closes=actuals,
                predicted_q50s=preds,
                last_actual_ret=last_ret,
                last_q_ret_deciles=last_q_ret,
                expert_losses_bps=last_expert_losses,
                conformal_cfg=engine.conformal_cfg,
            )
            updated["last_pinball_bps"] = round(pb_bps, 2)
            updated["processed_forecast_ids"] = (seen_ids + new_ids)[-200:]
            await save_calibration_state(session, symbol, timeframe, updated)
    except Exception as cal_err:
        logger.debug("[%s/%s] Closed-loop calibration update skipped: %s", symbol, timeframe, cal_err)


def _normalize_close_series(rows: List[Any]) -> pd.Series:
    """Normalize DB OHLCV rows to daily UTC close series, rejecting non-finite or non-positive values."""
    valid_ts: List[Any] = []
    valid_vals: List[float] = []
    for row in rows:
        try:
            val = float(row[1])
        except TypeError, ValueError:
            continue
        if math.isfinite(val) and val > 0.0:
            valid_ts.append(row[0])
            valid_vals.append(val)
    if not valid_vals:
        return pd.Series(dtype=np.float64)
    raw_idx = pd.to_datetime(valid_ts, utc=True)
    idx = pd.DatetimeIndex([ts.replace(hour=0, minute=0, second=0, microsecond=0) for ts in raw_idx])
    return pd.Series(valid_vals, index=idx, dtype=np.float64).groupby(level=0).last().sort_index()


def _validate_live_benchmark_quote(
    benchmark_live_quote: Optional[Tuple[float, datetime]],
    ref_now: datetime,
) -> Optional[float]:
    """Validate contemporaneous live US500 quote freshness (<=15m) and finiteness."""
    if benchmark_live_quote is None:
        return None
    raw_px, raw_ts = benchmark_live_quote
    try:
        px = float(raw_px)
    except TypeError, ValueError:
        return None
    if not (math.isfinite(px) and px > 0.0) or not isinstance(raw_ts, datetime):
        return None
    age_sec = (_ensure_utc(ref_now) - _ensure_utc(raw_ts)).total_seconds()
    if age_sec < -120.0 or age_sec > _MAX_BENCHMARK_LIVE_AGE_SECONDS:
        return None
    return px


def _is_benchmark_series_fresh(spx_ser: pd.Series, today_utc: datetime) -> bool:
    if len(spx_ser) < 40:
        return False
    last_ts = pd.Timestamp(str(spx_ser.index[-1]))
    if not isinstance(last_ts, pd.Timestamp):
        return False
    last_d = last_ts.date()
    bdays = int(np.busday_count(last_d.isoformat(), today_utc.date().isoformat()))
    return 0 <= bdays <= _MAX_BENCHMARK_D1_STALE_TRADING_DAYS


def _delta_log_to_price_quantiles(
    q_log: Mapping[str, Sequence[float]],
    anchor_log: float,
    entry_px: float,
) -> Optional[Dict[str, List[float]]]:
    """Convert log-price forecast quantiles via bounded delta log-return clip around `anchor_log`."""
    if not (math.isfinite(anchor_log) and math.isfinite(entry_px) and entry_px > 0.0):
        return None
    q_clean = extract_quantile_series(q_log)
    if not q_clean:
        return None
    out: Dict[str, List[float]] = {}
    for k, vals in q_clean.items():
        px_list: List[float] = []
        for v in vals:
            if not math.isfinite(v):
                return None
            delta = max(-1.0, min(1.0, float(v) - anchor_log))
            px_list.append(entry_px * math.exp(delta))
        out[k] = px_list
    return out


async def evaluate_equity_candidates_3frame_batch(
    engine: Any,
    session: AsyncSession,
    candidates: List[Dict[str, Any]],
    *,
    batch_predict_fn: BatchPredictFn,
    benchmark_symbol: str = "US500",
    beta_window_bars: int = 60,
    horizon_steps: int = 5,
    benchmark_live_quote: Optional[Tuple[float, datetime]] = None,
    as_of: Optional[datetime] = None,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Evaluate 09:30 ET equity candidates across 3 market-neutral TimesFM frames in 1 batch."""
    if not (engine.enabled and candidates):
        return {}
    if engine.mode != "sidecar":
        logger.warning(
            "[TimesFMEngine] 3-frame equity gate skipped because mode=%r != 'sidecar' (%d candidates).",
            engine.mode,
            len(candidates),
        )
        return {}
    if is_sidecar_circuit_open(engine.sidecar_url):
        return {}
    engine.trigger_autospawn_async()

    ref_now = _ensure_utc(as_of or clock.now())
    today_utc = ref_now.replace(hour=0, minute=0, second=0, microsecond=0)
    live_bench_px = _validate_live_benchmark_quote(benchmark_live_quote, ref_now)

    spx_ser: Optional[pd.Series] = None
    if live_bench_px is not None:
        spx_stmt = (
            select(PriceOHLCV.timestamp, PriceOHLCV.close)
            .where(
                PriceOHLCV.symbol == benchmark_symbol,
                PriceOHLCV.timeframe == "D1",
                PriceOHLCV.timestamp < today_utc,
            )
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(160)
        )
        spx_rows = list(reversed((await session.execute(spx_stmt)).all()))
        cand_spx = _normalize_close_series(spx_rows)
        if _is_benchmark_series_fresh(cand_spx, today_utc):
            spx_ser = cand_spx
        else:
            logger.debug("[TimesFMEngine] Benchmark %s D1 series stale/short; degrading to 1-frame.", benchmark_symbol)
    else:
        logger.debug(
            "[TimesFMEngine] Live %s quote missing/stale; degrading 3-frame batch cleanly to 1-frame lp_stock.",
            benchmark_symbol,
        )

    eq_cache: Dict[str, pd.Series] = {}
    items: List[Dict[str, Any]] = []
    meta_plan: List[Tuple[str, str, float, float, float, float, bool, str]] = []
    for cand in candidates:
        sym = str(cand["symbol"])
        sid = str(cand.get("strategy_id") or "")
        direction = str(cand.get("direction") or "buy")
        entry_px = float(cand["entry_price"])
        sl_px = float(cand["stop_loss"])
        atr_val = float(cand["atr"])
        if not (
            math.isfinite(entry_px)
            and entry_px > 0.0
            and math.isfinite(sl_px)
            and sl_px >= 0.0
            and math.isfinite(atr_val)
            and atr_val >= 0.0
        ):
            logger.warning("[TimesFMEngine] Skipping invalid 3-frame candidate %s/%s (non-finite inputs).", sid, sym)
            continue

        if sym not in eq_cache:
            eq_stmt = (
                select(PriceOHLCV.timestamp, PriceOHLCV.close)
                .where(PriceOHLCV.symbol == sym, PriceOHLCV.timeframe == "D1", PriceOHLCV.timestamp < today_utc)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(160)
            )
            eq_rows = list(reversed((await session.execute(eq_stmt)).all()))
            eq_cache[sym] = _normalize_close_series(eq_rows)
        eq_ser = eq_cache[sym]
        if len(eq_ser) < 40:
            continue

        closes = np.append(eq_ser.to_numpy(dtype=np.float64), entry_px)[-128:]
        lp_stock = np.log(closes)

        has_bench = False
        if spx_ser is not None and live_bench_px is not None:
            spx_al = spx_ser.reindex(eq_ser.index, method="ffill").dropna()
            common = eq_ser.index.intersection(spx_al.index)[-127:]
            if len(common) >= 30:
                lp_s_c = np.log(eq_ser.loc[common].to_numpy(dtype=np.float64))
                lp_b_c = np.log(spx_al.loc[common].to_numpy(dtype=np.float64))
                beta = compute_ols_beta_causal(lp_s_c, lp_b_c, window=beta_window_bars)
                lp_s_full = np.append(lp_s_c, math.log(entry_px))
                lp_b_full = np.append(lp_b_c, math.log(live_bench_px))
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
                meta_plan.append((sym, sid, entry_px, sl_px, atr_val, beta, True, direction))
                has_bench = True
        if not has_bench:
            items.append(
                {"context": [float(v) for v in lp_stock], "horizon": horizon_steps, "use_linear_detrending": False}
            )
            meta_plan.append((sym, sid, entry_px, sl_px, atr_val, 0.0, False, direction))

    if not items:
        return {}
    raw_results = await batch_predict_fn(engine.sidecar_url, min(engine.sidecar_timeout, 8.0), items)
    if not raw_results or len(raw_results) != len(items):
        return {}

    out_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    cursor = 0
    for sym, sid, entry_px, sl_px, atr_val, beta, has_bench, direction in meta_plan:
        lp_q_log = raw_results[cursor]
        if has_bench:
            idio_q_log = raw_results[cursor + 1]
            joint_q_log = raw_results[cursor + 2]
            lp_s_end = float(items[cursor]["context"][-1])
            idio_end = float(items[cursor + 1]["context"][-1])
            cursor += 3
            lp_q_px = _delta_log_to_price_quantiles(lp_q_log, lp_s_end, entry_px)
            idio_q_px = _delta_log_to_price_quantiles(idio_q_log, idio_end, entry_px)
            joint_q_px = _delta_log_to_price_quantiles(joint_q_log, lp_s_end, entry_px)
            if lp_q_px is None or idio_q_px is None or joint_q_px is None:
                continue
            lp_m = compute_trade_tail_metrics(lp_q_px, entry_px, sl_px, atr_val, direction=direction)
            idio_m = compute_trade_tail_metrics(idio_q_px, entry_px, sl_px, atr_val, direction=direction)
            joint_m = compute_trade_tail_metrics(joint_q_px, entry_px, sl_px, atr_val, direction=direction)
        else:
            lp_s_end = float(items[cursor]["context"][-1])
            cursor += 1
            lp_q_px = _delta_log_to_price_quantiles(lp_q_log, lp_s_end, entry_px)
            if lp_q_px is None:
                continue
            lp_m = compute_trade_tail_metrics(lp_q_px, entry_px, sl_px, atr_val, direction=direction)
            idio_m = lp_m
            joint_m = lp_m
        comp = compute_3frame_composite_score(lp_m, joint_m, idio_m)
        out_map[(sym, sid)] = {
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
    benchmark_live_quote: Optional[Tuple[float, datetime]] = None,
) -> List[Tuple[float, float, str, List[Any], float, Any]]:
    """Apply 3-frame market-neutral causal WF gate & 50/50 blend slot re-ranking per (symbol, strategy)."""
    from monika.core.config.settings import get_timesfm_config

    tfm_cfg = get_timesfm_config(engine.settings)
    raw_mr = tfm_cfg.get("mean_reversion_gate")
    mr_cfg: Dict[str, Any] = raw_mr if isinstance(raw_mr, dict) else {}
    raw_sz = tfm_cfg.get("sizing")
    sizing_cfg: Dict[str, Any] = raw_sz if isinstance(raw_sz, dict) else {}
    if not (engine.enabled and mr_cfg.get("enabled", False) and pending_routes):
        return pending_routes

    applicable = set(
        mr_cfg.get("applicable_strategies")
        or ("connors_rsi2_equity", "equity_intraday_gap_fade", "equity_gap_fade_bear_short")
    )
    defensive = set(sizing_cfg.get("defensive_only_strategies") or ("index_ibs_pullback",))
    eval_set = applicable | defensive
    blend_w = float(mr_cfg.get("slot_rerank_blend_weight", 0.50))

    batch_cands: List[Dict[str, Any]] = []
    seen_keys: set[Tuple[str, str]] = set()
    active_sids: set[str] = set()
    for _rank, _conf, sym, cands, _ts, _reg in pending_routes:
        for cand in cands:
            sid = str(getattr(cand, "strategy_id", "") or "")
            if sid in eval_set and (sym, sid) not in seen_keys:
                seen_keys.add((sym, sid))
                active_sids.add(sid)
                meta = getattr(cand, "meta", None) or {}
                batch_cands.append(
                    {
                        "symbol": sym,
                        "strategy_id": sid,
                        "direction": str(getattr(cand, "direction", "") or "buy"),
                        "entry_price": float(getattr(cand, "entry_price", 0.0) or 0.0),
                        "stop_loss": float(getattr(cand, "stop_loss", 0.0) or 0.0),
                        "atr": float(meta.get("atr", 0.0) or 0.0),
                    }
                )
    if not batch_cands:
        return pending_routes

    now_dt = trade_date or clock.now()
    frame_map = await evaluate_equity_candidates_3frame_batch(
        engine,
        session,
        batch_cands,
        batch_predict_fn=batch_predict_fn,
        benchmark_symbol=str(mr_cfg.get("benchmark_symbol", "US500")),
        beta_window_bars=int(mr_cfg.get("beta_window_bars", 60)),
        benchmark_live_quote=benchmark_live_quote,
        as_of=now_dt,
    )
    if not frame_map:
        from monika.domain.risk.timesfm_math import resolve_timesfm_outage_multiplier

        outage_policy = (
            "fail_closed"
            if mr_cfg.get("fail_closed_on_unavailable", False)
            else str(tfm_cfg.get("outage_policy") or "defensive_scale")
        )
        outage_routes: List[Tuple[float, float, str, List[Any], float, Any]] = []
        for rank_sc, conf, sym, cands, ts_v, reg in pending_routes:
            rem: List[Any] = []
            for c in cands:
                c_sid = str(getattr(c, "strategy_id", "") or "")
                c_meta = getattr(c, "meta", None)
                c_vix = c_meta.get("vix") if isinstance(c_meta, dict) else None
                if c_sid in applicable or c_sid == "equity_gap_fade_bear_short":
                    om = resolve_timesfm_outage_multiplier(outage_policy, strategy_id=c_sid, vix=c_vix)
                    if om <= 0.0:
                        continue
                    if isinstance(c_meta, dict):
                        c_meta["timesfm_risk_multiplier"] = om
                        c_meta["timesfm_outage_policy"] = outage_policy
                rem.append(c)
            if rem:
                outage_routes.append((rank_sc, conf, sym, rem, ts_v, reg))
        return outage_routes

    day_iso = utc_date_iso(now_dt)
    trackers: Dict[str, CausalExpandingScoreTracker] = {}
    prior_by_sid: Dict[str, List[float]] = {}
    today_by_sid: Dict[str, List[float]] = {}
    for sid in sorted(active_sids):
        tr = await CausalExpandingScoreTracker.load(session, strategy_id=sid)
        trackers[sid] = tr
        prior_by_sid[sid] = tr.prior_scores(day_iso)
        today_by_sid[sid] = []

    kept_routes: List[Tuple[float, float, str, List[Any], float, Any]] = []
    for rank_sc, conf, sym, cands, ts_v, reg in pending_routes:
        kept_cands: List[Any] = []
        cand_ranks: List[float] = []
        for cand in cands:
            sid = str(getattr(cand, "strategy_id", "") or "")
            c_meta = getattr(cand, "meta", None)
            base_cand_rank = float(
                (c_meta if isinstance(c_meta, dict) else {}).get("ranking_score", rank_sc) or rank_sc
            )
            f_info = frame_map.get((sym, sid))
            if f_info is None:
                kept_cands.append(cand)
                cand_ranks.append(base_cand_rank)
                continue
            approved, mult, reason = evaluate_causal_wf_decision(
                strategy_id=sid,
                frame_metrics=f_info,
                prior_scores=prior_by_sid.get(sid, ()),
                gate_cfg=mr_cfg,
                sizing_cfg=sizing_cfg,
            )
            if sid in applicable:
                today_by_sid.setdefault(sid, []).append(float(f_info.get("clean_sota_score", 0.0)))
            if not approved:
                logger.info("[%s/%s] TimesFM 3-frame MR gate rejected candidate: %s", sid, sym, reason)
                continue
            tfm_payload = {**f_info, "risk_multiplier": mult, "gate_reason": reason}
            if isinstance(c_meta, dict):
                c_meta["timesfm_3frame"] = tfm_payload
                c_meta["timesfm_risk_multiplier"] = mult
            blended_rank = (1.0 - blend_w) * base_cand_rank + blend_w * float(f_info.get("clean_sota_score", 0.0))
            kept_cands.append(cand)
            cand_ranks.append(blended_rank)
        if kept_cands:
            new_rank = max(cand_ranks)
            new_conf = max(float(getattr(c, "confidence", 0.0) or 0.0) for c in kept_cands)
            kept_routes.append((new_rank, new_conf, sym, kept_cands, ts_v, reg))

    for sid, scores in today_by_sid.items():
        if scores:
            trackers[sid].record_batch(day_iso, scores)
            await trackers[sid].save(session, strategy_id=sid)
    return kept_routes


__all__ = [
    "apply_equity_3frame_gate_and_rerank",
    "compute_sota_pool_via_sidecar",
    "evaluate_equity_candidates_3frame_batch",
    "update_realized_calibration",
]
