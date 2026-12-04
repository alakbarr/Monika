"""Security and isolation unit + subprocess tests for custom Lab Python strategies."""

from __future__ import annotations

import json
import runpy
from typing import Any
from unittest.mock import patch

import pytest

from monika.application.scheduler import _sandbox_security, _user_strategy_worker, user_strategy_sandbox
from monika.application.bootstrap import ensure_infra_ports_registered


def _sample_bars(n: int = 12) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    for i in range(n):
        c = 100.0 + i * 0.5
        bars.append(
            {
                "timestamp": f"2026-11-{i + 1:02d}T00:00:00+00:00",
                "open": c - 0.2,
                "high": c + 0.4,
                "low": c - 0.4,
                "close": c,
                "volume": 1000.0 + i,
            }
        )
    return bars


@pytest.mark.parametrize(
    "bad_code",
    [
        "",
        "   ",
        pytest.param("x" * 70_000, id="oversized_code"),
        "def broken(:\n    pass",
        "def evaluate(bars, indicators):\n    return (x for x in [1, 2])\n",
        "def evaluate(bars, indicators):\n    yield 1\n",
        "def evaluate(bars, indicators):\n    yield from [1, 2]\n",
        "def evaluate(bars, indicators):\n    return bars.gi_frame.f_globals\n",
        "def evaluate(bars, indicators):\n    return bars.cr_frame\n",
        "def evaluate(bars, indicators):\n    return bars.ag_frame\n",
        "def evaluate(bars, indicators):\n    return '{0}'.format(bars)\n",
        "def evaluate(bars, indicators):\n    return bars._secret\n",
        "async def evaluate(bars, indicators):\n    return None\n",
        "import os\ndef evaluate(bars, indicators):\n    return None\n",
        "from os import path\ndef evaluate(bars, indicators):\n    return None\n",
        "from . import helper\ndef evaluate(bars, indicators):\n    return None\n",
        "def evaluate(bars, indicators):\n    return eval('1+1')\n",
        "x = 1\ndef evaluate(bars, indicators):\n    global x\n    return None\n",
        "def evaluate(bars, indicators):\n    try:\n        pass\n    except* ValueError:\n        pass\n",
        "def helper():\n    return 1\n",
        "def evaluate(bars):\n    return None\n",
        "def evaluate(bars, indicators):\n    return unknown_symbol\n",
    ],
)
def test_strict_ast_rejects_escapes_and_unsafe_constructs(bad_code: str) -> None:
    ok, err = _sandbox_security.check_sandbox_ast_escapes(bad_code, strict_custom=True)
    assert ok is False
    assert isinstance(err, str) and len(err) > 0


def test_synthesis_mode_allows_class_but_blocks_frame_escapes() -> None:
    ok_cls, _ = _sandbox_security.check_sandbox_ast_escapes(
        "class Strat:\n    async def evaluate(self, s, sym, cfg):\n        return None\n",
        strict_custom=False,
    )
    assert ok_cls is True

    for exploit in (
        "x = g.gi_frame.f_builtins",
        "x = (i for i in range(3))",
        "def f(): yield 1",
    ):
        ok_bad, _ = _sandbox_security.check_sandbox_ast_escapes(exploit, strict_custom=False)
        assert ok_bad is False


def test_worker_payload_enforces_causal_slice_and_readonly_numpy() -> None:
    bars = _sample_bars(10)
    indicators = {"rsi_14": [40.0 + i for i in range(10)]}

    good_code = """
import math
import statistics
import numpy as np

def evaluate(bars, indicators):
    mean_close = statistics.fmean([b["close"] for b in bars[-3:]])
    if len(bars) >= 5 and indicators["rsi_14"][-1] >= 44 and math.isfinite(mean_close):
        arr = np.array([b["close"] for b in bars[-2:]])
        if float(np.mean(arr)) > 0:
            return {"direction": "long", "confidence": 0.85, "rationale": "causal"}
    return None
"""
    res = _user_strategy_worker.run_worker_payload(
        {"code": good_code, "bars": bars, "indicators": indicators, "start_index": 5}
    )
    assert res["ok"] is True
    assert len(res["signals"]) == 5
    assert res["signals"][0]["bar_index"] == 5
    assert res["signals"][0]["direction"] == "buy"

    # Attempting to mutate read-only numpy output must raise inside worker
    ro_attack = """
import numpy as np
def evaluate(bars, indicators):
    a = np.zeros(2)
    a[0] = 9.0
    return None
"""
    with pytest.raises(ValueError, match="read-only"):
        _user_strategy_worker.run_worker_payload({"code": ro_attack, "bars": bars, "indicators": indicators})

    # Causal prefix check: evaluate on step t never exposes bars[t+1]
    lookahead_probe = """
def evaluate(bars, indicators):
    try:
        _ = bars[len(bars)]
        return "buy"
    except IndexError:
        return None
"""
    res_probe = _user_strategy_worker.run_worker_payload(
        {"code": lookahead_probe, "bars": bars, "indicators": indicators, "start_index": 2}
    )
    assert res_probe["signals"] == []

    # Module proxy attribute mutation / import escape fails closed
    mod_attack = """
import numpy as np
def evaluate(bars, indicators):
    np.system = lambda x: x
    return None
"""
    with pytest.raises(AttributeError):
        _user_strategy_worker.run_worker_payload({"code": mod_attack, "bars": bars, "indicators": indicators})

    # String & short normalization + non-callable evaluate branches
    norm_str = _user_strategy_worker._normalize_signal("short", 3)
    assert norm_str is not None and norm_str["direction"] == "sell"
    assert _user_strategy_worker._normalize_signal("hold", 3) is None
    assert _user_strategy_worker._normalize_signal(123, 3) is None
    assert _user_strategy_worker._normalize_signal({"direction": "invalid"}, 3) is None
    with pytest.raises(ValueError):
        _user_strategy_worker._validate_ast_in_worker("import os")
    with pytest.raises(ValueError):
        _user_strategy_worker.run_worker_payload({"code": "evaluate = 123\n", "bars": bars, "indicators": {}})


