"""Wave 18A tests closing exact tot=1 statement gaps in chat get_session, order_executor lock proxy, broker_gateway_adapter, and sqlite_concurrency."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.chat import action_execution as ae_mod
from monika.application.agent.chat import streaming as st_mod
from monika.application.execution.service import order_executor as oe_mod
from monika.core import container as container_mod
from monika.infrastructure.adapters import broker_gateway_adapter as bga_mod
from monika.infrastructure.database import _sqlite_concurrency as sc_mod


@pytest.mark.asyncio
async def test_wave18a_chat_get_session_and_order_executor_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers action_execution.py:21, streaming.py:46, order_executor.py:135
    sentinel = SimpleNamespace(tag="tx")
    fake_store = SimpleNamespace(open_tx=lambda: sentinel)
    monkeypatch.setattr(
        container_mod,
        "resolve_port",
        lambda name, _tp: fake_store if name == "agent_chat_store" else None,
    )
    assert ae_mod.get_session() is sentinel
    assert st_mod.get_session() is sentinel

    proxy = oe_mod._LoopBoundLockProxy()
    assert isinstance(proxy._get_lock(), asyncio.Lock)


@pytest.mark.asyncio
async def test_wave18a_broker_gateway_mark_ambiguous_and_sqlite_immediate() -> None:
    # Covers broker_gateway_adapter.py:149, _sqlite_concurrency.py:161
    guard = SimpleNamespace(mark_ambiguous=AsyncMock())
    cls_names = [n for n in dir(bga_mod) if "Idempotency" in n and "Adapter" in n]
    assert cls_names
    adapter = getattr(bga_mod, cls_names[0])(guard)
    await adapter.mark_ambiguous("k1", "timeout", metadata={"a": 1})
    guard.mark_ambiguous.assert_awaited_once_with("k1", "timeout", metadata={"a": 1})

    sql_calls: list[str] = []
    fake_conn = SimpleNamespace(
        get_execution_options=lambda: {"immediate_write": True},
        exec_driver_sql=lambda q: sql_calls.append(q),
    )
    sc_mod._sqlite_begin_dispatch(fake_conn)
    assert sql_calls == ["BEGIN IMMEDIATE"]


def test_wave18a_paths_skewness_and_technical(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers core/paths.py:135->137, return_skewness.py:46->55, technical.py:386->390
    import numpy as np
    import pandas as pd
    import platform

    from monika.core import paths as paths_mod
    from monika.domain.indicators.alpha_zoo.factors.academic import return_skewness as rs_mod
    from monika.domain.indicators import technical as tech_mod

    monkeypatch.delenv("MT5_COMMON_FILES_PATH", raising=False)
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.delenv("APPDATA", raising=False)
    out_dir = paths_mod.get_default_mt5_common_dir()
    assert out_dir.name == "mt5_common"

    short_df = pd.DataFrame({"A": np.linspace(10.0, 12.0, 10), "B": np.linspace(20.0, 18.0, 10)})
    sk = rs_mod.compute({"close": short_df})
    assert len(sk) == 10

    from monika.core.native import rust_bridge

    monkeypatch.setattr(rust_bridge, "compute_canonical_bundle_f64", lambda *_a, **_k: None)
    idx = pd.date_range("2026-08-01", periods=60, freq="h", tz="UTC")
    closes = np.linspace(100.0, 110.0, 60)
    ohlc_zero_vol = pd.DataFrame(
        {"open": closes, "high": closes + 1.0, "low": closes - 1.0, "close": closes, "volume": [0.0] * 60},
        index=idx,
    )
    calc = tech_mod.TechnicalIndicatorCalculator()
    ind = calc._compute_all(ohlc_zero_vol, include_json=False)
    assert isinstance(ind, dict) and ind
    assert all(all(item.get("indicator_name") != "OBV" for item in items) for items in ind.values())
