"""Unit and contract tests for S4-B lean runtime bundle builder, NSIS hooks, and VPS installers."""

from __future__ import annotations

import io
import json
import runpy
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

from installer.windows import build_runtime_bundle as brb
from monika.core.paths import CANONICAL_CONFIG_SEEDS, REPO_ROOT


def _make_zip(path: Path, entries: dict[str, bytes], *, symlinks: tuple[str, ...] = ()) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            if name.endswith("/"):
                zf.writestr(name, b"")
            else:
                zf.writestr(name, data)
        for link_name in symlinks:
            info = zipfile.ZipInfo(link_name)
            info.external_attr = 0o120777 << 16
            zf.writestr(info, b"/etc/passwd")
    return path


def _make_tar_gz(
    path: Path, entries: dict[str, bytes], *, dir_entries: tuple[str, ...] = (), symlinks: tuple[str, ...] = ()
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tf:
        for dname in dir_entries:
            ti = tarfile.TarInfo(dname)
            ti.type = tarfile.DIRTYPE
            tf.addfile(ti)
        for name, data in entries.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        for link_name in symlinks:
            ti = tarfile.TarInfo(link_name)
            ti.type = tarfile.SYMTYPE
            ti.linkname = "/etc/passwd"
            tf.addfile(ti)
    return path


def _make_fake_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "monika-test"\ndependencies = ["pydantic>=2.7.0", "fastapi>=0.111.0"]\n',
        encoding="utf-8",
    )
    (root / "requirements.txt").write_text("pydantic>=2.7.0\nfastapi>=0.111.0\n", encoding="utf-8")
    cfg = root / "config"
    for rel in CANONICAL_CONFIG_SEEDS:
        dst = cfg / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(f"seed:{rel}\n", encoding="utf-8")
    return root


def _make_python_zip(path: Path, *, nested: bool = False) -> Path:
    prefix = "python/" if nested else ""
    return _make_zip(
        path,
        {
            f"{prefix}python.exe": b"MZ_FAKE_PY314",
            f"{prefix}Lib/site-packages/monika/__init__.py": b"__version__ = '1.0.0'\n",
            f"{prefix}Lib/site-packages/monika/__pycache__/x.pyc": b"\x00",
            f"{prefix}Lib/site-packages/monika/tests/t.py": b"assert True\n",
            f"{prefix}Lib/site-packages/monika/sub/tests/keep.py": b"keep = 1\n",
            f"{prefix}Lib/site-packages/monika/old.pyo": b"\x00",
        },
    )


def _make_pg_zip(
    path: Path,
    *,
    nested_prefix: str = "",
    include_pg_ctl: bool = True,
    include_pgvec: bool = False,
    include_bloat: bool = False,
) -> Path:
    entries: dict[str, bytes] = {
        f"{nested_prefix}bin/initdb.exe": b"MZ_INITDB",
    }
    if include_pg_ctl:
        entries[f"{nested_prefix}bin/pg_ctl.exe"] = b"MZ_PGCTL"
    if include_pgvec:
        entries[f"{nested_prefix}lib/vector.dll"] = b"MZ_VECTOR_DLL"
        entries[f"{nested_prefix}share/extension/vector.control"] = b"default_version = '0.8.0'\n"
    if include_bloat:
        entries[f"{nested_prefix}pgAdmin 4/pgAdmin4.exe"] = b"MZ_PGADMIN"
        entries[f"{nested_prefix}StackBuilder/stackbuilder.exe"] = b"MZ_SB"
        entries[f"{nested_prefix}doc/index.html"] = b"<html></html>"
        entries[f"{nested_prefix}include/postgres_ext.h"] = b"#define PG_EXT\n"
        entries[f"{nested_prefix}bin/wxbase326u.dll"] = b"MZ_WX"
        entries[f"{nested_prefix}bin/stackbuilder.exe"] = b"MZ_SB_BIN"
    return _make_zip(path, entries)


