"""Wave 19I tests closing garch_volatility, routes/agents ws cleanup, and sqlite_checkpointer vacuum error."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from monika.application.analysis.calculators import garch_volatility as gv_mod
from monika.infrastructure.graph.checkpointers import sqlite_checkpointer as sc_mod
from monika.interfaces.dashboard.routes import agents as agents_route_mod


def test_garch_volatility_unit_persistence_skips_halflife_and_uncond(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers garch_volatility.py: 220->224, 225->230 (persistence == 1.0 skips half_life and uncond_vol)
    n = 60
    rng = np.random.default_rng(7)
    prices = 100.0 + np.cumsum(rng.normal(0.0, 1.0, n))

    class _FakeRes:
        convergence_flag = 0
        params = pd.Series({"omega": 0.1, "alpha[1]": 0.2, "beta[1]": 0.8})
        conditional_volatility = pd.Series(np.linspace(0.5, 1.5, n - 1))
        aic = 1.0
        bic = 2.0
        loglikelihood = -1.0

        def forecast(self, horizon: int = 1):
            return SimpleNamespace(variance=pd.DataFrame({"h.1": [1.0]}))

    class _FakeModel:
        def fit(self, **_k):
            return _FakeRes()

    from monika.core.native import rust_bridge as rb_mod

    monkeypatch.setattr(rb_mod, "garch11_fit_f64", lambda *_a, **_k: None)
    monkeypatch.setattr(gv_mod, "ARCH_AVAILABLE", True)
    monkeypatch.setattr(gv_mod, "arch_model", lambda *_a, **_k: _FakeModel())
    res = gv_mod.GarchVolatilityEngine.estimate_garch11(prices)
    assert res.status == "SUCCESS" and res.persistence == 1.0


@pytest.mark.asyncio
async def test_agents_ws_accept_failure_releases_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers routes/agents.py: 232 (if not promoted: release_ws_reservation(websocket))
    from monika.interfaces.dashboard.routes.ws import common as ws_common

    released: list[object] = []
    monkeypatch.setattr(agents_route_mod, "resolve_client_locality", lambda *_a: ("127.0.0.1", True))
    monkeypatch.setattr(agents_route_mod, "is_origin_allowed", lambda *_a: True)
    monkeypatch.setattr(
        agents_route_mod,
        "resolve_ws_pre_accept_auth",
        AsyncMock(return_value=(False, "owner", None, True)),
    )
    monkeypatch.setattr(ws_common, "try_reserve_ws_slot", lambda *_a, **_k: True)
    monkeypatch.setattr(ws_common, "release_ws_reservation", lambda ws: released.append(ws))

    ws = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={},
        accept=AsyncMock(side_effect=RuntimeError("accept boom")),
    )
    with pytest.raises(RuntimeError, match="accept boom"):
        await agents_route_mod.websocket_agents_room(ws)
    assert released == [ws]


def test_sqlite_checkpointer_prune_vacuum_error_swallowed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers sqlite_checkpointer.py: 128-129 (WAL truncate/VACUUM OperationalError swallowed)
    db_file = tmp_path / "cp.db"
    cp = sc_mod.SqliteCheckpointSaver(db_path=str(db_file))
    with cp._factory() as sess:
        for i in range(12):
            sess.add(
                sc_mod.SessionWalBlob(
                    thread_id=f"t{i}",
                    record_kind="checkpoint",
                    checkpoint_id=f"c{i}",
                    data_type="bytes",
                    data_blob=b"x",
                    created_at=1.0,
                )
            )
        sess.commit()

    class _BadConn:
        def execution_options(self, **_k):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def exec_driver_sql(self, _sql: str):
            raise RuntimeError("vacuum locked")

    real_connect = cp._engine.connect
    calls = {"n": 0}

    def _connect_fail_vacuum():
        calls["n"] += 1
        if calls["n"] >= 2:
            return _BadConn()
        return real_connect()

    monkeypatch.setattr(cp._engine, "connect", _connect_fail_vacuum)
    deleted = cp.prune_disk_checkpoints(max_threads=1, retention_days=1)
    assert deleted >= 10
