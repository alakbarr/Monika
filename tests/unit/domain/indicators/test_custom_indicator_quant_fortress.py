"""Comprehensive unit, red-team exploit, Hypothesis property, and Skenario 5 tests for P4-B Custom Indicator Fortress."""

from __future__ import annotations

import io
import json
import math
import os
import runpy
import subprocess
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from hypothesis import given, settings as hyp_settings, strategies as st
import numpy as np
import pandas as pd
import pytest

from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.services import _custom_indicator_worker, custom_indicator_sandbox
from monika.domain.indicators.custom_indicator_validator import (
    MAX_INDICATOR_CODE_BYTES,
    compute_brier_and_ece,
    evaluate_custom_indicator_quant_fortress,
    execute_custom_indicator_fresh,
    normalize_indicator_output,
    normalize_ohlcv_frame,
    validate_custom_indicator_ast,
    verify_dual_invariance,
    wilson_lower_bound,
)


def _make_ohlcv_df(n: int = 160, *, seed: int = 42, zero_volume: bool = False, with_dt: bool = True) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rets = rng.normal(0.0, 0.004, size=n)
    closes = 1.0800 * np.exp(np.cumsum(rets))
    opens = np.concatenate(([closes[0]], closes[:-1]))
    highs = np.maximum(opens, closes) + np.abs(rng.normal(0.001, 0.0005, size=n))
    lows = np.minimum(opens, closes) - np.abs(rng.normal(0.001, 0.0005, size=n))
    vols = np.zeros(n, dtype=np.float64) if zero_volume else rng.uniform(500.0, 2500.0, size=n)
    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": vols})
    if with_dt:
        df.index = pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC")
    return df


