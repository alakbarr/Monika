# ==============================================================================
# File: application/scheduler/_sandbox_security.py
# ==============================================================================

"""Hardened AST security checks for synthesized and user-authored Lab strategies."""

from __future__ import annotations

import ast
import symtable

MAX_STRATEGY_CODE_BYTES = 65_536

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

FORBIDDEN_CUSTOM_IMPORTS: frozenset[str] = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "socket",
        "pathlib",
        "shutil",
        "ctypes",
        "importlib",
        "pickle",
        "marshal",
        "builtins",
        "io",
        "http",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "asyncio",
        "threading",
        "multiprocessing",
        "signal",
        "inspect",
        "gc",
        "tempfile",
        "glob",
        "sqlite3",
        "sqlalchemy",
    }
)

ALLOWED_CUSTOM_IMPORTS: frozenset[str] = frozenset({"math", "numpy", "statistics"})

FORBIDDEN_CUSTOM_CALLS: frozenset[str] = frozenset(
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


def _check_custom_node(node: ast.AST) -> str | None:
    if isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)):
        return "Async constructs are disallowed in custom Lab strategies (synchronous causal evaluation only)"
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.split(".", 1)[0]
            if top not in ALLOWED_CUSTOM_IMPORTS:
                return f"Disallowed import '{alias.name}' (allowed: {sorted(ALLOWED_CUSTOM_IMPORTS)})"
    if isinstance(node, ast.ImportFrom):
        mod = (node.module or "").split(".", 1)[0]
        if node.level > 0 or mod not in ALLOWED_CUSTOM_IMPORTS:
            return f"Disallowed import from '{node.module}' (allowed: {sorted(ALLOWED_CUSTOM_IMPORTS)})"
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CUSTOM_CALLS:
            return f"Disallowed builtin call '{node.func.id}()'"
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return "global/nonlocal mutations are disallowed in custom Lab strategies"
    if isinstance(node, ast.TryStar):
        return "ExceptionGroup syntax is disallowed in custom Lab strategies"
    return None


def check_sandbox_ast_escapes(code_str: str, *, strict_custom: bool = False) -> tuple[bool, str]:
    """Validate Python code against frame/coroutine escapes, generators, and custom sandbox policy."""
    if not isinstance(code_str, str) or not code_str.strip():
        return False, "Strategy code cannot be empty"
    if len(code_str.encode("utf-8", errors="replace")) > MAX_STRATEGY_CODE_BYTES:
        return False, f"Strategy code exceeds {MAX_STRATEGY_CODE_BYTES} byte limit"

    try:
        tree = ast.parse(code_str)
    except SyntaxError as exc:
        return False, f"Syntax error: {exc.msg} (line {exc.lineno})"

    for node in ast.walk(tree):
        if isinstance(node, ast.GeneratorExp):
            return False, "Disallowed generator expression (GeneratorExp blocked to prevent frame escapes)"
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return False, "Disallowed generator yield construct (Yield/YieldFrom blocked)"
        if isinstance(node, ast.Attribute):
            if node.attr in FRAME_ESCAPE_ATTRS:
                return False, f"Disallowed attribute '{node.attr}' (frame/format escape vector)"
            if strict_custom and node.attr.startswith("_"):
                return False, f"Disallowed private/dunder attribute '{node.attr}'"
        if strict_custom:
            custom_err = _check_custom_node(node)
            if custom_err is not None:
                return False, custom_err

    if strict_custom:
        fn_defs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        if "evaluate" not in fn_defs:
            return False, "Custom strategy must define top-level `def evaluate(bars, indicators):`"
        eval_fn = fn_defs["evaluate"]
        total_pos = len(eval_fn.args.posonlyargs) + len(eval_fn.args.args)
        if total_pos < 2 and eval_fn.args.vararg is None:
            return False, "`evaluate(bars, indicators)` must accept at least 2 positional arguments"
        tbl = symtable.symtable(code_str, "<custom_strategy>", "exec")
        allowed_globals = {
            "math",
            "np",
            "numpy",
            "statistics",
            "abs",
            "all",
            "any",
            "bool",
            "dict",
            "enumerate",
            "filter",
            "float",
            "int",
            "len",
            "list",
            "map",
            "max",
            "min",
            "pow",
            "range",
            "round",
            "set",
            "sorted",
            "str",
            "sum",
            "tuple",
            "zip",
            "True",
            "False",
            "None",
            "Exception",
            "ValueError",
            "TypeError",
            "KeyError",
            "IndexError",
        }

        def _defined_in_scope(scope_tbl: symtable.SymbolTable) -> set[str]:
            return {
                s.get_name() for s in scope_tbl.get_symbols() if s.is_local() or s.is_parameter() or s.is_imported()
            }

        def _check_unresolved(scope_tbl: symtable.SymbolTable, parent_defined: set[str]) -> str | None:
            own_defined = _defined_in_scope(scope_tbl)
            known = parent_defined | own_defined | allowed_globals
            for sym in scope_tbl.get_symbols():
                name = sym.get_name()
                if (sym.is_global() or sym.is_free() or sym.is_referenced()) and name not in known:
                    return f"Undefined symbol '{name}' in {scope_tbl.get_name()}"
            for child in scope_tbl.get_children():
                child_err = _check_unresolved(child, parent_defined | own_defined)
                if child_err:
                    return child_err
            return None

        undef_err = _check_unresolved(tbl, set())
        if undef_err is not None:
            return False, undef_err

    return True, ""


__all__ = [
    "ALLOWED_CUSTOM_IMPORTS",
    "FORBIDDEN_CUSTOM_CALLS",
    "FORBIDDEN_CUSTOM_IMPORTS",
    "FRAME_ESCAPE_ATTRS",
    "MAX_STRATEGY_CODE_BYTES",
    "check_sandbox_ast_escapes",
]
