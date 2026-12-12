"""Deterministic lean runtime bundle builder for Monika 1-Click Windows NSIS Installer (S4-B)."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from monika.core.paths import CANONICAL_CONFIG_SEEDS, REPO_ROOT
from monika.interfaces.cli.platform_compat import ensure_utf8_streams

logger = logging.getLogger("Monika.BuildRuntimeBundle")

MANIFEST_FILENAME = "bundle_manifest.json"
VALID_BUNDLE_MODES = frozenset({"trial", "full", "remote_only"})

FORBIDDEN_LEAN_PACKAGES: frozenset[str] = frozenset(
    {
        "claude-agent-sdk",
        "drissionpage",
        "hmmlearn",
        "hypothesis",
        "import-linter",
        "llmlingua",
        "mutmut",
        "pyright",
        "pytest",
        "pytest-asyncio",
        "pytest-cov",
        "pytest-xdist",
        "redis",
        "ruff",
        "timesfm",
        "torch",
    }
)

FORBIDDEN_USER_CONFIG_FILES: frozenset[str] = frozenset(
    {
        "settings.yaml",
        "models.yaml",
        "google_credentials.json",
        ".env",
    }
)


class BundleBuildError(RuntimeError):
    """Raised when runtime staging, security validation, or integrity checks fail closed."""


def normalize_package_name(spec: str) -> str:
    """Normalize a PEP 508 dependency specification or dist-info prefix to canonical lowercase hyphenated name."""
    raw = re.split(r"[><=!;\[ \t]", spec.strip(), maxsplit=1)[0]
    if raw.endswith(".dist-info"):
        raw = raw[: -len(".dist-info")]
        raw = re.split(r"-\d", raw, maxsplit=1)[0]
    return raw.lower().replace("_", "-")


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of a file using streaming chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file_sha256(path: Path, expected_sha256: str) -> str:
    """Verify file SHA-256 against expected hex digest (fail-closed on mismatch)."""
    expected = expected_sha256.strip().lower()
    if len(expected) != 64 or not all(ch in "0123456789abcdef" for ch in expected):
        raise BundleBuildError(f"Invalid expected SHA-256 digest: {expected_sha256!r}")
    actual = compute_file_sha256(path)
    if actual != expected:
        raise BundleBuildError(f"SHA-256 mismatch for {path.name}: expected={expected}, actual={actual}")
    return actual


def validate_pyproject_lean_core(
    pyproject_path: Path,
    *,
    forbidden: frozenset[str] = FORBIDDEN_LEAN_PACKAGES,
) -> list[str]:
    """Ensure `[project.dependencies]` in `pyproject.toml` excludes heavy/unused/dev packages."""
    if not pyproject_path.is_file():
        raise BundleBuildError(f"Missing pyproject.toml: {pyproject_path}")
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    deps = list(data.get("project", {}).get("dependencies", []))
    normalized = [normalize_package_name(str(dep)) for dep in deps if str(dep).strip()]
    violations = sorted(pkg for pkg in normalized if pkg in forbidden)
    if violations:
        raise BundleBuildError(f"Forbidden heavy/dev packages present in [project.dependencies]: {violations}")
    return normalized


def _resolve_safe_dest(dest_root: Path, member_name: str) -> Path:
    clean = member_name.replace("\\", "/").strip()
    if not clean or clean.startswith("/") or re.match(r"^[A-Za-z]:", clean):
        raise BundleBuildError(f"Absolute archive member path rejected fail-closed: {member_name!r}")
    rel = Path(clean)
    target = (dest_root / rel).resolve()
    root_resolved = dest_root.resolve()
    if ".." in rel.parts or (target != root_resolved and not target.is_relative_to(root_resolved)):
        raise BundleBuildError(f"Archive path traversal rejected fail-closed: {member_name!r}")
    return target


def safe_extract_archive(
    archive_path: Path,
    dest_dir: Path,
    *,
    expected_sha256: Optional[str] = None,
) -> list[Path]:
    """Safely extract `.zip` or `.tar*` archives with path-traversal, symlink, and SHA-256 checks."""
    if not archive_path.is_file():
        raise BundleBuildError(f"Archive does not exist: {archive_path}")
    if expected_sha256 is not None:
        verify_file_sha256(archive_path, expected_sha256)

    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    lower_name = archive_path.name.lower()

    if lower_name.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise BundleBuildError(f"Symlink archive member rejected fail-closed: {info.filename!r}")
                target = _resolve_safe_dest(dest_dir, info.filename)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted.append(target)
        return extracted

    if lower_name.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    raise BundleBuildError(f"Link archive member rejected fail-closed: {member.name!r}")
                target = _resolve_safe_dest(dest_dir, member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src_fh = tf.extractfile(member)
                    if src_fh is None:
                        raise BundleBuildError(f"Unreadable tar member: {member.name!r}")
                    with src_fh, target.open("wb") as dst:
                        shutil.copyfileobj(src_fh, dst)
                    extracted.append(target)
        return extracted

    raise BundleBuildError(f"Unsupported archive format: {archive_path.name}")


def stage_config_seeds(repo_root: Path, target_seed_dirs: Sequence[Path]) -> list[str]:
    """Copy the 9 canonical factory seed files into target seed directories without user secrets."""
    config_src = (repo_root / "config").resolve()
    if not config_src.is_dir():
        raise BundleBuildError(f"Missing repository config directory: {config_src}")

    staged_paths: list[str] = []
    for rel_seed in CANONICAL_CONFIG_SEEDS:
        src_file = (config_src / rel_seed).resolve()
        if not src_file.is_file():
            raise BundleBuildError(f"Missing canonical config seed file: {src_file}")

    for raw_dir in target_seed_dirs:
        seed_dir = raw_dir.resolve()
        seed_dir.mkdir(parents=True, exist_ok=True)
        for existing in seed_dir.rglob("*"):
            if existing.is_file() and (existing.name in FORBIDDEN_USER_CONFIG_FILES or existing.name.endswith(".bak")):
                raise BundleBuildError(f"Forbidden user config or backup leaked into seed dir: {existing}")
        for rel_seed in CANONICAL_CONFIG_SEEDS:
            src_file = (config_src / rel_seed).resolve()
            dst_file = (seed_dir / rel_seed).resolve()
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            staged_paths.append(dst_file.as_posix())

    return staged_paths


def stage_native_artifacts(
    site_packages_dir: Path,
    *,
    repo_root: Path,
    rust_dll_path: Optional[Path] = None,
    ea_binary_path: Optional[Path] = None,
    require_rust_dll: bool = True,
    require_ea_binary: bool = True,
) -> dict[str, str]:
    """Stage `monika_core_rs.dll` and `AIAgent_EA.ex5` into bundled `monika` package paths."""
    staged: dict[str, str] = {}

    eff_rust = rust_dll_path
    if eff_rust is None:
        candidates = (
            repo_root / "src" / "monika" / "core" / "native" / "monika_core_rs.dll",
            repo_root
            / "src"
            / "monika"
            / "core"
            / "native"
            / "monika_core_rs"
            / "target"
            / "release"
            / "monika_core_rs.dll",
        )
        eff_rust = next((cand for cand in candidates if cand.is_file()), None)

    if eff_rust is not None and eff_rust.is_file():
        dst_rust = site_packages_dir / "monika" / "core" / "native" / "monika_core_rs.dll"
        dst_rust.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(eff_rust, dst_rust)
        staged["rust_dll"] = compute_file_sha256(dst_rust)
    elif require_rust_dll:
        raise BundleBuildError("Required native kernel DLL `monika_core_rs.dll` not found")

    eff_ea = ea_binary_path
    if eff_ea is None:
        cand_ea = repo_root / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.ex5"
        eff_ea = cand_ea if cand_ea.is_file() else None

    if eff_ea is not None and eff_ea.is_file():
        dst_ea = site_packages_dir / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.ex5"
        dst_ea.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(eff_ea, dst_ea)
        staged["ea_binary"] = compute_file_sha256(dst_ea)
    elif require_ea_binary:
        raise BundleBuildError("Required MetaTrader 5 bridge binary `AIAgent_EA.ex5` not found")

    return staged


def stage_postgres_portable(
    runtime_dir: Path,
    *,
    pg_archive: Path,
    pgvector_dir: Optional[Path] = None,
    expected_pg_sha256: Optional[str] = None,
    require_pgvector: bool = True,
) -> dict[str, Any]:
    """Extract Portable PostgreSQL 16 into `runtime/postgres` and overlay `pgvector` artifacts."""
    pg_root = (runtime_dir / "postgres").resolve()
    if pg_root.exists():
        shutil.rmtree(pg_root)
    tmp_extract = (runtime_dir / "_pg_extract_tmp").resolve()
    if tmp_extract.exists():
        shutil.rmtree(tmp_extract)

    try:
        safe_extract_archive(pg_archive, tmp_extract, expected_sha256=expected_pg_sha256)
        if (tmp_extract / "bin" / "initdb.exe").is_file():
            shutil.move(str(tmp_extract), str(pg_root))
        else:
            nested_dirs = [p for p in tmp_extract.iterdir() if p.is_dir() and (p / "bin" / "initdb.exe").is_file()]
            if len(nested_dirs) != 1:
                raise BundleBuildError("Portable PostgreSQL archive must contain bin/initdb.exe")
            shutil.move(str(nested_dirs[0]), str(pg_root))
    finally:
        if tmp_extract.exists():
            shutil.rmtree(tmp_extract, ignore_errors=True)

    for required_exe in ("initdb.exe", "pg_ctl.exe"):
        if not (pg_root / "bin" / required_exe).is_file():
            raise BundleBuildError(f"Missing required PostgreSQL binary: postgres/bin/{required_exe}")

    # Strip EDB desktop GUI, manual docs, C headers, and symbol bloat unused by portable runtime.
    for bloat_dir in ("pgAdmin 4", "StackBuilder", "doc", "include", "symbols"):
        candidate = pg_root / bloat_dir
        if candidate.is_dir():
            shutil.rmtree(candidate, ignore_errors=True)
    pg_bin_dir = pg_root / "bin"
    for bloat_bin in pg_bin_dir.glob("wx*.dll"):
        bloat_bin.unlink(missing_ok=True)
    for unused_exe in (
        "stackbuilder.exe",
        "pgbench.exe",
        "ecpg.exe",
        "isolationtester.exe",
        "pg_regress.exe",
        "pg_regress_ecpg.exe",
        "pg_isolation_regress.exe",
    ):
        (pg_bin_dir / unused_exe).unlink(missing_ok=True)

    pgvector_staged: list[str] = []
    if pgvector_dir is not None:
        vec_src = pgvector_dir.resolve()
        vec_dll = vec_src / "vector.dll"
        if not vec_dll.is_file():
            vec_dll = vec_src / "lib" / "vector.dll"
        if not vec_dll.is_file():
            raise BundleBuildError(f"Missing CI-compiled pgvector `vector.dll` in {vec_src}")

        dst_lib = pg_root / "lib"
        dst_lib.mkdir(parents=True, exist_ok=True)
        shutil.copy2(vec_dll, dst_lib / "vector.dll")
        pgvector_staged.append("lib/vector.dll")

        ext_candidates = [vec_src, vec_src / "share" / "extension"]
        ext_files = [
            f
            for base in ext_candidates
            if base.is_dir()
            for f in sorted(base.iterdir(), key=lambda p: p.name.lower())
            if f.is_file() and (f.name == "vector.control" or (f.name.startswith("vector--") and f.suffix == ".sql"))
        ]
        if not any(f.name == "vector.control" for f in ext_files):
            raise BundleBuildError(f"Missing pgvector extension metadata `vector.control` in {vec_src}")

        dst_ext = pg_root / "share" / "extension"
        dst_ext.mkdir(parents=True, exist_ok=True)
        for ext_file in ext_files:
            shutil.copy2(ext_file, dst_ext / ext_file.name)
            pgvector_staged.append(f"share/extension/{ext_file.name}")
    elif require_pgvector:
        if (
            not (pg_root / "lib" / "vector.dll").is_file()
            or not (pg_root / "share" / "extension" / "vector.control").is_file()
        ):
            raise BundleBuildError(
                "pgvector artifacts (`lib/vector.dll` & `vector.control`) are required for Full tier"
            )

    return {"postgres_root": str(pg_root), "pgvector_files": pgvector_staged}


def stage_vcredist(
    runtime_dir: Path,
    vcredist_path: Path,
    *,
    expected_sha256: Optional[str] = None,
) -> Path:
    """Stage `VC_redist.x64.exe` into `runtime/` for silent runtime prerequisite installation."""
    src = vcredist_path.resolve()
    if not src.is_file():
        raise BundleBuildError(f"Missing VC_redist.x64.exe source: {src}")
    if expected_sha256 is not None:
        verify_file_sha256(src, expected_sha256)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    dst = runtime_dir / "VC_redist.x64.exe"
    shutil.copy2(src, dst)
    return dst


def prune_site_packages(site_packages_dir: Path) -> int:
    """Remove `__pycache__`, bytecode artifacts, and embedded test directories to minimize installer payload."""
    if not site_packages_dir.is_dir():
        return 0
    removed = 0
    for root, dirs, files in os.walk(site_packages_dir, topdown=False):
        root_path = Path(root)
        for fname in files:
            if fname.endswith((".pyc", ".pyo")):
                (root_path / fname).unlink(missing_ok=True)
                removed += 1
        for dname in dirs:
            if dname == "__pycache__":
                shutil.rmtree(root_path / dname, ignore_errors=True)
                removed += 1
            elif dname in ("tests", "test") and root_path.parent == site_packages_dir:
                shutil.rmtree(root_path / dname, ignore_errors=True)
                removed += 1
    return removed


CRITICAL_BUNDLED_IMPORTS: tuple[str, ...] = (
    "monika",
    "monika.interfaces.cli.main",
    "monika.interfaces.dashboard.api",
    "monika.application.bootstrap",
    "monika.application.main",
    "monika.core.primitives.decision_primitives",
    "monika.infrastructure.database.alembic_runner",
    "monika.core.native.rust_bridge",
    "monika.infrastructure.mcp.servers.excel_server",
    "fastapi",
    "uvicorn",
    "websockets",
    "asyncpg",
    "aiosqlite",
    "psycopg",
    "msgspec",
    "python_multipart",
)


def verify_bundled_python_imports(
    python_exe: Path,
    *,
    modules: Sequence[str] = CRITICAL_BUNDLED_IMPORTS,
) -> list[str]:
    """Verify bundled Python imports cleanly in strict `-I` isolated mode without host site leaks."""
    if not python_exe.is_file():
        raise BundleBuildError(f"Bundled python executable missing for import check: {python_exe}")
    probe_code = (
        "import importlib, sys; "
        "mods = sys.argv[1:]; "
        "[importlib.import_module(m) for m in mods]; "
        "print('OK:' + str(len(mods)))"
    )
    proc = subprocess.run(
        [str(python_exe), "-I", "-B", "-c", probe_code, *modules],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise BundleBuildError(
            f"Isolated bundled Python import check (`python -I`) failed (exit={proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()}"
        )
    return list(modules)


def audit_forbidden_packages(
    site_packages_dir: Path,
    *,
    forbidden: frozenset[str] = FORBIDDEN_LEAN_PACKAGES,
) -> None:
    """Fail closed if any excluded heavy/dev package is present inside bundled `site-packages`."""
    if not site_packages_dir.is_dir():
        raise BundleBuildError(f"Missing site-packages directory: {site_packages_dir}")
    found: set[str] = set()
    for entry in site_packages_dir.iterdir():
        pkg_name = normalize_package_name(entry.name)
        if pkg_name in forbidden:
            found.add(pkg_name)
    if found:
        raise BundleBuildError(f"Forbidden heavy/dev packages detected in bundled site-packages: {sorted(found)}")


def generate_bundle_manifest(
    runtime_dir: Path,
    *,
    bundle_mode: str,
    python_version: str = "3.14",
    size_budget_mb: Optional[float] = None,
) -> Path:
    """Write deterministic `bundle_manifest.json` with per-file SHA-256 checksums and size budget validation."""
    if bundle_mode not in VALID_BUNDLE_MODES:
        raise BundleBuildError(f"Unsupported bundle mode: {bundle_mode!r}")
    root = runtime_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)

    files_meta: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for file_path in sorted(
        (p for p in root.rglob("*") if p.is_file() and p.name != MANIFEST_FILENAME), key=lambda p: p.as_posix()
    ):
        rel = file_path.relative_to(root).as_posix()
        size = file_path.stat().st_size
        total_bytes += size
        files_meta[rel] = {
            "size_bytes": size,
            "sha256": compute_file_sha256(file_path),
        }

    total_mb = round(total_bytes / (1024 * 1024), 3)
    if size_budget_mb is not None and total_mb > float(size_budget_mb):
        raise BundleBuildError(
            f"Bundle size {total_mb:.2f} MB exceeds fail-closed budget {float(size_budget_mb):.2f} MB"
        )

    manifest = {
        "schema_version": 1,
        "bundle_mode": bundle_mode,
        "python_version": python_version,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "file_count": len(files_meta),
        "total_bytes": total_bytes,
        "total_mb": total_mb,
        "files": files_meta,
    }
    manifest_path = root / MANIFEST_FILENAME
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest_path


def verify_bundle_manifest(runtime_dir: Path) -> dict[str, Any]:
    """Verify staged runtime matches `bundle_manifest.json` checksums without missing or unexpected files."""
    root = runtime_dir.resolve()
    manifest_path = root / MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise BundleBuildError(f"Missing bundle manifest: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_files: dict[str, dict[str, Any]] = dict(data.get("files", {}))

    actual_rel_files = {
        p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file() and p.name != MANIFEST_FILENAME
    }
    missing = sorted(set(expected_files) - set(actual_rel_files))
    unexpected = sorted(set(actual_rel_files) - set(expected_files))
    if missing or unexpected:
        raise BundleBuildError(f"Bundle manifest file drift (missing={missing}, unexpected={unexpected})")

    for rel, meta in expected_files.items():
        verify_file_sha256(actual_rel_files[rel], str(meta["sha256"]))
    return data


def write_tauri_bundle_config(
    config_path: Path,
    *,
    include_runtime: bool,
    runtime_rel_pattern: str = "runtime/**/*",
) -> Path:
    """Write Tauri CLI `--config` JSON override toggling bundled `runtime/**/*` resources."""
    payload: dict[str, Any] = {
        "bundle": {
            "resources": [runtime_rel_pattern] if include_runtime else [],
        }
    }
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return config_path


def _install_lean_python_deps(
    *,
    python_exe: Path,
    repo_root: Path,
    site_packages_dir: Path,
    wheelhouse_dir: Optional[Path],
) -> None:
    req_file = repo_root / "requirements.txt"
    base_cmd: list[str] = [
        str(python_exe),
        "-m",
        "pip",
        "install",
        "--no-warn-script-location",
        "--target",
        str(site_packages_dir),
    ]
    if wheelhouse_dir is not None:
        base_cmd.extend(["--no-index", "--find-links", str(wheelhouse_dir)])

    install_steps = (
        ("requirements", [*base_cmd, "-r", str(req_file)]),
        ("monika package", [*base_cmd, "--no-deps", str(repo_root)]),
    )
    for label, cmd in install_steps:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise BundleBuildError(
                f"pip install into runtime failed during {label} (exit={proc.returncode}): {proc.stderr or proc.stdout}"
            )


def _resolve_python_layout(python_dir: Path, archive: Path, expected_sha256: Optional[str]) -> tuple[Path, Path]:
    with tempfile.TemporaryDirectory(dir=python_dir.parent, prefix="_py_extract_") as raw_tmp:
        tmp_dir = Path(raw_tmp)
        safe_extract_archive(archive, tmp_dir, expected_sha256=expected_sha256)
        if (tmp_dir / "python.exe").is_file():
            shutil.move(str(tmp_dir), str(python_dir))
        elif (tmp_dir / "python" / "python.exe").is_file():
            shutil.move(str(tmp_dir / "python"), str(python_dir))
        else:
            raise BundleBuildError("Python standalone archive must contain python.exe")

    python_exe = python_dir / "python.exe"
    site_packages = python_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    return python_exe, site_packages


def build_runtime_bundle(
    *,
    output_dir: Path,
    mode: str = "full",
    repo_root: Path = REPO_ROOT,
    python_archive: Optional[Path] = None,
    python_sha256: Optional[str] = None,
    pg_archive: Optional[Path] = None,
    pg_sha256: Optional[str] = None,
    pgvector_dir: Optional[Path] = None,
    vcredist_path: Optional[Path] = None,
    vcredist_sha256: Optional[str] = None,
    rust_dll_path: Optional[Path] = None,
    ea_binary_path: Optional[Path] = None,
    wheelhouse_dir: Optional[Path] = None,
    skip_pip_install: bool = False,
    require_native_artifacts: bool = True,
    size_budget_mb: Optional[float] = 950.0,
    tauri_config_out: Optional[Path] = None,
) -> dict[str, Any]:
    """Assemble verified Monika runtime staging tree for NSIS packaging."""
    if mode not in VALID_BUNDLE_MODES:
        raise BundleBuildError(f"Invalid bundle mode {mode!r}; expected one of {sorted(VALID_BUNDLE_MODES)}")

    validate_pyproject_lean_core(repo_root / "pyproject.toml")

    runtime_dir = output_dir.resolve()
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    if mode == "remote_only":
        manifest_path = generate_bundle_manifest(runtime_dir, bundle_mode=mode, size_budget_mb=size_budget_mb)
        manifest = verify_bundle_manifest(runtime_dir)
        if tauri_config_out is not None:
            write_tauri_bundle_config(tauri_config_out, include_runtime=False)
        return {"manifest_path": str(manifest_path), "manifest": manifest}

    if python_archive is None:
        raise BundleBuildError("--python-archive is required for `trial` and `full` bundle modes")

    python_dir = runtime_dir / "python"
    python_exe, site_packages = _resolve_python_layout(python_dir, python_archive, python_sha256)

    if not skip_pip_install:
        _install_lean_python_deps(
            python_exe=python_exe,
            repo_root=repo_root,
            site_packages_dir=site_packages,
            wheelhouse_dir=wheelhouse_dir,
        )

    stage_config_seeds(
        repo_root,
        [runtime_dir / "config_seed", site_packages / "monika" / "config_seed"],
    )
    stage_native_artifacts(
        site_packages,
        repo_root=repo_root,
        rust_dll_path=rust_dll_path,
        ea_binary_path=ea_binary_path,
        require_rust_dll=require_native_artifacts,
        require_ea_binary=require_native_artifacts,
    )
    prune_site_packages(site_packages)
    audit_forbidden_packages(site_packages)
    if not skip_pip_install:
        verify_bundled_python_imports(python_exe)

    if mode == "full" or pg_archive is not None:
        if pg_archive is None:
            raise BundleBuildError("--pg-archive is required when building `full` bundle mode")
        stage_postgres_portable(
            runtime_dir,
            pg_archive=pg_archive,
            pgvector_dir=pgvector_dir,
            expected_pg_sha256=pg_sha256,
            require_pgvector=(mode == "full"),
        )

    if vcredist_path is not None:
        stage_vcredist(runtime_dir, vcredist_path, expected_sha256=vcredist_sha256)

    manifest_path = generate_bundle_manifest(runtime_dir, bundle_mode=mode, size_budget_mb=size_budget_mb)
    manifest = verify_bundle_manifest(runtime_dir)
    if tauri_config_out is not None:
        write_tauri_bundle_config(tauri_config_out, include_runtime=True)
    return {"manifest_path": str(manifest_path), "manifest": manifest}


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for building or verifying Monika Windows installer runtime staging."""
    ensure_utf8_streams()
    parser = argparse.ArgumentParser(description="Build lean Monika Windows NSIS runtime bundle")
    parser.add_argument("--mode", choices=sorted(VALID_BUNDLE_MODES), default="full")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "apps" / "monika-native" / "src-tauri" / "runtime",
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--python-archive", type=Path, default=None)
    parser.add_argument("--python-sha256", default=None)
    parser.add_argument("--pg-archive", type=Path, default=None)
    parser.add_argument("--pg-sha256", default=None)
    parser.add_argument("--pgvector-dir", type=Path, default=None)
    parser.add_argument("--vcredist-path", type=Path, default=None)
    parser.add_argument("--vcredist-sha256", default=None)
    parser.add_argument("--rust-dll-path", type=Path, default=None)
    parser.add_argument("--ea-binary-path", type=Path, default=None)
    parser.add_argument("--wheelhouse-dir", type=Path, default=None)
    parser.add_argument("--skip-pip-install", action="store_true")
    parser.add_argument("--allow-missing-native", action="store_true")
    parser.add_argument("--size-budget-mb", type=float, default=950.0)
    parser.add_argument("--write-tauri-config", type=Path, default=None)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--verify-imports", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.verify_only:
        manifest = verify_bundle_manifest(args.output_dir)
        if args.verify_imports and manifest.get("bundle_mode") != "remote_only":
            verify_bundled_python_imports(args.output_dir / "python" / "python.exe")
        logger.info(
            "Verified bundle (%s): %d files, %.2f MB",
            manifest["bundle_mode"],
            manifest["file_count"],
            manifest["total_mb"],
        )
        return 0

    result = build_runtime_bundle(
        output_dir=args.output_dir,
        mode=args.mode,
        repo_root=args.repo_root,
        python_archive=args.python_archive,
        python_sha256=args.python_sha256,
        pg_archive=args.pg_archive,
        pg_sha256=args.pg_sha256,
        pgvector_dir=args.pgvector_dir,
        vcredist_path=args.vcredist_path,
        vcredist_sha256=args.vcredist_sha256,
        rust_dll_path=args.rust_dll_path,
        ea_binary_path=args.ea_binary_path,
        wheelhouse_dir=args.wheelhouse_dir,
        skip_pip_install=bool(args.skip_pip_install),
        require_native_artifacts=not bool(args.allow_missing_native),
        size_budget_mb=args.size_budget_mb,
        tauri_config_out=args.write_tauri_config,
    )
    manifest = result["manifest"]
    logger.info(
        "Built %s bundle: %d files, %.2f MB", manifest["bundle_mode"], manifest["file_count"], manifest["total_mb"]
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