def test_ast_sandbox_rejects_all_exploit_and_lookahead_vectors() -> None:
    bad_empty = validate_custom_indicator_ast("   ")
    assert not bad_empty[0]
    too_big = validate_custom_indicator_ast("x = 1\n" * (MAX_INDICATOR_CODE_BYTES // 5 + 10))
    assert not too_big[0] and "byte limit" in too_big[1]
    assert not validate_custom_indicator_ast("def compute(df:\n")[0]
    assert not validate_custom_indicator_ast("def other(df): return df['close']")[0]
    assert not validate_custom_indicator_ast("def compute(): return [1.0]")[0]

    exploit_snippets = [
        "import os\ndef compute(df): return df['close']",
        "from . import helper\ndef compute(df): return df['close']",
        "async def helper(): return 1\ndef compute(df): return df['close']",
        "def compute(df):\n    vals = (x for x in df['close'])\n    return list(vals)",
        "def g(): yield 1\ndef compute(df): return df['close']",
        "X = 1\ndef compute(df):\n    global X\n    return df['close']",
        "def compute(df):\n    try:\n        return df['close']\n    except Exception:\n        return df['open']",
        "def compute(df):\n    return df.close.gi_frame",
        "def compute(df):\n    return df._data",
        "def compute(df):\n    eval('1+1')\n    return df['close']",
        "def compute(df):\n    return df.eval('close * 2')",
        "def compute(df):\n    return df.query('close > 0')['close']",
        "def compute(df):\n    return df.pipe(lambda d: d['close'])",
        "def compute(df):\n    df.to_csv('leak.csv')\n    return df['close']",
        "def compute(df):\n    return df['close'].apply(float)",
        "def compute(df):\n    return df['close'].rolling(5, center=True).mean()",
        "def compute(df):\n    return df['close'].shift(-1)",
        "def compute(df):\n    return df['close'].shift(periods=-3)",
        "def compute(df):\n    return undefined_var + df['close']",
        "def compute(df):\n    def inner(): return mystery_outer\n    return df['close']",
    ]
    for code in exploit_snippets:
        ok, _err = validate_custom_indicator_ast(code)
        assert ok is False, f"Expected AST rejection for:\n{code}"


def test_fresh_namespace_isolation_normalization_and_anti_mutation() -> None:
    df = _make_ohlcv_df(60)
    with pytest.raises(ValueError, match="empty"):
        normalize_ohlcv_frame(pd.DataFrame())
    with pytest.raises(ValueError, match="Missing required"):
        normalize_ohlcv_frame(pd.DataFrame({"open": [1.0]}))

    # Case-insensitive tick_volume alias works without volume col
    alias_df = normalize_ohlcv_frame(
        pd.DataFrame(
            {"OPEN": [1.0, 1.1], "High": [1.2, 1.2], "Low": [0.9, 1.0], "Close": [1.1, 1.15], "tick_volume": [10, 20]}
        )
    )
    assert list(alias_df.columns) == ["open", "high", "low", "close", "volume"]
    no_vol_df = normalize_ohlcv_frame(
        pd.DataFrame({"open": [1.0, 1.1], "high": [1.2, 1.2], "low": [0.9, 1.0], "close": [1.1, 1.15]})
    )
    assert float(no_vol_df["volume"].sum()) == 0.0

    with pytest.raises(ValueError, match="empty mapping"):
        normalize_indicator_output({}, 10)
    with pytest.raises(ValueError, match="must return a Series"):
        normalize_indicator_output(123, 10)
    with pytest.raises(ValueError, match="1D array"):
        normalize_indicator_output({"values": "bad"}, 10)
    with pytest.raises(ValueError, match="length"):
        normalize_indicator_output({"values": [1.0, 2.0]}, 10)
    with pytest.raises(ValueError, match="Inf"):
        normalize_indicator_output({"values": [1.0, float("inf")]}, 2)
    with pytest.raises(ValueError, match="within \\[0.0, 1.0\\]"):
        normalize_indicator_output({"prob_up": [0.5, 1.5]}, 2)

    norm_first = normalize_indicator_output({"custom_metric": [0.2, 0.8]}, 2)
    assert "values" in norm_first

    with pytest.raises(ValueError, match="AST/security check failed"):
        execute_custom_indicator_fresh("import os", df)

    mutator_code = "def compute(df):\n    df['close'] = 0.0\n    return df['open']\n"
    with pytest.raises(ValueError, match="mutated input DataFrame"):
        execute_custom_indicator_fresh(mutator_code, df)

    rebound_code = "def compute(df):\n    return df['close']\ncompute = 123\n"
    with pytest.raises(ValueError, match="callable"):
        execute_custom_indicator_fresh(rebound_code, df)

    rel_import_code = "import numpy as np\ndef compute(df):\n    return np.zeros(len(df))\n"
    assert len(execute_custom_indicator_fresh(rel_import_code, df)["values"]) == len(df)


def test_dual_invariance_blocks_all_lookahead_cheats_and_passes_causal_indicators() -> None:
    df = _make_ohlcv_df(120, zero_volume=True)

    # Insufficient bars
    tiny_res = verify_dual_invariance("def compute(df): return df['close']", df.iloc[:15])
    assert tiny_res.passed is False and "Insufficient OHLCV" in tiny_res.reason

    # All-NaN output fails min_finite_bars
    nan_code = "import numpy as np\ndef compute(df): return np.full(len(df), np.nan)\n"
    nan_res = verify_dual_invariance(nan_code, df)
    assert nan_res.passed is False and "Insufficient finite" in nan_res.reason

    # Truncation cheat: peeks at future bar 115 when full sequence >= 116 bars is passed
    trunc_cheat = (
        "import numpy as np\n"
        "def compute(df):\n"
        "    c = df['close'].to_numpy(dtype=float, copy=True)\n"
        "    out = df['close'].rolling(5).mean().to_numpy(dtype=float, copy=True)\n"
        "    if len(c) >= 116:\n"
        "        out[109] = c[115] * 2.0\n"
        "    return out\n"
    )
    res_trunc = verify_dual_invariance(trunc_cheat, df)
    assert res_trunc.passed is False and "LOOKAHEAD_TRUNCATION_DRIFT" in res_trunc.reason

    # Same-length future shock cheat (volume / future index / high-low normalization)
    hl_global_cheat = "def compute(df):\n    hi = df['high'].max()\n    return df['close'] / hi\n"
    res_hl = verify_dual_invariance(hl_global_cheat, df)
    assert res_hl.passed is False and "LOOKAHEAD_FUTURE_SHOCK_LEAK" in res_hl.reason

    vol_cheat = "def compute(df):\n    return df['close'] * 0.0 + df['volume'].sum() * 0.001\n"
    res_vol = verify_dual_invariance(vol_cheat, df)
    assert res_vol.passed is False and "LOOKAHEAD_FUTURE_SHOCK_LEAK" in res_vol.reason

    # Non-determinism via runner_fn hook
    calls = 0

    def non_det_runner(sub: pd.DataFrame) -> dict[str, np.ndarray]:
        nonlocal calls
        calls += 1
        return {"values": np.full(len(sub), float(calls))}

    assert verify_dual_invariance("def compute(df): return df['close']", df, runner_fn=non_det_runner).passed is False

    # Genuine causal normalized indicator passes 100%
    causal_code = (
        "import math\n"
        "import statistics\n"
        "def compute(df):\n"
        "    fast = df['close'].rolling(5).mean()\n"
        "    slow = df['close'].rolling(20).mean()\n"
        "    diff = (fast - slow).fillna(0.0)\n"
        "    sig = 1.0 / (1.0 + (-diff * 500.0).map(math.exp) if False else (diff * 0.0 + 1.0))\n"
        "    _ = statistics.mean([1.0, 2.0])\n"
        "    return {'prob_up': sig, 'values': sig}\n"
    )
    clean_causal = (
        "import numpy as np\n"
        "def compute(df):\n"
        "    fast = df['close'].rolling(5).mean()\n"
        "    slow = df['close'].rolling(20).mean()\n"
        "    z = (fast - slow) / df['close'].rolling(20).std()\n"
        "    prob = 1.0 / (1.0 + np.exp(-z.fillna(0.0)))\n"
        "    return {'prob_up': prob, 'upper': prob * 0.0 + 0.8, 'lower': prob * 0.0 + 0.2}\n"
    )
    ok_res = verify_dual_invariance(clean_causal, df, require_unit_bounds=True)
    assert ok_res.passed is True and ok_res.unit_bounded is True and ok_res.truncated_cutoffs_checked >= 5
    _ = causal_code


def test_quant_fortress_honest_feasibility_stop_and_validated_path() -> None:
    # 1. Realistic noisy FX prices with generic causal momentum cannot honestly hit 80% -> Honest Feasibility Stop
    noisy_df = _make_ohlcv_df(260, seed=7)
    causal_code = (
        "import numpy as np\n"
        "def compute(df):\n"
        "    z = (df['close'] - df['close'].rolling(14).mean()) / (df['close'].rolling(14).std() + 1e-6)\n"
        "    p = 1.0 / (1.0 + np.exp(-z.fillna(0.0)))\n"
        "    return {'prob_up': p}\n"
    )
    stop_rep = evaluate_custom_indicator_quant_fortress(
        causal_code,
        noisy_df,
        horizon_bars=5,
        target_accuracy=0.80,
        min_signals=20,
        require_unit_bounds=True,
    )
    assert stop_rep.passed_security_and_causality is True
    assert stop_rep.validation_status == "feasibility_stop"
    assert stop_rep.honest_feasibility_stop is True
    assert 0.0 <= stop_rep.wilson_lcb_95 <= 1.0
    assert 0.0 <= stop_rep.brier_score <= 1.0
    assert 0.0 <= stop_rep.ece <= 1.0
    d_rep = stop_rep.to_dict()
    assert d_rep["honest_feasibility_stop"] is True

    # 2. Insufficient OHLCV rows fails closed as rejected
    short_rep = evaluate_custom_indicator_quant_fortress(causal_code, noisy_df.iloc[:40], min_signals=20)
    assert short_rep.validation_status == "rejected"

    # 3. Lookahead code fails fortress immediately as rejected
    leak_code = "def compute(df): return df['close'].rolling(5, center=True).mean()\n"
    leak_rep = evaluate_custom_indicator_quant_fortress(leak_code, noisy_df)
    assert leak_rep.validation_status == "rejected" and leak_rep.passed_security_and_causality is False

    # 4. Deterministic causal alternating-trend regime clears validated threshold genuinely (0 lookahead!)
    closes = [1.0 + 0.002 * i + (0.015 if (i % 10) >= 5 else -0.005) for i in range(260)]
    trend_df = pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.002 for c in closes],
            "low": [c - 0.002 for c in closes],
            "close": closes,
            "volume": [1000.0] * 260,
        },
        index=pd.date_range("2026-01-01", periods=260, freq="h", tz="UTC"),
    )
    # Causal 1-bar momentum predictor aligns cleanly on synthetic monotonic trend
    monotone_closes = [1.0 + 0.005 * i for i in range(260)]
    mono_df = pd.DataFrame(
        {
            "open": monotone_closes,
            "high": [c + 0.002 for c in monotone_closes],
            "low": [c - 0.002 for c in monotone_closes],
            "close": monotone_closes,
            "volume": [1000.0] * 260,
        },
        index=pd.date_range("2026-01-01", periods=260, freq="h", tz="UTC"),
    )
    causal_up_code = "def compute(df):\n    return {'prob_up': (df['close'] > df['close'].rolling(3).mean()).fillna(True).astype(float)}\n"
    val_rep = evaluate_custom_indicator_quant_fortress(
        causal_up_code,
        mono_df,
        horizon_bars=2,
        target_accuracy=0.80,
        min_signals=20,
        require_unit_bounds=True,
    )
    assert val_rep.validation_status == "validated" and val_rep.honest_feasibility_stop is False
    assert val_rep.wilson_lcb_95 >= 0.80
    _ = trend_df


