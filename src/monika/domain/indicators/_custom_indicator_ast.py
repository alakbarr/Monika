# ==============================================================================
# File: domain/indicators/_custom_indicator_ast.py
# ==============================================================================

"""AST/symtable static sandbox and fresh-namespace executor for custom indicators."""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
import hashlib
import math
import statistics
import symtable
from typing import Any

import numpy as np
import pandas as pd

MAX_INDICATOR_CODE_BYTES = 65_536

ALLOWED_INDICATOR_IMPORTS: frozenset[str] = frozenset({"math", "numpy", "pandas", "statistics"})

FRAME_ESCAPE_ATTRS: frozenset[str] = frozenset(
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

FORBIDDEN_INDICATOR_CALLS: frozenset[str] = frozenset(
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

FORBIDDEN_DATAFRAME_METHODS: frozenset[str] = frozenset(
    {
        "eval",
        "query",
        "pipe",
        "apply",
        "applymap",
        "map",
        "transform",
        "agg",
        "aggregate",
        "to_parquet",
        "read_parquet",
        "to_feather",
        "read_feather",
        "to_pickle",
        "read_pickle",
        "to_csv",
        "read_csv",
        "to_excel",
        "read_excel",
        "to_json",
        "read_json",
        "to_sql",
        "read_sql",
        "fromfile",
        "tofile",
        "memmap",
        "savemat",
        "load",
        "save",
    }
)

_SAFE_BUILTINS: dict[str, Any] = {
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
    "True": True,
    "False": False,
    "None": None,
}

_ALLOWED_SYMTABLE_GLOBALS: frozenset[str] = frozenset(
    {
        *_SAFE_BUILTINS.keys(),
        "math",
        "np",
        "numpy",
        "pd",
        "pandas",
        "statistics",
    }
)


def _negative_literal_arg(node: ast.AST | None) -> bool:
    return (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
        and node.operand.value > 0
    )


def _check_ast_node(node: ast.AST) -> str | None:
    if isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)):
        return "Async constructs are disallowed in custom indicators."
    if isinstance(node, (ast.GeneratorExp, ast.Yield, ast.YieldFrom)):
        return "Generator expressions and yield constructs are disallowed in custom indicators."
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return "global/nonlocal statements are disallowed in custom indicators."
    if isinstance(node, (ast.Try, ast.TryStar)):
        return "try/except blocks are disallowed in custom indicators."
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.split(".", 1)[0]
            if top not in ALLOWED_INDICATOR_IMPORTS:
                return f"Disallowed import '{alias.name}' (allowed: {sorted(ALLOWED_INDICATOR_IMPORTS)})."
    if isinstance(node, ast.ImportFrom):
        mod = (node.module or "").split(".", 1)[0]
        if node.level > 0 or mod not in ALLOWED_INDICATOR_IMPORTS:
            return f"Disallowed import from '{node.module}' (allowed: {sorted(ALLOWED_INDICATOR_IMPORTS)})."
    if isinstance(node, ast.Attribute):
        if node.attr in FRAME_ESCAPE_ATTRS:
            return f"Disallowed frame/format attribute '{node.attr}'."
        if node.attr.startswith("_"):
            return f"Disallowed private/dunder attribute '{node.attr}'."
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_INDICATOR_CALLS:
            return f"Disallowed builtin call '{node.func.id}()'."
        if isinstance(node.func, ast.Attribute):
            method = node.func.attr
            if method in FORBIDDEN_DATAFRAME_METHODS:
                return f"Disallowed method call '.{method}()' (sandbox RCE/IO blocked)."
            if method == "rolling":
                for kw in node.keywords:
                    if kw.arg == "center" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        return "Look-ahead `.rolling(..., center=True)` is strictly forbidden."
            if method == "shift":
                if node.args and _negative_literal_arg(node.args[0]):
                    return "Negative `.shift(-k)` future look-ahead is strictly forbidden."
                for kw in node.keywords:
                    if kw.arg == "periods" and _negative_literal_arg(kw.value):
                        return "Negative `.shift(periods=-k)` future look-ahead is strictly forbidden."
            if method == "roll":
                if len(node.args) >= 2 and _negative_literal_arg(node.args[1]):
                    return "Negative `np.roll(..., -k)` future look-ahead is strictly forbidden."
                for kw in node.keywords:
                    if kw.arg == "shift" and _negative_literal_arg(kw.value):
                        return "Negative `np.roll(shift=-k)` future look-ahead is strictly forbidden."
    if isinstance(node, ast.Slice) and _negative_literal_arg(node.step):
        return "Negative slice stepping `[::-k]` reverse look-ahead is strictly forbidden."
    return None


