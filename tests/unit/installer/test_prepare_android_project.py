"""Unit tests achieving 100% statement+branch coverage for `installer/android/prepare_android_project.py`."""

from __future__ import annotations

import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

from installer.android import prepare_android_project as android_prep


def _clone_tauri_fixture(tmp_path: Path) -> Path:
    """Copy minimal real Tauri Android overlay files into an isolated tmp_path."""
    src_tauri = android_prep.default_tauri_dir()
    dst_tauri = tmp_path / "src-tauri"
    for rel in (
        "tauri.conf.json",
        "capabilities/mobile.json",
        "src/mobile/remote_bridge.rs",
        *[f"gen/android/{p}" for p in android_prep.OVERLAY_RELATIVE_PATHS],
    ):
        src_file = src_tauri / rel
        dst_file = dst_tauri / rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
    return dst_tauri


def test_real_repo_android_overlay_passes_full_audit() -> None:
    tauri_dir = android_prep.default_tauri_dir()
    assert android_prep.verify_android_project(tauri_dir) == []
    assert android_prep.main(["--verify", "--tauri-dir", str(tauri_dir)]) == 0


def test_manifest_audit_fails_closed_on_missing_malformed_and_insecure_variants(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.xml"
    assert any("Missing AndroidManifest.xml" in e for e in android_prep.verify_android_manifest(missing))

    bad_xml = tmp_path / "bad.xml"
    bad_xml.write_text("<manifest><unclosed>", encoding="utf-8")
    assert any("Malformed AndroidManifest.xml" in e for e in android_prep.verify_android_manifest(bad_xml))

    no_app = tmp_path / "no_app.xml"
    no_app.write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
        '<uses-permission android:name="android.permission.INTERNET" />'
        "</manifest>",
        encoding="utf-8",
    )
    errs = android_prep.verify_android_manifest(no_app)
    assert any("permissions drift" in e for e in errs)
    assert any("missing <application>" in e for e in errs)

    # Extra permission, insecure application flags, non-exported MainActivity, missing FileProvider
    insecure = tmp_path / "insecure.xml"
    insecure.write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
        '<uses-permission android:name="android.permission.INTERNET" />'
        '<uses-permission android:name="android.permission.CAMERA" />'
        '<uses-permission android:name="android.permission.USE_BIOMETRIC" />'
        '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />'
        '<uses-permission android:name="android.permission.READ_CONTACTS" />'
        '<application android:allowBackup="true" android:usesCleartextTraffic="true">'
        '<activity android:name=".MainActivity" android:exported="false" />'
        "</application></manifest>",
        encoding="utf-8",
    )
    errs = android_prep.verify_android_manifest(insecure)
    assert any("READ_CONTACTS" in e for e in errs)
    assert any("allowBackup" in e for e in errs)
    assert any("usesCleartextTraffic" in e for e in errs)
    assert any("MainActivity" in e for e in errs)
    assert any("missing androidx.core.content.FileProvider" in e for e in errs)

    # Missing MainActivity + exported FileProvider without grantUriPermissions
    bad_provider = tmp_path / "bad_provider.xml"
    bad_provider.write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
        '<uses-permission android:name="android.permission.INTERNET" />'
        '<uses-permission android:name="android.permission.CAMERA" />'
        '<uses-permission android:name="android.permission.USE_BIOMETRIC" />'
        '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />'
        '<application android:allowBackup="false" android:usesCleartextTraffic="false" '
        'android:networkSecurityConfig="@xml/network_security_config" '
        'android:fullBackupContent="@xml/backup_rules" '
        'android:dataExtractionRules="@xml/data_extraction_rules">'
        '<provider android:name="androidx.core.content.FileProvider" '
        'android:exported="true" android:grantUriPermissions="false" />'
        "</application></manifest>",
        encoding="utf-8",
    )
    errs = android_prep.verify_android_manifest(bad_provider)
    assert any("missing .MainActivity" in e for e in errs)
    assert any("FileProvider must declare android:exported='false'" in e for e in errs)
    assert any("FileProvider must declare android:grantUriPermissions='true'" in e for e in errs)


