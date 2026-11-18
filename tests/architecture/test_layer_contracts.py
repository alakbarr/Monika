"""
Architecture boundary tests ensuring layer isolation and Clean Architecture invariants.
Uses import-linter and AST anti-smuggling checks to verify that no forbidden layer crossings occur.
"""

import ast
import os
from pathlib import Path
import subprocess
import sys

_TRANSITIONAL_CORE_IMPORTLIB_ALLOWLIST: set[tuple[str, str]] = set()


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
    core_root = Path(__file__).resolve().parents[2] / "src" / "monika" / "core"
    assert core_root.is_dir(), f"Missing core directory: {core_root}"

    violations: list[str] = []
    outer_prefixes = ("monika.domain", "monika.application", "monika.infrastructure", "monika.interfaces")

    for py_file in sorted(core_root.rglob("*.py")):
        rel = py_file.relative_to(core_root).as_posix()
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
