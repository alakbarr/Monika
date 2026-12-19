"""
Architecture boundary tests ensuring layer isolation and Clean Architecture invariants.
Uses import-linter and single-pass cached AST anti-smuggling checks to verify that
no forbidden layer crossings, persistence/I/O leaks, mock-detection hacks, or
financial precision violations occur.
"""

from __future__ import annotations

import ast
import functools
import io
import os
import subprocess
import sys
import tokenize
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import NamedTuple

import yaml

from tests.support.ast_index import compute_dir_manifest, load_json_cache, save_json_cache

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_ROOT = _REPO_ROOT / "src" / "monika"
_TESTS_ROOT = _REPO_ROOT / "tests"
_CORE_ROOT = _SRC_ROOT / "core"
_DOMAIN_ROOT = _SRC_ROOT / "domain"

_TRANSITIONAL_CORE_IMPORTLIB_ALLOWLIST: set[tuple[str, str]] = set()

# Transitional Phase 2 burn-down allowlists (0 importlib / 0 SQLAlchemy / 0 disk I/O in domain!)
_TRANSITIONAL_DOMAIN_IMPORTLIB_ALLOWLIST: set[tuple[str, str]] = set()
_TRANSITIONAL_DOMAIN_FORBIDDEN_IMPORTS_ALLOWLIST: set[tuple[str, str]] = set()
_TRANSITIONAL_DOMAIN_DISK_IO_ALLOWLIST: set[str] = set()
_TRANSITIONAL_DOMAIN_MOCK_DETECTION_ALLOWLIST: set[str] = set()
_TRANSITIONAL_DOMAIN_ROUND_LOT_ALLOWLIST: set[str] = set()

# Permanently locked at zero pragma-no-cover suppressions across src/monika/ and tests/.
_LEGACY_PRAGMA_NO_COVER_ALLOWLIST: frozenset[str] = frozenset()

_FORBIDDEN_DOMAIN_LIBS = frozenset(
    {
        "sqlalchemy",
        "alembic",
        "sqlite3",
        "aiohttp",
        "requests",
        "httpx",
        "MetaTrader5",
        "unittest",
    }
)
_FORBIDDEN_PATH_IO_ATTRS = frozenset(
    {
        "read_text",
        "write_text",
        "read_bytes",
        "write_bytes",
        "unlink",
        "mkdir",
    }
)
_LOT_VAR_NAMES = frozenset({"lots", "lot", "lot_size", "recommended_lots", "volume", "vol", "adjusted"})
_MOCK_LITERALS = frozenset({"MagicMock", "AsyncMock", "_mock_name"})


class _SrcSummary(NamedTuple):
    rel_src: str
    rel_repo: str
    file_name: str
    line_count: int
    has_sys_modules_shim: bool
    has_path_hijack: bool
    has_sys_modules_lookup: bool
    pragma_lines: tuple[int, ...]
    imports: tuple[tuple[int, str], ...]
    import_froms: tuple[tuple[int, str, tuple[str, ...]], ...]
    dyn_imports: tuple[tuple[int, str | None], ...]
    disk_io_calls: tuple[tuple[int, str], ...]
    risk_float_decimals: tuple[tuple[int, str], ...]
    risk_lot_rounds: tuple[tuple[int, str], ...]
    flagged_literals: tuple[tuple[int, str], ...]
    naive_now_lines: tuple[int, ...]
    utcnow_hits: tuple[tuple[int, str], ...]
    print_lines: tuple[int, ...]
    bad_excepts: tuple[tuple[int, str], ...]
    sys_modules_attr_count: int
    mixin_classes: tuple[tuple[int, str], ...]
    cancelled_swallows: tuple[int, ...]


class _TestSummary(NamedTuple):
    rel_repo: str
    pragma_lines: tuple[int, ...]
    bad_fixture_names: tuple[tuple[int, str], ...]
    zero_assert_tests: tuple[tuple[int, str], ...]
    priv_patches: tuple[tuple[int, str], ...]
    sleep_lines: tuple[int, ...]