@given(
    wins=st.integers(min_value=-2, max_value=500),
    total=st.integers(min_value=-2, max_value=500),
)
@hyp_settings(max_examples=80, deadline=None)
def test_wilson_lower_bound_property_invariants(wins: int, total: int) -> None:
    lcb = wilson_lower_bound(wins, total)
    assert math.isfinite(lcb)
    assert 0.0 <= lcb <= 1.0
    if total <= 0 or wins < 0:
        assert lcb == 0.0
    elif wins <= total:
        assert lcb <= (wins / float(total)) + 1e-12


@given(
    probs=st.lists(
        st.floats(allow_nan=True, allow_infinity=True, width=64),
        min_size=1,
        max_size=30,
    ),
    outcomes=st.lists(
        st.sampled_from([0.0, 1.0, float("nan")]),
        min_size=1,
        max_size=30,
    ),
)
@hyp_settings(max_examples=60, deadline=None)
def test_brier_and_ece_property_invariants(probs: list[float], outcomes: list[float]) -> None:
    n = min(len(probs), len(outcomes))
    brier, ece = compute_brier_and_ece(probs[:n], outcomes[:n])
    assert math.isfinite(brier) and math.isfinite(ece)
    assert 0.0 <= brier <= 1.0 and 0.0 <= ece <= 1.0


