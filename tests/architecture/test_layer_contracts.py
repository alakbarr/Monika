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

# Transitional Phase 2 burn-down allowlists (must reach set() by Wave 4!)
_TRANSITIONAL_DOMAIN_IMPORTLIB_ALLOWLIST: set[tuple[str, str]] = {
    ("indicators/pattern_similarity/context_verifier.py", "monika.infrastructure.data_ingestion.sources.web_search"),
    ("market/playbook_screener.py", "monika.infrastructure.storage.playbook_catalog_repository"),
    ("risk/risk_gate.py", "monika.infrastructure.database.db"),
}
_TRANSITIONAL_DOMAIN_FORBIDDEN_IMPORTS_ALLOWLIST: set[tuple[str, str]] = {
    ("indicators/pattern_similarity/context_scorer.py", "sqlalchemy"),
    ("indicators/pattern_similarity/context_verifier.py", "sqlalchemy"),
    ("indicators/pattern_similarity/engine.py", "sqlalchemy"),
    ("market/dynamic_correlation.py", "sqlalchemy"),
    ("market/usd_strength_proxy.py", "sqlalchemy"),
    ("risk/evaluators/execution_checks.py", "sqlalchemy"),
    ("risk/evaluators/intelligence_checks.py", "sqlalchemy"),
    ("risk/evaluators/market_checks.py", "sqlalchemy"),
    ("risk/evaluators/portfolio_checks.py", "sqlalchemy"),
    ("risk/portfolio_correlation_gate.py", "sqlalchemy"),
    ("risk/risk_gate.py", "sqlalchemy"),
}
# Phase 3 static JSON catalog readers (out of Phase 2 scope; track separately in Phase 3 audit)
_PHASE3_STATIC_CATALOG_IO_FILES: frozenset[str] = frozenset(
    {
        "indicators/alpha_zoo/registry.py",
        "indicators/alpha_zoo/vector_factor_engine.py",
    }
)
_TRANSITIONAL_DOMAIN_DISK_IO_ALLOWLIST: set[str] = {
    "market/instrument_identity.py",
    "risk/approval_hub.py",
    "risk/crypto_audit_ledger.py",
    "risk/pending_action.py",
}
_TRANSITIONAL_DOMAIN_MOCK_DETECTION_ALLOWLIST: set[str] = {
    "entities/position.py",
    "risk/risk_gate.py",
}
_TRANSITIONAL_DOMAIN_ROUND_LOT_ALLOWLIST: set[str] = {
    "risk/risk_rule_plugin.py",
}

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
                if (
                    (is_builtin_open or is_fsync or is_path_io)
                    and rel not in _TRANSITIONAL_DOMAIN_DISK_IO_ALLOWLIST
                    and rel not in _PHASE3_STATIC_CATALOG_IO_FILES
                ):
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


def _run_ast_guards() -> int:
    """Standalone CLI entrypoint for fast CI lint job (no pytest required)."""
    checks = (
        test_core_has_no_dynamic_outer_layer_imports,
        test_domain_has_no_dynamic_outer_layer_imports,
        test_domain_has_no_persistence_network_or_disk_io,
        test_domain_has_no_mock_detection,
        test_domain_risk_financial_math_hygiene,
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