@pytest.mark.asyncio
async def test_real_confined_subprocess_executes_causally_and_isolates_env() -> None:
    ensure_infra_ports_registered()
    bars = _sample_bars(8)
    indicators = {"rsi_14": [25.0, 28.0, 32.0, 45.0, 55.0, 62.0, 68.0, 72.0]}
    code = """
import numpy as np
def evaluate(bars, indicators):
    if indicators["rsi_14"][-1] > 60:
        _ = np.mean([b["close"] for b in bars[-3:]])
        return {"direction": "sell", "confidence": 0.77, "rationale": "overbought"}
    return None
"""
    signals = await user_strategy_sandbox.run_custom_python_strategy_sandbox(
        code,
        bars,
        indicators,
        start_index=3,
        timeout_seconds=10.0,
    )
    assert [s["bar_index"] for s in signals] == [5, 6, 7]
    assert all(s["direction"] == "sell" for s in signals)

    # AST rejection blocks execution before spawning subprocess
    with pytest.raises(ValueError, match="security check rejected"):
        await user_strategy_sandbox.run_custom_python_strategy_sandbox(
            "def evaluate(bars, indicators):\n    return bars.gi_frame\n",
            bars,
            indicators,
        )

    # Worker runtime error surfaces fail-closed ValueError
    with pytest.raises(ValueError, match="RuntimeError|ValueError|TypeError"):
        await user_strategy_sandbox.run_custom_python_strategy_sandbox(
            "def evaluate(bars, indicators):\n    raise ValueError('boom')\n",
            bars,
            indicators,
        )

    # Confined subprocess timeout enforcement
    with pytest.raises(TimeoutError):
        await user_strategy_sandbox.run_custom_python_strategy_sandbox(
            "def evaluate(bars, indicators):\n    while True:\n        pass\n",
            bars,
            indicators,
            timeout_seconds=0.3,
        )


def test_sandbox_error_handling_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeProc:
        returncode = 1

        def __init__(self, out: str, err: str) -> None:
            self._out = out
            self._err = err

        def communicate(self, input: str, timeout: float):
            return self._out, self._err

        def kill(self) -> None:
            return None

    class _FakeRt:
        def __init__(self, out: str, err: str) -> None:
            self._proc = _FakeProc(out, err)

        def spawn_in_win32_confined_job(self, *args: Any, **kwargs: Any):
            return self._proc, None

        def terminate_win32_job(self, handle: Any) -> None:
            return None

    with patch.object(user_strategy_sandbox, "resolve_port", return_value=_FakeRt("", "crashed")):
        with pytest.raises(RuntimeError, match="crashed"):
            user_strategy_sandbox._execute_confined_sync("def evaluate(b,i): return None", [], {})

    with patch.object(user_strategy_sandbox, "resolve_port", return_value=_FakeRt("{bad json", "")):
        with pytest.raises(RuntimeError, match="invalid JSON"):
            user_strategy_sandbox._execute_confined_sync("def evaluate(b,i): return None", [], {})

    ok_payload = json.dumps({"ok": True, "signals": "not_a_list"})
    with patch.object(user_strategy_sandbox, "resolve_port", return_value=_FakeRt(ok_payload, "")):
        assert user_strategy_sandbox._execute_confined_sync("def evaluate(b,i): return None", [], {}) == []