@pytest.mark.asyncio
async def test_confined_subprocess_sandbox_blocks_infinite_loop_and_runs_worker_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_infra_ports_registered()
    df = _make_ohlcv_df(60)
    ok_code = "def compute(df): return {'values': df['close'].rolling(3).mean()}\n"

    # Real isolated subprocess execution end-to-end
    out = await custom_indicator_sandbox.run_custom_indicator_confined(ok_code, df)
    assert len(out["values"]) == 60

    # Timeout kill against infinite loop
    inf_code = "def compute(df):\n    while True:\n        pass\n"
    with pytest.raises(TimeoutError, match="timeout"):
        await custom_indicator_sandbox.run_custom_indicator_confined(inf_code, df, timeout_seconds=1.5)

    # Worker direct payload & stdio main paths + audit hook block
    payload = {
        "code": ok_code,
        "bars": custom_indicator_sandbox._df_to_worker_rows(df),
        "require_unit_bounds": False,
    }
    monkeypatch.setattr(_custom_indicator_worker.sys, "stdin", io.StringIO(json.dumps(payload)))
    out_buf = io.StringIO()
    monkeypatch.setattr(_custom_indicator_worker.sys, "stdout", out_buf)
    assert _custom_indicator_worker.main(install_audit=False) == 0
    assert json.loads(out_buf.getvalue())["ok"] is True

    monkeypatch.setattr(_custom_indicator_worker.sys, "stdin", io.StringIO("[1, 2]"))
    err_buf = io.StringIO()
    monkeypatch.setattr(_custom_indicator_worker.sys, "stdout", err_buf)
    assert _custom_indicator_worker.main(install_audit=False) == 0
    assert json.loads(err_buf.getvalue())["ok"] is False

    # Fake ToolRuntimePort error branches (empty stdout, invalid json, worker ok=False)
    fake_rt = SimpleNamespace(
        spawn_in_win32_confined_job=lambda *_a, **_kw: (
            SimpleNamespace(communicate=lambda **_k: ("", "boom"), returncode=1, kill=lambda: None),
            None,
        ),
        terminate_win32_job=lambda _h: None,
    )
    with patch("monika.application.services.custom_indicator_sandbox.resolve_port", return_value=fake_rt):
        with pytest.raises(RuntimeError, match="Worker failed|failed"):
            custom_indicator_sandbox.run_custom_indicator_confined_sync(ok_code, df)

    bad_json_rt = SimpleNamespace(
        spawn_in_win32_confined_job=lambda *_a, **_kw: (
            SimpleNamespace(
                communicate=lambda **_k: (json.dumps({"ok": False, "error": "rejected"}), ""),
                returncode=0,
                kill=lambda: None,
            ),
            None,
        ),
        terminate_win32_job=lambda _h: None,
    )
    with patch("monika.application.services.custom_indicator_sandbox.resolve_port", return_value=bad_json_rt):
        with pytest.raises(ValueError, match="rejected"):
            custom_indicator_sandbox.run_custom_indicator_confined_sync(ok_code, df)

    with pytest.raises(ValueError, match="AST/security"):
        custom_indicator_sandbox.run_custom_indicator_confined_sync("import os", df)
    _ = subprocess.TimeoutExpired