def _dotted_name(node: ast.AST) -> str:
    """Fast pure-AST dotted name resolver avoiding expensive ast.unparse() on hot paths."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    if isinstance(node, ast.Call):
        return _dotted_name(node.func)
    return ""


def _pragma_lines_in_text(text: str) -> tuple[int, ...]:
    if "pragma: no cover" not in text:
        return ()
    return tuple(
        tok.start[0]
        for tok in tokenize.generate_tokens(io.StringIO(text).readline)
        if tok.type == tokenize.COMMENT and "pragma: no cover" in tok.string
    )


def _find_cancelled_swallows(tree: ast.AST, text: str) -> tuple[int, ...]:
    if "BaseException" not in text or "async " not in text:
        return ()
    hits: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        fn_has_cancel_call = False
        try_nodes: list[ast.Try] = []
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "cancel":
                fn_has_cancel_call = True
            elif isinstance(sub, ast.Try):
                try_nodes.append(sub)
        if fn_has_cancel_call or not try_nodes:
            continue
        for sub in try_nodes:
            for handler in sub.handlers:
                if not (isinstance(handler.type, ast.Name) and handler.type.id == "BaseException"):
                    continue
                safe_handled = False
                for hnode in ast.walk(handler):
                    if isinstance(hnode, ast.Raise) or (
                        isinstance(hnode, ast.Call)
                        and isinstance(hnode.func, ast.Attribute)
                        and hnode.func.attr == "set_exception"
                    ):
                        safe_handled = True
                        break
                if not safe_handled:
                    hits.append(handler.lineno)
    return tuple(hits)


def _parse_and_summarize_src_file(args: tuple[Path, Path, Path]) -> _SrcSummary:
    py_file, src_root, repo_root = args
    text = py_file.read_text(encoding="utf-8", errors="replace")
    rel_src = py_file.relative_to(src_root).as_posix()
    rel_repo = py_file.relative_to(repo_root).as_posix()
    tree = ast.parse(text, filename=str(py_file))

    is_domain = rel_src.startswith("domain/")
    is_risk = rel_src.startswith("domain/risk/")
    is_cli = rel_src.startswith("interfaces/cli/")

    imports: list[tuple[int, str]] = []
    import_froms: list[tuple[int, str, tuple[str, ...]]] = []
    dyn_imports: list[tuple[int, str | None]] = []
    disk_io_calls: list[tuple[int, str]] = []
    risk_float_decimals: list[tuple[int, str]] = []
    risk_lot_rounds: list[tuple[int, str]] = []
    flagged_literals: list[tuple[int, str]] = []
    naive_now_lines: list[int] = []
    utcnow_hits: list[tuple[int, str]] = []
    print_lines: list[int] = []
    bad_excepts: list[tuple[int, str]] = []
    sys_modules_attr_count = 0
    mixin_classes: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if (
                (isinstance(func, ast.Attribute) and func.attr == "import_module")
                or (isinstance(func, ast.Name) and func.id == "__import__")
            ) and node.args:
                arg0 = node.args[0]
                target = arg0.value if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) else None
                dyn_imports.append((node.lineno, target))

            if is_domain:
                is_open = isinstance(func, ast.Name) and func.id == "open"
                is_fsync = isinstance(func, ast.Attribute) and func.attr == "fsync"
                is_path_io = isinstance(func, ast.Attribute) and func.attr in _FORBIDDEN_PATH_IO_ATTRS
                if is_open or is_fsync or is_path_io:
                    call_name = func.id if isinstance(func, ast.Name) else f".{func.attr}"
                    disk_io_calls.append((node.lineno, call_name))

                if is_risk and isinstance(func, ast.Name) and node.args:
                    if func.id == "Decimal" and isinstance(node.args[0], ast.Constant):
                        if isinstance(node.args[0].value, float):
                            risk_float_decimals.append((node.lineno, repr(node.args[0].value)))
                    elif func.id == "round" and isinstance(node.args[0], ast.Name):
                        if node.args[0].id in _LOT_VAR_NAMES:
                            risk_lot_rounds.append((node.lineno, node.args[0].id))

            if isinstance(func, ast.Attribute):
                if (
                    func.attr == "now"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "datetime"
                    and not node.args
                    and not node.keywords
                ):
                    naive_now_lines.append(node.lineno)
                elif func.attr == "utcnow":
                    utcnow_hits.append((node.lineno, "call"))
            elif not is_cli and isinstance(func, ast.Name) and func.id == "print":
                print_lines.append(node.lineno)

        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))

        elif isinstance(node, ast.ImportFrom) and node.module:
            names = tuple(a.name for a in node.names)
            import_froms.append((node.lineno, node.module, names))
            if node.module == "datetime" and "utcnow" in names:
                utcnow_hits.append((node.lineno, "import"))

        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if "unittest.mock" in val or val in _MOCK_LITERALS or "PYTEST_CURRENT_TEST" in val:
                flagged_literals.append((node.lineno, val))

        elif isinstance(node, ast.ExceptHandler):
            if node.type is None:
                bad_excepts.append((node.lineno, "bare"))
            elif len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                bad_excepts.append((node.lineno, "pass"))

        elif (
            isinstance(node, ast.Attribute)
            and node.attr == "modules"
            and isinstance(node.value, ast.Name)
            and node.value.id == "sys"
        ):
            sys_modules_attr_count += 1

        elif isinstance(node, ast.ClassDef) and "Mixin" in node.name:
            mixin_classes.append((node.lineno, node.name))

    return _SrcSummary(
        rel_src=rel_src,
        rel_repo=rel_repo,
        file_name=py_file.name,
        line_count=len(text.splitlines()),
        has_sys_modules_shim="sys.modules[__name__]" in text,
        has_path_hijack="__path__" in text and "__path__ =" in text,
        has_sys_modules_lookup="sys.modules[" in text or "sys.modules.get(" in text,
        pragma_lines=_pragma_lines_in_text(text),
        imports=tuple(imports),
        import_froms=tuple(import_froms),
        dyn_imports=tuple(dyn_imports),
        disk_io_calls=tuple(disk_io_calls),
        risk_float_decimals=tuple(risk_float_decimals),
        risk_lot_rounds=tuple(risk_lot_rounds),
        flagged_literals=tuple(flagged_literals),
        naive_now_lines=tuple(naive_now_lines),
        utcnow_hits=tuple(utcnow_hits),
        print_lines=tuple(print_lines),
        bad_excepts=tuple(bad_excepts),
        sys_modules_attr_count=sys_modules_attr_count,
        mixin_classes=tuple(mixin_classes),
        cancelled_swallows=_find_cancelled_swallows(tree, text),
    )


def _summarize_src_chunk(chunk: list[tuple[Path, Path, Path]]) -> list[_SrcSummary]:
    return [_parse_and_summarize_src_file(item) for item in chunk]


def _parse_and_summarize_test_file(args: tuple[Path, Path]) -> _TestSummary:
    py_file, repo_root = args
    text = py_file.read_text(encoding="utf-8", errors="replace")
    rel_repo = py_file.relative_to(repo_root).as_posix()
    tree = ast.parse(text, filename=rel_repo)

    bad_fixture_names: list[tuple[int, str]] = []
    zero_assert_tests: list[tuple[int, str]] = []
    priv_patches: list[tuple[int, str]] = []
    sleep_lines: list[int] = []

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            is_fixture = any("fixture" in (_dotted_name(dec) or ast.unparse(dec)) for dec in node.decorator_list)
            if is_fixture and node.name.startswith("test_"):
                bad_fixture_names.append((node.lineno, node.name))
            elif node.name.startswith("test_") and not is_fixture:
                has_assert = False
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Assert):
                        has_assert = True
                        break
                    if isinstance(sub, ast.Call):
                        fn_name = _dotted_name(sub.func) or ast.unparse(sub.func)
                        if any(tok in fn_name for tok in ("assert", "raises", "fail", "allclose", "testing")):
                            has_assert = True
                            break
                if not has_assert:
                    zero_assert_tests.append((node.lineno, node.name))
        elif isinstance(node, ast.Call):
            fn_str = _dotted_name(node.func)
            if fn_str in ("patch", "mock.patch", "unittest.mock.patch"):
                target = node.args[0] if node.args else None
                if isinstance(target, ast.Constant) and isinstance(target.value, str):
                    if "._" in target.value or target.value.startswith("_"):
                        priv_patches.append((node.lineno, f"patch({target.value!r})"))
            elif fn_str in ("patch.object", "mock.patch.object", "unittest.mock.patch.object"):
                target = node.args[1] if len(node.args) >= 2 else None
                if target is None:
                    for kw in node.keywords:
                        if kw.arg == "attribute":
                            target = kw.value
                if isinstance(target, ast.Constant) and isinstance(target.value, str):
                    if target.value.startswith("_"):
                        priv_patches.append((node.lineno, f"patch.object(..., {target.value!r})"))
            elif fn_str == "time.sleep":
                sleep_lines.append(node.lineno)

    return _TestSummary(
        rel_repo=rel_repo,
        pragma_lines=_pragma_lines_in_text(text),
        bad_fixture_names=tuple(bad_fixture_names),
        zero_assert_tests=tuple(zero_assert_tests),
        priv_patches=tuple(priv_patches),
        sleep_lines=tuple(sleep_lines),
    )


def _summarize_test_chunk(chunk: list[tuple[Path, Path]]) -> list[_TestSummary]:
    return [_parse_and_summarize_test_file(item) for item in chunk]


def _can_use_process_pool(item_count: int) -> bool:
    return item_count >= 128 and not os.environ.get("PYTEST_XDIST_WORKER")


def _chunked(seq: list, chunks: int) -> list[list]:
    step = max(1, (len(seq) + chunks - 1) // chunks)
    return [seq[i : i + step] for i in range(0, len(seq), step)]


def _serialize_summary(obj: _SrcSummary | _TestSummary) -> list[object]:
    return [list(v) if isinstance(v, tuple) else v for v in obj]


def _deserialize_src_summary(row: list[object]) -> _SrcSummary:
    return _SrcSummary(
        rel_src=str(row[0]),
        rel_repo=str(row[1]),
        file_name=str(row[2]),
        line_count=int(row[3]),
        has_sys_modules_shim=bool(row[4]),
        has_path_hijack=bool(row[5]),
        has_sys_modules_lookup=bool(row[6]),
        pragma_lines=tuple(int(x) for x in row[7]),
        imports=tuple((int(x[0]), str(x[1])) for x in row[8]),
        import_froms=tuple((int(x[0]), str(x[1]), int(x[2]), tuple(str(n) for n in x[3])) for x in row[9]),
        dyn_imports=tuple((int(x[0]), str(x[1])) for x in row[10]),
        disk_io_calls=tuple((int(x[0]), str(x[1])) for x in row[11]),
        risk_float_decimals=tuple((int(x[0]), str(x[1])) for x in row[12]),
        risk_lot_rounds=tuple(int(x) for x in row[13]),
        flagged_literals=tuple((int(x[0]), str(x[1])) for x in row[14]),
        naive_now_lines=tuple(int(x) for x in row[15]),
        utcnow_hits=tuple(int(x) for x in row[16]),
        print_lines=tuple(int(x) for x in row[17]),
        bad_excepts=tuple((int(x[0]), str(x[1])) for x in row[18]),
        sys_modules_attr_count=int(row[19]),
        mixin_classes=tuple((int(x[0]), str(x[1])) for x in row[20]),
        cancelled_swallows=tuple(int(x) for x in row[21]),
    )


def _deserialize_test_summary(row: list[object]) -> _TestSummary:
    return _TestSummary(
        rel_repo=str(row[0]),
        pragma_lines=tuple(int(x) for x in row[1]),
        bad_fixture_names=tuple((int(x[0]), str(x[1])) for x in row[2]),
        zero_assert_tests=tuple((int(x[0]), str(x[1])) for x in row[3]),
        priv_patches=tuple((int(x[0]), str(x[1])) for x in row[4]),
        sleep_lines=tuple(int(x) for x in row[5]),
    )


@functools.lru_cache(maxsize=1)
def _get_src_summaries() -> tuple[_SrcSummary, ...]:
    """Parse and summarize every module under src/monika/ once across all workers via manifest JSON cache."""
    manifest, py_files = compute_dir_manifest(_SRC_ROOT, "*.py", extra_salts=(Path(__file__),))
    cached = load_json_cache("layer_src_summaries", manifest)
    if isinstance(cached, list):
        try:
            return tuple(_deserialize_src_summary(row) for row in cached)
        except IndexError, TypeError, ValueError:
            pass

    items = [(py_file, _SRC_ROOT, _REPO_ROOT) for py_file in py_files]
    summaries: tuple[_SrcSummary, ...] | None = None
    if _can_use_process_pool(len(items)):
        workers = min(8, os.cpu_count() or 4)
        try:
            results: list[_SrcSummary] = []
            with ProcessPoolExecutor(max_workers=workers) as pool:
                for part in pool.map(_summarize_src_chunk, _chunked(items, workers)):
                    results.extend(part)
            summaries = tuple(results)
        except OSError, PermissionError, RuntimeError, ImportError:
            pass
    if summaries is None:
        summaries = tuple(_parse_and_summarize_src_file(item) for item in items)
    save_json_cache("layer_src_summaries", manifest, [_serialize_summary(s) for s in summaries])
    return summaries


@functools.lru_cache(maxsize=None)
def _get_src_summaries_in(prefix: str) -> tuple[_SrcSummary, ...]:
    """Return summarized modules under a specific src/monika/ subpackage by slicing the single cached index."""
    all_summaries = _get_src_summaries()
    if not prefix:
        return all_summaries
    norm = prefix.rstrip("/") + "/"
    return tuple(s for s in all_summaries if s.rel_src.startswith(norm))


@functools.lru_cache(maxsize=1)
def _get_test_summaries() -> tuple[_TestSummary, ...]:
    """Parse and summarize every test_*.py module under tests/ once across all workers via manifest JSON cache."""
    manifest, py_files = compute_dir_manifest(_TESTS_ROOT, "test_*.py", extra_salts=(Path(__file__),))
    cached = load_json_cache("layer_test_summaries", manifest)
    if isinstance(cached, list):
        try:
            return tuple(_deserialize_test_summary(row) for row in cached)
        except IndexError, TypeError, ValueError:
            pass

    items = [(py_file, _REPO_ROOT) for py_file in py_files]
    summaries: tuple[_TestSummary, ...] | None = None
    if _can_use_process_pool(len(items)):
        workers = min(8, os.cpu_count() or 4)
        try:
            results: list[_TestSummary] = []
            with ProcessPoolExecutor(max_workers=workers) as pool:
                for part in pool.map(_summarize_test_chunk, _chunked(items, workers)):
                    results.extend(part)
            summaries = tuple(results)
        except OSError, PermissionError, RuntimeError, ImportError:
            pass
    if summaries is None:
        summaries = tuple(_parse_and_summarize_test_file(item) for item in items)
    save_json_cache("layer_test_summaries", manifest, [_serialize_summary(s) for s in summaries])
    return summaries


def _src_under(prefix: str) -> list[tuple[str, _SrcSummary]]:
    summaries = _get_src_summaries()
    return [(m.rel_src[len(prefix) :], m) for m in summaries if m.rel_src.startswith(prefix)]


def test_import_linter_contracts():
    """Verify that all architectural layer contracts defined in .importlinter pass."""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from importlinter.cli import lint_imports_command; sys.exit(lint_imports_command())",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    assert result.returncode == 0, f"Import Linter failed:\n{result.stdout}\n{result.stderr}"


def test_core_has_no_dynamic_outer_layer_imports():
    """Block importlib.import_module('monika.*') / __import__('monika.*') smuggling inside core/."""
    assert _CORE_ROOT.is_dir(), f"Missing core directory: {_CORE_ROOT}"

    violations: list[str] = []
    outer_prefixes = ("monika.domain", "monika.application", "monika.infrastructure", "monika.interfaces")

    for rel, mod in _src_under("core/"):
        for lineno, target in mod.dyn_imports:
            if target is not None:
                if target.startswith(outer_prefixes) and (rel, target) not in _TRANSITIONAL_CORE_IMPORTLIB_ALLOWLIST:
                    violations.append(f"{rel}:{lineno} dynamic import of '{target}'")
            else:
                violations.append(f"{rel}:{lineno} non-literal dynamic import call forbidden in core/")

    assert not violations, "Forbidden dynamic outer-layer import(s) found in monika.core:\n" + "\n".join(violations)


def test_domain_has_no_dynamic_outer_layer_imports():
    """Block importlib.import_module / __import__ smuggling to outer layers inside domain/."""
    assert _DOMAIN_ROOT.is_dir(), f"Missing domain directory: {_DOMAIN_ROOT}"

    violations: list[str] = []
    outer_prefixes = ("monika.application", "monika.infrastructure", "monika.interfaces")

    for rel, mod in _src_under("domain/"):
        for lineno, target in mod.dyn_imports:
            if target is not None:
                if target.startswith(outer_prefixes) and (rel, target) not in _TRANSITIONAL_DOMAIN_IMPORTLIB_ALLOWLIST:
                    violations.append(f"{rel}:{lineno} dynamic import of '{target}'")
            elif (rel, "<dynamic>") not in _TRANSITIONAL_DOMAIN_IMPORTLIB_ALLOWLIST:
                violations.append(f"{rel}:{lineno} non-literal dynamic import call forbidden in domain/")

    assert not violations, "Forbidden dynamic outer-layer import(s) found in monika.domain:\n" + "\n".join(violations)


def test_domain_has_no_persistence_network_or_disk_io():
    """Block SQLAlchemy/network/broker imports and direct filesystem I/O inside domain/."""
    assert _DOMAIN_ROOT.is_dir(), f"Missing domain directory: {_DOMAIN_ROOT}"

    import_violations: list[str] = []
    io_violations: list[str] = []

    for rel, mod in _src_under("domain/"):
        for lineno, imported_name in mod.imports:
            top = imported_name.split(".")[0]
            if top in _FORBIDDEN_DOMAIN_LIBS and (rel, top) not in _TRANSITIONAL_DOMAIN_FORBIDDEN_IMPORTS_ALLOWLIST:
                import_violations.append(f"{rel}:{lineno} import {imported_name}")
        for lineno, module_name, _ in mod.import_froms:
            top = module_name.split(".")[0]
            if top in _FORBIDDEN_DOMAIN_LIBS and (rel, top) not in _TRANSITIONAL_DOMAIN_FORBIDDEN_IMPORTS_ALLOWLIST:
                import_violations.append(f"{rel}:{lineno} from {module_name} import ...")
        if rel not in _TRANSITIONAL_DOMAIN_DISK_IO_ALLOWLIST:
            for lineno, call_name in mod.disk_io_calls:
                io_violations.append(f"{rel}:{lineno} direct disk I/O call '{call_name}'")

    all_v = import_violations + io_violations
    assert not all_v, "Forbidden persistence/network/disk-I/O found in monika.domain:\n" + "\n".join(all_v)


def test_domain_has_no_mock_detection():
    """Block production code in domain/ from inspecting unittest.mock / MagicMock / AsyncMock."""
    assert _DOMAIN_ROOT.is_dir(), f"Missing domain directory: {_DOMAIN_ROOT}"

    violations: list[str] = []
    forbidden_tokens = ("unittest.mock", "MagicMock", "AsyncMock")

    for rel, mod in _src_under("domain/"):
        if rel in _TRANSITIONAL_DOMAIN_MOCK_DETECTION_ALLOWLIST:
            continue
        for lineno, val in mod.flagged_literals:
            if any(tok in val for tok in forbidden_tokens):
                violations.append(f"{rel}:{lineno} mock detection literal {val!r}")

    assert not violations, "Forbidden mock-detection logic found in monika.domain:\n" + "\n".join(violations)


def test_domain_risk_financial_math_hygiene():
    """Block Decimal(float_literal) and round(lots, ...) in monika.domain.risk."""
    risk_root = _DOMAIN_ROOT / "risk"
    assert risk_root.is_dir(), f"Missing risk directory: {risk_root}"

    violations: list[str] = []
    for rel, mod in _src_under("domain/risk/"):
        domain_rel = f"risk/{rel}"
        for lineno, literal_repr in mod.risk_float_decimals:
            violations.append(f"{domain_rel}:{lineno} Decimal({literal_repr}) must use str literal")
        if domain_rel not in _TRANSITIONAL_DOMAIN_ROUND_LOT_ALLOWLIST:
            for lineno, var_name in mod.risk_lot_rounds:
                violations.append(f"{domain_rel}:{lineno} round({var_name}, ...) violates ROUND_DOWN rule")

    assert not violations, "Financial math hygiene violations in monika.domain.risk:\n" + "\n".join(violations)


def test_infrastructure_has_no_smuggling_mock_hacks_or_runtime_artifacts():
    """Enforce zero importlib outer-layer smuggling, unittest.mock checks, split-brain shims, or runtime files in Fase 5 infra."""
    infra_root = _SRC_ROOT / "infrastructure"
    assert infra_root.is_dir(), f"Missing infrastructure directory: {infra_root}"

    fase5_subpackages = frozenset(
        {
            "providers",
            "llm",
            "api",
            "auth",
            "credentials",
            "data_ingestion",
            "mcp",
            "sandboxes",
            "browser",
            "lsp",
            "ml",
        }
    )
    violations: list[str] = []

    for rel, mod in _src_under("infrastructure/"):
        for lineno, target in mod.dyn_imports:
            if target is not None and target.startswith(("monika.application", "monika.interfaces")):
                violations.append(f"{rel}:{lineno} dynamic outer import '{target}'")
        for lineno, val in mod.flagged_literals:
            if "unittest.mock" in val:
                violations.append(f"{rel}:{lineno} mock-detection string {val!r}")

        top_pkg = rel.split("/", 1)[0]
        if top_pkg in fase5_subpackages:
            if mod.has_sys_modules_shim:
                violations.append(f"{rel}: forbidden sys.modules[__name__] split-brain assignment")
            if mod.has_path_hijack:
                violations.append(f"{rel}: forbidden __path__ hijacking")

    runtime_data_dir = infra_root / "data_ingestion" / "data"
    if runtime_data_dir.exists():
        leaked = [p.relative_to(infra_root).as_posix() for p in runtime_data_dir.rglob("*") if p.is_file()]
        if leaked:
            violations.append(f"Runtime artifact files leaked inside src/ tree: {leaked}")

    assert not violations, "Infrastructure hygiene/layer smuggling violations:\n" + "\n".join(violations)


def test_application_layer_architecture_guards():
    """Verify application layer invariants: no interface smuggling, no sys.modules hacks, no mock-sniffing, no leaked runtime dirs."""
    app_root = _SRC_ROOT / "application"
    assert app_root.is_dir(), f"Missing application directory: {app_root}"

    violations: list[str] = []
    for sub in ("data", "logs"):
        leaked_dir = app_root / sub
        if leaked_dir.exists():
            leaked_files = [p.relative_to(app_root).as_posix() for p in leaked_dir.rglob("*") if p.is_file()]
            if leaked_files:
                violations.append(f"Leaked runtime artifacts inside application/{sub}: {leaked_files}")

    sys_mod_guarded = frozenset(
        {
            "main.py",
            "execution/service/order_executor.py",
            "execution/service/position_synchronizer.py",
            "execution/service/risk_evaluator.py",
            "execution/service/emergency_manager.py",
        }
    )

    for rel, mod in _src_under("application/"):
        if rel in sys_mod_guarded and mod.has_sys_modules_lookup:
            violations.append(f"{rel}: forbidden sys.modules lookup/proxy hack")
        for lineno, target in mod.dyn_imports:
            if target is not None and target.startswith("monika.interfaces"):
                violations.append(f"{rel}:{lineno} dynamic interface smuggling '{target}'")
        for lineno, val in mod.flagged_literals:
            if val in _MOCK_LITERALS:
                violations.append(f"{rel}:{lineno} forbidden mock-sniffing literal {val!r}")

    assert not violations, "Application layer architecture guard violations:\n" + "\n".join(violations)


def test_five_layer_no_dynamic_smuggling_and_application_isolation():
    """Enforce PR R3.6 5-layer isolation & anti-smuggling invariants across core, domain, application, infrastructure, and interfaces."""
    violations: list[str] = []

    app_forbidden_prefixes = (
        "monika.infrastructure",
        "monika.interfaces",
        "sqlalchemy",
        "aiosqlite",
        "asyncpg",
        "MetaTrader5",
    )
    app_forbidden_tops = frozenset({"sqlalchemy", "aiosqlite", "asyncpg", "MetaTrader5"})
    iface_forbidden_prefixes = ("monika.infrastructure", "sqlalchemy", "sqlite3", "aiosqlite", "alembic", "MetaTrader5")
    iface_surfaces = frozenset({"cli", "dashboard", "telegram", "gateway"})
    allowed_dynamic_app_files = frozenset(
        {
            "analysis/tools/registry.py",
            "analysis/tools/unified_registry.py",
            "governance/run_manifest.py",
            "plugins/engine/engine.py",
        }
    )

    for rel, mod in _src_under("application/"):
        if rel == "bootstrap.py":
            continue
        for lineno, imported_name in mod.imports:
            top = imported_name.split(".")[0]
            if imported_name.startswith(("monika.infrastructure", "monika.interfaces")) or top in app_forbidden_tops:
                violations.append(f"application/{rel}:{lineno} forbidden import '{imported_name}'")
        for lineno, module_name, _ in mod.import_froms:
            top = module_name.split(".")[0]
            if module_name.startswith(("monika.infrastructure", "monika.interfaces")) or top in app_forbidden_tops:
                violations.append(f"application/{rel}:{lineno} forbidden from '{module_name}'")
        if rel not in allowed_dynamic_app_files:
            for lineno, target in mod.dyn_imports:
                if target is not None:
                    if target.startswith(app_forbidden_prefixes):
                        violations.append(f"application/{rel}:{lineno} forbidden dynamic import '{target}'")
                else:
                    violations.append(f"application/{rel}:{lineno} non-literal dynamic import forbidden")

    for rel, mod in _src_under("interfaces/"):
        own_surface = rel.split("/", 1)[0] if "/" in rel else ""
        candidates: list[tuple[int, str]] = list(mod.imports)
        candidates.extend((lineno, module_name) for lineno, module_name, _ in mod.import_froms)
        for lineno, target in mod.dyn_imports:
            if target is not None:
                candidates.append((lineno, target))
            elif not rel.startswith("cli/"):
                violations.append(f"interfaces/{rel}:{lineno} non-literal dynamic import forbidden")

        for lineno, imported_mod in candidates:
            if imported_mod.startswith(iface_forbidden_prefixes):
                violations.append(f"interfaces/{rel}:{lineno} forbidden infra/driver import '{imported_mod}'")
            if own_surface in iface_surfaces and imported_mod.startswith("monika.interfaces."):
                parts = imported_mod.split(".")
                target_surface = parts[2] if len(parts) > 2 else ""
                if target_surface in iface_surfaces and target_surface != own_surface:
                    violations.append(
                        f"interfaces/{rel}:{lineno} forbidden cross-surface import '{own_surface}' -> '{target_surface}'"
                    )
            if imported_mod == "monika.interfaces.runtime_wiring" or imported_mod.startswith(
                "monika.interfaces.runtime_wiring."
            ):
                if rel != "cli/commands/daemon_runner.py":
                    violations.append(
                        f"interfaces/{rel}:{lineno} only cli/commands/daemon_runner.py may import runtime_wiring"
                    )

    assert not violations, "5-layer strict isolation / anti-smuggling violations:\n" + "\n".join(violations[:50])


test_application_fase6_architecture_guards = test_application_layer_architecture_guards


def test_runtime_hygiene_ast_ratchet_guards():
    """Enforce PR R1.7 runtime hygiene across all of src/monika/:
    - 0 unittest.mock imports or literals
    - 0 PYTEST_CURRENT_TEST literals
    - 0 naive datetime.now() calls (without tz argument)
    - 0 non-CLI print() calls outside interfaces/cli/
    - 0 bare except: or except ...: pass handlers
    - sys.modules usage ratcheted <= 45 and zero cross-layer CLI/pytest sniffing
    """
    violations: list[str] = []
    sys_modules_count = 0

    for mod in _get_src_summaries():
        rel = mod.rel_src
        for lineno, imported_name in mod.imports:
            if imported_name == "unittest.mock" or imported_name.startswith("unittest.mock."):
                violations.append(f"{rel}:{lineno} forbidden import {imported_name}")
        for lineno, module_name, names in mod.import_froms:
            if module_name == "unittest.mock" or module_name.startswith("unittest.mock."):
                violations.append(f"{rel}:{lineno} forbidden from {module_name} import ...")
            elif module_name == "unittest" and "mock" in names:
                violations.append(f"{rel}:{lineno} forbidden from unittest import mock")
        for lineno, val in mod.flagged_literals:
            if "unittest.mock" in val:
                violations.append(f"{rel}:{lineno} forbidden unittest.mock literal {val!r}")
            if val in _MOCK_LITERALS:
                violations.append(f"{rel}:{lineno} forbidden mock-detection literal {val!r}")
            if "PYTEST_CURRENT_TEST" in val:
                violations.append(f"{rel}:{lineno} forbidden PYTEST_CURRENT_TEST literal")
        for lineno in mod.naive_now_lines:
            violations.append(f"{rel}:{lineno} forbidden naive datetime.now() without timezone")
        for lineno in mod.print_lines:
            violations.append(f"{rel}:{lineno} forbidden non-CLI print() call")
        for lineno, kind in mod.bad_excepts:
            if kind == "bare":
                violations.append(f"{rel}:{lineno} forbidden bare except:")
            else:
                violations.append(f"{rel}:{lineno} forbidden silent except ...: pass")
        sys_modules_count += mod.sys_modules_attr_count

    if sys_modules_count > 45:
        violations.append(f"sys.modules usage count ({sys_modules_count}) exceeded R1.7 ratchet ceiling (45)")

    assert not violations, "PR R1.7 runtime hygiene AST violations:\n" + "\n".join(violations[:50])


_LEGACY_PRE_R3_PORT_FILES: frozenset[str] = frozenset(
    {
        "__init__.py",
        "analysis_repository.py",
        "backtest_port.py",
        "benchmark_repository.py",
        "llm.py",
        "llm_hooks.py",
        "macro_data_port.py",
        "market_data.py",
        "mcp.py",
        "memory_store_port.py",
        "notifier.py",
        "repository.py",
        "risk_ports.py",
        "runtime_ports.py",
        "sandbox_port.py",
    }
)

_FORBIDDEN_PORT_INFRA_TOKENS: tuple[str, ...] = (
    "mt5",
    "sqlalchemy",
    "sqlite_checkpointer",
    "async_session",
    "session_scope",
    "session_factory",
    "safe_commit",
    "get_repository",
)


def _annotation_is_raw_any(node: ast.expr | None) -> bool:
    """Return True if a return annotation is `Any`, `Optional[Any]`, or `Any | None`."""
    if node is None:
        return False
    if isinstance(node, ast.Name) and node.id == "Any":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "Any":
        return True
    if isinstance(node, ast.Subscript):
        base = node.value
        if (isinstance(base, ast.Name) and base.id == "Optional") or (
            isinstance(base, ast.Attribute) and base.attr == "Optional"
        ):
            return _annotation_is_raw_any(node.slice)
        if (isinstance(base, ast.Name) and base.id == "Union") or (
            isinstance(base, ast.Attribute) and base.attr == "Union"
        ):
            if isinstance(node.slice, ast.Tuple):
                return any(_annotation_is_raw_any(elt) for elt in node.slice.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _annotation_is_raw_any(node.left) or _annotation_is_raw_any(node.right)
    return False


def test_domain_ports_strict_typing_and_no_global_singletons():
    """Enforce PR R3.1 architectural contract on canonical and newly created `domain/ports/` modules."""
    ports_root = _DOMAIN_ROOT / "ports"
    assert ports_root.is_dir(), f"Missing domain/ports directory: {ports_root}"

    violations: list[str] = []

    for py_file in sorted(ports_root.glob("*.py")):
        rel = py_file.relative_to(ports_root).as_posix()
        if rel in _LEGACY_PRE_R3_PORT_FILES:
            continue

        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if (
                        isinstance(tgt, ast.Name)
                        and tgt.id.startswith("_")
                        and tgt.id.endswith(("_PORT", "_FACTORY", "_LOADER", "_REGISTRY", "_INSTANCE"))
                    ):
                        violations.append(f"{rel}:{stmt.lineno} forbidden mutable module singleton '{tgt.id}'")
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                name = stmt.target.id
                if name.startswith("_") and name.endswith(("_PORT", "_FACTORY", "_LOADER", "_REGISTRY", "_INSTANCE")):
                    violations.append(f"{rel}:{stmt.lineno} forbidden mutable module singleton '{name}'")
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if (stmt.name.startswith("register_") and stmt.name.endswith(("_port", "_factory", "_loader"))) or (
                    stmt.name.startswith("get_") and stmt.name.endswith(("_port", "_loader", "_unit_of_work"))
                ):
                    violations.append(f"{rel}:{stmt.lineno} forbidden global port service-locator '{stmt.name}'")
                if _annotation_is_raw_any(stmt.returns):
                    violations.append(f"{rel}:{stmt.lineno} forbidden untyped `-> Any` return on '{stmt.name}'")
            elif isinstance(stmt, ast.ClassDef):
                for item in stmt.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if _annotation_is_raw_any(item.returns):
                            violations.append(
                                f"{rel}:{item.lineno} forbidden untyped `-> Any` return on '{stmt.name}.{item.name}'"
                            )
                        lowered_name = item.name.lower()
                        for tok in _FORBIDDEN_PORT_INFRA_TOKENS:
                            if tok in lowered_name:
                                violations.append(
                                    f"{rel}:{item.lineno} infrastructure leakage token '{tok}' in '{stmt.name}.{item.name}'"
                                )
                        for arg in (*item.args.args, *item.args.kwonlyargs):
                            lowered_arg = arg.arg.lower()
                            for tok in _FORBIDDEN_PORT_INFRA_TOKENS:
                                if tok in lowered_arg:
                                    violations.append(
                                        f"{rel}:{item.lineno} infrastructure leakage token '{tok}' in param '{arg.arg}' of '{stmt.name}.{item.name}'"
                                    )

    assert not violations, "Domain port strict typing / zero-singleton guard violations:\n" + "\n".join(violations)


def test_r5_god_module_ceiling_and_zero_mixin_classes():
    """Enforce PR R5.1-R5.4 permanent architectural invariants across src/monika/."""
    loc_violations: list[str] = []
    mixin_violations: list[str] = []

    if _get_src_summaries.cache_info().currsize > 0:
        for mod in _get_src_summaries():
            rel = mod.rel_src
            if mod.file_name != "0001_initial_schema.py" and mod.line_count > 800:
                loc_violations.append(f"{rel}: {mod.line_count} physical lines (max 800)")
            for lineno, cls_name in mod.mixin_classes:
                mixin_violations.append(f"{rel}:{lineno} forbidden Mixin class definition '{cls_name}'")
    else:
        for py_file in sorted(_SRC_ROOT.rglob("*.py")):
            text = py_file.read_text(encoding="utf-8", errors="replace")
            rel = py_file.relative_to(_SRC_ROOT).as_posix()
            line_count = len(text.splitlines())
            if py_file.name != "0001_initial_schema.py" and line_count > 800:
                loc_violations.append(f"{rel}: {line_count} physical lines (max 800)")
            if "Mixin" in text:
                tree = ast.parse(text, filename=str(py_file))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ClassDef) and "Mixin" in node.name:
                        mixin_violations.append(f"{rel}:{node.lineno} forbidden Mixin class definition '{node.name}'")

    assert not loc_violations, "God-module >800 LOC ceiling violations in src/monika:\n" + "\n".join(loc_violations)
    assert not mixin_violations, "Forbidden *Mixin class definitions in src/monika:\n" + "\n".join(mixin_violations)


def test_r6_test_honesty_ast_guards():
    """Enforce PR R6.2 test honesty invariants across tests/."""
    priv_violations: list[str] = []
    fixture_violations: list[str] = []
    sleep_violations: list[str] = []
    zero_assert_violations: list[str] = []

    for mod in _get_test_summaries():
        rel = mod.rel_repo
        for lineno, desc in mod.priv_patches:
            priv_violations.append(f"{rel}:{lineno} {desc}")
        for lineno, fn_name in mod.bad_fixture_names:
            fixture_violations.append(f"{rel}:{lineno} fixture '{fn_name}' starts with test_")
        for lineno in mod.sleep_lines:
            sleep_violations.append(f"{rel}:{lineno} bare time.sleep() call")
        for lineno, fn_name in mod.zero_assert_tests:
            zero_assert_violations.append(f"{rel}:{lineno} zero-assertion test '{fn_name}'")

    assert not priv_violations, "Forbidden private-symbol patches in tests/:\n" + "\n".join(priv_violations)
    assert not fixture_violations, "Forbidden test_* fixture names in tests/:\n" + "\n".join(fixture_violations)
    assert not sleep_violations, "Forbidden bare time.sleep() in tests/:\n" + "\n".join(sleep_violations)
    assert not zero_assert_violations, "Forbidden zero-assertion test(s) in tests/:\n" + "\n".join(
        zero_assert_violations
    )


def test_paper_trading_defaults_to_enabled_in_config_and_schema():
    """Fail-closed safety guard: paper_trading.enabled must default to True in canonical root YAML, loaded settings, and schema."""
    example_cfg = _REPO_ROOT / "config" / "settings.example.yaml"
    assert example_cfg.is_file(), f"Missing settings.example.yaml: {example_cfg}"
    parsed = yaml.safe_load(example_cfg.read_text(encoding="utf-8")) or {}
    assert parsed.get("paper_trading", {}).get("enabled") is True, (
        "config/settings.example.yaml root paper_trading.enabled must default to true"
    )
    assert "paper_trading" not in (parsed.get("trading") or {}), (
        "config/settings.example.yaml must consolidate paper_trading at root (no split trading.paper_trading)"
    )

    from monika.core.config._schemas_trading import PaperTradingConfig
    from monika.core.config.settings import load_settings

    loaded = load_settings(path=example_cfg)
    assert loaded["paper_trading"]["enabled"] is True
    assert loaded["trading"]["paper_trading"]["enabled"] is True
    assert PaperTradingConfig.model_fields["enabled"].default is True
    assert PaperTradingConfig().enabled is True


def test_src_has_no_datetime_utcnow_or_cancelled_error_swallow():
    """Block deprecated naive datetime.utcnow() and bare/BaseException CancelledError swallowing in src/monika/."""
    violations: list[str] = []

    if _get_src_summaries.cache_info().currsize > 0:
        for mod in _get_src_summaries():
            rel = mod.rel_src
            for lineno, kind in mod.utcnow_hits:
                if kind == "call":
                    violations.append(f"{rel}:{lineno} forbidden naive datetime.utcnow() call")
                else:
                    violations.append(f"{rel}:{lineno} forbidden utcnow import from datetime")
            for lineno in mod.cancelled_swallows:
                violations.append(f"{rel}:{lineno} async except BaseException swallows CancelledError")
    else:
        for py_file in sorted(_SRC_ROOT.rglob("*.py")):
            text = py_file.read_text(encoding="utf-8", errors="replace")
            has_utcnow = "utcnow" in text
            has_base_exc = "BaseException" in text and "async " in text
            if not has_utcnow and not has_base_exc:
                continue
            rel = py_file.relative_to(_SRC_ROOT).as_posix()
            tree = ast.parse(text, filename=str(py_file))
            if has_utcnow:
                for node in ast.walk(tree):
                    if (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "utcnow"
                    ):
                        violations.append(f"{rel}:{node.lineno} forbidden naive datetime.utcnow() call")
                    elif isinstance(node, ast.ImportFrom) and node.module == "datetime":
                        if any(alias.name == "utcnow" for alias in node.names):
                            violations.append(f"{rel}:{node.lineno} forbidden utcnow import from datetime")
            if has_base_exc:
                for lineno in _find_cancelled_swallows(tree, text):
                    violations.append(f"{rel}:{lineno} async except BaseException swallows CancelledError")

    assert not violations, "Time/cancellation safety AST violations in src/monika:\n" + "\n".join(violations)


def test_no_new_pragma_no_cover_in_src_or_tests():
    """Block any new `# pragma: no cover` suppressions across src/monika/ and tests/."""
    hits: list[tuple[str, int]] = []
    if _get_src_summaries.cache_info().currsize > 0 and _get_test_summaries.cache_info().currsize > 0:
        for mod in _get_src_summaries():
            for lineno in mod.pragma_lines:
                hits.append((mod.rel_repo, lineno))
        for mod in _get_test_summaries():
            for lineno in mod.pragma_lines:
                hits.append((mod.rel_repo, lineno))
    else:
        for py_file in (*sorted(_SRC_ROOT.rglob("*.py")), *sorted(_TESTS_ROOT.rglob("test_*.py"))):
            text = py_file.read_text(encoding="utf-8", errors="replace")
            if "pragma: no cover" not in text:
                continue
            rel_repo = py_file.relative_to(_REPO_ROOT).as_posix()
            for lineno in _pragma_lines_in_text(text):
                hits.append((rel_repo, lineno))

    unexpected = [f"{rel}:{lineno}" for rel, lineno in hits if rel not in _LEGACY_PRAGMA_NO_COVER_ALLOWLIST]
    assert not unexpected, "Forbidden `# pragma: no cover` comment(s) detected:\n" + "\n".join(unexpected)
    assert len(hits) <= len(_LEGACY_PRAGMA_NO_COVER_ALLOWLIST), (
        f"Unexpected growth in `# pragma: no cover` count ({len(hits)})"
    )


def test_alembic_single_head_invariant():
    """Verify Alembic migration versions form a single linear chain with exactly one head."""
    versions_dir = _SRC_ROOT / "infrastructure" / "database" / "migrations" / "versions"
    assert versions_dir.is_dir(), f"Missing Alembic versions directory: {versions_dir}"

    revisions: set[str] = set()
    down_revisions: set[str] = set()

    for py_file in sorted(versions_dir.glob("*.py")):
        if py_file.name == "__init__.py":
            continue
        rel = py_file.relative_to(versions_dir).as_posix()
        rev_val: str | None = None
        down_val: str | list[str] | None = None
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
        for stmt in tree.body:
            target_name: str | None = None
            val_node: ast.expr | None = None
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                target_name = stmt.targets[0].id
                val_node = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                target_name = stmt.target.id
                val_node = stmt.value
            if target_name == "revision" and isinstance(val_node, ast.Constant) and isinstance(val_node.value, str):
                rev_val = val_node.value
            elif target_name == "down_revision" and val_node is not None:
                if isinstance(val_node, ast.Constant) and isinstance(val_node.value, str):
                    down_val = val_node.value
                elif isinstance(val_node, (ast.Tuple, ast.List)):
                    down_val = [
                        elt.value
                        for elt in val_node.elts
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    ]
        assert rev_val, f"Migration '{rel}' missing string `revision`"
        revisions.add(rev_val)
        if isinstance(down_val, str):
            down_revisions.add(down_val)
        elif isinstance(down_val, list):
            down_revisions.update(down_val)

    heads = sorted(revisions - down_revisions)
    assert len(heads) == 1, f"Alembic must have exactly 1 head, found {len(heads)}: {heads}"


def test_e2e_test_files_have_tests_or_live_mark():
    """Ensure tests/e2e/test_*.py files expose real pytest test_* functions or explicit pytest.mark.live."""
    e2e_files = sorted((_TESTS_ROOT / "e2e").rglob("test_*.py"))
    assert e2e_files, "Expected at least one test_*.py module under tests/e2e/"

    violations: list[str] = []
    for py_file in e2e_files:
        text = py_file.read_text(encoding="utf-8", errors="replace")
        rel_repo = py_file.relative_to(_REPO_ROOT).as_posix()
        tree = ast.parse(text, filename=rel_repo)
        has_test_fn = any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
            for node in ast.walk(tree)
        )
        if not has_test_fn and "pytest.mark.live" not in text:
            violations.append(f"{rel_repo}: contains neither `def test_*` nor `pytest.mark.live`")

    assert not violations, "E2E test discovery/live-mark guard violations:\n" + "\n".join(violations)


def test_position_sizer_sync_calculate_allowlist_contract():
    """Enforce that synchronous PositionSizer.calculate() is never called outside offline prober allowlist."""
    allowlist = frozenset({"application/analysis/recursive_harness/prober.py"})
    violations: list[str] = []

    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        rel_src = py_file.relative_to(_SRC_ROOT).as_posix()
        text = py_file.read_text(encoding="utf-8", errors="replace")
        if ".calculate(" not in text:
            continue
        tree = ast.parse(text, filename=rel_src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "calculate":
                if rel_src not in allowlist:
                    violations.append(
                        f"{rel_src}:{node.lineno} forbidden sync .calculate() call; "
                        "use await calculate_with_session() instead"
                    )
                    continue
                has_explicit_backtest = any(
                    kw.arg == "is_backtest" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                    for kw in node.keywords
                )
                if not has_explicit_backtest:
                    violations.append(
                        f"{rel_src}:{node.lineno} allowlisted sync .calculate() must pass literal is_backtest=True"
                    )

    assert not violations, "PositionSizer sync calculate() contract violations:\n" + "\n".join(violations)


def _tarjan_cycles(nodes: set[str], edges: dict[str, set[str]]) -> list[list[str]]:
    """Compute strongly connected components with size > 1."""
    old_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old_limit, len(nodes) + 500))
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    comps: list[list[str]] = []

    def _visit(v: str) -> None:
        nonlocal index
        indices[v] = lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(edges.get(v, ())):
            if w not in nodes:
                continue
            if w not in indices:
                _visit(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                comps.append(sorted(comp))

    try:
        for n in sorted(nodes):
            if n not in indices:
                _visit(n)
    finally:
        sys.setrecursionlimit(old_limit)
    return sorted(comps, key=lambda c: (-len(c), c[0]))


def test_zero_top_level_or_cross_subpackage_import_cycles():
    """Enforce 0 top-level SCCs, 0 core cycles, and 0 cross-subpackage combined SCCs across src/monika."""
    mods: dict[str, Path] = {}
    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_SRC_ROOT.parent).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            mods[".".join(parts)] = py_file

    def _map_target(cand: str | None) -> str | None:
        if not cand:
            return None
        if cand in mods:
            return cand
        parts = cand.split(".")
        while parts:
            joined = ".".join(parts)
            if joined in mods:
                return joined
            parts.pop()
        return None

    def _resolve(mod: str, is_pkg: bool, tgt: str | None, level: int) -> str | None:
        if level == 0:
            return tgt
        pkg_parts = mod.split(".") if is_pkg else mod.split(".")[:-1]
        up = level - 1
        base = pkg_parts if up == 0 else pkg_parts[:-up]
        return ".".join(base + ([tgt] if tgt else []))

    src_manifest, _ = compute_dir_manifest(_SRC_ROOT, "*.py", extra_salts=(Path(__file__),))
    cached_edges = load_json_cache("layer_import_edges", src_manifest)
    top_edges: dict[str, set[str]] = {}
    all_edges: dict[str, set[str]] = {}
    if isinstance(cached_edges, dict) and "top" in cached_edges and "all" in cached_edges:
        top_edges = {k: set(v) for k, v in cached_edges["top"].items()}
        all_edges = {k: set(v) for k, v in cached_edges["all"].items()}
    else:
        for mod, path in mods.items():
            top_edges[mod] = set()
            all_edges[mod] = set()
            is_pkg = path.name == "__init__.py"
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))

            def _walk(node: ast.AST, in_local: bool) -> None:
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, ast.If) and (
                        (isinstance(child.test, ast.Name) and child.test.id == "TYPE_CHECKING")
                        or (isinstance(child.test, ast.Attribute) and child.test.attr == "TYPE_CHECKING")
                    ):
                        for orelse_node in child.orelse:
                            _walk(orelse_node, in_local)
                        continue
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        _walk(child, True)
                        continue
                    if isinstance(child, ast.Import):
                        for alias in child.names:
                            tgt = _map_target(alias.name)
                            if tgt and tgt != mod:
                                all_edges[mod].add(tgt)
                                if not in_local:
                                    top_edges[mod].add(tgt)
                    elif isinstance(child, ast.ImportFrom):
                        base = _resolve(mod, is_pkg, child.module, child.level)
                        added_sub = False
                        if base:
                            for alias in child.names:
                                sub_tgt = _map_target(f"{base}.{alias.name}")
                                if sub_tgt and sub_tgt != mod and sub_tgt != base:
                                    added_sub = True
                                    all_edges[mod].add(sub_tgt)
                                    if not in_local:
                                        top_edges[mod].add(sub_tgt)
                        tgt = _map_target(base)
                        if tgt and tgt != mod and not (added_sub and child.level == 0):
                            all_edges[mod].add(tgt)
                            if not in_local:
                                top_edges[mod].add(tgt)
                    _walk(child, in_local)

            _walk(tree, False)
        save_json_cache(
            "layer_import_edges",
            src_manifest,
            {
                "top": {k: sorted(v) for k, v in top_edges.items()},
                "all": {k: sorted(v) for k, v in all_edges.items()},
            },
        )

    all_nodes = set(mods)
    top_sccs = _tarjan_cycles(all_nodes, top_edges)
    assert not top_sccs, f"Top-level import cycles forbidden: {top_sccs[:5]}"

    all_sccs = _tarjan_cycles(all_nodes, all_edges)
    core_sccs = [c for c in all_sccs if any(m.startswith("monika.core.") for m in c)]
    assert not core_sccs, f"Import cycles forbidden in monika.core: {core_sccs[:5]}"

    cross_sccs = [c for c in all_sccs if len({".".join(m.split(".")[:3]) for m in c}) > 1]
    assert not cross_sccs, f"Cross-subpackage combined import cycles forbidden: {cross_sccs[:5]}"


def test_zero_suppressed_markers_and_static_dir_constants():
    """Block suppressed pytest markers and static DATA_DIR/CONFIG_DIR definitions outside core/paths.py."""
    violations: list[str] = []
    forbidden_supp = "monika." + "suppressed"
    forbidden_mark = "@pytest.mark." + "suppressed"
    for py_file in (*sorted(_SRC_ROOT.rglob("*.py")), *sorted(_TESTS_ROOT.rglob("*.py"))):
        rel = py_file.relative_to(_REPO_ROOT).as_posix()
        txt = py_file.read_text(encoding="utf-8", errors="replace")
        if forbidden_supp in txt or forbidden_mark in txt:
            violations.append(f"{rel} forbidden {forbidden_supp} marker")
        if py_file.is_relative_to(_SRC_ROOT):
            rel_src = py_file.relative_to(_SRC_ROOT).as_posix()
            if rel_src != "core/paths.py" and ("DATA_DIR" in txt or "CONFIG_DIR" in txt):
                tree = ast.parse(txt, filename=rel_src)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign):
                        for tgt in node.targets:
                            if isinstance(tgt, ast.Name) and tgt.id in ("DATA_DIR", "CONFIG_DIR"):
                                violations.append(f"{rel_src}:{node.lineno} forbidden static {tgt.id}")
                    elif (
                        isinstance(node, ast.AnnAssign)
                        and isinstance(node.target, ast.Name)
                        and node.target.id in ("DATA_DIR", "CONFIG_DIR")
                    ):
                        violations.append(f"{rel_src}:{node.lineno} forbidden static {node.target.id}")

    assert not violations, "Suppressed marker / static dir violations:\n" + "\n".join(violations)


def test_paper_trading_direct_get_allowlist_and_async_hygiene():
    """Restrict direct .get('paper_trading'), block sync locks held across await, and require create_task tracking."""
    pt_allowlist = frozenset(
        {
            "core/config/trading_mode.py",
            "core/config/settings.py",
            "core/config/_section_resolvers.py",
            "core/config/migrations.py",
            "core/config/_custom_profile_bridge.py",
            "core/security/api_route_policy.py",
            "application/services/config_management_service.py",
            "application/agent/startup_checks.py",
        }
    )
    violations: list[str] = []

    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        rel_src = py_file.relative_to(_SRC_ROOT).as_posix()
        txt = py_file.read_text(encoding="utf-8", errors="replace")
        has_pt = "paper_trading" in txt and rel_src not in pt_allowlist
        has_await_lock = "await" in txt and "Lock" in txt
        has_create_task = "create_task" in txt
        if not (has_pt or has_await_lock or has_create_task):
            continue

        tree = ast.parse(txt, filename=rel_src)
        if has_pt:
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "paper_trading"
                ):
                    violations.append(
                        f"{rel_src}:{node.lineno} direct .get('paper_trading'); use resolve_trading_mode(settings)"
                    )

        if has_await_lock:
            sync_lock_names: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                    fn = node.value.func
                    fn_name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                    is_async = (
                        isinstance(fn, ast.Attribute)
                        and isinstance(fn.value, ast.Name)
                        and fn.value.id in ("asyncio", "anyio")
                    )
                    if fn_name in ("Lock", "RLock") and not is_async:
                        for tgt in node.targets:
                            if isinstance(tgt, ast.Name):
                                sync_lock_names.add(tgt.id)
                            elif isinstance(tgt, ast.Attribute):
                                sync_lock_names.add(tgt.attr)
            if sync_lock_names:
                for node in ast.walk(tree):
                    if isinstance(node, ast.AsyncFunctionDef):
                        for w in ast.walk(node):
                            if isinstance(w, ast.With) and any(
                                isinstance(x, (ast.Await, ast.AsyncWith, ast.AsyncFor)) for x in ast.walk(w)
                            ):
                                for item in w.items:
                                    ctx = item.context_expr
                                    cname = (
                                        ctx.attr
                                        if isinstance(ctx, ast.Attribute)
                                        else (ctx.id if isinstance(ctx, ast.Name) else "")
                                    )
                                    if cname in sync_lock_names:
                                        violations.append(f"{rel_src}:{w.lineno} sync lock '{cname}' held across await")

        if has_create_task:
            tg_vars: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.AsyncWith):
                    for item in node.items:
                        ctx = item.context_expr
                        if (
                            isinstance(ctx, ast.Call)
                            and isinstance(ctx.func, ast.Attribute)
                            and ctx.func.attr == "TaskGroup"
                            and isinstance(item.optional_vars, ast.Name)
                        ):
                            tg_vars.add(item.optional_vars.id)
            for node in ast.walk(tree):
                if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                    fn = node.value.func
                    if isinstance(fn, ast.Attribute) and fn.attr == "create_task":
                        if isinstance(fn.value, ast.Name) and fn.value.id in tg_vars:
                            continue
                        violations.append(f"{rel_src}:{node.lineno} unassigned create_task() call")
                    elif isinstance(fn, ast.Name) and fn.id == "create_task":
                        violations.append(f"{rel_src}:{node.lineno} unassigned create_task() call")

    assert not violations, "SSOT paper_trading / async lock / create_task violations:\n" + "\n".join(violations)


def test_zero_new_orphan_production_modules():
    """Block unreferenced new production modules outside registered plugin/worker/entrypoint trees."""
    import re

    mods: dict[str, Path] = {}
    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        if py_file.name == "__init__.py":
            continue
        rel = py_file.relative_to(_SRC_ROOT.parent).with_suffix("")
        mods[".".join(rel.parts)] = py_file

    refs: set[str] = {
        "monika.application.main",
        "monika.interfaces.cli.main",
        "monika.interfaces.dashboard.api",
        "monika.infrastructure.brokers.mt5._worker_entry",
        "monika.infrastructure.brokers.mt5_gateway_server",
        "monika.interfaces.cli.commands.parser_analytics",
        "monika.interfaces.cli.commands.parser_models",
        "monika.interfaces.cli.commands.parser_ops",
    }
    toml_txt = (_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8", errors="replace")
    for m in re.finditer(r"monika\.[A-Za-z0-9_.]+", toml_txt):
        refs.add(m.group(0))

    src_m, _ = compute_dir_manifest(_SRC_ROOT, "*.py", extra_salts=(_REPO_ROOT / "pyproject.toml", Path(__file__)))
    scr_m, _ = compute_dir_manifest(_REPO_ROOT / "scripts", "*.py")
    orphan_manifest = f"{src_m}:{scr_m}"
    cached_refs = load_json_cache("layer_module_refs", orphan_manifest)
    if isinstance(cached_refs, list):
        refs.update(cached_refs)
    else:
        scanned_refs: set[str] = set()
        for root_dir in (_SRC_ROOT.parent, _REPO_ROOT / "scripts"):
            if not root_dir.exists():
                continue
            for py_file in root_dir.rglob("*.py"):
                own_mod = (
                    ".".join(py_file.relative_to(_SRC_ROOT.parent).with_suffix("").parts)
                    if py_file.is_relative_to(_SRC_ROOT.parent)
                    else ""
                )
                if own_mod.endswith(".__init__"):
                    own_mod = own_mod[:-9]
                txt = py_file.read_text(encoding="utf-8", errors="replace")
                tree = ast.parse(txt, filename=str(py_file))
                pkg = own_mod.rsplit(".", 1)[0] if "." in own_mod else own_mod
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name != own_mod:
                                scanned_refs.add(alias.name)
                    elif isinstance(node, ast.ImportFrom):
                        base = node.module or ""
                        if node.level > 0 and own_mod:
                            segs = own_mod.split(".") if py_file.name == "__init__.py" else pkg.split(".")
                            base = ".".join(segs[: max(0, len(segs) - (node.level - 1))] + ([base] if base else []))
                        if base and base != own_mod:
                            scanned_refs.add(base)
                            for alias in node.names:
                                cand = f"{base}.{alias.name}"
                                if cand != own_mod:
                                    scanned_refs.add(cand)
                for m in re.finditer(r'(["\'])(monika\.[A-Za-z0-9_.]+)\1', txt):
                    if m.group(2) != own_mod:
                        scanned_refs.add(m.group(2))
        save_json_cache("layer_module_refs", orphan_manifest, sorted(scanned_refs))
        refs.update(scanned_refs)

    legacy_unreferenced = frozenset(
        {
            "application/analysis/prompt/macro_council_schemas.py",
            "application/analysis/validators/chart_visual_auditor.py",
        }
    )
    dynamic_prefixes = (
        "infrastructure/database/migrations/",
        "application/analysis/strategies/synthesized/",
        "domain/indicators/alpha_zoo/factors/",
        "application/analysis/tools/domain/",
        "application/analysis/tools/handlers/",
        "application/plugins/",
        "infrastructure/mcp/servers/",
    )

    orphans: list[str] = []
    for mod_name, py_file in sorted(mods.items()):
        rel_src = py_file.relative_to(_SRC_ROOT).as_posix()
        if (
            rel_src.startswith(dynamic_prefixes)
            or py_file.name == "__main__.py"
            or rel_src.endswith("_worker.py")
            or mod_name in refs
        ):
            continue
        if rel_src not in legacy_unreferenced:
            orphans.append(rel_src)

    assert not orphans, "New unreferenced orphan production module(s) detected:\n" + "\n".join(orphans)


def _run_ast_guards() -> int:
    """Standalone CLI entrypoint for fast CI lint job (no pytest required)."""
    _get_src_summaries()
    _get_test_summaries()
    checks = (
        test_core_has_no_dynamic_outer_layer_imports,
        test_domain_has_no_dynamic_outer_layer_imports,
        test_domain_has_no_persistence_network_or_disk_io,
        test_domain_has_no_mock_detection,
        test_domain_risk_financial_math_hygiene,
        test_infrastructure_has_no_smuggling_mock_hacks_or_runtime_artifacts,
        test_application_layer_architecture_guards,
        test_five_layer_no_dynamic_smuggling_and_application_isolation,
        test_runtime_hygiene_ast_ratchet_guards,
        test_domain_ports_strict_typing_and_no_global_singletons,
        test_r5_god_module_ceiling_and_zero_mixin_classes,
        test_r6_test_honesty_ast_guards,
        test_paper_trading_defaults_to_enabled_in_config_and_schema,
        test_src_has_no_datetime_utcnow_or_cancelled_error_swallow,
        test_no_new_pragma_no_cover_in_src_or_tests,
        test_alembic_single_head_invariant,
        test_e2e_test_files_have_tests_or_live_mark,
        test_position_sizer_sync_calculate_allowlist_contract,
        test_zero_top_level_or_cross_subpackage_import_cycles,
        test_zero_suppressed_markers_and_static_dir_constants,
        test_paper_trading_direct_get_allowlist_and_async_hygiene,
        test_zero_new_orphan_production_modules,
    )
    failed = 0
    for check in checks:
        try:
            check()
            print(f"[PASS] {check.__name__}")
        except AssertionError as exc:
            print(f"[FAIL] {check.__name__}:\n{exc}\n")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_ast_guards())
