"""Wave 17F tests closing residual tot=2 gaps in equity gap fade, process checkpoints, sentiment commodities, statistical tests, and persistent session kernel."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from monika.application.analysis.strategies import equity_gap_fade_bear_short as egf_mod
from monika.application.analysis.tools import _process_checkpoints as pc_mod
from monika.application.analysis.tools.handlers.macro import sentiment_commodities as sc_mod
from monika.application.analysis.tools.kernel import persistent_session_kernel as psk_mod
from monika.application.backtest import statistical_tests as st_mod
from monika.core.native import rust_bridge


@pytest.mark.asyncio
async def test_equity_gap_fade_enabled_true_and_live_spread_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers equity_gap_fade_bear_short.py: 51->55 (enabled=True), 155->170 (live spread within limit)
    cfg = {"trading": {"edge_strategy": {"strategies": {"equity_gap_fade_bear_short": {"enabled": True}}}}}
    strat = egf_mod.EquityGapFadeBearShortStrategy(cfg)
    assert strat.is_enabled("AAPL.US") is True

    # 2026-08-03 13:32 UTC = 09:32 ET (Monday cash open window)
    as_of_live = datetime(2026, 8, 3, 13, 32, tzinfo=timezone.utc)
    base_dt = as_of_live - timedelta(days=320)
    bars: list[egf_mod.CandleDict] = []
    d_cur = base_dt
    while len(bars) < 205:
        if d_cur.weekday() < 5:
            c = 150.0 - len(bars) * 0.25
            bars.append(
                egf_mod.CandleDict(
                    timestamp=d_cur,
                    open=c + 0.5,
                    high=c + 3.0,
                    low=c - 3.0,
                    close=c,
                    volume=1000.0,
                )
            )
        d_cur += timedelta(days=1)

    spx_bars = [
        egf_mod.CandleDict(
            timestamp=datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc) + timedelta(days=i),
            open=5000.0,
            high=5025.0,
            low=4975.0,
            close=5000.0,
            volume=1000.0,
        )
        for i in range(30)
    ]

    async def _candles_for(_sess: object, sym: str, *_a: object, **_k: object) -> list[egf_mod.CandleDict]:
        return spx_bars if sym == "US500" else bars

    monkeypatch.setattr(strat, "get_historical_candles", _candles_for)
    monkeypatch.setattr(
        egf_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(
            get_vix_series=AsyncMock(
                return_value=[{"date": "2026-06-08", "close": 22.0}, {"date": "2026-06-05", "close": 22.0}]
            )
        ),
    )
    monkeypatch.setattr(egf_mod, "is_nyse_holiday", lambda _d: False)
    monkeypatch.setattr(egf_mod.clock, "now", lambda: as_of_live)
    prev_close = float(bars[-1].close)
    monkeypatch.setattr(
        egf_mod,
        "_resolve_live_open_quote",
        lambda sym, *_a, **_k: (5000.0, 0.5, True) if sym == "US500" else (prev_close + 7.0, 0.05, True),
    )
    sig = await strat.evaluate(SimpleNamespace(), "AAPL.US", settings=cfg, as_of=None)
    assert sig.strategy_id == "equity_gap_fade_bear_short"
    assert sig.direction == "sell" and sig.valid is True


def test_process_checkpoints_default_psutil_and_existing_exit_code(tmp_path: Path) -> None:
    # Covers _process_checkpoints.py: 56->60 (pid_exists=None uses psutil), 70->72 (exit_code already set)
    @dataclass
    class _Entry:
        pid: int
        is_running: bool
        exit_code: int | None
        start_time: float

    cp = tmp_path / "proc.json"
    cp.write_text(
        json.dumps({"s1": {"pid": 9999999, "is_running": True, "exit_code": 7, "start_time": 9999999999.0}}),
        encoding="utf-8",
    )
    loaded = pc_mod.load_process_checkpoints(str(cp), _Entry, {"pid", "is_running", "exit_code", "start_time"})
    assert "s1" in loaded and loaded["s1"].is_running is False and loaded["s1"].exit_code == 7


@pytest.mark.asyncio
async def test_sentiment_commodities_vix_non_date_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers sentiment_commodities.py: 273 (vix_date is neither datetime nor date -> fallback to now)
    from monika.core import container as container_mod

    fake_row = SimpleNamespace(date="invalid-date-str", close=15.0, open=15.0, high=16.0, low=14.0)
    fake_store = SimpleNamespace(list_vix_data=AsyncMock(return_value=[fake_row]))
    monkeypatch.setattr(
        container_mod,
        "resolve_port",
        lambda name, _tp: fake_store if name == "tool_market_store" else None,
    )
    res = await sc_mod.handle_get_vix({"days_back": 5}, session=SimpleNamespace())
    assert res["sentiment"] == "complacency_risk_on"


def test_statistical_tests_ljung_box_nan_pvalue_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers statistical_tests.py: 713 (statsmodels fallback returning NaN lb_pvalue)
    import statsmodels.stats.diagnostic as sm_diag

    monkeypatch.setattr(st_mod, "ljung_box_f64", lambda *_a, **_k: None, raising=False)
    monkeypatch.setattr(rust_bridge, "ljung_box_f64", lambda *_a, **_k: None, raising=False)
    monkeypatch.setattr(
        sm_diag,
        "acorr_ljungbox",
        lambda *_a, **_k: pd.DataFrame({"lb_stat": [1.0], "lb_pvalue": [float("nan")]}, index=[1]),
    )
    rng = np.random.default_rng(3)
    actual = rng.normal(100.0, 1.0, size=60)
    pred = actual + rng.normal(0.0, 0.2, size=60)
    res_nan = st_mod.TimesFMResidualValidator.validate_residuals(actual, pred)
    assert res_nan.status == "ERROR"

    # Finite p-value hits line 713 (lb_pvals[lag_idx] = round(pval, 5))
    monkeypatch.setattr(
        sm_diag,
        "acorr_ljungbox",
        lambda *_a, **_k: pd.DataFrame({"lb_stat": [1.0], "lb_pvalue": [0.42]}, index=[1]),
    )
    res_ok = st_mod.TimesFMResidualValidator.validate_residuals(actual, pred)
    assert res_ok.status == "SUCCESS"


def test_persistent_session_kernel_win32_no_windll_and_dup_fail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers persistent_session_kernel.py: 307->344 (windll is None), 333->344 (DuplicateHandle returns False)
    fake_proc = SimpleNamespace(pid=1234, poll=lambda: None, stdin=None, stdout=None, stderr=None)
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: fake_proc)
    monkeypatch.setattr(sys, "platform", "win32")

    orig_windll = getattr(ctypes, "windll", None)
    monkeypatch.setattr(ctypes, "windll", None, raising=False)
    k1 = psk_mod.PersistentSessionKernel(session_id="w17_k1", working_dir=str(tmp_path))
    k1._ensure_started()
    assert k1.proc is fake_proc

    fake_k32 = SimpleNamespace(
        GetCurrentProcess=lambda: 1,
        DuplicateHandle=lambda *_a, **_k: 0,
    )
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=fake_k32), raising=False)
    k2 = psk_mod.PersistentSessionKernel(session_id="w17_k2", working_dir=str(tmp_path))
    k2._ensure_started()
    assert k2.proc is fake_proc
    monkeypatch.setattr(ctypes, "windll", orig_windll, raising=False)