def test_worker_full_branch_and_posix_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    # Valid from math import in AST checker (closes _sandbox_security ImportFrom branch)
    ok_from, _ = _sandbox_security.check_sandbox_ast_escapes(
        "from math import sqrt\ndef evaluate(bars, indicators):\n    return None if sqrt(1) > 0 else 'buy'\n",
        strict_custom=True,
    )
    assert ok_from is True

    # Direct _validate_ast_in_worker rejection paths
    for bad_w in (
        "def evaluate(b, i): return (x for x in [1])",
        "async def evaluate(b, i): return None",
        "x = 1\ndef evaluate(b, i):\n    global x\n    return None",
        "def evaluate(b, i): return b._priv",
        "from os import getcwd\ndef evaluate(b, i): return None",
        "from . import helper\ndef evaluate(b, i): return None",
        "def evaluate(b, i): return eval('1')",
    ):
        with pytest.raises(ValueError):
            _user_strategy_worker._validate_ast_in_worker(bad_w)

    # Valid from math import + statistics + string "buy" + NaN confidence + finite confidence
    bars = _sample_bars(6)
    code = """
from math import sqrt
def evaluate(bars, indicators):
    val_ok = sqrt(bars[-1]["close"]) > 0
    if len(bars) == 3 and val_ok:
        return "buy"
    if len(bars) == 4:
        return {"direction": "short", "stop_loss": True, "confidence": float("nan"), "rationale": "nan-conf"}
    if len(bars) == 5:
        return {"direction": "long", "stop_loss": "bad", "take_profit": 200.0, "confidence": 0.9}
    return None
"""
    res = _user_strategy_worker.run_worker_payload({"code": code, "bars": bars, "indicators": {"bad": "skip"}})
    assert [s["direction"] for s in res["signals"]] == ["buy", "sell", "buy"]

    # ReadOnlyModuleView attr guard & safe import rejections
    env = _user_strategy_worker._build_safe_globals()
    assert dir(env["np"]) == []
    assert env["np"].__name__ == "numpy"
    with pytest.raises(AttributeError):
        _ = env["np"]._members
    with pytest.raises(AttributeError):
        _ = env["np"].nonexistent_attr
    safe_imp = env["__builtins__"]["__import__"]
    with pytest.raises(ImportError):
        safe_imp("math", level=1)
    with pytest.raises(ImportError):
        safe_imp("os")

    # Worker CLI main() ok + exception exit codes
    stdin_buf = io.StringIO(
        json.dumps(
            {
                "code": "from math import sqrt\ndef evaluate(b,i): return None\n",
                "bars": bars,
                "indicators": {},
                "start_index": 2,
            }
        )
    )
    stdout_buf = io.StringIO()
    monkeypatch.setattr(_user_strategy_worker.sys, "stdin", stdin_buf)
    monkeypatch.setattr(_user_strategy_worker.sys, "stdout", stdout_buf)
    assert _user_strategy_worker.main() == 0
    assert json.loads(stdout_buf.getvalue())["ok"] is True

    monkeypatch.setattr(_user_strategy_worker.sys, "stdin", io.StringIO("{not-json"))
    err_out = io.StringIO()
    monkeypatch.setattr(_user_strategy_worker.sys, "stdout", err_out)
    assert _user_strategy_worker.main() == 1
    assert json.loads(err_out.getvalue())["ok"] is False

    from pathlib import Path

    monkeypatch.setattr(
        _user_strategy_worker.sys,
        "stdin",
        io.StringIO(
            json.dumps({"code": "def evaluate(b,i): return None\n", "bars": bars, "indicators": {}, "start_index": 2})
        ),
    )
    monkeypatch.setattr(_user_strategy_worker.sys, "stdout", io.StringIO())
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(str(Path(_user_strategy_worker.__file__)), run_name="__main__")
    assert exc_info.value.code == 0

    # NT + POSIX _sterile_env branches (both set & unset env vars)
    monkeypatch.setattr(user_strategy_sandbox.os, "name", "nt")
    monkeypatch.delenv("TMP", raising=False)
    nt_env = user_strategy_sandbox._sterile_env()
    assert "TMP" not in nt_env

    monkeypatch.setattr(user_strategy_sandbox.os, "name", "posix")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.delenv("LANG", raising=False)
    monkeypatch.delenv("LC_ALL", raising=False)
    s_env = user_strategy_sandbox._sterile_env()
    assert s_env["PATH"] == "/usr/bin"
    monkeypatch.setenv("TMPDIR", "/tmp")
    assert user_strategy_sandbox._sterile_env()["TMPDIR"] == "/tmp"

    from monika.application.scheduler import synthesis_validator

    ok_syn, err_syn = synthesis_validator.validate_code_safety_detailed(
        "class AnnStrat(EdgeStrategy):\n    factor_family: str = 'trend'\n    def evaluate(self, df):\n        return sum(x for x in [1, 2])\n"
    )
    assert ok_syn is False and "AST security check failed" in err_syn
