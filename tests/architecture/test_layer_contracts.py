"""
Architecture boundary tests ensuring layer isolation and Clean Architecture invariants.
Uses import-linter and AST anti-smuggling checks to verify that no forbidden layer crossings,
persistence/I/O leaks, mock-detection hacks, or financial precision violations occur.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_ROOT = _REPO_ROOT / "src" / "monika"
_CORE_ROOT = _SRC_ROOT / "core"
_DOMAIN_ROOT = _SRC_ROOT / "domain"

_TRANSITIONAL_CORE_IMPORTLIB_ALLOWLIST: set[tuple[str, str]] = set()

# Transitional Phase 2 burn-down allowlists (0 importlib / 0 SQLAlchemy / 0 disk I/O in domain!)
_TRANSITIONAL_DOMAIN_IMPORTLIB_ALLOWLIST: set[tuple[str, str]] = set()
_TRANSITIONAL_DOMAIN_FORBIDDEN_IMPORTS_ALLOWLIST: set[tuple[str, str]] = set()
_TRANSITIONAL_DOMAIN_DISK_IO_ALLOWLIST: set[str] = set()
_TRANSITIONAL_DOMAIN_MOCK_DETECTION_ALLOWLIST: set[str] = set()
_TRANSITIONAL_DOMAIN_ROUND_LOT_ALLOWLIST: set[str] = set()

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

    for py_file in sorted(_CORE_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_CORE_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_import_module = isinstance(func, ast.Attribute) and func.attr == "import_module"
            is_dunder_import = isinstance(func, ast.Name) and func.id == "__import__"
            if not (is_import_module or is_dunder_import):
                continue
            if not node.args:
                continue
            arg0 = node.args[0]
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                target = arg0.value
                if target.startswith(outer_prefixes) and (rel, target) not in _TRANSITIONAL_CORE_IMPORTLIB_ALLOWLIST:
                    violations.append(f"{rel}:{node.lineno} dynamic import of '{target}'")
            else:
                violations.append(f"{rel}:{node.lineno} non-literal dynamic import call forbidden in core/")

    assert not violations, "Forbidden dynamic outer-layer import(s) found in monika.core:\n" + "\n".join(violations)


def test_domain_has_no_dynamic_outer_layer_imports():
    """Block importlib.import_module / __import__ smuggling to outer layers inside domain/."""
    assert _DOMAIN_ROOT.is_dir(), f"Missing domain directory: {_DOMAIN_ROOT}"

    violations: list[str] = []
    outer_prefixes = ("monika.application", "monika.infrastructure", "monika.interfaces")

    for py_file in sorted(_DOMAIN_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_DOMAIN_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_import_module = isinstance(func, ast.Attribute) and func.attr == "import_module"
            is_dunder_import = isinstance(func, ast.Name) and func.id == "__import__"
            if not (is_import_module or is_dunder_import) or not node.args:
                continue
            arg0 = node.args[0]
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                target = arg0.value
                if target.startswith(outer_prefixes) and (rel, target) not in _TRANSITIONAL_DOMAIN_IMPORTLIB_ALLOWLIST:
                    violations.append(f"{rel}:{node.lineno} dynamic import of '{target}'")
            elif (rel, "<dynamic>") not in _TRANSITIONAL_DOMAIN_IMPORTLIB_ALLOWLIST:
                violations.append(f"{rel}:{node.lineno} non-literal dynamic import call forbidden in domain/")

    assert not violations, "Forbidden dynamic outer-layer import(s) found in monika.domain:\n" + "\n".join(violations)


def test_domain_has_no_persistence_network_or_disk_io():
    """Block SQLAlchemy/network/broker imports and direct filesystem I/O inside domain/."""
    assert _DOMAIN_ROOT.is_dir(), f"Missing domain directory: {_DOMAIN_ROOT}"

    import_violations: list[str] = []
    io_violations: list[str] = []

    for py_file in sorted(_DOMAIN_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_DOMAIN_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if (
                        top in _FORBIDDEN_DOMAIN_LIBS
                        and (rel, top) not in _TRANSITIONAL_DOMAIN_FORBIDDEN_IMPORTS_ALLOWLIST
                    ):
                        import_violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top in _FORBIDDEN_DOMAIN_LIBS and (rel, top) not in _TRANSITIONAL_DOMAIN_FORBIDDEN_IMPORTS_ALLOWLIST:
                    import_violations.append(f"{rel}:{node.lineno} from {node.module} import ...")
            elif isinstance(node, ast.Call):
                func = node.func
                is_builtin_open = isinstance(func, ast.Name) and func.id == "open"
                is_fsync = isinstance(func, ast.Attribute) and func.attr == "fsync"
                is_path_io = isinstance(func, ast.Attribute) and func.attr in _FORBIDDEN_PATH_IO_ATTRS
                if (is_builtin_open or is_fsync or is_path_io) and rel not in _TRANSITIONAL_DOMAIN_DISK_IO_ALLOWLIST:
                    call_name = func.id if isinstance(func, ast.Name) else f".{func.attr}"
                    io_violations.append(f"{rel}:{node.lineno} direct disk I/O call '{call_name}'")

    all_v = import_violations + io_violations
    assert not all_v, "Forbidden persistence/network/disk-I/O found in monika.domain:\n" + "\n".join(all_v)


def test_domain_has_no_mock_detection():
    """Block production code in domain/ from inspecting unittest.mock / MagicMock / AsyncMock."""
    assert _DOMAIN_ROOT.is_dir(), f"Missing domain directory: {_DOMAIN_ROOT}"

    violations: list[str] = []
    forbidden_tokens = ("unittest.mock", "MagicMock", "AsyncMock")

    for py_file in sorted(_DOMAIN_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_DOMAIN_ROOT).as_posix()
        if rel in _TRANSITIONAL_DOMAIN_MOCK_DETECTION_ALLOWLIST:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if any(tok in node.value for tok in forbidden_tokens):
                    violations.append(f"{rel}:{node.lineno} mock detection literal {node.value!r}")

    assert not violations, "Forbidden mock-detection logic found in monika.domain:\n" + "\n".join(violations)


def test_domain_risk_financial_math_hygiene():
    """Block Decimal(float_literal) and round(lots, ...) in monika.domain.risk."""
    risk_root = _DOMAIN_ROOT / "risk"
    assert risk_root.is_dir(), f"Missing risk directory: {risk_root}"

    violations: list[str] = []
    lot_names = frozenset({"lots", "lot", "lot_size", "recommended_lots", "volume", "vol", "adjusted"})

    for py_file in sorted(risk_root.rglob("*.py")):
        rel = py_file.relative_to(_DOMAIN_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name) and node.func.id == "Decimal" and node.args:
                if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, float):
                    violations.append(f"{rel}:{node.lineno} Decimal({node.args[0].value!r}) must use str literal")
            if isinstance(node.func, ast.Name) and node.func.id == "round" and node.args:
                arg0 = node.args[0]
                if (
                    isinstance(arg0, ast.Name)
                    and arg0.id in lot_names
                    and rel not in _TRANSITIONAL_DOMAIN_ROUND_LOT_ALLOWLIST
                ):
                    violations.append(f"{rel}:{node.lineno} round({arg0.id}, ...) violates ROUND_DOWN rule")

    assert not violations, "Financial math hygiene violations in monika.domain.risk:\n" + "\n".join(violations)


def test_infrastructure_has_no_smuggling_mock_hacks_or_runtime_artifacts():
    """Enforce zero importlib outer-layer smuggling, unittest.mock checks, split-brain shims, or runtime files in Fase 5 infra."""
    infra_root = _SRC_ROOT / "infrastructure"
    assert infra_root.is_dir(), f"Missing infrastructure directory: {infra_root}"

    fase5_subpackages = (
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
    )
    violations: list[str] = []

    for py_file in sorted(infra_root.rglob("*.py")):
        rel = py_file.relative_to(infra_root).as_posix()
        src_text = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src_text, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                is_import_module = isinstance(func, ast.Attribute) and func.attr == "import_module"
                is_dunder_import = isinstance(func, ast.Name) and func.id == "__import__"
                if (is_import_module or is_dunder_import) and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        if arg0.value.startswith(("monika.application", "monika.interfaces")):
                            violations.append(f"{rel}:{node.lineno} dynamic outer import '{arg0.value}'")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if "unittest.mock" in node.value:
                    violations.append(f"{rel}:{node.lineno} mock-detection string {node.value!r}")

        top_pkg = rel.split("/", 1)[0]
        if top_pkg in fase5_subpackages:
            if "sys.modules[__name__]" in src_text:
                violations.append(f"{rel}: forbidden sys.modules[__name__] split-brain assignment")
            if "__path__" in src_text and "__path__ =" in src_text:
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

    for py_file in sorted(app_root.rglob("*.py")):
        rel = py_file.relative_to(app_root).as_posix()
        src_text = py_file.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src_text, filename=str(py_file))

        if rel in (
            "main.py",
            "execution/service/order_executor.py",
            "execution/service/position_synchronizer.py",
            "execution/service/risk_evaluator.py",
            "execution/service/emergency_manager.py",
        ):
            if "sys.modules[" in src_text or "sys.modules.get(" in src_text:
                violations.append(f"{rel}: forbidden sys.modules lookup/proxy hack")

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                is_import_module = isinstance(func, ast.Attribute) and func.attr == "import_module"
                is_dunder_import = isinstance(func, ast.Name) and func.id == "__import__"
                if (is_import_module or is_dunder_import) and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        if arg0.value.startswith("monika.interfaces"):
                            violations.append(f"{rel}:{node.lineno} dynamic interface smuggling '{arg0.value}'")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in ("_mock_name", "MagicMock", "AsyncMock"):
                    violations.append(f"{rel}:{node.lineno} forbidden mock-sniffing literal {node.value!r}")

    assert not violations, "Application layer architecture guard violations:\n" + "\n".join(violations)


def test_five_layer_no_dynamic_smuggling_and_application_isolation():
    """Enforce PR R3.6 5-layer isolation & anti-smuggling invariants across core, domain, application, infrastructure, and interfaces."""
    violations: list[str] = []

    app_root = _SRC_ROOT / "application"
    iface_root = _SRC_ROOT / "interfaces"
    app_forbidden_prefixes = (
        "monika.infrastructure",
        "monika.interfaces",
        "sqlalchemy",
        "aiosqlite",
        "asyncpg",
        "MetaTrader5",
    )
    iface_forbidden_prefixes = ("monika.infrastructure", "sqlalchemy", "sqlite3", "aiosqlite", "alembic", "MetaTrader5")
    iface_surfaces = ("cli", "dashboard", "telegram", "gateway")
    allowed_dynamic_app_files = frozenset(
        {
            "analysis/tools/registry.py",
            "analysis/tools/unified_registry.py",
            "governance/run_manifest.py",
            "plugins/engine/engine.py",
        }
    )

    for py_file in sorted(app_root.rglob("*.py")):
        rel = py_file.relative_to(app_root).as_posix()
        if rel == "bootstrap.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if alias.name.startswith(("monika.infrastructure", "monika.interfaces")) or top in {
                        "sqlalchemy",
                        "aiosqlite",
                        "asyncpg",
                        "MetaTrader5",
                    }:
                        violations.append(f"application/{rel}:{node.lineno} forbidden import '{alias.name}'")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if node.module.startswith(("monika.infrastructure", "monika.interfaces")) or top in {
                    "sqlalchemy",
                    "aiosqlite",
                    "asyncpg",
                    "MetaTrader5",
                }:
                    violations.append(f"application/{rel}:{node.lineno} forbidden from '{node.module}'")
            elif isinstance(node, ast.Call):
                func = node.func
                is_dyn = (isinstance(func, ast.Attribute) and func.attr == "import_module") or (
                    isinstance(func, ast.Name) and func.id == "__import__"
                )
                if is_dyn and node.args and rel not in allowed_dynamic_app_files:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        if arg0.value.startswith(app_forbidden_prefixes):
                            violations.append(
                                f"application/{rel}:{node.lineno} forbidden dynamic import '{arg0.value}'"
                            )
                    else:
                        violations.append(f"application/{rel}:{node.lineno} non-literal dynamic import forbidden")

    for py_file in sorted(iface_root.rglob("*.py")):
        rel = py_file.relative_to(iface_root).as_posix()
        own_surface = rel.split("/", 1)[0] if "/" in rel else ""
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
        for node in ast.walk(tree):
            mods: list[str] = []
            is_dynamic = False
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            elif isinstance(node, ast.Call):
                func = node.func
                is_dyn = (isinstance(func, ast.Attribute) and func.attr == "import_module") or (
                    isinstance(func, ast.Name) and func.id == "__import__"
                )
                if is_dyn and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        mods = [arg0.value]
                    elif not rel.startswith("cli/"):
                        violations.append(f"interfaces/{rel}:{node.lineno} non-literal dynamic import forbidden")

            for mod in mods:
                if mod.startswith(iface_forbidden_prefixes):
                    violations.append(f"interfaces/{rel}:{node.lineno} forbidden infra/driver import '{mod}'")
                if own_surface in iface_surfaces and mod.startswith("monika.interfaces."):
                    target_surface = mod.split(".")[2] if len(mod.split(".")) > 2 else ""
                    if target_surface in iface_surfaces and target_surface != own_surface:
                        violations.append(
                            f"interfaces/{rel}:{node.lineno} forbidden cross-surface import '{own_surface}' -> '{target_surface}'"
                        )
                if mod == "monika.interfaces.runtime_wiring" or mod.startswith("monika.interfaces.runtime_wiring."):
                    if rel != "cli/commands/daemon_runner.py":
                        violations.append(
                            f"interfaces/{rel}:{node.lineno} only cli/commands/daemon_runner.py may import runtime_wiring"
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

    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_SRC_ROOT).as_posix()
        src_text = py_file.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src_text, filename=str(py_file))
        is_cli_file = rel.startswith("interfaces/cli/")

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "unittest.mock" or alias.name.startswith("unittest.mock."):
                        violations.append(f"{rel}:{node.lineno} forbidden import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "unittest.mock" or node.module.startswith("unittest.mock."):
                    violations.append(f"{rel}:{node.lineno} forbidden from {node.module} import ...")
                elif node.module == "unittest" and any(a.name == "mock" for a in node.names):
                    violations.append(f"{rel}:{node.lineno} forbidden from unittest import mock")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if "unittest.mock" in node.value:
                    violations.append(f"{rel}:{node.lineno} forbidden unittest.mock literal {node.value!r}")
                if node.value in ("MagicMock", "AsyncMock", "_mock_name"):
                    violations.append(f"{rel}:{node.lineno} forbidden mock-detection literal {node.value!r}")
                if "PYTEST_CURRENT_TEST" in node.value:
                    violations.append(f"{rel}:{node.lineno} forbidden PYTEST_CURRENT_TEST literal")
            elif isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "now"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "datetime"
                    and not node.args
                    and not node.keywords
                ):
                    violations.append(f"{rel}:{node.lineno} forbidden naive datetime.now() without timezone")
                if not is_cli_file and isinstance(func, ast.Name) and func.id == "print":
                    violations.append(f"{rel}:{node.lineno} forbidden non-CLI print() call")
            elif isinstance(node, ast.ExceptHandler):
                if node.type is None:
                    violations.append(f"{rel}:{node.lineno} forbidden bare except:")
                elif len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    violations.append(f"{rel}:{node.lineno} forbidden silent except ...: pass")
            elif (
                isinstance(node, ast.Attribute)
                and node.attr == "modules"
                and isinstance(node.value, ast.Name)
                and node.value.id == "sys"
            ):
                sys_modules_count += 1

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
    """Enforce PR R3.1 architectural contract on canonical and newly created `domain/ports/` modules:
    1. ZERO untyped `-> Any` / `-> Optional[Any]` service-locator return annotations.
    2. ZERO module-level mutable `_..._PORT` / `_..._FACTORY` / `_..._LOADER` singletons or `register_*_port`/`get_*_port`.
    3. ZERO infrastructure leakage tokens (mt5, sqlalchemy, session_scope, session_factory, safe_commit, etc.).
    """
    ports_root = _DOMAIN_ROOT / "ports"
    assert ports_root.is_dir(), f"Missing domain/ports directory: {ports_root}"

    violations: list[str] = []

    for py_file in sorted(ports_root.rglob("*.py")):
        rel = py_file.relative_to(ports_root).as_posix()
        if rel in _LEGACY_PRE_R3_PORT_FILES:
            continue

        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for stmt in tree.body:
            # Guard 2: No module-level mutable port/factory/loader singletons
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
    """Enforce PR R5.1-R5.4 permanent architectural invariants across src/monika/:
    1. ZERO production Python modules exceed 800 physical lines (excluding historical migration 0001_initial_schema.py).
    2. ZERO `*Mixin` class definitions (`ast.ClassDef` with 'Mixin' in `node.name`) exist anywhere in src/monika/.
    """
    loc_violations: list[str] = []
    mixin_violations: list[str] = []

    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_SRC_ROOT).as_posix()
        src_text = py_file.read_text(encoding="utf-8")
        line_count = len(src_text.splitlines())
        if py_file.name != "0001_initial_schema.py" and line_count > 800:
            loc_violations.append(f"{rel}: {line_count} physical lines (max 800)")

        tree = ast.parse(src_text, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and "Mixin" in node.name:
                mixin_violations.append(f"{rel}:{node.lineno} forbidden Mixin class definition '{node.name}'")

    assert not loc_violations, "God-module >800 LOC ceiling violations in src/monika:\n" + "\n".join(loc_violations)
    assert not mixin_violations, "Forbidden *Mixin class definitions in src/monika:\n" + "\n".join(mixin_violations)


def test_r6_test_honesty_ast_guards():
    """Enforce PR R6.2 test honesty invariants across tests/:
    1. ZERO private symbol patches (`patch('..._...')` / `patch.object(..., '_...')`).
    2. ZERO `@pytest.fixture` functions named `test_*`.
    3. ZERO bare `time.sleep(...)` calls in test code.
    4. ZERO zero-assertion test functions.
    """
    tests_root = _REPO_ROOT / "tests"
    priv_violations: list[str] = []
    fixture_violations: list[str] = []
    sleep_violations: list[str] = []
    zero_assert_violations: list[str] = []

    for py_file in sorted(tests_root.rglob("test_*.py")):
        rel = py_file.relative_to(_REPO_ROOT).as_posix()
        src_text = py_file.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src_text, filename=rel)

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_fixture = any("fixture" in ast.unparse(dec) for dec in node.decorator_list)
                if is_fixture and node.name.startswith("test_"):
                    fixture_violations.append(f"{rel}:{node.lineno} fixture '{node.name}' starts with test_")
                if node.name.startswith("test_") and not is_fixture:
                    has_assert = any(isinstance(sub, ast.Assert) for sub in ast.walk(node))
                    has_call_assert = any(
                        isinstance(sub, ast.Call)
                        and any(
                            tok in ast.unparse(sub.func) for tok in ("assert", "raises", "fail", "allclose", "testing")
                        )
                        for sub in ast.walk(node)
                    )
                    if not has_assert and not has_call_assert:
                        zero_assert_violations.append(f"{rel}:{node.lineno} zero-assertion test '{node.name}'")
            elif isinstance(node, ast.Call):
                fn_str = ast.unparse(node.func)
                if fn_str in ("patch", "mock.patch", "unittest.mock.patch"):
                    target = node.args[0] if node.args else None
                    if isinstance(target, ast.Constant) and isinstance(target.value, str):
                        if "._" in target.value or target.value.startswith("_"):
                            priv_violations.append(f"{rel}:{node.lineno} patch({target.value!r})")
                elif fn_str in ("patch.object", "mock.patch.object", "unittest.mock.patch.object"):
                    target = node.args[1] if len(node.args) >= 2 else None
                    if target is None:
                        for kw in node.keywords:
                            if kw.arg == "attribute":
                                target = kw.value
                    if isinstance(target, ast.Constant) and isinstance(target.value, str):
                        if target.value.startswith("_"):
                            priv_violations.append(f"{rel}:{node.lineno} patch.object(..., {target.value!r})")
                elif fn_str == "time.sleep":
                    sleep_violations.append(f"{rel}:{node.lineno} bare time.sleep() call")

    assert not priv_violations, "Forbidden private-symbol patches in tests/:\n" + "\n".join(priv_violations)
    assert not fixture_violations, "Forbidden test_* fixture names in tests/:\n" + "\n".join(fixture_violations)
    assert not sleep_violations, "Forbidden bare time.sleep() in tests/:\n" + "\n".join(sleep_violations)
    assert not zero_assert_violations, "Forbidden zero-assertion test(s) in tests/:\n" + "\n".join(
        zero_assert_violations
    )


def _run_ast_guards() -> int:
    """Standalone CLI entrypoint for fast CI lint job (no pytest required)."""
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