def test_package_name_sha256_and_pyproject_lean_audit(tmp_path: Path) -> None:
    """Verify PEP 508 name normalization, SHA-256 verification, and lean dependency auditing."""
    assert brb.normalize_package_name("claude_agent_sdk-0.2.181.dist-info") == "claude-agent-sdk"
    assert brb.normalize_package_name("SQLAlchemy[asyncio]>=2.0.30") == "sqlalchemy"

    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"monika-s4b-payload")
    digest = brb.compute_file_sha256(sample)
    assert brb.verify_file_sha256(sample, digest.upper()) == digest

    with pytest.raises(brb.BundleBuildError, match="Invalid expected SHA-256"):
        brb.verify_file_sha256(sample, "short")
    with pytest.raises(brb.BundleBuildError, match="SHA-256 mismatch"):
        brb.verify_file_sha256(sample, "0" * 64)

    # Real repo pyproject.toml & requirements.txt must pass lean core audit and include critical deps
    core_deps = brb.validate_pyproject_lean_core(REPO_ROOT / "pyproject.toml")
    assert "fastapi" in core_deps
    assert "python-multipart" in core_deps
    assert "msgspec" in core_deps
    assert "psycopg" in core_deps
    assert not (set(core_deps) & brb.FORBIDDEN_LEAN_PACKAGES)
    req_txt = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "python-multipart" in req_txt
    assert "msgspec" in req_txt
    assert "psycopg[binary,pool]" in req_txt

    with pytest.raises(brb.BundleBuildError, match="Missing pyproject.toml"):
        brb.validate_pyproject_lean_core(tmp_path / "missing.toml")

    bad_pp = tmp_path / "bad_pyproject.toml"
    bad_pp.write_text('[project]\nname = "bad"\ndependencies = ["llmlingua>=0.2.2"]\n', encoding="utf-8")
    with pytest.raises(brb.BundleBuildError, match="Forbidden heavy/dev packages"):
        brb.validate_pyproject_lean_core(bad_pp)