def validate_custom_indicator_ast(code_str: str) -> tuple[bool, str]:
    """Validate custom indicator Python source against AST security and causal syntax rules."""
    if not isinstance(code_str, str) or not code_str.strip():
        return False, "Indicator code cannot be empty."
    if len(code_str.encode("utf-8", errors="replace")) > MAX_INDICATOR_CODE_BYTES:
        return False, f"Indicator code exceeds {MAX_INDICATOR_CODE_BYTES} byte limit."

    try:
        tree = ast.parse(code_str)
    except SyntaxError as exc:
        return False, f"Syntax error: {exc.msg} (line {exc.lineno})."

    for node in ast.walk(tree):
        err = _check_ast_node(node)
        if err is not None:
            return False, err

    fn_defs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    if "compute" not in fn_defs:
        return False, "Custom indicator must define top-level synchronous `def compute(df):`."
    compute_fn = fn_defs["compute"]
    pos_count = len(compute_fn.args.posonlyargs) + len(compute_fn.args.args)
    if pos_count < 1 and compute_fn.args.vararg is None:
        return False, "`compute(df)` must accept at least 1 positional DataFrame argument."

    tbl = symtable.symtable(code_str, "<custom_indicator>", "exec")

    def _defined(scope_tbl: symtable.SymbolTable) -> set[str]:
        return {s.get_name() for s in scope_tbl.get_symbols() if s.is_local() or s.is_parameter() or s.is_imported()}

    def _check_scope(scope_tbl: symtable.SymbolTable, parent_def: set[str]) -> str | None:
        own = _defined(scope_tbl)
        known = parent_def | own | _ALLOWED_SYMTABLE_GLOBALS
        for sym in scope_tbl.get_symbols():
            name = sym.get_name()
            if (sym.is_global() or sym.is_free() or sym.is_referenced()) and name not in known:
                return f"Undefined symbol '{name}' in scope '{scope_tbl.get_name()}'."
        for child in scope_tbl.get_children():
            child_err = _check_scope(child, parent_def | own)
            if child_err is not None:
                return child_err
        return None

    scope_err = _check_scope(tbl, set())
    if scope_err is not None:
        return False, scope_err
    return True, ""


def _restricted_import(
    name: str,
    globals_dict: Any = None,
    locals_dict: Any = None,
    fromlist: Sequence[str] = (),
    level: int = 0,
) -> Any:
    _ = globals_dict, locals_dict, fromlist
    if level != 0:
        raise ImportError("Relative imports are disallowed.")
    top = str(name or "").split(".", 1)[0]
    if top not in ALLOWED_INDICATOR_IMPORTS:
        raise ImportError(f"Import '{name}' is disallowed in custom indicator sandbox.")
    if top == "math":
        return math
    if top in {"np", "numpy"}:
        return np
    if top in {"pd", "pandas"}:
        return pd
    return statistics


def _hash_ohlcv_df(df: pd.DataFrame) -> str:
    h = hashlib.sha256()
    h.update(repr(list(df.columns)).encode("utf-8"))
    h.update(repr(df.index.tolist()).encode("utf-8"))
    for col in df.columns:
        arr = np.asarray(df[col].to_numpy(dtype=np.float64))
        h.update(arr.tobytes())
    return h.hexdigest()