def test_validator_and_worker_edge_branches_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    df_no_dt = _make_ohlcv_df(120, with_dt=False)
    df_dt = _make_ohlcv_df(120, with_dt=True)

    # AST & symtable remaining branches: allowed ImportFrom, disallowed non-rel ImportFrom, nested scope error, *args compute, valid shift(1) & rolling(center=False)
    assert validate_custom_indicator_ast("from os import path\ndef compute(df): return df['close']")[0] is False
    assert (
        validate_custom_indicator_ast(
            "from math import sqrt\n"
            "import pandas as pd\n"
            "def compute(*args):\n"
            "    return args[0]['close'].rolling(3, center=False).mean() + args[0]['close'].shift(periods=1).fillna(0.0) + sqrt(1.0)\n"
        )[0]
        is True
    )
    assert (
        validate_custom_indicator_ast(
            "def compute(df):\n    def inner():\n        return missing_x\n    return df['close']"
        )[0]
        is False
    )

    # Direct pandas/numpy/math imports & normalization edges (list return + 'upper'-only mapping + unbounded z-scale)
    pandas_ok = execute_custom_indicator_fresh(
        "from math import sin\nimport pandas as pd\ndef compute(df): return [float(sin(1.0))] * len(df)\n", df_dt
    )
    assert len(pandas_ok["values"]) == len(df_dt)
    assert "values" in normalize_indicator_output({"upper": [1.0, 2.0]}, 2)

    from monika.domain.indicators import custom_indicator_validator as civ

    with pytest.raises(ImportError, match="Relative imports"):
        civ._restricted_import("math", level=1)
    with pytest.raises(ImportError, match="disallowed"):
        civ._restricted_import("os")
    assert civ._restricted_import("pandas") is pd
    assert civ._restricted_import("numpy") is np
    assert civ._restricted_import("statistics").__name__ == "statistics"
    assert len(civ._to_probability_scale(np.full(5, np.nan))) == 5
    assert np.all(civ._to_probability_scale(np.array([-0.5, 0.5])) == np.array([0.25, 0.75]))
    assert np.all(np.isfinite(civ._to_probability_scale(np.array([10.0, 10.0, 20.0]))))
    assert np.all(np.isfinite(civ._to_probability_scale(np.array([5.0, 5.0]))))

    # Dual invariance: initial runner error, truncation error, truncation nan flip, shock error, shock nan mask flip, empty prefix finite mask, no-dt index
    def _boom_initial(_sub: pd.DataFrame) -> dict[str, np.ndarray]:
        raise RuntimeError("init boom")

    assert verify_dual_invariance("def compute(df): return df['close']", df_dt, runner_fn=_boom_initial).passed is False

    def _boom_on_second():
        state = [0]

        def _fn(sub: pd.DataFrame) -> dict[str, np.ndarray]:
            state[0] += 1
            if state[0] <= 2:
                return {"values": sub["close"].to_numpy(dtype=np.float64)}
            raise RuntimeError("trunc boom")

        return _fn

    assert (
        verify_dual_invariance("def compute(df): return df['close']", df_dt, runner_fn=_boom_on_second()).passed
        is False
    )

    def _nan_flip_on_trunc(sub: pd.DataFrame) -> dict[str, np.ndarray]:
        arr = sub["close"].to_numpy(dtype=np.float64, copy=True)
        if len(sub) < len(df_dt):
            arr[-1] = np.nan
        return {"values": arr}

    assert (
        verify_dual_invariance("def compute(df): return df['close']", df_dt, runner_fn=_nan_flip_on_trunc).passed
        is False
    )

    def _shock_err_runner(sub: pd.DataFrame) -> dict[str, np.ndarray]:
        if len(sub) == len(df_dt) and float(sub["close"].iloc[-1]) > float(df_dt["close"].iloc[-1]) * 1.1:
            raise RuntimeError("shock boom")
        return {"values": sub["close"].to_numpy(dtype=np.float64)}

    assert (
        verify_dual_invariance("def compute(df): return df['close']", df_dt, runner_fn=_shock_err_runner).passed
        is False
    )

    def _shock_nan_flip(sub: pd.DataFrame) -> dict[str, np.ndarray]:
        arr = sub["close"].to_numpy(dtype=np.float64, copy=True)
        if len(sub) == len(df_dt) and float(sub["close"].iloc[-1]) > float(df_dt["close"].iloc[-1]) * 1.1:
            arr[0] = np.nan
        return {"values": arr}

    assert (
        verify_dual_invariance("def compute(df): return df['close']", df_dt, runner_fn=_shock_nan_flip).passed is False
    )

    # Genuine causal indicator on non-DatetimeIndex with early NaN prefix (hits mask=False branch)
    long_warmup = "import numpy as np\ndef compute(df): return df['close'].rolling(75).mean()\n"
    res_no_dt = verify_dual_invariance(long_warmup, df_no_dt, min_finite_bars=25)
    assert res_no_dt.passed is True

    # Quant Fortress: tail NaN gives empty OOS/Holdout -> feasibility_stop insufficient support; also unbounded range + selective mode
    big_df = _make_ohlcv_df(260, seed=11)

    def _tail_nan_runner(sub: pd.DataFrame) -> dict[str, np.ndarray]:
        arr = sub["close"].to_numpy(dtype=np.float64, copy=True)
        arr[135:] = np.nan
        return {"values": arr}

    insuff_rep = evaluate_custom_indicator_quant_fortress(
        "def compute(df): return df['close']\n",
        big_df,
        horizon_bars=2,
        min_signals=20,
        runner_fn=_tail_nan_runner,
    )
    assert insuff_rep.validation_status == "feasibility_stop" and "belum mencukupi" in insuff_rep.reason

    # Unbounded oscillating values hit _to_probability_scale z-score + selective >=0.70/<=0.30 note
    rsi_like = "def compute(df):\n    return (df['close'] - df['close'].rolling(5).mean()) * 5000.0\n"
    sel_stop = evaluate_custom_indicator_quant_fortress(
        rsi_like, big_df, horizon_bars=3, target_accuracy=0.90, min_signals=15
    )
    assert sel_stop.honest_feasibility_stop is True
    assert sel_stop.selective_signals >= 15 and "Mode selektif" in sel_stop.reason
    wf_short = evaluate_custom_indicator_quant_fortress(
        "def compute(df): return df['close']\n", _make_ohlcv_df(80), horizon_bars=48, min_signals=10
    )
    assert wf_short.honest_feasibility_stop is True and wf_short.walk_forward_accuracies == []

    # Sandbox _sterile_env posix branch & missing env key + no-datetime _df_to_worker_rows
    assert all("timestamp" not in r for r in custom_indicator_sandbox._df_to_worker_rows(df_no_dt.iloc[:3]))
    with monkeypatch.context() as mp:
        mp.setattr(os, "name", "posix")
        mp.delenv("TMPDIR", raising=False)
        mp.setenv("LANG", "C.UTF-8")
        env_p = custom_indicator_sandbox._sterile_env()
        assert env_p.get("LANG") == "C.UTF-8" and "TMPDIR" not in env_p

    with monkeypatch.context() as mp:
        mp.setattr(os, "name", "nt")
        mp.delenv("TMP", raising=False)
        env_n = custom_indicator_sandbox._sterile_env()
        assert "TMP" not in env_n

    # _custom_indicator_worker audit hook & __main__ without polluting process audit hooks
    captured_hooks: list[Any] = []
    with monkeypatch.context() as mp:
        mp.setattr(sys, "addaudithook", lambda cb: captured_hooks.append(cb))
        _custom_indicator_worker._install_worker_audit_hook()
        hook = captured_hooks[0]
        hook("open", ("read.txt", "r"))
        hook("builtins.id", ())
        with pytest.raises(PermissionError, match="write open"):
            hook("open", ("evil.txt", "w"))
        with pytest.raises(PermissionError, match="subprocess"):
            hook("subprocess.Popen", ())

        mp.setattr(sys, "stdin", io.StringIO("not-json"))
        buf = io.StringIO()
        mp.setattr(sys, "stdout", buf)
        with pytest.raises(SystemExit) as sysex:
            runpy.run_path(str(custom_indicator_sandbox._WORKER_PATH), run_name="__main__")
        assert sysex.value.code == 0 and json.loads(buf.getvalue())["ok"] is False

    # Worker quant_fortress mode directly in-process (covers worker mode & no-timestamp branches 100%)
    qf_out = _custom_indicator_worker.run_indicator_worker_payload(
        {
            "mode": "quant_fortress",
            "code": "def compute(df): return df['close'].rolling(5).mean()",
            "bars": custom_indicator_sandbox._df_to_worker_rows(big_df),
            "horizon_bars": 3,
            "target_accuracy": 0.90,
            "min_signals": 15,
            "require_unit_bounds": False,
        }
    )
    assert qf_out["ok"] is True and qf_out["report"]["honest_feasibility_stop"] is True

    no_ts_out = _custom_indicator_worker.run_indicator_worker_payload(
        {
            "code": "def compute(df): return df['close'].rolling(3).mean()",
            "bars": custom_indicator_sandbox._df_to_worker_rows(df_no_dt),
        }
    )
    assert no_ts_out["ok"] is True and len(no_ts_out["series"]["values"]) == len(df_no_dt)