def test_safe_extract_archive_zip_tar_and_traversal_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify `.zip` & `.tar.gz` extraction, checksum gating, and Zip/Tar-Slip fail-closed rejections."""
    with pytest.raises(brb.BundleBuildError, match="does not exist"):
        brb.safe_extract_archive(tmp_path / "missing.zip", tmp_path / "out")

    bad_ext = tmp_path / "archive.rar"
    bad_ext.write_bytes(b"rar")
    with pytest.raises(brb.BundleBuildError, match="Unsupported archive"):
        brb.safe_extract_archive(bad_ext, tmp_path / "out")

    good_zip = _make_zip(tmp_path / "good.zip", {"dir_a/": b"", "dir_a/ok.txt": b"hello"})
    good_sha = brb.compute_file_sha256(good_zip)
    extracted = brb.safe_extract_archive(good_zip, tmp_path / "out_zip", expected_sha256=good_sha)
    assert len(extracted) == 1 and (tmp_path / "out_zip" / "dir_a" / "ok.txt").read_bytes() == b"hello"

    good_tar = _make_tar_gz(tmp_path / "good.tar.gz", {"sub/a.txt": b"tar_ok"}, dir_entries=("sub",))
    extracted_tar = brb.safe_extract_archive(good_tar, tmp_path / "out_tar")
    assert len(extracted_tar) == 1 and (tmp_path / "out_tar" / "sub" / "a.txt").read_bytes() == b"tar_ok"

    # Security rejections: Zip-Slip, absolute path, symlink in zip/tar, FIFO non-file tar member, unreadable tar member
    slip_zip = _make_zip(tmp_path / "slip.zip", {"../escape.txt": b"evil"})
    with pytest.raises(brb.BundleBuildError, match="traversal"):
        brb.safe_extract_archive(slip_zip, tmp_path / "out_bad1")

    abs_zip = _make_zip(tmp_path / "abs.zip", {"C:/Windows/evil.txt": b"evil"})
    with pytest.raises(brb.BundleBuildError, match="Absolute archive"):
        brb.safe_extract_archive(abs_zip, tmp_path / "out_bad2")

    sym_zip = _make_zip(tmp_path / "sym.zip", {}, symlinks=("evil_link",))
    with pytest.raises(brb.BundleBuildError, match="Symlink"):
        brb.safe_extract_archive(sym_zip, tmp_path / "out_bad3")

    sym_tar = _make_tar_gz(tmp_path / "sym.tar.gz", {}, symlinks=("evil_tar_link",))
    with pytest.raises(brb.BundleBuildError, match="Link archive"):
        brb.safe_extract_archive(sym_tar, tmp_path / "out_bad4")

    fifo_tar = tmp_path / "fifo.tar.gz"
    with tarfile.open(fifo_tar, "w:gz") as tf:
        ti = tarfile.TarInfo("pipe_entry")
        ti.type = tarfile.FIFOTYPE
        tf.addfile(ti)
    assert brb.safe_extract_archive(fifo_tar, tmp_path / "out_fifo") == []

    monkeypatch.setattr(tarfile.TarFile, "extractfile", lambda self, member: None)
    with pytest.raises(brb.BundleBuildError, match="Unreadable tar member"):
        brb.safe_extract_archive(good_tar, tmp_path / "out_unreadable")


def test_stage_config_seeds_native_artifacts_and_forbidden_audits(tmp_path: Path) -> None:
    """Verify 9 canonical config seeds, native artifacts discovery, pruning, and forbidden audits."""
    repo = _make_fake_repo(tmp_path / "repo")
    target_dir = tmp_path / "seed_out"
    (target_dir / "nested").mkdir(parents=True)
    (target_dir / "nested" / "ok.txt").write_text("benign", encoding="utf-8")

    staged = brb.stage_config_seeds(repo, [target_dir])
    assert len(staged) == len(CANONICAL_CONFIG_SEEDS)
    for rel in CANONICAL_CONFIG_SEEDS:
        assert (target_dir / rel).is_file()

    # Secret or backup in target seed dir must fail closed
    (target_dir / "settings.yaml").write_text("secret: true\n", encoding="utf-8")
    with pytest.raises(brb.BundleBuildError, match="Forbidden user config"):
        brb.stage_config_seeds(repo, [target_dir])

    # Missing config dir / missing seed file
    with pytest.raises(brb.BundleBuildError, match="Missing repository config"):
        brb.stage_config_seeds(tmp_path / "empty_repo", [tmp_path / "s2"])
    (repo / "config" / CANONICAL_CONFIG_SEEDS[0]).unlink()
    with pytest.raises(brb.BundleBuildError, match="Missing canonical config seed"):
        brb.stage_config_seeds(repo, [tmp_path / "s3"])

    # Native artifact staging: target/release auto-discovery, optional skip, and fail-closed missing
    sp = tmp_path / "site_packages"
    sp.mkdir()
    assert brb.stage_native_artifacts(sp, repo_root=repo, require_rust_dll=False, require_ea_binary=False) == {}

    with pytest.raises(brb.BundleBuildError, match="monika_core_rs.dll"):
        brb.stage_native_artifacts(sp, repo_root=repo, require_rust_dll=True, require_ea_binary=False)

    rel_dll = (
        repo / "src" / "monika" / "core" / "native" / "monika_core_rs" / "target" / "release" / "monika_core_rs.dll"
    )
    rel_dll.parent.mkdir(parents=True)
    rel_dll.write_bytes(b"MZ_RUST")
    with pytest.raises(brb.BundleBuildError, match="AIAgent_EA.ex5"):
        brb.stage_native_artifacts(sp, repo_root=repo, require_rust_dll=True, require_ea_binary=True)

    ea_path = repo / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.ex5"
    ea_path.parent.mkdir(parents=True)
    ea_path.write_bytes(b"EX5_BIN")
    nat = brb.stage_native_artifacts(sp, repo_root=repo)
    assert set(nat) == {"rust_dll", "ea_binary"}

    # Pruning & forbidden package audit
    assert brb.prune_site_packages(tmp_path / "no_sp") == 0
    (sp / "llmlingua-0.2.2.dist-info").mkdir()
    with pytest.raises(brb.BundleBuildError, match="Forbidden heavy/dev packages"):
        brb.audit_forbidden_packages(sp)
    with pytest.raises(brb.BundleBuildError, match="Missing site-packages"):
        brb.audit_forbidden_packages(tmp_path / "no_sp")


def test_stage_postgres_vcredist_manifest_and_full_bundle_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify full/trial/remote_only bundle builds, PG16+pgvector staging, manifest checks, and CLI."""
    repo = _make_fake_repo(tmp_path / "repo")
    rust_dll = tmp_path / "artifacts" / "monika_core_rs.dll"
    rust_dll.parent.mkdir(parents=True)
    rust_dll.write_bytes(b"MZ_RUST_PROD")
    ea_bin = tmp_path / "artifacts" / "AIAgent_EA.ex5"
    ea_bin.write_bytes(b"EX5_PROD")
    vcredist = tmp_path / "artifacts" / "VC_redist.x64.exe"
    vcredist.write_bytes(b"MZ_VCREDIST")

    py_zip = _make_python_zip(tmp_path / "py314.zip", nested=False)
    py_nested_zip = _make_python_zip(tmp_path / "py314_nested.zip", nested=True)
    py_bad_zip = _make_zip(tmp_path / "py_bad.zip", {"readme.txt": b"no python.exe"})

    pg_flat_zip = _make_pg_zip(tmp_path / "pg_flat.zip", nested_prefix="", include_pgvec=True)
    pg_nested_zip = _make_pg_zip(
        tmp_path / "pg_nested.zip", nested_prefix="pgsql/", include_pgvec=False, include_bloat=True
    )
    pg_missing_ctl = _make_pg_zip(tmp_path / "pg_noctl.zip", include_pg_ctl=False)
    pg_bad_zip = _make_zip(tmp_path / "pg_bad.zip", {"empty.txt": b"x"})

    pgvec_flat = tmp_path / "pgvec_flat"
    pgvec_flat.mkdir()
    (pgvec_flat / "vector.dll").write_bytes(b"MZ_VEC")
    (pgvec_flat / "vector.control").write_text("default_version = '0.8.0'\n", encoding="utf-8")
    (pgvec_flat / "vector--0.8.0.sql").write_text("-- sql\n", encoding="utf-8")

    pgvec_lib = tmp_path / "pgvec_lib"
    (pgvec_lib / "lib").mkdir(parents=True)
    (pgvec_lib / "lib" / "vector.dll").write_bytes(b"MZ_VEC2")

    # Test PG edge cases
    rt_pg = tmp_path / "rt_pg"
    (rt_pg / "postgres").mkdir(parents=True)
    (rt_pg / "_pg_extract_tmp").mkdir(parents=True)
    pg_res = brb.stage_postgres_portable(rt_pg, pg_archive=pg_nested_zip, pgvector_dir=pgvec_flat)
    assert "lib/vector.dll" in pg_res["pgvector_files"]
    for stripped in ("pgAdmin 4", "StackBuilder", "doc", "include"):
        assert not (rt_pg / "postgres" / stripped).exists()
    assert not (rt_pg / "postgres" / "bin" / "wxbase326u.dll").exists()
    assert not (rt_pg / "postgres" / "bin" / "stackbuilder.exe").exists()

    assert (
        brb.stage_postgres_portable(tmp_path / "rt_pg_flat", pg_archive=pg_flat_zip, require_pgvector=False)[
            "pgvector_files"
        ]
        == []
    )
    assert (
        brb.stage_postgres_portable(tmp_path / "rt_pg_flat2", pg_archive=pg_flat_zip, require_pgvector=True)[
            "pgvector_files"
        ]
        == []
    )

    with pytest.raises(brb.BundleBuildError, match="pgvector artifacts"):
        brb.stage_postgres_portable(tmp_path / "rt_pg_no_vec", pg_archive=pg_nested_zip, require_pgvector=True)
    with pytest.raises(brb.BundleBuildError, match="bin/initdb.exe"):
        brb.stage_postgres_portable(tmp_path / "rt_pg_bad", pg_archive=pg_bad_zip)
    with pytest.raises(brb.BundleBuildError, match="pg_ctl.exe"):
        brb.stage_postgres_portable(tmp_path / "rt_pg_noctl", pg_archive=pg_missing_ctl)
    with pytest.raises(brb.BundleBuildError, match="vector.dll"):
        brb.stage_postgres_portable(tmp_path / "rt_pg_nodll", pg_archive=pg_nested_zip, pgvector_dir=tmp_path)
    with pytest.raises(brb.BundleBuildError, match="vector.control"):
        brb.stage_postgres_portable(tmp_path / "rt_pg_noctrl", pg_archive=pg_nested_zip, pgvector_dir=pgvec_lib)

    # VC_redist edge
    with pytest.raises(brb.BundleBuildError, match="VC_redist"):
        brb.stage_vcredist(tmp_path / "rt_vc", tmp_path / "missing_vc.exe")
    brb.stage_vcredist(tmp_path / "rt_vc", vcredist, expected_sha256=brb.compute_file_sha256(vcredist))

    # Build remote_only, trial, and full bundles
    tauri_cfg = tmp_path / "tauri.bundle.runtime.json"
    rem_res = brb.build_runtime_bundle(
        output_dir=tmp_path / "bundle_remote",
        mode="remote_only",
        repo_root=repo,
        tauri_config_out=tauri_cfg,
    )
    assert rem_res["manifest"]["bundle_mode"] == "remote_only"
    assert json.loads(tauri_cfg.read_text(encoding="utf-8"))["bundle"]["resources"] == []
    assert (
        brb.build_runtime_bundle(output_dir=tmp_path / "bundle_remote_plain", mode="remote_only", repo_root=repo)[
            "manifest"
        ]["bundle_mode"]
        == "remote_only"
    )

    # Pip install invocation mock + failure branch
    pip_calls: list[list[str]] = []

    def _ok_pip(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        pip_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", _ok_pip)
    trial_res = brb.build_runtime_bundle(
        output_dir=tmp_path / "bundle_trial",
        mode="trial",
        repo_root=repo,
        python_archive=py_nested_zip,
        rust_dll_path=rust_dll,
        ea_binary_path=ea_bin,
        wheelhouse_dir=tmp_path / "wheels",
        skip_pip_install=False,
    )
    assert trial_res["manifest"]["bundle_mode"] == "trial"
    assert len(pip_calls) == 3
    assert "--find-links" in pip_calls[0]
    assert "-r" in pip_calls[0] and "--no-deps" not in pip_calls[0]
    assert "--no-deps" in pip_calls[1] and str(repo) in pip_calls[1]
    assert "-I" in pip_calls[2]
    assert not (tmp_path / "bundle_trial" / "python" / "Lib" / "site-packages" / "monika" / "tests").exists()
    assert (
        tmp_path / "bundle_trial" / "python" / "Lib" / "site-packages" / "monika" / "sub" / "tests" / "keep.py"
    ).is_file()

    def _fail_pip(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="wheel error")

    monkeypatch.setattr(subprocess, "run", _fail_pip)
    with pytest.raises(brb.BundleBuildError, match="pip install into runtime failed during requirements"):
        brb.build_runtime_bundle(
            output_dir=tmp_path / "bundle_pip_fail",
            mode="trial",
            repo_root=repo,
            python_archive=py_zip,
            skip_pip_install=False,
        )

    def _fail_second_pip(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "--no-deps" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="pkg install error")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", _fail_second_pip)
    with pytest.raises(brb.BundleBuildError, match="pip install into runtime failed during monika package"):
        brb.build_runtime_bundle(
            output_dir=tmp_path / "bundle_pip_fail_pkg",
            mode="trial",
            repo_root=repo,
            python_archive=py_zip,
            skip_pip_install=False,
        )

    # Full bundle + pre-existing output dir overwrite + VC_redist + PG16 + Tauri config
    full_out = tmp_path / "bundle_full"
    full_out.mkdir()
    (full_out / "stale.txt").write_text("old", encoding="utf-8")
    full_res = brb.build_runtime_bundle(
        output_dir=full_out,
        mode="full",
        repo_root=repo,
        python_archive=py_zip,
        pg_archive=pg_nested_zip,
        pgvector_dir=pgvec_flat,
        vcredist_path=vcredist,
        rust_dll_path=rust_dll,
        ea_binary_path=ea_bin,
        skip_pip_install=True,
        tauri_config_out=tauri_cfg,
    )
    assert full_res["manifest"]["bundle_mode"] == "full"
    assert not (full_out / "stale.txt").exists()
    assert (full_out / "VC_redist.x64.exe").is_file()
    assert (full_out / "postgres" / "lib" / "vector.dll").is_file()
    assert json.loads(tauri_cfg.read_text(encoding="utf-8"))["bundle"]["resources"] == ["runtime/**/*"]

    # Manifest verification & tamper/budget failures
    with pytest.raises(brb.BundleBuildError, match="Unsupported bundle mode"):
        brb.generate_bundle_manifest(full_out, bundle_mode="invalid")
    with pytest.raises(brb.BundleBuildError, match="exceeds fail-closed budget"):
        brb.generate_bundle_manifest(full_out, bundle_mode="full", size_budget_mb=0.0001)
    with pytest.raises(brb.BundleBuildError, match="Missing bundle manifest"):
        brb.verify_bundle_manifest(tmp_path / "no_manifest")

    (full_out / "tamper.txt").write_text("unexpected", encoding="utf-8")
    with pytest.raises(brb.BundleBuildError, match="manifest file drift"):
        brb.verify_bundle_manifest(full_out)

    # Build error modes
    with pytest.raises(brb.BundleBuildError, match="Invalid bundle mode"):
        brb.build_runtime_bundle(output_dir=tmp_path / "b_bad", mode="unknown")
    with pytest.raises(brb.BundleBuildError, match="--python-archive"):
        brb.build_runtime_bundle(output_dir=tmp_path / "b_nopy", mode="trial", repo_root=repo)
    with pytest.raises(brb.BundleBuildError, match="python.exe"):
        brb.build_runtime_bundle(
            output_dir=tmp_path / "b_badpy",
            mode="trial",
            repo_root=repo,
            python_archive=py_bad_zip,
            skip_pip_install=True,
        )
    with pytest.raises(brb.BundleBuildError, match="--pg-archive"):
        brb.build_runtime_bundle(
            output_dir=tmp_path / "b_nopg",
            mode="full",
            repo_root=repo,
            python_archive=py_zip,
            rust_dll_path=rust_dll,
            ea_binary_path=ea_bin,
            skip_pip_install=True,
        )

    # CLI main & --verify-only & __main__
    cli_out = tmp_path / "bundle_cli"
    assert (
        brb.main(
            [
                "--mode",
                "trial",
                "--output-dir",
                str(cli_out),
                "--repo-root",
                str(repo),
                "--python-archive",
                str(py_zip),
                "--skip-pip-install",
                "--allow-missing-native",
            ]
        )
        == 0
    )
    assert brb.main(["--output-dir", str(cli_out), "--verify-only"]) == 0
    assert brb.main(["--output-dir", str(tmp_path / "bundle_remote"), "--verify-only", "--verify-imports"]) == 0
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout="OK:1", stderr=""),
    )
    assert brb.main(["--output-dir", str(cli_out), "--verify-only", "--verify-imports"]) == 0
    assert brb.verify_bundled_python_imports(cli_out / "python" / "python.exe", modules=("monika",)) == ["monika"]

    with pytest.raises(brb.BundleBuildError, match="Bundled python executable missing"):
        brb.verify_bundled_python_imports(tmp_path / "missing_py.exe")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No module named msgspec"),
    )
    with pytest.raises(brb.BundleBuildError, match="Isolated bundled Python import check"):
        brb.verify_bundled_python_imports(cli_out / "python" / "python.exe", modules=("msgspec",))
    monkeypatch.undo()

    monkeypatch.setattr(sys, "argv", ["build_runtime_bundle.py", "--output-dir", str(cli_out), "--verify-only"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(Path(str(brb.__file__))), run_name="__main__")
    assert exit_info.value.code == 0


def test_nsis_hooks_tauri_conf_and_vps_scripts_contracts() -> None:
    """Verify NSIS 1-screen hooks, tauri.conf.json, Windows VPS PowerShell AST, and Linux unattended script."""
    tauri_conf = json.loads(
        (REPO_ROOT / "apps" / "monika-native" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    assert tauri_conf["mainBinaryName"] == "Monika"
    assert isinstance(tauri_conf["plugins"]["updater"]["endpoints"], list)
    assert isinstance(tauri_conf["plugins"]["updater"]["pubkey"], str)
    nsis_cfg = tauri_conf["bundle"]["windows"]["nsis"]
    assert nsis_cfg["installMode"] == "currentUser"
    assert nsis_cfg["installerHooks"] == "./nsis/hooks.nsh"

    hooks_text = (REPO_ROOT / "apps" / "monika-native" / "src-tauri" / "nsis" / "hooks.nsh").read_text(encoding="utf-8")
    for required_token in (
        "Page custom MonikaOptionsPageCreate MonikaOptionsPageLeave",
        "UninstPage custom un.MonikaDataPageCreate un.MonikaDataPageLeave",
        "WS_GROUP",
        "!macro NSIS_HOOK_PREINSTALL",
        "!macro NSIS_HOOK_POSTINSTALL",
        "!macro NSIS_HOOK_PREUNINSTALL",
        "!macro NSIS_HOOK_POSTUNINSTALL",
        "!macro MonikaStopActiveProcesses",
        "pg_ctl.exe",
        "postmaster.pid",
        "taskkill /IM Monika.exe /T",
        "taskkill /IM monika-native.exe /T",
        "runtime\\python\\python.exe",
        ".monika_tier",
        ".monika_mode",
        "vcruntime140_1.dll",
        "VC_redist.x64.exe",
        "${If} ${Silent}",
        'RMDir /r "$LOCALAPPDATA\\Monika"',
    ):
        assert required_token in hooks_text

    # PowerShell 5.1 AST syntax check on installer/vps/install_vps_headless.ps1
    ps1_path = REPO_ROOT / "installer" / "vps" / "install_vps_headless.ps1"
    ps1_text = ps1_path.read_text(encoding="utf-8")
    assert "/sc onlogon /delay 0000:10 /it" in ps1_text
    assert "profile=private" in ps1_text
    assert 'Set-EnvVar -EnvPath $EnvFile -Key "PAPER_TRADING_MODE" -Value "true"' in ps1_text
    assert "/api/v1/remote/pair/challenge" in ps1_text
    assert "never NT AUTHORITY\\SYSTEM" in ps1_text

    if sys.platform.startswith("win"):
        ast_check_cmd = (
            "$errs = $null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{ps1_path}', [ref]$null, [ref]$errs); "
            "if ($errs -and $errs.Count -gt 0) { $errs | ForEach-Object { Write-Error $_.Message }; exit 1 }"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ast_check_cmd],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"PowerShell syntax check failed: {proc.stderr or proc.stdout}"

    sh_text = (REPO_ROOT / "deploy" / "install_vps.sh").read_text(encoding="utf-8")
    for token in (
        "--unattended",
        "/api/v1/remote/pair/challenge",
        "qrencode -t ANSIUTF8",
        "MONIKA_DEPLOYMENT_MODE",
        "MONIKA_TIER",
    ):
        assert token in sh_text
