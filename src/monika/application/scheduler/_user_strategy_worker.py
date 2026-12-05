"""Isolated subprocess worker for executing user-authored Python strategies causally.

Invoked strictly via ``sys.executable -I`` inside a Win32 Job Object / confined subprocess.
Contains ZERO Monika imports, reads JSON payload on stdin, evaluates ``evaluate(bars, indicators)``
per causal bar prefix ``bars[:t+1]``, and prints JSON signals on stdout.
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
import math
import operator
import statistics
import sys
from types import MappingProxyType
from typing import Any, Mapping

import numpy as np

_FRAME_ESCAPE_ATTRS = frozenset(
    {
        "gi_frame",
        "cr_frame",
        "ag_frame",
        "gi_code",
        "cr_code",
        "ag_code",
        "gi_yieldfrom",
        "cr_await",
        "ag_await",
        "cr_origin",
        "f_globals",
        "f_locals",
        "f_builtins",
        "f_back",
        "f_code",
        "f_trace",
        "f_lineno",
        "func_globals",
        "func_code",
        "im_func",
        "im_self",
        "im_class",
        "format",
        "format_map",
    }
)

_ALLOWED_IMPORTS = frozenset({"math", "numpy", "statistics"})
_FORBIDDEN_CALLS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "breakpoint",
        "input",
        "memoryview",
        "type",
        "object",
        "super",
        "classmethod",
        "staticmethod",
        "property",
    }
)


def _validate_ast_in_worker(code_str: str) -> ast.Module:
    tree = ast.parse(code_str)
    for node in ast.walk(tree):
        if isinstance(node, (ast.GeneratorExp, ast.Yield, ast.YieldFrom)):
            raise ValueError("Generator constructs are disallowed")
        if isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)):
            raise ValueError("Async constructs are disallowed")
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.TryStar)):
            raise ValueError("Unsupported control-flow construct")
        if isinstance(node, ast.Attribute):
            if node.attr in _FRAME_ESCAPE_ATTRS or node.attr.startswith("_"):
                raise ValueError(f"Disallowed attribute '{node.attr}'")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".", 1)[0] not in _ALLOWED_IMPORTS:
                    raise ValueError(f"Disallowed import '{alias.name}'")
        if isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".", 1)[0]
            if node.level > 0 or mod not in _ALLOWED_IMPORTS:
                raise ValueError(f"Disallowed import from '{node.module}'")
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALLS:
                raise ValueError(f"Disallowed builtin call '{node.func.id}'")
    return tree


def _ro_array(obj: Any, dtype: Any = np.float64) -> np.ndarray:
    arr = np.array(obj, dtype=dtype, copy=True)
    arr.setflags(write=False)
    return arr


def _build_safe_numpy_proxy() -> MappingProxyType[str, Any]:
    def _wrap_fn(fn: Any):
        def _inner(*args: Any, **kwargs: Any) -> Any:
            out = fn(*args, **kwargs)
            if isinstance(out, np.ndarray):
                out_ro = np.array(out, copy=True)
                out_ro.setflags(write=False)
                return out_ro
            return out

        return _inner

    proxy_dict: dict[str, Any] = {
        "nan": float("nan"),
        "inf": float("inf"),
        "pi": math.pi,
        "e": math.e,
        "float64": np.float64,
        "int64": np.int64,
        "bool_": np.bool_,
        "array": _ro_array,
        "asarray": _ro_array,
        "zeros": _wrap_fn(np.zeros),
        "ones": _wrap_fn(np.ones),
        "full": _wrap_fn(np.full),
        "mean": _wrap_fn(np.mean),
        "nanmean": _wrap_fn(np.nanmean),
        "std": _wrap_fn(np.std),
        "nanstd": _wrap_fn(np.nanstd),
        "var": _wrap_fn(np.var),
        "median": _wrap_fn(np.median),
        "sum": _wrap_fn(np.sum),
        "min": _wrap_fn(np.min),
        "max": _wrap_fn(np.max),
        "argmin": _wrap_fn(np.argmin),
        "argmax": _wrap_fn(np.argmax),
        "abs": _wrap_fn(np.abs),
        "sqrt": _wrap_fn(np.sqrt),
        "log": _wrap_fn(np.log),
        "exp": _wrap_fn(np.exp),
        "clip": _wrap_fn(np.clip),
        "diff": _wrap_fn(np.diff),
        "where": _wrap_fn(np.where),
        "isnan": _wrap_fn(np.isnan),
        "isfinite": _wrap_fn(np.isfinite),
        "maximum": _wrap_fn(np.maximum),
        "minimum": _wrap_fn(np.minimum),
        "corrcoef": _wrap_fn(np.corrcoef),
        "percentile": _wrap_fn(np.percentile),
    }
    return MappingProxyType(proxy_dict)


class _ReadOnlyModuleView:
    __slots__ = ("_members", "__name__")

    def __init__(self, members: MappingProxyType[str, Any], name: str) -> None:
        object.__setattr__(self, "_members", members)
        object.__setattr__(self, "__name__", name)

    def __getattribute__(self, item: str) -> Any:
        if item == "__name__":
            return object.__getattribute__(self, "__name__")
        members = object.__getattribute__(self, "_members")
        if item.startswith("_") or item not in members:
            raise AttributeError(f"Disallowed or unknown attribute '{item}'")
        return members[item]

    def __setattr__(self, item: str, value: Any) -> None:
        raise AttributeError("Module proxy is read-only")

    def __dir__(self) -> list[str]:
        return []


def _build_safe_globals() -> dict[str, Any]:
    np_view = _ReadOnlyModuleView(_build_safe_numpy_proxy(), "numpy")
    math_members = MappingProxyType(
        {
            k: getattr(math, k)
            for k in (
                "acos",
                "asin",
                "atan",
                "atan2",
                "ceil",
                "cos",
                "e",
                "exp",
                "fabs",
                "floor",
                "inf",
                "isfinite",
                "isinf",
                "isnan",
                "log",
                "log10",
                "log2",
                "nan",
                "pi",
                "pow",
                "sin",
                "sqrt",
                "tan",
                "tau",
            )
            if hasattr(math, k)
        }
    )
    math_view = _ReadOnlyModuleView(math_members, "math")
    stats_members = MappingProxyType(
        {
            k: getattr(statistics, k)
            for k in ("mean", "fmean", "median", "pstdev", "pvariance", "stdev", "variance")
            if hasattr(statistics, k)
        }
    )
    stats_view = _ReadOnlyModuleView(stats_members, "statistics")

    def _safe_import(name: str, globals_: Any = None, locals_: Any = None, fromlist: Any = (), level: int = 0) -> Any:
        if level != 0:
            raise ImportError("Relative imports are disallowed")
        root = name.split(".", 1)[0]
        if root == "numpy":
            return np_view
        if root == "math":
            return math_view
        if root == "statistics":
            return stats_view
        raise ImportError(f"Import of '{name}' is disallowed in strategy sandbox")

    safe_builtins = MappingProxyType(
        {
            "__import__": _safe_import,
            "abs": abs,
            "all": all,
            "any": any,
            "bool": bool,
            "dict": dict,
            "enumerate": enumerate,
            "filter": filter,
            "float": float,
            "int": int,
            "len": len,
            "list": list,
            "map": map,
            "max": max,
            "min": min,
            "pow": pow,
            "range": range,
            "round": round,
            "set": set,
            "sorted": sorted,
            "str": str,
            "sum": sum,
            "tuple": tuple,
            "zip": zip,
            "Exception": Exception,
            "ValueError": ValueError,
            "TypeError": TypeError,
            "KeyError": KeyError,
            "IndexError": IndexError,
        }
    )
    return {
        "__builtins__": safe_builtins,
        "np": np_view,
        "numpy": np_view,
        "math": math_view,
        "statistics": stats_view,
    }


def _normalize_signal(raw: Any, bar_index: int) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        d = raw.strip().lower()
        if d in ("buy", "long"):
            return {
                "bar_index": bar_index,
                "direction": "buy",
                "stop_loss": None,
                "take_profit": None,
                "confidence": 0.65,
                "rationale": "",
            }
        if d in ("sell", "short"):
            return {
                "bar_index": bar_index,
                "direction": "sell",
                "stop_loss": None,
                "take_profit": None,
                "confidence": 0.65,
                "rationale": "",
            }
        return None
    if not isinstance(raw, (dict, MappingProxyType)):
        return None
    direction = str(raw.get("direction") or "").strip().lower()
    if direction == "long":
        direction = "buy"
    elif direction == "short":
        direction = "sell"
    if direction not in ("buy", "sell"):
        return None

    def _opt_float(key: str) -> float | None:
        val = raw.get(key)
        if val is None or isinstance(val, bool):
            return None
        try:
            fval = float(val)
            return fval if math.isfinite(fval) else None
        except TypeError, ValueError:
            return None

    conf = _opt_float("confidence")
    if conf is None:
        conf = 0.65
    conf = max(0.0, min(1.0, conf))
    return {
        "bar_index": bar_index,
        "direction": direction,
        "stop_loss": _opt_float("stop_loss"),
        "take_profit": _opt_float("take_profit"),
        "confidence": conf,
        "rationale": str(raw.get("rationale") or "")[:240],
    }


def _make_causal_view(seq: tuple[Any, ...], cursor_box: list[int]) -> Any:
    """Return an O(1) read-only causal prefix view over ``seq`` bounded by ``cursor_box[0]``."""

    class _CausalView:
        __slots__ = ()

        def __len__(self) -> int:
            return max(0, min(len(seq), cursor_box[0]))

        def __getitem__(self, idx: int | slice) -> Any:
            cur = max(0, min(len(seq), cursor_box[0]))
            if isinstance(idx, slice):
                return tuple(seq[i] for i in range(*idx.indices(cur)))
            pos = operator.index(idx)
            if pos < 0:
                pos += cur
            if pos < 0 or pos >= cur:
                raise IndexError("Causal view index out of range")
            return seq[pos]

        def __iter__(self) -> Any:
            cur = max(0, min(len(seq), cursor_box[0]))
            return iter(seq[:cur])

        def __repr__(self) -> str:
            cur = max(0, min(len(seq), cursor_box[0]))
            return f"_CausalView(len={cur})"

    return _CausalView()


def _enrich_bar(raw_bar: Mapping[str, Any]) -> MappingProxyType[str, Any]:
    """Return an immutable bar copy enriched with UTC hour, weekday, and session when timestamp is valid."""
    bar = dict(raw_bar)
    ts_raw = bar.get("timestamp")
    if ts_raw is not None:
        try:
            ts_str = str(ts_raw).strip()
            if ts_str.endswith("Z"):
                ts_str = ts_str[:-1] + "+00:00"
            dt = datetime.fromisoformat(ts_str)
            dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            utc_hour = dt.hour
            minute_of_day = utc_hour * 60 + dt.minute
            if 21 * 60 + 55 <= minute_of_day <= 22 * 60 + 15:
                session = "rollover"
            elif utc_hour <= 6:
                session = "asia"
            elif utc_hour <= 12:
                session = "london"
            elif utc_hour <= 20:
                session = "ny"
            else:
                session = "off_peak"
            bar["utc_hour"] = utc_hour
            bar["weekday"] = dt.weekday()
            bar["session"] = session
        except ValueError, TypeError:
            bar.pop("utc_hour", None)
    return MappingProxyType(bar)


def run_worker_payload(payload: dict[str, Any]) -> dict[str, Any]:
    code = str(payload.get("code") or "")
    bars_raw = payload.get("bars") or []
    indicators_raw = payload.get("indicators") or {}
    start_index = max(1, int(payload.get("start_index") or 1))

    tree = _validate_ast_in_worker(code)
    compiled = compile(tree, "<user_strategy>", "exec")
    env = _build_safe_globals()
    exec(compiled, env, env)

    eval_fn = env.get("evaluate")
    if not callable(eval_fn):
        raise ValueError("Strategy must define callable `evaluate(bars, indicators)`")

    frozen_bars = tuple(_enrich_bar(b) for b in bars_raw)
    n_bars = len(frozen_bars)
    frozen_ind_series = {str(k): tuple(v) for k, v in indicators_raw.items() if isinstance(v, list)}

    cursor = [start_index]
    causal_bars = _make_causal_view(frozen_bars, cursor)
    causal_ind = MappingProxyType({k: _make_causal_view(seq, cursor) for k, seq in frozen_ind_series.items()})

    signals: list[dict[str, Any]] = []
    for idx in range(start_index, n_bars):
        cursor[0] = idx + 1
        sig = eval_fn(causal_bars, causal_ind)
        norm = _normalize_signal(sig, idx)
        if norm is not None:
            signals.append(norm)

    return {"ok": True, "signals": signals}


def main() -> int:
    try:
        raw_input = sys.stdin.read()
        payload = json.loads(raw_input)
        result = run_worker_payload(payload)
        sys.stdout.write(json.dumps(result))
        sys.stdout.flush()
        return 0
    except Exception as exc:
        err_payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "signals": []}
        sys.stdout.write(json.dumps(err_payload))
        sys.stdout.flush()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
