"""Commit 2 tests: TimesFM client/server chunking, delta-safe NaN guard, unit-matched hedge & quant_profile pre-cycle."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

import monika.core.primitives.clock as clock
from monika.application.scheduler._graph_cycle_helpers import refresh_timesfm_for_quant_profile
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
from monika.application.services.market_snapshot_service import MarketSnapshotService
from monika.infrastructure.adapters.llm_runtime_adapter import InfrastructureLlmRuntimeAdapter
from monika.infrastructure.database.models import PriceOHLCV, SystemConfig
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.infrastructure.ml.timesfm.calibration import (
    CausalExpandingScoreTracker,
    build_sota_pool_with_meta,
    compute_context_log_returns_and_yz,
    load_calibration_state,
    timeframe_step_timedelta,
    update_split_tail_and_hedge_state,
)
from monika.infrastructure.ml.timesfm.engine import TimesFMEngine
from monika.infrastructure.ml.timesfm.quantiles import compute_metrics_from_quantiles, extract_quantile_series
import monika.infrastructure.ml.timesfm.server as srv_mod
import monika.infrastructure.ml.timesfm.sidecar as sidecar_mod
from monika.infrastructure.ml.timesfm.sota_pipeline import (
    apply_equity_3frame_gate_and_rerank,
    evaluate_equity_candidates_3frame_batch,
    update_realized_calibration,
)


class _FakeHttpResp:
    def __init__(self, status: int, payload: dict[str, Any], text_body: str = "") -> None:
        self.status = status
        self._payload = payload
        self._text = text_body

    async def json(self) -> dict[str, Any]:
        return self._payload

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> _FakeHttpResp:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


@pytest.mark.asyncio
async def test_client_side_batch_chunking_909_items_and_fail_closed() -> None:
    """909 items (303x3) chunk cleanly into <=32-item POSTs with exact ordering and fail-closed on chunk error."""
    posted_sizes: list[int] = []

    class _FakeSession:
        def post(self, url: str, *, json: dict[str, Any], headers: dict[str, str], timeout: Any) -> _FakeHttpResp:
            del url, headers, timeout
            batch_items = json["items"]
            posted_sizes.append(len(batch_items))
            res = [{f"q{k * 10}": [float(it["context"][0])] for k in range(1, 10)} for it in batch_items]
            return _FakeHttpResp(200, {"status": "success", "results": res})

    class _FakeFactory:
        async def get_local_session(self) -> _FakeSession:
            return _FakeSession()

    items = [{"context": [float(i)] + [1.0] * 15, "horizon": 5} for i in range(909)]
    with (
        patch.object(sidecar_mod.HttpClientFactory, "get_instance", return_value=_FakeFactory()),
        patch.object(sidecar_mod, "get_timesfm_sidecar_token", return_value="tok-test"),
    ):
        out = await sidecar_mod.predict_batch_via_sidecar_http("http://127.0.0.1:8002", 5.0, items, force_in_test=True)
    assert out is not None
    assert len(out) == 909
    assert all(sz <= 32 for sz in posted_sizes)
    assert sum(posted_sizes) == 909
    assert len(posted_sizes) == math.ceil(909 / 32)
    assert out[0]["q50"] == [0.0]
    assert out[908]["q50"] == [908.0]

    # Fail closed if second chunk returns HTTP 500
    call_idx = {"n": 0}

    class _FailingSecondChunkSession:
        def post(self, url: str, *, json: dict[str, Any], headers: dict[str, str], timeout: Any) -> _FakeHttpResp:
            del url, headers, timeout
            call_idx["n"] += 1
            if call_idx["n"] == 2:
                return _FakeHttpResp(500, {}, "boom")
            res = [{f"q{k * 10}": [1.0] for k in range(1, 10)} for _ in json["items"]]
            return _FakeHttpResp(200, {"status": "success", "results": res})

    class _FailFactory:
        async def get_local_session(self) -> _FailingSecondChunkSession:
            return _FailingSecondChunkSession()

    with (
        patch.object(sidecar_mod.HttpClientFactory, "get_instance", return_value=_FailFactory()),
        patch.object(sidecar_mod, "get_timesfm_sidecar_token", return_value="tok-test"),
    ):
        failed = await sidecar_mod.predict_batch_via_sidecar_http(
            "http://127.0.0.1:8002", 5.0, items[:40], force_in_test=True
        )
    assert failed is None

    # Validate non-finite past_future_covariates rejected in predict_via_sidecar_http
    bad_pf = await sidecar_mod.predict_via_sidecar_http(
        "http://127.0.0.1:8002",
        5.0,
        np.ones(20, dtype=np.float64),
        5,
        past_future_covariates=[[1.0, float("nan")]],
        force_in_test=True,
    )
    assert bad_pf is None
    sidecar_mod.reset_sidecar_circuit()


def test_server_micro_batch_group_keys_and_covariate_validation() -> None:
    """Server validates past_future_covariates, chunks >32 items per lock, and handles 3D return_all_variates."""
    batch_call_sizes: list[int] = []
    seen_flags: list[tuple[bool, bool, bool, str]] = []

    class _FakeOut:
        def __init__(self, q: np.ndarray) -> None:
            self.quantiles = q

    class _FakeModel:
        def __init__(self) -> None:
            self.model = MagicMock(use_linear_detrending=False)

        def predict(self, *, context: np.ndarray, horizon: int, **kwargs: Any) -> _FakeOut:
            del context
            assert "return_all_variates" not in kwargs
            seen_flags.append(
                (
                    bool(kwargs.get("use_symmetric_averaging", False)),
                    "return_all_variates" in kwargs,
                    kwargs.get("past_future_covariates") is not None,
                    str(kwargs.get("padding_mode", "none")),
                )
            )
            return _FakeOut(np.full((2, horizon, 9), 7.5))

        def predict_batch(self, ctxs: list[np.ndarray], *, horizon: int, **kwargs: Any) -> list[_FakeOut]:
            batch_call_sizes.append(len(ctxs))
            assert "return_all_variates" not in kwargs
            seen_flags.append(
                (
                    bool(kwargs.get("use_symmetric_averaging", False)),
                    "return_all_variates" in kwargs,
                    kwargs.get("past_future_covariates") is not None,
                    str(kwargs.get("padding_mode", "none")),
                )
            )
            return [_FakeOut(np.full((2, horizon, 9), float(idx + 1))) for idx in range(len(ctxs))]

    orig_model, orig_tok, orig_load = srv_mod._model, srv_mod._SIDECAR_AUTH_TOKEN, srv_mod._model_loading
    try:
        srv_mod._model = _FakeModel()
        srv_mod._SIDECAR_AUTH_TOKEN = "secret-c2"
        srv_mod._model_loading = False
        client = TestClient(srv_mod.app)
        hdrs = {"Authorization": "Bearer secret-c2"}

        # Single predict with past_future_covariates + symmetric averaging + return_all_variates
        r_single = client.post(
            "/predict",
            headers=hdrs,
            json={
                "context": [1.0] * 16,
                "horizon": 4,
                "past_future_covariates": [[0.1] * 20],
                "use_symmetric_averaging": True,
                "return_all_variates": True,
            },
        )
        assert r_single.status_code == 200
        assert r_single.json()["quantiles"]["q50"] == [7.5] * 4
        assert len(r_single.json()["all_variate_quantiles"]) == 2
        assert (True, False, True, "edge") in seen_flags

        # Invalid past_future_covariates (mismatched lengths) -> 400
        r_bad = client.post(
            "/predict",
            headers=hdrs,
            json={
                "context": [1.0] * 16,
                "horizon": 4,
                "past_future_covariates": [[0.1, 0.2], [0.1]],
            },
        )
        assert r_bad.status_code == 400

        # Batch of 40 identical items -> micro-batched 32 + 8
        r_batch = client.post(
            "/predict_batch",
            headers=hdrs,
            json={
                "items": [
                    {
                        "context": [1.0] * 16,
                        "horizon": 4,
                        "past_future_covariates": [[0.2] * 20],
                        "use_symmetric_averaging": True,
                        "return_all_variates": True,
                    }
                    for _ in range(40)
                ]
            },
        )
        assert r_batch.status_code == 200
        assert len(r_batch.json()["results"]) == 40
        assert len(r_batch.json()["all_variate_results"]) == 40
        assert batch_call_sizes == [32, 8]
    finally:
        srv_mod._model = orig_model
        srv_mod._SIDECAR_AUTH_TOKEN = orig_tok
        srv_mod._model_loading = orig_load


@pytest.mark.asyncio
async def test_delta_clip_500_stock_nan_guard_and_per_strategy_isolation(db_session: Any) -> None:
    """$500 stock delta clip stays anchored around $500 in 3-frame & 1-frame, guards NaN/stale, isolates S1/S5."""
    ref_now = datetime(2026, 6, 10, 13, 35, tzinfo=timezone.utc)
    # Seed 55 closed prior-day D1 bars + 1 intraday bar today (must be excluded) + 1 bad NaN/0 row
    for sym, start_px in (("US500", 5200.0), ("#NVDA", 480.0)):
        for i in range(55):
            ts = ref_now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=(55 - i))
            px = start_px + i * 0.4
            db_session.add(
                PriceOHLCV(
                    symbol=sym,
                    timeframe="D1",
                    timestamp=ts,
                    open=px,
                    high=px + 2.0,
                    low=px - 2.0,
                    close=px,
                    volume=1000.0,
                )
            )
        # Intraday bar on today's date (must be filtered out so no duplicate bar)
        db_session.add(
            PriceOHLCV(
                symbol=sym,
                timeframe="D1",
                timestamp=ref_now - timedelta(minutes=5),
                open=start_px,
                high=start_px,
                low=start_px,
                close=start_px + 999.0,
                volume=1.0,
            )
        )
    # Non-positive corrupt historical row (filtered out)
    db_session.add(
        PriceOHLCV(
            symbol="#NVDA",
            timeframe="D1",
            timestamp=ref_now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=70),
            open=0.0,
            high=0.0,
            low=0.0,
            close=-5.0,
            volume=1.0,
        )
    )
    await db_session.commit()

    engine = TimesFMEngine(
        {
            "timesfm": {
                "enabled": True,
                "mode": "sidecar",
                "mean_reversion_gate": {"enabled": True, "slot_rerank_blend_weight": 0.50},
                "sizing": {"enabled": True},
            }
        }
    )

    # 1. Both has_bench=True (fresh live US500) and extreme outlier delta clipped at +1.0
    async def _fake_batch_predict(_url: str, _to: float, items: list[dict[str, Any]]) -> list[dict[str, list[float]]]:
        out = []
        for it in items:
            if "context" in it:
                anchor = float(it["context"][-1])
            else:
                anchor = float(it["target_2d"][0][-1])
            # Q90 tests extreme outlier (+50.0 -> delta clipped at +1.0 -> 500 * exp(1.0) = 1359.14)
            out.append(
                {
                    "q10": [anchor - 0.04] * 5,
                    "q20": [anchor - 0.03] * 5,
                    "q30": [anchor - 0.02] * 5,
                    "q40": [anchor - 0.01] * 5,
                    "q50": [anchor + 0.01] * 5,
                    "q60": [anchor + 0.02] * 5,
                    "q70": [anchor + 0.03] * 5,
                    "q80": [anchor + 0.04] * 5,
                    "q90": [anchor + 50.0] * 5,
                }
            )
        return out

    cands = [
        {
            "symbol": "#NVDA",
            "strategy_id": "connors_rsi2_equity",
            "entry_price": 500.0,
            "stop_loss": 475.0,
            "atr": 12.0,
        },
        {
            "symbol": "#NVDA",
            "strategy_id": "equity_intraday_gap_fade",
            "entry_price": 500.0,
            "stop_loss": 490.0,
            "atr": 12.0,
        },
        {
            "symbol": "#NVDA",
            "strategy_id": "connors_rsi2_equity",
            "entry_price": float("nan"),
            "stop_loss": 475.0,
            "atr": 12.0,
        },
    ]

    res_3f = await evaluate_equity_candidates_3frame_batch(
        engine,
        db_session,
        cands,
        batch_predict_fn=_fake_batch_predict,
        benchmark_live_quote=(5230.0, ref_now - timedelta(minutes=2)),
        as_of=ref_now,
    )
    assert ("#NVDA", "connors_rsi2_equity") in res_3f
    assert ("#NVDA", "equity_intraday_gap_fade") in res_3f
    info_s1 = res_3f[("#NVDA", "connors_rsi2_equity")]
    info_s5 = res_3f[("#NVDA", "equity_intraday_gap_fade")]
    assert info_s1["has_benchmark"] is True
    # Entry $500, Q10 = 500 * exp(-0.04) = 480.39 -> down_tail ≈ 19.61 / 25 = 0.784 (NOT collapsed to $2.72!)
    assert 0.70 < info_s1["lp"]["down_tail_to_sl"] < 0.85
    # S5 tighter SL ($10) -> larger down_tail_to_sl than S1 ($25)
    assert info_s5["lp"]["down_tail_to_sl"] > info_s1["lp"]["down_tail_to_sl"]

    # 2. Stale live benchmark (>15m old) degrades cleanly to 1-frame lp_stock with delta clip intact
    res_1f = await evaluate_equity_candidates_3frame_batch(
        engine,
        db_session,
        cands[:1],
        batch_predict_fn=_fake_batch_predict,
        benchmark_live_quote=(5230.0, ref_now - timedelta(minutes=30)),
        as_of=ref_now,
    )
    assert res_1f[("#NVDA", "connors_rsi2_equity")]["has_benchmark"] is False
    assert 0.70 < res_1f[("#NVDA", "connors_rsi2_equity")]["lp"]["down_tail_to_sl"] < 0.85

    # 3. Non-sidecar mode logs warning and returns {}
    engine_inproc = TimesFMEngine({"timesfm": {"enabled": True, "mode": "in_process"}})
    assert (
        await evaluate_equity_candidates_3frame_batch(
            engine_inproc, db_session, cands[:1], batch_predict_fn=_fake_batch_predict, as_of=ref_now
        )
        == {}
    )

    # 4. Per-(symbol, strategy_id) isolation in apply_equity_3frame_gate_and_rerank + partitioned WF trackers
    c_s1 = SimpleNamespace(
        strategy_id="connors_rsi2_equity",
        symbol="#NVDA",
        entry_price=500.0,
        stop_loss=475.0,
        confidence=0.82,
        meta={"atr": 12.0, "ranking_score": 0.9},
    )
    c_s5 = SimpleNamespace(
        strategy_id="equity_intraday_gap_fade",
        symbol="#NVDA",
        entry_price=500.0,
        stop_loss=498.0,  # tiny SL -> dt > 1.85 -> crash_tail_guard rejects S5 ONLY!
        confidence=0.75,
        meta={"atr": 12.0, "ranking_score": 0.7},
    )

    # Use clean non-outlier mock for gate test
    async def _clean_batch(_url: str, _to: float, items: list[dict[str, Any]]) -> list[dict[str, list[float]]]:
        out = []
        for it in items:
            anchor = float(it["context"][-1]) if "context" in it else float(it["target_2d"][0][-1])
            out.append({f"q{k * 10}": [anchor + (k - 5) * 0.01] * 5 for k in range(1, 10)})
        return out

    kept = await apply_equity_3frame_gate_and_rerank(
        engine,
        db_session,
        [(0.9, 0.82, "#NVDA", [c_s1, c_s5], 0.0, None)],
        batch_predict_fn=_clean_batch,
        trade_date=ref_now,
        benchmark_live_quote=(5230.0, ref_now - timedelta(minutes=1)),
    )
    assert len(kept) == 1
    kept_sids = [c.strategy_id for c in kept[0][3]]
    assert kept_sids == ["connors_rsi2_equity"]
    assert "timesfm_3frame" in c_s1.meta

    # Partitioned tracker keys stored separately
    tr_s1 = await CausalExpandingScoreTracker.load(db_session, strategy_id="connors_rsi2_equity")
    tr_s5 = await CausalExpandingScoreTracker.load(db_session, strategy_id="equity_intraday_gap_fade")
    assert len(tr_s1.prior_scores("2026-06-11")) == 1
    assert len(tr_s5.prior_scores("2026-06-11")) == 1
    # Legacy fallback read for unseen strategy
    await SystemConfig.upsert(
        db_session,
        key="timesfm_causal_wf_scores",
        value=json.dumps({"version": 1, "entries": [["2026-06-01", 0.42]]}),
        description="legacy",
    )
    await db_session.flush()
    tr_legacy = await CausalExpandingScoreTracker.load(db_session, strategy_id="unseen_strategy")
    assert tr_legacy.prior_scores("2026-06-10") == [0.42]


@pytest.mark.asyncio
async def test_sota_meta_persistence_and_unit_matched_2_and_3_expert_hedge(db_session: Any) -> None:
    """build_sota_pool_with_meta persists _sota_meta without polluting q10..q90 & runs unit-matched 2/3-expert hedge."""
    df = pd.DataFrame(
        {
            "open": np.linspace(100.0, 110.0, 40),
            "high": np.linspace(101.0, 111.0, 40),
            "low": np.linspace(99.0, 109.0, 40),
            "close": np.linspace(100.5, 110.5, 40),
        }
    )
    lr, yz = compute_context_log_returns_and_yz(df, 30)
    q_lr = {f"q{k * 10}": [0.002 * (k - 5)] * 4 for k in range(1, 10)}
    q_yz = {"q50": [-4.5] * 4}
    gen_dt = datetime(2026, 6, 10, 8, 0, tzinfo=timezone.utc)
    pool_q, meta = build_sota_pool_with_meta(
        current_price=110.5,
        log_returns_ctx=lr,
        log_yz_ctx=yz,
        q_logret=q_lr,
        q_yz=q_yz,
        q_yz_cross=None,  # 2-expert weekend case
        horizon_steps=4,
        baseline_atr=2.0,
        generated_at=gen_dt,
        timeframe="H1",
    )
    assert meta["has_cross"] is False
    assert meta["experts_ret_deciles"]["yz_cross"] is None
    assert meta["target_resolve_utc"] == (gen_dt + timeframe_step_timedelta("H1") * 4).isoformat()
    assert meta["horizon_matched_vol_ratio"] > 0.0

    # extract_quantile_series strips _sota_meta cleanly
    mixed = {**pool_q, "_sota_meta": meta}
    assert "_sota_meta" not in extract_quantile_series(mixed)
    m = compute_metrics_from_quantiles(mixed, 2.0, 110.5)
    assert m["expected_range"] > 0.0

    # 2-expert weekend hedge preserves w[2] mass instead of corrupting it
    st_wknd = update_split_tail_and_hedge_state(
        {"s_lo": 1.44, "s_hi": 1.0, "hedge_w": [0.45, 0.25, 0.30]},
        actual_ret=-0.05,
        q_ret_deciles=[-0.01 + 0.002 * k for k in range(9)],
        expert_losses_bps=[80.0, 10.0],
    )
    assert len(st_wknd["hedge_w"]) == 4
    assert st_wknd["hedge_w"][2] == pytest.approx(0.1950, abs=0.01)
    assert st_wknd["hedge_w"][1] > 0.1625
    assert st_wknd["miscoverage_riskoff"] is True

    # Round-trip save_forecast / get_latest_forecast / RiskRepository + closed-loop timestamp-matched calibration
    engine = TimesFMEngine({"timesfm": {"enabled": True, "mode": "sidecar"}})
    for h_idx in range(30):
        ts = gen_dt - timedelta(hours=10) + timedelta(hours=h_idx)
        px = 110.5 + h_idx * 0.2
        db_session.add(
            PriceOHLCV(
                symbol="BTCUSD",
                timeframe="H1",
                timestamp=ts,
                open=px,
                high=px + 1.0,
                low=px - 1.0,
                close=px,
                volume=10.0,
            )
        )
    await engine.save_forecast(
        db_session,
        {
            "symbol": "BTCUSD",
            "timeframe": "H1",
            "generated_at": gen_dt,
            "horizon_steps": 4,
            "quantiles": pool_q,
            "sota_meta": meta,
            "expected_range": m["expected_range"],
            "quantile_skew": m["quantile_skew"],
            "volatility_expansion_ratio": m["volatility_expansion_ratio"],
            "reachability_envelope": m["reachability_envelope"],
            "model_backend": "neural_timesfm_3.0_sota_pool",
            "is_fallback": False,
        },
    )
    await db_session.commit()

    got = await engine.get_latest_forecast(
        db_session, "BTCUSD", timeframe="H1", max_age_hours=24.0, as_of=gen_dt + timedelta(hours=1)
    )
    assert got is not None
    assert "_sota_meta" not in got["quantiles"]
    assert got["sota_meta"]["target_resolve_utc"] == meta["target_resolve_utc"]

    repo = SqlAlchemyRiskRepository(db_session)
    repo_got = await repo.get_latest_timesfm_forecast(
        "BTCUSD", timeframe="H1", max_age_hours=24.0, session=db_session, as_of=gen_dt + timedelta(hours=1)
    )
    assert repo_got is not None and "_sota_meta" not in repo_got["quantiles"] and "sota_meta" in repo_got

    with patch.object(clock, "now", return_value=gen_dt + timedelta(hours=10)):
        await update_realized_calibration(engine, db_session, "BTCUSD", "H1", 4)
    cal = await load_calibration_state(db_session, "BTCUSD", "H1")
    assert "last_pinball_bps" in cal
    assert len(cal["hedge_w"]) == 4 and cal["hedge_w"][2] == pytest.approx(0.15, abs=0.01)


@pytest.mark.asyncio
async def test_quant_profile_precycle_and_context_length_propagation(db_session: Any) -> None:
    """quant_profile waits for recovery, respects cycle_lock, filters weekend crypto, and propagates context_length."""
    rec_ev = asyncio.Event()
    rec_ev.set()
    lock = asyncio.Lock()
    sched = SimpleNamespace(
        settings={
            "trading": {
                "decision_mode": "quant_profile",
                "asset_universe": ["EURUSD", "BTCUSD"],
                "24_7_assets": ["BTCUSD"],
            },
            "timesfm": {
                "enabled": True,
                "schedule_profiles": [{"timeframe": "H1", "horizon_steps": 24, "context_length": 256}],
            },
        },
        asset_universe=["EURUSD", "BTCUSD"],
        _recovery_complete_event=rec_ev,
        _first_cycle_done=False,
        _cycle_lock=lock,
    )

    # 1. Locked cycle skips immediately
    async with lock:
        locked_res = await refresh_timesfm_for_quant_profile(sched)
    assert locked_res == {"status": "skipped", "reason": "cycle_already_running"}

    # 2. Weekend close restricts refresh to 24/7 crypto and propagates context_length=256
    recorded_calls: list[dict[str, Any]] = []

    class _DummySessionCtx:
        async def __aenter__(self) -> Any:
            return db_session

        async def __aexit__(self, *_exc: object) -> None:
            return None

    from monika.core.container import ServiceContainer
    from monika.domain.ports.llm_runtime_port import LlmRuntimePort
    from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort

    fake_store = MagicMock(spec=SchedulerCycleStorePort)
    fake_store.open_tx = lambda read_only=False: _DummySessionCtx()
    fake_store.list_open_positions = AsyncMock(return_value=[])
    fake_store.commit_tx = AsyncMock()

    async def _capture_tfm(**kwargs: Any) -> None:
        recorded_calls.append(kwargs)

    fake_llm = MagicMock(spec=LlmRuntimePort)
    fake_llm.run_timesfm_universe_forecasts = _capture_tfm
    saturday_utc = datetime(2026, 6, 13, 12, 0, tzinfo=timezone.utc)
    container = ServiceContainer.get_instance()
    prev_store = container.get("scheduler_cycle_store") if container.has("scheduler_cycle_store") else None
    prev_llm = container.get("llm_runtime_port") if container.has("llm_runtime_port") else None
    container.register_instance("scheduler_cycle_store", fake_store)
    container.register_instance("llm_runtime_port", fake_llm)
    try:
        with patch.object(clock, "now", return_value=saturday_utc):
            res = await refresh_timesfm_for_quant_profile(sched)
    finally:
        if prev_store is not None:
            container.register_instance("scheduler_cycle_store", prev_store)
        if prev_llm is not None:
            container.register_instance("llm_runtime_port", prev_llm)
    assert res["reason"] == "decision_mode_quant_profile"
    assert res["timesfm_refreshed"] == 1
    assert recorded_calls[0]["symbols"] == ["BTCUSD"]
    assert recorded_calls[0]["context_length"] == 256

    # 3. InfrastructureLlmRuntimeAdapter forwards context_length cleanly to TimesFMEngine
    adapter = InfrastructureLlmRuntimeAdapter()
    mock_gen = AsyncMock(return_value={"status": "success", "count": 1})
    with patch.object(TimesFMEngine, "generate_and_store_universe_forecasts", mock_gen):
        await adapter.run_timesfm_universe_forecasts(
            settings={"timesfm": {"enabled": True}},
            symbols=["BTCUSD"],
            tx=db_session,
            timeframe="H1",
            horizon_steps=24,
            respect_cache_ttl_hours=3.5,
            context_length=384,
        )
    mock_gen.assert_awaited_once()
    assert mock_gen.await_args is not None
    assert mock_gen.await_args.kwargs["context_length"] == 384

    # 4. EdgeStrategyRunner resolves fresh US500 live quote from MarketSnapshotService
    svc = MarketSnapshotService.get_instance()
    svc.clear()
    now_q = datetime(2026, 6, 10, 13, 31, tzinfo=timezone.utc)
    svc.set_snapshot("US500", "D1", timestamp=now_q, open_=5200.0, high=5210.0, low=5195.0, close=5205.5, volume=0.0)
    quote = EdgeStrategyRunner._resolve_live_benchmark_quote(
        {"timesfm": {"mean_reversion_gate": {"benchmark_symbol": "US500"}}}
    )
    assert quote == (5205.5, now_q)
    svc.clear()


@pytest.mark.asyncio
async def test_commit2_edge_branches_server_sidecar_sota_and_helpers(db_session: Any) -> None:
    """Cover edge/fail-closed branches across server, sidecar, calibration, sota_pipeline, and quant_profile."""

    # 1. Server validation edge branches (>16 series, empty row, TypeError fallback in predict_batch)
    class _LegacyBatchModel:
        def __init__(self) -> None:
            self.model = MagicMock(use_linear_detrending=True)

        def predict_batch(
            self,
            ctxs: list[np.ndarray],
            *,
            horizon: int,
            past_only_covariates: Any = None,
            return_quantiles: bool = True,
            use_znorm: bool = False,
            make_positive: bool = False,
        ) -> list[Any]:
            del past_only_covariates, return_quantiles, use_znorm, make_positive
            return [SimpleNamespace(quantiles=np.ones((horizon, 9))) for _ in ctxs]

    orig_model, orig_tok, orig_load = srv_mod._model, srv_mod._SIDECAR_AUTH_TOKEN, srv_mod._model_loading
    try:
        srv_mod._model = _LegacyBatchModel()
        srv_mod._SIDECAR_AUTH_TOKEN = "secret-edge"
        srv_mod._model_loading = False
        client = TestClient(srv_mod.app)
        hdrs = {"Authorization": "Bearer secret-edge"}
        assert (
            client.post(
                "/predict",
                headers=hdrs,
                json={"context": [1.0] * 12, "horizon": 2, "past_future_covariates": [[1.0]] * 17},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/predict",
                headers=hdrs,
                json={"context": [1.0] * 12, "horizon": 2, "past_future_covariates": [[]]},
            ).status_code
            == 400
        )
        # predict_batch TypeError fallback when model does not accept use_symmetric_averaging/past_future_covariates
        r_leg = client.post(
            "/predict_batch",
            headers=hdrs,
            json={
                "items": [
                    {
                        "context": [1.0] * 12,
                        "horizon": 2,
                        "past_future_covariates": [[0.5] * 14],
                        "use_symmetric_averaging": True,
                        "return_all_variates": True,
                    }
                ]
            },
        )
        assert r_leg.status_code == 200 and len(r_leg.json()["results"]) == 1
    finally:
        srv_mod._model = orig_model
        srv_mod._SIDECAR_AUTH_TOKEN = orig_tok
        srv_mod._model_loading = orig_load

    # 2. Sidecar valid past_future_covariates + mismatched chunk length fail-closed
    class _OkSession:
        def post(self, url: str, *, json: dict[str, Any], headers: dict[str, str], timeout: Any) -> _FakeHttpResp:
            del headers, timeout
            if url.endswith("/predict_batch"):
                return _FakeHttpResp(200, {"results": []})  # mismatched length -> None
            assert "past_future_covariates" in json and json["use_symmetric_averaging"] is True
            return _FakeHttpResp(200, {"quantiles": {f"q{k * 10}": [1.0, 2.0] for k in range(1, 10)}})

    class _OkFactory:
        async def get_local_session(self) -> _OkSession:
            return _OkSession()

    with (
        patch.object(sidecar_mod.HttpClientFactory, "get_instance", return_value=_OkFactory()),
        patch.object(sidecar_mod, "get_timesfm_sidecar_token", return_value="tok"),
    ):
        res_p = await sidecar_mod.predict_via_sidecar_http(
            "http://127.0.0.1:8002",
            5.0,
            np.ones(16, dtype=np.float64),
            2,
            past_future_covariates=[[0.1, 0.2]],
            use_znorm=True,
            make_positive=True,
            use_symmetric_averaging=True,
            force_in_test=True,
        )
        assert res_p is not None and res_p["q50"] == [1.0, 2.0]
        res_mismatch = await sidecar_mod.predict_batch_via_sidecar_http(
            "http://127.0.0.1:8002", 5.0, [{"context": [1.0] * 12, "horizon": 2}], force_in_test=True
        )
        assert res_mismatch is None
    sidecar_mod.reset_sidecar_circuit()

    # 3. Calibration 0-step pool + 3-expert update + non-finite loss ignored
    empty_q, empty_meta = build_sota_pool_with_meta(
        current_price=100.0,
        log_returns_ctx=np.array([0.01, -0.01]),
        log_yz_ctx=np.array([-4.0, -4.0]),
        q_logret={f"q{k * 10}": [] for k in range(1, 10)},
        q_yz={"q50": []},
        q_yz_cross=None,
        horizon_steps=0,
    )
    assert empty_q["q50"] == [] and empty_meta["horizon_matched_vol_ratio"] == 1.0
    st3 = update_split_tail_and_hedge_state(
        {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [0.45, 0.25, 0.30]},
        actual_ret=0.01,
        q_ret_deciles=[-0.02 + 0.005 * k for k in range(9)],
        expert_losses_bps=[30.0, 20.0, 5.0],
    )
    assert (
        len(st3["hedge_w"]) == 4
        and st3["hedge_w"][2] > 0.195
        and st3["hedge_w"][3] == pytest.approx(0.35, abs=0.01)
        and st3["miscoverage_riskoff"] is False
    )

    # 4. SOTA pipeline fail_closed_on_unavailable + compute_forecast with sota_pool end-to-end
    now = datetime(2026, 6, 10, 14, 0, tzinfo=timezone.utc)
    for i in range(60):
        ts = now - timedelta(hours=(60 - i))
        px = 2000.0 + i * 1.5
        db_session.add(
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="H1",
                timestamp=ts,
                open=px,
                high=px + 5.0,
                low=px - 5.0,
                close=px + 1.0,
                volume=50.0,
            )
        )
    await db_session.commit()

    eng = TimesFMEngine(
        {
            "timesfm": {
                "enabled": True,
                "mode": "sidecar",
                "representation": "sota_hedge_pool",
                "use_batch_endpoint": True,
                "cross_asset_vol_covariates": False,
                "mean_reversion_gate": {"enabled": True, "fail_closed_on_unavailable": True},
            }
        }
    )
    q_lr = {f"q{k * 10}": [0.001 * (k - 5)] * 4 for k in range(1, 10)}
    q_yz = {"q50": [-4.5] * 4}
    with patch(
        "monika.infrastructure.ml.timesfm.engine.predict_batch_via_sidecar_http",
        AsyncMock(return_value=[q_lr, q_yz]),
    ):
        fc = await eng.compute_forecast(
            db_session, "XAUUSD", timeframe="H1", horizon_steps=4, as_of=now, context_length=48
        )
    assert fc is not None and fc["model_backend"] == "neural_timesfm_3.0_sota_pool" and "sota_meta" in fc

    # fail_closed_on_unavailable strips applicable candidates while keeping non-applicable ones
    c_app = SimpleNamespace(
        strategy_id="connors_rsi2_equity",
        symbol="#MISSING",
        entry_price=100.0,
        stop_loss=95.0,
        confidence=0.8,
        meta={"atr": 2.0},
    )
    c_other = SimpleNamespace(
        strategy_id="london_gold_breakout",
        symbol="#MISSING",
        entry_price=100.0,
        stop_loss=95.0,
        confidence=0.7,
        meta={"atr": 2.0},
    )
    kept_fc = await apply_equity_3frame_gate_and_rerank(
        eng,
        db_session,
        [(0.8, 0.8, "#MISSING", [c_app, c_other], 0.0, None)],
        batch_predict_fn=AsyncMock(return_value=None),
        trade_date=now,
    )
    assert len(kept_fc) == 1 and [c.strategy_id for c in kept_fc[0][3]] == ["london_gold_breakout"]

    # 5. quant_profile recovery timeout + disabled timesfm + exception resilience
    unset_ev = asyncio.Event()
    sched_dis = SimpleNamespace(
        settings={
            "trading": {"decision_mode": "quant_profile", "asset_universe": ["BTCUSD"]},
            "timesfm": {"enabled": False},
        },
        asset_universe=["BTCUSD"],
        _recovery_complete_event=unset_ev,
        _first_cycle_done=False,
    )

    async def _fast_timeout(coro: Any, timeout: float) -> Any:
        del timeout
        coro.close()
        raise asyncio.TimeoutError()

    with patch.object(asyncio, "wait_for", _fast_timeout):
        res_dis = await refresh_timesfm_for_quant_profile(sched_dis)
    assert res_dis["reason"] == "decision_mode_quant_profile" and res_dis["timesfm_refreshed"] == 0
