"""Wave 14D tests closing exact residual gaps in timesfm/sota_pipeline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.ml.timesfm import calibration as cal_mod
from monika.infrastructure.ml.timesfm import sota_pipeline as sp_mod


class _FakeSess(AsyncSession):
    def __init__(self, execute_results: list[list[object]]) -> None:
        self._res = list(execute_results)

    async def execute(self, *_a: object, **_k: object) -> object:
        rows = self._res.pop(0) if self._res else []

        class _Scalars:
            def all(self) -> list[object]:
                return rows

        class _Result:
            def scalars(self) -> _Scalars:
                return _Scalars()

            def all(self) -> list[object]:
                return rows

        return _Result()


def _make_ohlcv_df(n: int = 80) -> pd.DataFrame:
    idx = pd.date_range("2026-07-01", periods=n, freq="h", tz="UTC")
    closes = np.linspace(100.0, 110.0, n)
    return pd.DataFrame(
        {
            "open": closes - 0.1,
            "high": closes + 0.3,
            "low": closes - 0.3,
            "close": closes,
            "volume": np.full(n, 100.0),
        },
        index=idx,
    )


@pytest.mark.asyncio
async def test_sota_pool_cross_asset_empty_and_nonfinite(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 156->171 (cross_yz empty) and 160->171 (cov_payload invalid/non-finite)
    df = _make_ohlcv_df(80)
    q_dummy = {f"q{q}": [105.0] * 4 for q in (10, 20, 30, 40, 50, 60, 70, 80, 90)}
    engine = SimpleNamespace(
        context_length=64,
        cross_asset_vol_covariates=True,
        sidecar_url="http://127.0.0.1:9",
        sidecar_timeout=1.0,
        conformal_cfg={"enabled": False},
    )

    async def _batch(_url: str, _to: float, items: list[dict[str, object]]) -> list[dict[str, list[float]]]:
        assert len(items) == 2  # No cross item appended when empty or non-finite!
        return [q_dummy, q_dummy]

    monkeypatch.setattr(sp_mod, "fetch_cross_asset_yz_covariates", AsyncMock(return_value={}))
    out_empty = await sp_mod.compute_sota_pool_via_sidecar(
        engine, _FakeSess([]), "EURUSD", df, "H1", 4, batch_predict_fn=_batch
    )
    assert out_empty is not None

    bad_series = pd.Series([float("nan")] * 64)
    monkeypatch.setattr(sp_mod, "fetch_cross_asset_yz_covariates", AsyncMock(return_value={"USDJPY": bad_series}))
    out_bad = await sp_mod.compute_sota_pool_via_sidecar(
        engine, _FakeSess([]), "EURUSD", df, "H1", 4, batch_predict_fn=_batch
    )
    assert out_bad is not None


@pytest.mark.asyncio
async def test_update_realized_calibration_nat_tz_and_bad_close(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 278 (generated_at=None -> NaT), 279->281 (tz-aware generated_at), 294 (cur_c<=0 or non-finite)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(sp_mod.clock, "now", lambda: now)
    monkeypatch.setattr(sp_mod, "load_calibration_state", AsyncMock(return_value={}))
    save_cal = AsyncMock()
    monkeypatch.setattr(sp_mod, "save_calibration_state", save_cal)

    q_payload = {f"0.{i}": [1.1] for i in range(1, 10)}
    fc_nat = SimpleNamespace(id=1, generated_at=None, horizon_steps=2, quantiles_json=json.dumps(q_payload))
    fc_tz = SimpleNamespace(
        id=2,
        generated_at=now - timedelta(hours=6),
        horizon_steps=2,
        quantiles_json=json.dumps(q_payload),
    )
    bars = list(reversed([(now - timedelta(hours=10 - i), 0.0 if i == 4 else 1.1 + i * 0.001) for i in range(10)]))
    sess = _FakeSess([[fc_tz, fc_nat], bars])
    engine = SimpleNamespace(conformal_cfg={"enabled": True})
    await sp_mod.update_realized_calibration(engine, sess, "EURUSD", "H1", 2)
    assert save_cal.await_count == 0


def test_is_benchmark_series_fresh_nat_index() -> None:
    # Covers 401 (last_ts is NaT -> False)
    idx = pd.Index([f"2026-07-{i:02d}" for i in range(1, 31)] + [f"2026-08-{i:02d}" for i in range(1, 11)] + ["NaT"])
    ser = pd.Series(np.linspace(5000.0, 5100.0, len(idx)), index=idx)
    assert sp_mod._is_benchmark_series_fresh(ser, datetime(2026, 8, 12, tzinfo=timezone.utc)) is False


@pytest.mark.asyncio
async def test_apply_equity_3frame_gate_and_rerank_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 699->701 (sid not in applicable), 705->708 (c_meta not dict), 711->678 (all rejected), 717->716 (empty scores)
    fake_tracker = SimpleNamespace(prior_scores=lambda _d: (), record_batch=lambda *_a: None, save=AsyncMock())
    monkeypatch.setattr(cal_mod.CausalExpandingScoreTracker, "load", AsyncMock(return_value=fake_tracker))

    c_rej = SimpleNamespace(
        strategy_id="connors_rsi2_equity", confidence=0.5, entry_price=100.0, stop_loss=95.0, meta=None
    )
    c_other = SimpleNamespace(
        strategy_id="index_ibs_pullback", confidence=0.7, entry_price=100.0, stop_loss=95.0, meta=None
    )

    # 1) All rejected (711->678) + non-dict c_meta + defensive sid not in applicable (699->701)
    monkeypatch.setattr(
        sp_mod,
        "evaluate_equity_candidates_3frame_batch",
        AsyncMock(
            return_value={
                ("#AAPL", "connors_rsi2_equity"): {"clean_sota_score": -1.0},
                ("#MSFT", "index_ibs_pullback"): {"clean_sota_score": 1.0},
            }
        ),
    )
    decisions = iter([(False, 0.0, "blocked"), (True, 1.0, "ok")])
    monkeypatch.setattr(sp_mod, "evaluate_causal_wf_decision", lambda **_k: next(decisions))

    pending = [
        (0.5, 0.5, "#AAPL", [c_rej], 1.0, "range"),
        (0.6, 0.7, "#MSFT", [c_other], 1.0, "range"),
    ]
    engine = SimpleNamespace(
        enabled=True,
        settings={
            "timesfm": {
                "mean_reversion_gate": {
                    "enabled": True,
                    "applicable_strategies": ["connors_rsi2_equity"],
                },
                "sizing": {"defensive_only_strategies": ["index_ibs_pullback"]},
            }
        },
    )
    trade_dt = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    kept = await sp_mod.apply_equity_3frame_gate_and_rerank(
        engine,
        object(),
        pending,
        batch_predict_fn=AsyncMock(),
        trade_date=trade_dt,
    )
    assert len(kept) == 1 and kept[0][2] == "#MSFT"

    # 2) Active strategy in applicable but absent from frame_map -> scores empty (717->716)
    monkeypatch.setattr(
        sp_mod,
        "evaluate_equity_candidates_3frame_batch",
        AsyncMock(return_value={("#MSFT", "index_ibs_pullback"): {"clean_sota_score": 1.0}}),
    )
    monkeypatch.setattr(sp_mod, "evaluate_causal_wf_decision", lambda **_k: (True, 1.0, "ok"))
    c_miss = SimpleNamespace(
        strategy_id="connors_rsi2_equity", confidence=0.5, entry_price=100.0, stop_loss=95.0, meta={}
    )
    kept2 = await sp_mod.apply_equity_3frame_gate_and_rerank(
        engine,
        object(),
        [
            (0.5, 0.5, "#NVDA", [c_miss], 1.0, "range"),
            (0.6, 0.7, "#MSFT", [c_other], 1.0, "range"),
        ],
        batch_predict_fn=AsyncMock(),
        trade_date=trade_dt,
    )
    assert len(kept2) == 2