def test_xml_resources_audit_detects_missing_and_permissive_configs(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_android"
    empty_dir.mkdir()
    missing_errs = android_prep.verify_android_xml_resources(empty_dir)
    assert len(missing_errs) == 4

    tauri_dir = _clone_tauri_fixture(tmp_path)
    android_dir = tauri_dir / "gen/android"
    (android_dir / "app/src/main/res/xml/network_security_config.xml").write_text(
        '<network-security-config><base-config cleartextTrafficPermitted="true" /></network-security-config>',
        encoding="utf-8",
    )
    (android_dir / "app/src/main/res/xml/file_paths.xml").write_text(
        '<paths><root-path name="all" path="." /></paths>',
        encoding="utf-8",
    )
    (android_dir / "app/src/main/res/xml/backup_rules.xml").write_text(
        "<full-backup-content />",
        encoding="utf-8",
    )
    errs = android_prep.verify_android_xml_resources(android_dir)
    assert any("cleartextTrafficPermitted='false'" in e for e in errs)
    assert any("file_paths.xml" in e for e in errs)
    assert any("backup_rules.xml" in e for e in errs)


def test_kotlin_proguard_rust_and_tauri_config_audits_fail_closed(tmp_path: Path) -> None:
    empty_tauri = tmp_path / "empty_tauri"
    empty_android = empty_tauri / "gen/android"
    empty_android.mkdir(parents=True)

    kt_missing = android_prep.verify_kotlin_and_proguard(empty_android, empty_tauri / "src/mobile/remote_bridge.rs")
    assert len(kt_missing) == 4

    cfg_missing = android_prep.verify_tauri_android_config(empty_tauri)
    assert len(cfg_missing) == 2

    tauri_dir = _clone_tauri_fixture(tmp_path)
    android_dir = tauri_dir / "gen/android"

    (android_dir / "app/src/main/java/ai/monika/trading/MainActivity.kt").write_text(
        "package ai.monika.trading\nclass MainActivity\n",
        encoding="utf-8",
    )
    (android_dir / "app/src/main/java/ai/monika/trading/MonikaAndroidPlugin.kt").write_text(
        "package ai.monika.trading\nclass OtherPlugin\n",
        encoding="utf-8",
    )
    (android_dir / "app/proguard-rules.pro").write_text("# empty\n", encoding="utf-8")
    (tauri_dir / "src/mobile/remote_bridge.rs").write_text("// empty\n", encoding="utf-8")

    kt_errs = android_prep.verify_kotlin_and_proguard(android_dir, tauri_dir / "src/mobile/remote_bridge.rs")
    assert any("MainActivity.kt must extend TauriActivity()" in e for e in kt_errs)
    assert any("MonikaAndroidPlugin.kt missing required symbol/guard" in e for e in kt_errs)
    assert any("missing @Command method" in e for e in kt_errs)
    assert any("missing notification channel" in e for e in kt_errs)
    assert any("proguard-rules.pro missing R8 keep directive" in e for e in kt_errs)
    assert any("remote_bridge.rs out of sync" in e for e in kt_errs)

    conf_path = tauri_dir / "tauri.conf.json"
    conf = json.loads(conf_path.read_text(encoding="utf-8"))
    conf["bundle"]["android"]["minSdkVersion"] = 21
    conf_path.write_text(json.dumps(conf), encoding="utf-8")

    cap_path = tauri_dir / "capabilities/mobile.json"
    cap_path.write_text(json.dumps({"permissions": ["core:default"]}), encoding="utf-8")

    cfg_errs = android_prep.verify_tauri_android_config(tauri_dir)
    assert any("minSdkVersion must be 24" in e for e in cfg_errs)
    assert any("capabilities/mobile.json missing permissions" in e for e in cfg_errs)

    assert android_prep.main(["--verify", "--tauri-dir", str(tauri_dir)]) == 1


def test_sync_after_init_runs_init_when_gradlew_missing_and_restores_hardened_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tauri_dir = _clone_tauri_fixture(tmp_path)
    android_dir = tauri_dir / "gen/android"
    manifest_path = android_dir / "app/src/main/AndroidManifest.xml"
    original_manifest = manifest_path.read_text(encoding="utf-8")

    # Remove one optional overlay file to cover missing-source branch during snapshot
    colors_path = android_dir / "app/src/main/res/values/colors.xml"
    colors_path.unlink()

    called_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        assert cwd == tauri_dir
        assert check is True
        called_cmds.append(list(cmd))
        # Simulate `tauri android init` overwriting manifest with permissive default & writing gradlew
        manifest_path.write_text(
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
            '<application android:allowBackup="true" />'
            "</manifest>",
            encoding="utf-8",
        )
        (android_dir / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    # First run: gradlew absent -> invokes default `cargo tauri android init --ci` and restores hardened overlay
    errs = android_prep.sync_after_init(tauri_dir)
    assert errs == []
    assert called_cmds == [["cargo", "tauri", "android", "init", "--ci"]]
    assert manifest_path.read_text(encoding="utf-8") == original_manifest

    # Second run via CLI `--sync-after-init`: gradlew now exists -> skips init command cleanly
    called_cmds.clear()
    rc = android_prep.main(["--sync-after-init", "--tauri-dir", str(tauri_dir)])
    assert rc == 0
    assert called_cmds == []

    # Third run with explicit custom init_cmd after removing gradlew
    (android_dir / "gradlew").unlink()
    errs = android_prep.sync_after_init(tauri_dir, init_cmd=["custom-tauri-init"])
    assert errs == []
    assert called_cmds == [["custom-tauri-init"]]


def test_module_entrypoint_main_invokes_verify(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["prepare_android_project.py", "--verify"])
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(str(Path(android_prep.__file__)), run_name="__main__")
    assert exc_info.value.code == 0


def test_gradle_release_signing_patch_night_theme_and_viewport_cover(tmp_path: Path) -> None:
    android_dir = tmp_path / "gen/android"
    assert android_prep.patch_android_build_gradle_signing(android_dir) is False

    gradle_path = android_dir / "app/build.gradle.kts"
    gradle_path.parent.mkdir(parents=True, exist_ok=True)
    gradle_path.write_text(
        'android {\n    buildTypes {\n        getByName("release") {\n            isMinifyEnabled = true\n        }\n    }\n}\n',
        encoding="utf-8",
    )
    assert android_prep.verify_android_gradle_and_theme(android_dir)
    assert android_prep.patch_android_build_gradle_signing(android_dir) is True
    assert android_prep.patch_android_build_gradle_signing(android_dir) is False

    android_prep.ensure_night_theme(android_dir)
    assert android_prep.verify_android_gradle_and_theme(android_dir) == []

    night_theme = android_dir / "app/src/main/res/values-night/themes.xml"
    night_theme.write_text('<resources><style name="Theme.monika_native" /></resources>', encoding="utf-8")
    assert any("values-night/themes.xml" in e for e in android_prep.verify_android_gradle_and_theme(android_dir))

    fe_index = android_prep.default_tauri_dir().parents[2] / "frontend/index.html"
    assert "viewport-fit=cover" in fe_index.read_text(encoding="utf-8")