def normalize_ohlcv_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize column casing and return a clean finite OHLCV float64 DataFrame copy."""
    if df is None or not isinstance(df, pd.DataFrame) or len(df) == 0:
        raise ValueError("OHLCV DataFrame cannot be empty.")
    col_map: dict[Any, str] = {}
    for col in df.columns:
        low = str(col).strip().lower()
        if low in {"open", "high", "low", "close", "volume"}:
            col_map[col] = low
        elif low in {"tick_volume", "vol"} and "volume" not in col_map.values():
            col_map[col] = "volume"
    out = df.rename(columns=col_map)
    cols_dict: dict[str, np.ndarray] = {}
    for req in ("open", "high", "low", "close"):
        if req not in out.columns:
            raise ValueError(f"Missing required OHLCV column '{req}'.")
        cols_dict[req] = np.asarray(pd.to_numeric(out[req].tolist(), errors="coerce"), dtype=np.float64)
    if "volume" in out.columns:
        raw_vol = np.asarray(pd.to_numeric(out["volume"].tolist(), errors="coerce"), dtype=np.float64)
        cols_dict["volume"] = np.where(np.isnan(raw_vol), 0.0, raw_vol)
    else:
        cols_dict["volume"] = np.zeros(len(out), dtype=np.float64)
    return pd.DataFrame(cols_dict, index=out.index, dtype=np.float64)


def normalize_indicator_output(
    raw_output: Any,
    expected_len: int,
    *,
    require_unit_bounds: bool = False,
) -> dict[str, np.ndarray]:
    """Validate and coerce indicator output into named float64 vectors matching `expected_len`."""
    raw_map: dict[str, Any] = {}
    if isinstance(raw_output, Mapping):
        for k, v in raw_output.items():
            raw_map[str(k)] = v
    elif isinstance(raw_output, (pd.Series, np.ndarray, list, tuple)):
        raw_map["values"] = raw_output
    else:
        raise ValueError("Indicator `compute(df)` must return a Series/array/list or mapping of series.")

    if not raw_map:
        raise ValueError("Indicator returned empty mapping.")

    primary_key: str | None = None
    for cand in ("values", "signal", "prob_up", "probability", "score"):
        if cand in raw_map:
            primary_key = cand
            break
    if primary_key is None:
        primary_key = next(iter(raw_map))

    normalized: dict[str, np.ndarray] = {}
    for key, val in raw_map.items():
        arr: np.ndarray
        if isinstance(val, pd.Series):
            arr = np.asarray(pd.to_numeric(val.tolist(), errors="coerce"), dtype=np.float64).reshape(-1)
        elif isinstance(val, (np.ndarray, list, tuple)):
            arr = np.asarray(val, dtype=np.float64).reshape(-1)
        else:
            raise ValueError(f"Indicator output '{key}' must be a 1D array/Series/list.")
        if len(arr) != expected_len:
            raise ValueError(f"Indicator output '{key}' length {len(arr)} != input length {expected_len}.")
        if np.any(np.isinf(arr)):
            raise ValueError(f"Indicator output '{key}' contains +/-Inf values.")
        target_key = "values" if key == primary_key and key not in {"upper", "lower", "direction"} else key
        normalized[target_key] = arr

    if "values" not in normalized:
        normalized["values"] = normalized[primary_key]

    unit_check = require_unit_bounds or any(k in raw_map for k in ("prob_up", "probability", "score"))
    if unit_check:
        vals = normalized["values"]
        finite_vals = vals[np.isfinite(vals)]
        if len(finite_vals) > 0 and (float(np.min(finite_vals)) < -1e-9 or float(np.max(finite_vals)) > 1.0 + 1e-9):
            raise ValueError("Probability/unit-bounded indicator output must stay within [0.0, 1.0].")
        normalized["values"] = np.clip(vals, 0.0, 1.0)

    return normalized


def execute_custom_indicator_fresh(
    code_str: str,
    df: pd.DataFrame,
    *,
    require_unit_bounds: bool = False,
) -> dict[str, np.ndarray]:
    """Execute validated custom indicator code inside an isolated fresh namespace per call."""
    ok, err = validate_custom_indicator_ast(code_str)
    if not ok:
        raise ValueError(f"Indicator AST/security check failed: {err}")

    clean_df = normalize_ohlcv_frame(df)
    input_df = clean_df.copy(deep=True)
    before_hash = _hash_ohlcv_df(input_df)

    ns: dict[str, Any] = {
        "__builtins__": {**_SAFE_BUILTINS, "__import__": _restricted_import},
        "math": math,
        "np": np,
        "numpy": np,
        "pd": pd,
        "pandas": pd,
        "statistics": statistics,
    }
    compiled = compile(code_str, "<custom_indicator>", "exec")
    exec(compiled, ns, ns)  # noqa: S102
    compute_fn = ns.get("compute")
    if not callable(compute_fn):
        raise ValueError("Custom indicator failed to expose callable `compute(df)`.")

    raw_out = compute_fn(input_df)
    after_hash = _hash_ohlcv_df(input_df)
    if after_hash != before_hash:
        raise ValueError("Indicator mutated input DataFrame in-place (Anti-Mutation Guard triggered).")

    return normalize_indicator_output(raw_out, len(clean_df), require_unit_bounds=require_unit_bounds)


__all__ = [
    "ALLOWED_INDICATOR_IMPORTS",
    "FORBIDDEN_DATAFRAME_METHODS",
    "FORBIDDEN_INDICATOR_CALLS",
    "FRAME_ESCAPE_ATTRS",
    "MAX_INDICATOR_CODE_BYTES",
    "_restricted_import",
    "execute_custom_indicator_fresh",
    "normalize_indicator_output",
    "normalize_ohlcv_frame",
    "validate_custom_indicator_ast",
]
