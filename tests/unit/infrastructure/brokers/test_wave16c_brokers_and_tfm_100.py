"""Wave 16C tests closing exact residual gaps in mt5_gateway_server, simulated_broker_adapter, and timesfm/repository."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from monika.infrastructure.brokers import mt5_gateway_server as gw_mod
from monika.infrastructure.brokers import simulated_broker_adapter as sba_mod
from monika.infrastructure.ml.timesfm import repository as tfm_repo


def test_mt5_gateway_server_inflight_no_idem_exc_and_ambiguous_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers mt5_gateway_server.py: 379 (IN_FLIGHT -> 409), 405->410 (HTTPException without idem_key),
    # 421 (ambiguous result marks ambiguous)
    class _FakeBroker:
        def __init__(self) -> None:
            self.mode = "ok"

        async def submit_order(self, _req: object, **_k: object) -> dict[str, object]:
            if self.mode == "http_err":
                raise HTTPException(status_code=400, detail="bad order")
            return {"success": False, "ambiguous": True, "error": "uncertain"}

    broker = _FakeBroker()
    token = "t" * 32
    app: FastAPI = gw_mod.create_gateway_app(broker=broker, auth_token=token)
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    body = {
        "symbol": "EURUSD",
        "direction": "buy",
        "volume": 0.1,
        "order_type": "MARKET",
        "entry_price": 1.1,
        "stop_loss": 1.09,
        "take_profit": 1.12,
    }

    # Case 1: no idem_key + HTTPException -> hits 405->410
    broker.mode = "http_err"
    r1 = client.post("/orders", json=body, headers=headers)
    assert r1.status_code == 400

    # Case 2: with idem_key + ambiguous result -> hits 421
    broker.mode = "amb"
    r2 = client.post("/orders", json=body, headers={**headers, "X-Idempotency-Key": "k-amb-1"})
    assert r2.status_code == 200 and r2.json().get("ambiguous") is True

    # Case 3: IN_FLIGHT -> 409 (379)
    monkeypatch.setattr(
        gw_mod.GatewayIdempotencyCache,
        "begin",
        AsyncMock(return_value=("IN_FLIGHT", None)),
    )
    r3 = client.post("/orders", json=body, headers={**headers, "X-Idempotency-Key": "k-inf-1"})
    assert r3.status_code == 409


@pytest.mark.asyncio
async def test_simulated_broker_adapter_modify_none_fields_and_close_disappeared() -> None:
    # Covers simulated_broker_adapter.py: 451->456 (price None), 456->462 (sl None),
    # 462->468 (tp None), 611 (ticket vanishes during tick fetch)
    ad = sba_mod.SimulatedBrokerAdapter(initial_balance=10000.0)
    pending = SimpleNamespace(
        client_order_id="cid-1",
        mt5_ticket=5001,
        price=1.1000,
        sl=1.0900,
        tp=1.1200,
    )
    ad.pending_orders["cid-1"] = pending
    res_mod = await ad.modify_pending_order(5001, price=None, sl=None, tp=None)
    assert res_mod["success"] is True

    ad.positions[9001] = {"symbol": "EURUSD", "volume": 0.1, "type": "buy", "open_price": 1.1}

    async def _disappearing_tick(_sym: str) -> dict[str, float]:
        ad.positions.pop(9001, None)
        return {"bid": 1.101, "ask": 1.102}

    ad.get_tick = _disappearing_tick
    res_close = await ad.close_position(9001)
    assert res_close["success"] is False and "not found" in res_close["error"].lower()


@pytest.mark.asyncio
async def test_timesfm_repository_cov_nan_cross_yz_nan_and_non_dict_quantiles() -> None:
    # Covers timesfm/repository.py: 128->130 (aligned covariate has NaN), 134->113 (aligned_m has NaN),
    # 181->161 (cross_yz aligned has NaN), 290 (non-dict quantiles_json list)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    idx_target = [now - timedelta(hours=35 - i) for i in range(32)]
    idx_shifted = [now + timedelta(hours=10 + i) for i in range(32)]

    target_objs = [
        SimpleNamespace(timestamp=ts, open=1.1, high=1.2, low=1.0, close=1.1, volume=10.0)
        for ts in reversed(idx_target)
    ]

    class _CovSess:
        def __init__(self) -> None:
            self._n = 0

        async def execute(self, *_a: object, **_k: object) -> object:
            self._n += 1
            if self._n == 1:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: target_objs))
            if self._n == 2:
                return SimpleNamespace(all=lambda: [(ts, 100.0) for ts in reversed(idx_shifted)])
            # macro table rows shifted after target -> aligned_m has NaN
            return SimpleNamespace(all=lambda: [(ts, 100.0) for ts in reversed(idx_shifted)])

    tdf, covs = await tfm_repo.fetch_multivariate_series(
        _CovSess(),
        "EURUSD",
        ["DXY"],
        "H1",
        limit=32,
        as_of=now,
    )
    assert len(tdf) == 32 and covs == {}

    class _YzSess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return SimpleNamespace(all=lambda: [(ts, 1.1, 1.2, 1.0, 1.1) for ts in reversed(idx_shifted)])

    yz_out = await tfm_repo.fetch_cross_asset_yz_covariates(
        _YzSess(),
        "EURUSD",
        pd.Index(idx_target),
        "H1",
        32,
        as_of=now,
    )
    assert yz_out == {}

    rec = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        timeframe="H1",
        generated_at=now,
        horizon_steps=24,
        quantiles_json="[[1.0, 1.1]]",
        expected_range=0.01,
        quantile_skew=0.0,
        volatility_expansion_ratio=1.0,
        reachability_envelope="[]",
        context_length=64,
        model_version="v1",
    )

    class _LatestSess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return SimpleNamespace(scalar_one_or_none=lambda: rec)

    latest = await tfm_repo.fetch_latest_neural_forecast(_LatestSess(), "EURUSD", timeframe="H1", as_of=now)
    assert latest is not None and latest["quantiles"] == [[1.0, 1.1]]
