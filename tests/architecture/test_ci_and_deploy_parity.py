"""Architecture tests verifying CI workflows, Makefile, deploy env-vars, dependency parity, and active scripts."""

from __future__ import annotations

import ast
import importlib.util
import re
import tomllib

import yaml

from monika.core.paths import REPO_ROOT

COMPOSE_INFRA_ENV_VARS = {
    "COMPOSE_PROFILES",
    "DASHBOARD_BIND_IP",
    "POSTGRES_DB",
    "POSTGRES_PASSWORD",
    "POSTGRES_USER",
}


def _collect_code_env_references() -> set[str]:
    pattern = re.compile(r"""["']([A-Z][A-Z0-9_]{2,})["']""")
    referenced: set[str] = set()
    for base in (REPO_ROOT / "src" / "monika", REPO_ROOT / "deploy"):
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.suffix in {".py", ".yml", ".yaml", ".sh", ".ps1"} and path.is_file():
                if path.name.startswith("install_vps"):
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                referenced.update(pattern.findall(text))
                referenced.update(re.findall(r"\$\{([A-Z][A-Z0-9_]{2,})[:\}-]", text))
    return referenced


def test_deploy_installers_only_write_consumed_env_vars() -> None:
    """Every env var written by deploy/install_vps.{sh,ps1} must be read in src/monika or Compose."""
    sh_text = (REPO_ROOT / "deploy" / "install_vps.sh").read_text(encoding="utf-8")
    ps1_text = (REPO_ROOT / "deploy" / "install_vps.ps1").read_text(encoding="utf-8")

    written_vars = set(re.findall(r'set_env_var\s+"([A-Z0-9_]+)"', sh_text))
    written_vars.update(re.findall(r'Set-EnvVar\s+"([A-Z0-9_]+)"', ps1_text))
    assert written_vars, "Expected deploy installers to configure environment variables"

    consumed = _collect_code_env_references() | COMPOSE_INFRA_ENV_VARS
    dead_vars = sorted(v for v in written_vars if v not in consumed)
    assert not dead_vars, f"Deploy installers write unconsumed env vars: {dead_vars}"


def test_pyproject_and_requirements_dependency_parity() -> None:
    """Verify pyproject.toml [project.dependencies] matches requirements.txt package set."""
    pyproject_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pp_deps = pyproject_data["project"]["dependencies"]
    req_lines = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()

    def _normalize(spec: str) -> str:
        return re.split(r"[><=!;\[ ]", spec.strip(), maxsplit=1)[0].lower().replace("_", "-")

    pp_pkgs = {_normalize(dep) for dep in pp_deps if dep.strip() and not dep.strip().startswith("#")}
    req_pkgs = {_normalize(line) for line in req_lines if line.strip() and not line.strip().startswith("#")}

    only_pyproject = sorted(pp_pkgs - req_pkgs)
    only_requirements = sorted(req_pkgs - pp_pkgs)
    assert not only_pyproject and not only_requirements, (
        f"Dependency drift between pyproject.toml and requirements.txt: "
        f"only_pyproject={only_pyproject}, only_requirements={only_requirements}"
    )


def test_active_scripts_compile_and_resolve_monika_imports() -> None:
    """All tracked/active Python scripts under scripts/ must parse cleanly and resolve internal monika imports."""
    scripts_dir = REPO_ROOT / "scripts"
    failures: list[str] = []

    for script_path in sorted(scripts_dir.rglob("*.py")):
        rel = script_path.relative_to(REPO_ROOT).as_posix()
        source = script_path.read_text(encoding="utf-8", errors="strict")
        try:
            tree = ast.parse(source, filename=rel)
        except SyntaxError as exc:
            failures.append(f"{rel}: SyntaxError line {exc.lineno}: {exc.msg}")
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "monika" or alias.name.startswith("monika."):
                        if importlib.util.find_spec(alias.name) is None:
                            failures.append(f"{rel}:{node.lineno} unresolved import {alias.name}")
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and (node.module == "monika" or node.module.startswith("monika."))
            ):
                if importlib.util.find_spec(node.module) is None:
                    failures.append(f"{rel}:{node.lineno} unresolved from-import {node.module}")

    assert not failures, "Broken active scripts:\n" + "\n".join(failures)


def test_ci_and_makefile_hardening_invariants() -> None:
    """Verify CI workflow & Makefile implement Gate 1-12 parity without stale paths."""
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    ci = yaml.safe_load(ci_text)
    jobs = ci["jobs"]

    pg_service = jobs["python-test"]["services"]["postgres"]
    assert pg_service["image"] == "pgvector/pgvector:pg16"
    assert pg_service["env"]["POSTGRES_DB"] == "monika_trading"
    assert "TEST_DATABASE_URL" in ci_text
    assert "COVERAGE_PROCESS_START" in ci_text
    assert "-n auto --dist worksteal" in ci_text
    assert "windows-os-coverage-shard" in jobs
    assert "coverage-gate-100" in jobs
    assert "--fail-under=100" in ci_text
    assert "cargo llvm-cov --fail-under-lines 100 --fail-under-regions 100" in ci_text
    assert "rust-nightly-branch-coverage" in jobs
    assert "tier0-mutation-gate" in jobs
    assert "mutmut" in ci_text
    assert "npm run test:coverage" in ci_text
    assert "npm run test:e2e" in ci_text
    assert "generate_design_tokens.py --check" in ci_text
    assert "docker-build-smoke" in jobs
    assert "test_rust_risk_parity.py" in ci_text
    assert "test_rust_simulation_parity.py" in ci_text
    assert "test_engineering_ratchets.py" in ci_text

    pyproject_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject_data["tool"]["coverage"]["run"]["branch"] is True
    assert "paths" in pyproject_data["tool"]["coverage"]
    assert "mutmut" in pyproject_data["tool"]

    harness_text = (REPO_ROOT / ".github" / "workflows" / "harness-audit.yml").read_text(encoding="utf-8")
    assert "tests/evals " not in harness_text and "tests/benchmark " not in harness_text
    assert "tests/unit/application/evals" in harness_text

    makefile_text = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    for required in (
        "--max-old-space-size=4096",
        "PYTHONIOENCODING",
        "lint-imports:",
        "arch-guards:",
        "tauri-test:",
        "frontend:",
        "cargo:",
        "cargo-cov:",
        "test-coverage:",
        "e2e:",
        "docs-check:",
        "-n auto --dist worksteal",
        "npm run test:coverage",
        "npm run test:e2e",
    ):
        assert required in makefile_text, f"Makefile missing required target/setting: {required}"
