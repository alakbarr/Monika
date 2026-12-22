"""Unit tests closing edge, calibration, degradation, and 3-frame gate paths in sota_pipeline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.infrastructure.database.models import Base, PriceOHLCV, TimesFMForecast
from monika.infrastructure.ml.timesfm import sota_pipeline as sp


def _make_ohlcv(n: int = 50, *, intraday: bool = False) -> pd.DataFrame:
    idx = (
        pd.date_range("2026-06-01 00:00", periods=n, freq="h", tz="UTC")
        if intraday
        else pd.date_range("2026-06-01", periods=n, freq="D", tz="UTC")
    )
    close = np.linspace(100.0, 120.0, n)
    return pd.DataFrame(
        {
            "open": close - 0.5,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.full(n, 1000.0),
        },
        index=idx,
    )


def _dummy_q_dict(val: float = 0.01, horizon: int = 4) -> dict[str, list[float]]:
    return {f"q{d}": [val + (d - 50) * 0.001] * horizon for d in range(10, 100, 10)}


def _dummy_px_q_dict(base: float = 100.0, horizon: int = 4) -> dict[str, list[float]]:
    return {f"q{d}": [base + (d - 50) * 0.1] * horizon for d in range(10, 100, 10)}


async def _make_mem_session() -> tuple[object, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def test_sota_pipeline_helpers_unit_matched_and_delta_log() -> None:
    naive_dt = datetime(2026, 6, 1, 12, 0)
    assert sp._ensure_utc(naive_dt).tzinfo == timezone.utc

    assert sp._compute_unit_matched_expert_losses({}, 0.01) is None
    assert sp._compute_unit_matched_expert_losses({"experts_ret_deciles": {"logret": [1.0]}}, 0.01) is None
    dec = [0.01 * (i - 4) for i in range(9)]
    bad_dec = [float("nan")] + dec[1:]
    assert sp._compute_unit_matched_expert_losses({"experts_ret_deciles": {"logret": bad_dec, "yz": dec}}, 0.01) is None
    losses_full = sp._compute_unit_matched_expert_losses(
        {"experts_ret_deciles": {"logret": dec, "yz": dec, "yz_cross": dec, "ewma": dec}}, 0.01
    )
    assert losses_full is not None and len(losses_full) == 4 and all(x is not None for x in losses_full)
    losses_opt = sp._compute_unit_matched_expert_losses(
        {"experts_ret_deciles": {"logret": dec, "yz": dec, "yz_cross": bad_dec, "ewma": bad_dec}}, 0.01
    )
    assert losses_opt is not None and losses_opt[2] is None and losses_opt[3] is None

    # _resolve_target_bar_index: valid target_resolve_utc, out-of-bounds, invalid ISO, legacy fallback
    t0 = datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp()
    epochs = [t0 + i * 86400.0 for i in range(10)]
    target_iso = datetime.fromtimestamp(t0 + 4 * 86400.0, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    assert sp._resolve_target_bar_index(epochs, 1, 2, {"target_resolve_utc": target_iso}) == 4
    assert sp._resolve_target_bar_index(epochs, 5, 2, {"target_resolve_utc": target_iso}) is None
    assert sp._resolve_target_bar_index(epochs, 1, 2, {"target_resolve_utc": "not-an-iso"}) == 3
    assert sp._resolve_target_bar_index(epochs, 8, 5, None) is None

    # _normalize_close_series, _validate_live_benchmark_quote, _is_benchmark_series_fresh
    empty_ser = sp._normalize_close_series([(datetime(2026, 6, 1), "bad"), (datetime(2026, 6, 1), -5.0)])
    assert empty_ser.empty
    good_ser = sp._normalize_close_series(
        [(datetime(2026, 6, 1), 100.0), (datetime(2026, 6, 1), 102.0), (datetime(2026, 6, 2), float("nan"))]
    )
    assert len(good_ser) == 1 and float(good_ser.iloc[0]) == 102.0

    ref_now = datetime(2026, 8, 10, 14, 0, tzinfo=timezone.utc)
    assert sp._validate_live_benchmark_quote(None, ref_now) is None
    assert sp._validate_live_benchmark_quote((float("nan"), ref_now), ref_now) is None
    assert sp._validate_live_benchmark_quote((500.0, ref_now), ref_now) == 500.0
    bad_quote: tuple[object, datetime] = ("bad", ref_now)
    assert sp._validate_live_benchmark_quote(bad_quote, ref_now) is None
    assert sp._validate_live_benchmark_quote((-1.0, ref_now), ref_now) is None
    assert sp._validate_live_benchmark_quote((500.0, ref_now - timedelta(hours=2)), ref_now) is None
    assert sp._validate_live_benchmark_quote((500.0, ref_now + timedelta(minutes=10)), ref_now) is None
    assert sp._validate_live_benchmark_quote((500.0, ref_now - timedelta(minutes=1)), ref_now) == 500.0

    assert sp._is_benchmark_series_fresh(good_ser, ref_now) is False
    fresh_idx = pd.date_range("2026-06-01", periods=45, freq="B", tz="UTC")
    fresh_ser = pd.Series(np.full(45, 500.0), index=fresh_idx)
    assert sp._is_benchmark_series_fresh(fresh_ser, datetime(2026, 8, 3, tzinfo=timezone.utc)) is True

    # _delta_log_to_price_quantiles
    assert sp._delta_log_to_price_quantiles({}, float("nan"), 100.0) is None
    assert sp._delta_log_to_price_quantiles({}, 4.6, 100.0) is None
    assert sp._delta_log_to_price_quantiles({"q50": [float("nan")]}, 4.6, 100.0) is None
    px_q = sp._delta_log_to_price_quantiles({"q50": [4.6 + 5.0, 4.6 - 5.0]}, 4.6, 100.0)
    assert px_q is not None
    assert math.isclose(px_q["q50"][0], 100.0 * math.exp(1.0), rel_tol=1e-9)
    assert math.isclose(px_q["q50"][1], 100.0 * math.exp(-1.0), rel_tol=1e-9)


@pytest.mark.asyncio
async def test_compute_sota_pool_via_sidecar_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    eng = SimpleNamespace(
        context_length=32,
        cross_asset_vol_covariates=True,
        sidecar_url="http://127.0.0.1:9999",
        sidecar_timeout=5.0,
        conformal_cfg={"enabled": False, "use_student_t6": True},
    )
    batch_fn = AsyncMock(return_value=[_dummy_q_dict(), _dummy_q_dict(), _dummy_q_dict()])

    # Too short / missing columns / insufficient returns
    missing_sess: object = None
    assert (
        await sp.compute_sota_pool_via_sidecar(
            eng, missing_sess, "AAPL", pd.DataFrame(), "D1", 4, batch_predict_fn=batch_fn
        )
        is None
    )
    short_cols = pd.DataFrame({"close": [100.0] * 40})
    assert (
        await sp.compute_sota_pool_via_sidecar(
            eng, missing_sess, "AAPL", short_cols, "D1", 4, batch_predict_fn=batch_fn
        )
        is None
    )
    monkeypatch.setattr(sp, "compute_context_log_returns_and_yz", lambda df, ctx: (np.ones(4), np.ones(4)))
    assert (
        await sp.compute_sota_pool_via_sidecar(
            eng, missing_sess, "AAPL", _make_ohlcv(50), "D1", 4, batch_predict_fn=batch_fn
        )
        is None
    )

    # Restore valid helper and exercise intraday covariates + cross-asset covariates + short batch_out
    monkeypatch.undo()
    engine, sm = await _make_mem_session()
    try:
        async with sm() as session:
            # Cross-asset covariate present & matching length
            df_h1 = _make_ohlcv(50, intraday=True)
            cov_ser = pd.Series(np.linspace(0.1, 0.2, 50), index=df_h1.index)
            monkeypatch.setattr(sp, "fetch_cross_asset_yz_covariates", AsyncMock(return_value={"vix": cov_ser}))
            out = await sp.compute_sota_pool_via_sidecar(
                eng, session, "AAPL", df_h1, "H1", 4, batch_predict_fn=batch_fn
            )
            assert out is not None and len(batch_fn.call_args.args[2]) == 3

            # Short batch_out returns None
            short_batch = AsyncMock(return_value=[_dummy_q_dict()])
            assert (
                await sp.compute_sota_pool_via_sidecar(
                    eng, session, "AAPL", df_h1, "H1", 4, batch_predict_fn=short_batch
                )
                is None
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_update_realized_calibration_edge_and_happy_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    eng = SimpleNamespace(conformal_cfg={"enabled": False})
    none_sess: object = None
    await sp.update_realized_calibration(eng, none_sess, "AAPL", "D1", 4)

    eng_on = SimpleNamespace(conformal_cfg={"enabled": True, "alpha_lo": 0.1, "alpha_hi": 0.1})
    engine, sm = await _make_mem_session()
    try:
        async with sm() as session:
            # No forecasts yet -> early return
            await sp.update_realized_calibration(eng_on, session, "AAPL", "D1", 4)

            # Seed forecast with insufficient bars
            base_dt = datetime(2026, 7, 1, tzinfo=timezone.utc)
            session.add(
                TimesFMForecast(
                    symbol="AAPL",
                    timeframe="D1",
                    generated_at=base_dt,
                    horizon_steps=2,
                    quantiles_json=json.dumps(_dummy_px_q_dict(100.0, 2)),
                    expected_range=4.0,
                    quantile_skew=0.0,
                    volatility_expansion_ratio=1.0,
                    reachability_envelope=4.0,
                    is_fallback=False,
                )
            )
            await session.commit()
            await sp.update_realized_calibration(eng_on, session, "AAPL", "D1", 2)

            # Seed 10 bars + several edge forecasts (before bars, non-dict, future target, missing q, non-finite q, valid x2)
            for i in range(10):
                session.add(
                    PriceOHLCV(
                        symbol="AAPL",
                        timeframe="D1",
                        timestamp=base_dt + timedelta(days=i),
                        open=100.0 + i,
                        high=101.0 + i,
                        low=99.0 + i,
                        close=100.0 + i,
                        volume=1000.0,
                    )
                )
            bad_rows = [
                (base_dt - timedelta(days=5), json.dumps(_dummy_px_q_dict())),
                (base_dt + timedelta(days=1), json.dumps([1, 2, 3])),
                (
                    base_dt + timedelta(days=1),
                    json.dumps({"_sota_meta": {"target_resolve_utc": "2099-01-01T00:00:00Z"}}),
                ),
                (base_dt + timedelta(days=1), json.dumps({"q10": [100.0]})),
                (base_dt + timedelta(days=1), json.dumps({f"q{d}": [float("nan")] for d in range(10, 100, 10)})),
                (
                    base_dt + timedelta(days=1),
                    json.dumps({**_dummy_px_q_dict(101.0, 2), "_sota_meta": {"raw_q50": 102.0}}),
                ),
                (base_dt + timedelta(days=2), json.dumps(_dummy_px_q_dict(102.0, 2))),
            ]
            for gen_dt, qj in bad_rows:
                session.add(
                    TimesFMForecast(
                        symbol="AAPL",
                        timeframe="D1",
                        generated_at=gen_dt,
                        horizon_steps=2,
                        quantiles_json=qj,
                        expected_range=4.0,
                        quantile_skew=0.0,
                        volatility_expansion_ratio=1.0,
                        reachability_envelope=4.0,
                        is_fallback=False,
                    )
                )
            await session.commit()

            # Pre-seed processed_forecast_ids so rolling multi-step loop runs too
            monkeypatch.setattr(
                sp,
                "load_calibration_state",
                AsyncMock(
                    return_value={
                        "s_lo": 1.0,
                        "s_hi": 1.0,
                        "hedge_w": [0.25, 0.25, 0.15, 0.35],
                        "processed_forecast_ids": [9999],
                    }
                ),
            )
            save_mock = AsyncMock()
            monkeypatch.setattr(sp, "save_calibration_state", save_mock)
            monkeypatch.setattr(sp.clock, "now", lambda: base_dt + timedelta(days=12))
            await sp.update_realized_calibration(eng_on, session, "AAPL", "D1", 2)
            assert save_mock.await_count == 1

            # Exception guard path
            monkeypatch.setattr(sp, "load_calibration_state", AsyncMock(side_effect=RuntimeError("boom")))
            await sp.update_realized_calibration(eng_on, session, "AAPL", "D1", 2)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_3frame_batch_and_gate_degradation_and_rerank(monkeypatch: pytest.MonkeyPatch) -> None:
    eng_off = SimpleNamespace(
        enabled=False, mode="sidecar", sidecar_url="http://127.0.0.1:9999", sidecar_timeout=5.0, settings={}
    )
    batch_fn = AsyncMock(return_value=[])
    engine, sm = await _make_mem_session()
    try:
        async with sm() as session:
            assert (
                await sp.evaluate_equity_candidates_3frame_batch(eng_off, session, [], batch_predict_fn=batch_fn) == {}
            )

            eng_local = SimpleNamespace(
                enabled=True,
                mode="in_process",
                sidecar_url="http://127.0.0.1:9999",
                sidecar_timeout=5.0,
                trigger_autospawn_async=lambda: None,
            )
            cand = [
                {
                    "symbol": "AAPL",
                    "strategy_id": "connors_rsi2_equity",
                    "entry_price": 100.0,
                    "stop_loss": 95.0,
                    "atr": 2.0,
                }
            ]
            assert (
                await sp.evaluate_equity_candidates_3frame_batch(eng_local, session, cand, batch_predict_fn=batch_fn)
                == {}
            )

            eng = SimpleNamespace(
                enabled=True,
                mode="sidecar",
                sidecar_url="http://127.0.0.1:9999",
                sidecar_timeout=5.0,
                settings={
                    "timesfm": {
                        "enabled": True,
                        "mean_reversion_gate": {"enabled": True, "fail_closed_on_unavailable": True},
                    }
                },
                trigger_autospawn_async=lambda: None,
            )
            monkeypatch.setattr(sp, "is_sidecar_circuit_open", lambda url: True)
            assert await sp.evaluate_equity_candidates_3frame_batch(eng, session, cand, batch_predict_fn=batch_fn) == {}

            monkeypatch.setattr(sp, "is_sidecar_circuit_open", lambda url: False)
            now = datetime(2026, 8, 10, 14, 0, tzinfo=timezone.utc)
            # Invalid candidate + short history -> empty items
            bad_cands = [
                {
                    "symbol": "AAPL",
                    "strategy_id": "connors_rsi2_equity",
                    "entry_price": float("nan"),
                    "stop_loss": 95.0,
                    "atr": 2.0,
                },
                {
                    "symbol": "MSFT",
                    "strategy_id": "connors_rsi2_equity",
                    "entry_price": 100.0,
                    "stop_loss": 95.0,
                    "atr": 2.0,
                },
            ]
            assert (
                await sp.evaluate_equity_candidates_3frame_batch(
                    eng, session, bad_cands, batch_predict_fn=batch_fn, benchmark_live_quote=(500.0, now), as_of=now
                )
                == {}
            )

            # Seed 50 business days for AAPL (without US500 -> degrades cleanly to 1-frame)
            bdays = pd.date_range("2026-05-25", periods=55, freq="B", tz="UTC")
            for i, d in enumerate(bdays):
                session.add(
                    PriceOHLCV(
                        symbol="AAPL",
                        timeframe="D1",
                        timestamp=d.to_pydatetime(),
                        open=100.0 + i * 0.2,
                        high=101.0 + i * 0.2,
                        low=99.0 + i * 0.2,
                        close=100.0 + i * 0.2,
                        volume=1000.0,
                    )
                )
            await session.commit()

            # Stale benchmark quote -> 1-frame fallback; mismatched raw_results length -> {}
            bad_batch = AsyncMock(return_value=[])
            assert (
                await sp.evaluate_equity_candidates_3frame_batch(
                    eng, session, cand, batch_predict_fn=bad_batch, as_of=now
                )
                == {}
            )
            ok_1frame = AsyncMock(return_value=[{f"q{d}": [4.6 + (d - 50) * 0.005] * 5 for d in range(10, 100, 10)}])
            out_1f = await sp.evaluate_equity_candidates_3frame_batch(
                eng, session, cand, batch_predict_fn=ok_1frame, as_of=now
            )
            assert ("AAPL", "connors_rsi2_equity") in out_1f and out_1f[("AAPL", "connors_rsi2_equity")][
                "has_benchmark"
            ] is False

            # Seed stale US500 (5 bars) -> degrades to 1-frame; then full US500 -> 3-frame path!
            for i in range(5):
                session.add(
                    PriceOHLCV(
                        symbol="US500",
                        timeframe="D1",
                        timestamp=bdays[i].to_pydatetime(),
                        open=500.0 + i,
                        high=501.0 + i,
                        low=499.0 + i,
                        close=500.0 + i,
                        volume=1000.0,
                    )
                )
            await session.commit()
            out_stale_bench = await sp.evaluate_equity_candidates_3frame_batch(
                eng, session, cand, batch_predict_fn=ok_1frame, benchmark_live_quote=(560.0, now), as_of=now
            )
            assert out_stale_bench[("AAPL", "connors_rsi2_equity")]["has_benchmark"] is False

            for i in range(5, len(bdays)):
                session.add(
                    PriceOHLCV(
                        symbol="US500",
                        timeframe="D1",
                        timestamp=bdays[i].to_pydatetime(),
                        open=500.0 + i * 0.5,
                        high=501.0 + i * 0.5,
                        low=499.0 + i * 0.5,
                        close=500.0 + i * 0.5,
                        volume=1000.0,
                    )
                )
            await session.commit()
            q_log_ok = {f"q{d}": [4.6 + (d - 50) * 0.005] * 5 for d in range(10, 100, 10)}
            ok_3frame = AsyncMock(return_value=[q_log_ok, q_log_ok, q_log_ok])
            out_3f = await sp.evaluate_equity_candidates_3frame_batch(
                eng, session, cand, batch_predict_fn=ok_3frame, benchmark_live_quote=(530.0, now), as_of=now
            )
            assert out_3f[("AAPL", "connors_rsi2_equity")]["has_benchmark"] is True

            # Bad quantile payload inside 3-frame and 1-frame returns empty map
            bad_3frame = AsyncMock(return_value=[{"q50": [float("nan")]}, q_log_ok, q_log_ok])
            assert (
                await sp.evaluate_equity_candidates_3frame_batch(
                    eng, session, cand, batch_predict_fn=bad_3frame, benchmark_live_quote=(530.0, now), as_of=now
                )
                == {}
            )
            bad_1frame = AsyncMock(return_value=[{"q50": [float("nan")]}])
            assert (
                await sp.evaluate_equity_candidates_3frame_batch(
                    eng, session, cand, batch_predict_fn=bad_1frame, as_of=now
                )
                == {}
            )

            # apply_equity_3frame_gate_and_rerank: disabled, no matching strategies, fail-closed on empty, keep+reject+rerank
            c_mr = SimpleNamespace(
                strategy_id="connors_rsi2_equity",
                entry_price=100.0,
                stop_loss=95.0,
                confidence=0.8,
                meta={"atr": 2.0, "ranking_score": 0.5},
            )
            c_other = SimpleNamespace(strategy_id="fx_trend", entry_price=1.1, stop_loss=1.09, confidence=0.7, meta={})
            routes = [(0.5, 0.8, "AAPL", [c_mr, c_other], now, "bull")]
            assert (
                await sp.apply_equity_3frame_gate_and_rerank(
                    eng_off, session, routes, batch_predict_fn=ok_1frame, trade_date=now
                )
                == routes
            )
            only_other = [(0.5, 0.7, "EURUSD", [c_other], now, "bull")]
            assert (
                await sp.apply_equity_3frame_gate_and_rerank(
                    eng, session, only_other, batch_predict_fn=ok_1frame, trade_date=now
                )
                == only_other
            )

            monkeypatch.setattr(sp, "evaluate_equity_candidates_3frame_batch", AsyncMock(return_value={}))
            fc_routes = await sp.apply_equity_3frame_gate_and_rerank(
                eng, session, routes, batch_predict_fn=ok_1frame, trade_date=now
            )
            assert len(fc_routes) == 1 and fc_routes[0][3] == [c_other]
            # Fail-closed when all candidates in route belong to applicable strategy -> route dropped
            assert (
                await sp.apply_equity_3frame_gate_and_rerank(
                    eng, session, [(0.5, 0.8, "AAPL", [c_mr], now, "bull")], batch_predict_fn=ok_1frame, trade_date=now
                )
                == []
            )

            eng.settings["timesfm"]["mean_reversion_gate"]["fail_closed_on_unavailable"] = False
            assert (
                await sp.apply_equity_3frame_gate_and_rerank(
                    eng, session, routes, batch_predict_fn=ok_1frame, trade_date=now
                )
                == routes
            )

            # Approved + rejected + missing frame_map entry
            c_rej = SimpleNamespace(
                strategy_id="equity_intraday_gap_fade",
                entry_price=100.0,
                stop_loss=95.0,
                confidence=0.6,
                meta={"atr": 2.0},
            )
            routes2 = [(0.5, 0.8, "AAPL", [c_mr, c_rej, c_other], now, "bull")]
            monkeypatch.setattr(
                sp,
                "evaluate_equity_candidates_3frame_batch",
                AsyncMock(
                    return_value={
                        ("AAPL", "connors_rsi2_equity"): {
                            "dt_ens3": 1.0,
                            "d1_ens3": 0.0,
                            "vr_ens2": 1.0,
                            "clean_sota_score": 0.6,
                        },
                        ("AAPL", "equity_intraday_gap_fade"): {
                            "dt_ens3": 2.5,
                            "d1_ens3": 0.0,
                            "vr_ens2": 2.2,
                            "clean_sota_score": -1.0,
                        },
                    }
                ),
            )
            kept = await sp.apply_equity_3frame_gate_and_rerank(
                eng, session, routes2, batch_predict_fn=ok_1frame, trade_date=now
            )
            assert len(kept) == 1 and c_mr in kept[0][3] and c_rej not in kept[0][3] and c_other in kept[0][3]
            assert "timesfm_3frame" in c_mr.meta
    finally:
        await engine.dispose()
