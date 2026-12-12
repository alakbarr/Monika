"""Hardened Tauri v2 Android overlay verifier and CI `tauri android init` sync utility (S5-A)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"

EXPECTED_ANDROID_PERMISSIONS: frozenset[str] = frozenset(
    {
        "android.permission.INTERNET",
        "android.permission.CAMERA",
        "android.permission.USE_BIOMETRIC",
        "android.permission.POST_NOTIFICATIONS",
    }
)

REQUIRED_KOTLIN_COMMANDS: tuple[str, ...] = (
    "keystoreGet",
    "keystoreSet",
    "keystoreDelete",
    "shareFile",
    "getLifecycleState",
    "lockSession",
    "acknowledgeUnlock",
)

REQUIRED_NOTIFICATION_CHANNELS: tuple[str, ...] = (
    "monika_critical_alerts",
    "monika_hitl_approvals",
    "monika_trade_activity",
)

REQUIRED_MOBILE_CAPABILITIES: tuple[str, ...] = (
    "biometric:default",
    "barcode-scanner:default",
    "notification:default",
    "http:default",
    "websocket:default",
)

OVERLAY_RELATIVE_PATHS: tuple[str, ...] = (
    "app/src/main/AndroidManifest.xml",
    "app/src/main/java/ai/monika/trading/MainActivity.kt",
    "app/src/main/java/ai/monika/trading/MonikaAndroidPlugin.kt",
    "app/src/main/res/xml/network_security_config.xml",
    "app/src/main/res/xml/file_paths.xml",
    "app/src/main/res/xml/backup_rules.xml",
    "app/src/main/res/xml/data_extraction_rules.xml",
    "app/src/main/res/values/strings.xml",
    "app/src/main/res/values/colors.xml",
    "app/src/main/res/values/themes.xml",
    "app/proguard-rules.pro",
)


def default_tauri_dir() -> Path:
    """Resolve `apps/monika-native/src-tauri` relative to this script."""
    return Path(__file__).resolve().parents[2] / "apps" / "monika-native" / "src-tauri"


def verify_android_manifest(manifest_path: Path) -> list[str]:
    """Audit AndroidManifest.xml for strict 4-permission least privilege and fail-closed attributes."""
    errors: list[str] = []
    if not manifest_path.is_file():
        return [f"Missing AndroidManifest.xml: {manifest_path}"]

    try:
        root = ET.parse(manifest_path).getroot()
    except ET.ParseError as exc:
        return [f"Malformed AndroidManifest.xml: {exc}"]

    declared_perms = {elem.attrib.get(f"{ANDROID_NS}name", "") for elem in root.findall("uses-permission")}
    if declared_perms != EXPECTED_ANDROID_PERMISSIONS:
        extra = sorted(declared_perms - EXPECTED_ANDROID_PERMISSIONS)
        missing = sorted(EXPECTED_ANDROID_PERMISSIONS - declared_perms)
        errors.append(f"AndroidManifest permissions drift (missing={missing}, extra={extra})")

    app_elem = root.find("application")
    if app_elem is None:
        errors.append("AndroidManifest.xml missing <application> element")
        return errors

    expected_app_attrs = {
        "allowBackup": "false",
        "usesCleartextTraffic": "false",
        "networkSecurityConfig": "@xml/network_security_config",
        "fullBackupContent": "@xml/backup_rules",
        "dataExtractionRules": "@xml/data_extraction_rules",
    }
    for attr_name, expected_val in expected_app_attrs.items():
        actual_val = app_elem.attrib.get(f"{ANDROID_NS}{attr_name}")
        if actual_val != expected_val:
            errors.append(f"<application android:{attr_name}> must be '{expected_val}' (got {actual_val!r})")

    activities = {elem.attrib.get(f"{ANDROID_NS}name", ""): elem for elem in app_elem.findall("activity")}
    main_act = activities.get(".MainActivity")
    if main_act is None:
        errors.append("AndroidManifest.xml missing .MainActivity declaration")
    elif main_act.attrib.get(f"{ANDROID_NS}exported") != "true":
        errors.append(".MainActivity must declare android:exported='true'")

    providers = {elem.attrib.get(f"{ANDROID_NS}name", ""): elem for elem in app_elem.findall("provider")}
    file_provider = providers.get("androidx.core.content.FileProvider")
    if file_provider is None:
        errors.append("AndroidManifest.xml missing androidx.core.content.FileProvider")
    else:
        if file_provider.attrib.get(f"{ANDROID_NS}exported") != "false":
            errors.append("FileProvider must declare android:exported='false'")
        if file_provider.attrib.get(f"{ANDROID_NS}grantUriPermissions") != "true":
            errors.append("FileProvider must declare android:grantUriPermissions='true'")

    return errors


def verify_android_xml_resources(android_dir: Path) -> list[str]:
    """Audit network_security_config, FileProvider paths, and Android backup exclusions."""
    errors: list[str] = []

    net_cfg_path = android_dir / "app/src/main/res/xml/network_security_config.xml"
    if not net_cfg_path.is_file():
        errors.append(f"Missing network_security_config.xml: {net_cfg_path}")
    else:
        net_root = ET.parse(net_cfg_path).getroot()
        base_cfg = net_root.find("base-config")
        if base_cfg is None or base_cfg.attrib.get("cleartextTrafficPermitted") != "false":
            errors.append("network_security_config.xml must set <base-config cleartextTrafficPermitted='false'>")

    file_paths = android_dir / "app/src/main/res/xml/file_paths.xml"
    if not file_paths.is_file():
        errors.append(f"Missing file_paths.xml: {file_paths}")
    else:
        fp_root = ET.parse(file_paths).getroot()
        children = list(fp_root)
        if len(children) != 1 or children[0].tag != "cache-path" or children[0].attrib.get("path") != "shared/":
            errors.append("file_paths.xml must restrict FileProvider strictly to <cache-path path='shared/' />")

    for backup_rel in (
        "app/src/main/res/xml/backup_rules.xml",
        "app/src/main/res/xml/data_extraction_rules.xml",
    ):
        backup_path = android_dir / backup_rel
        if not backup_path.is_file():
            errors.append(f"Missing backup rules file: {backup_path}")
            continue
        text = backup_path.read_text(encoding="utf-8")
        if 'domain="sharedpref"' not in text:
            errors.append(f"{backup_rel} must exclude sharedpref domain from backups")

    return errors


def verify_kotlin_and_proguard(android_dir: Path, rust_bridge_path: Path) -> list[str]:
    """Verify Kotlin plugin symbols, ProGuard R8 -keep rules, and Rust remote_bridge parity."""
    errors: list[str] = []

    main_activity = android_dir / "app/src/main/java/ai/monika/trading/MainActivity.kt"
    if not main_activity.is_file():
        errors.append(f"Missing MainActivity.kt: {main_activity}")
    else:
        main_text = main_activity.read_text(encoding="utf-8")
        if "class MainActivity : TauriActivity()" not in main_text:
            errors.append("MainActivity.kt must extend TauriActivity()")

    plugin_kt = android_dir / "app/src/main/java/ai/monika/trading/MonikaAndroidPlugin.kt"
    if not plugin_kt.is_file():
        errors.append(f"Missing MonikaAndroidPlugin.kt: {plugin_kt}")
    else:
        kt_text = plugin_kt.read_text(encoding="utf-8")
        for needle in (
            "package ai.monika.trading",
            "@TauriPlugin",
            "class MonikaAndroidPlugin",
            "AndroidKeyStore",
            "AES/GCM/NoPadding",
            "SystemClock.elapsedRealtime()",
            "vaultLock",
            "override fun onPause",
            "override fun onResume",
        ):
            if needle not in kt_text:
                errors.append(f"MonikaAndroidPlugin.kt missing required symbol/guard: {needle}")
        for cmd in REQUIRED_KOTLIN_COMMANDS:
            if f"fun {cmd}(invoke: Invoke)" not in kt_text:
                errors.append(f"MonikaAndroidPlugin.kt missing @Command method: {cmd}")
        for chan in REQUIRED_NOTIFICATION_CHANNELS:
            if f'"{chan}"' not in kt_text:
                errors.append(f"MonikaAndroidPlugin.kt missing notification channel: {chan}")

    proguard_path = android_dir / "app/proguard-rules.pro"
    if not proguard_path.is_file():
        errors.append(f"Missing proguard-rules.pro: {proguard_path}")
    else:
        pg_text = proguard_path.read_text(encoding="utf-8")
        for keep_needle in (
            "-keep class ai.monika.trading.MonikaAndroidPlugin",
            "-keep @app.tauri.annotation.TauriPlugin",
            "-keep @app.tauri.annotation.InvokeArg",
        ):
            if keep_needle not in pg_text:
                errors.append(f"proguard-rules.pro missing R8 keep directive: {keep_needle}")

    if not rust_bridge_path.is_file():
        errors.append(f"Missing Rust remote_bridge.rs: {rust_bridge_path}")
    else:
        rs_text = rust_bridge_path.read_text(encoding="utf-8")
        for rust_needle in (
            'ANDROID_PLUGIN_PACKAGE: &str = "ai.monika.trading"',
            'ANDROID_PLUGIN_CLASS: &str = "MonikaAndroidPlugin"',
            *[f'"{cmd}"' for cmd in REQUIRED_KOTLIN_COMMANDS],
            *[f'"{chan}"' for chan in REQUIRED_NOTIFICATION_CHANNELS],
        ):
            if rust_needle not in rs_text:
                errors.append(f"remote_bridge.rs out of sync with Android plugin: {rust_needle}")

    return errors


def verify_tauri_android_config(tauri_dir: Path) -> list[str]:
    """Verify tauri.conf.json Android minSdkVersion and least-privilege mobile capability."""
    errors: list[str] = []

    conf_path = tauri_dir / "tauri.conf.json"
    if not conf_path.is_file():
        errors.append(f"Missing tauri.conf.json: {conf_path}")
    else:
        conf = json.loads(conf_path.read_text(encoding="utf-8"))
        min_sdk = conf.get("bundle", {}).get("android", {}).get("minSdkVersion")
        if min_sdk != 24:
            errors.append(f"tauri.conf.json bundle.android.minSdkVersion must be 24 (got {min_sdk!r})")

    cap_path = tauri_dir / "capabilities/mobile.json"
    if not cap_path.is_file():
        errors.append(f"Missing capabilities/mobile.json: {cap_path}")
    else:
        cap = json.loads(cap_path.read_text(encoding="utf-8"))
        perms = set(cap.get("permissions", []))
        missing_caps = [c for c in REQUIRED_MOBILE_CAPABILITIES if c not in perms]
        if missing_caps:
            errors.append(f"capabilities/mobile.json missing permissions: {missing_caps}")

    return errors


_SIGNING_BLOCK = """    signingConfigs {
        val ksPropsFile = rootProject.file("keystore.properties")
        if (ksPropsFile.exists()) {
            val ksProps = Properties().apply {
                ksPropsFile.inputStream().use { load(it) }
            }
            create("release") {
                storeFile = file(ksProps.getProperty("storeFile"))
                storePassword = ksProps.getProperty("storePassword")
                keyAlias = ksProps.getProperty("keyAlias")
                keyPassword = ksProps.getProperty("keyPassword")
            }
        }
    }
"""

_NIGHT_THEME_XML = """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <style name="Theme.Monika" parent="Theme.AppCompat.DayNight.NoActionBar">
        <item name="android:windowBackground">@color/monika_canvas</item>
        <item name="android:statusBarColor">@android:color/transparent</item>
        <item name="android:navigationBarColor">@android:color/transparent</item>
    </style>
</resources>
"""


def ensure_night_theme(android_dir: Path) -> None:
    """Keep `values-night/themes.xml` aligned with `Theme.Monika` so dark-mode cold start never flashes."""
    night_theme = android_dir / "app/src/main/res/values-night/themes.xml"
    night_theme.parent.mkdir(parents=True, exist_ok=True)
    night_theme.write_text(_NIGHT_THEME_XML, encoding="utf-8")


def patch_android_build_gradle_signing(android_dir: Path) -> bool:
    """Idempotently configure `keystore.properties` release signing in `app/build.gradle.kts`."""
    gradle_path = android_dir / "app/build.gradle.kts"
    if not gradle_path.is_file():
        return False

    text = gradle_path.read_text(encoding="utf-8")
    changed = False
    if "signingConfigs {" not in text and "    buildTypes {" in text:
        text = text.replace("    buildTypes {", f"{_SIGNING_BLOCK}    buildTypes {{", 1)
        changed = True
    if 'signingConfig = signingConfigs.findByName("release")' not in text and '        getByName("release") {' in text:
        text = text.replace(
            '        getByName("release") {',
            '        getByName("release") {\n            signingConfig = signingConfigs.findByName("release")',
            1,
        )
        changed = True
    if changed:
        gradle_path.write_text(text, encoding="utf-8")
    return changed


def verify_android_gradle_and_theme(android_dir: Path) -> list[str]:
    """Verify `build.gradle.kts` signing wiring and `values-night/themes.xml` when generated files exist."""
    errors: list[str] = []
    gradle_path = android_dir / "app/build.gradle.kts"
    if gradle_path.is_file():
        g_text = gradle_path.read_text(encoding="utf-8")
        for needle in ("signingConfigs", "keystore.properties", 'signingConfigs.findByName("release")'):
            if needle not in g_text:
                errors.append(f"app/build.gradle.kts missing release signing config ({needle})")

    night_theme = android_dir / "app/src/main/res/values-night/themes.xml"
    if night_theme.is_file():
        nt_text = night_theme.read_text(encoding="utf-8")
        if "Theme.Monika" not in nt_text or "Theme.monika_native" in nt_text:
            errors.append("values-night/themes.xml must define Theme.Monika (not Theme.monika_native)")
    return errors


def verify_android_project(tauri_dir: Path) -> list[str]:
    """Run all static Android manifest, XML, Kotlin/ProGuard, Rust parity, and Tauri config checks."""
    android_dir = tauri_dir / "gen/android"
    rust_bridge = tauri_dir / "src/mobile/remote_bridge.rs"
    errors: list[str] = []
    errors.extend(verify_android_manifest(android_dir / "app/src/main/AndroidManifest.xml"))
    errors.extend(verify_android_xml_resources(android_dir))
    errors.extend(verify_kotlin_and_proguard(android_dir, rust_bridge))
    errors.extend(verify_tauri_android_config(tauri_dir))
    errors.extend(verify_android_gradle_and_theme(android_dir))
    return errors


def sync_after_init(tauri_dir: Path, init_cmd: list[str] | None = None) -> list[str]:
    """Preserve tracked hardened Android overlay across `cargo tauri android init --ci` on CI."""
    android_dir = tauri_dir / "gen/android"
    cmd = init_cmd if init_cmd is not None else ["cargo", "tauri", "android", "init", "--ci"]

    with tempfile.TemporaryDirectory(prefix="monika_android_overlay_") as tmp_name:
        staging = Path(tmp_name)
        saved_rel_paths: list[str] = []
        for rel in OVERLAY_RELATIVE_PATHS:
            src = android_dir / rel
            if src.is_file():
                dst = staging / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                saved_rel_paths.append(rel)

        if not (android_dir / "gradlew").is_file():
            subprocess.run(cmd, cwd=tauri_dir, check=True)

        for rel in saved_rel_paths:
            dst = android_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(staging / rel, dst)

    ensure_night_theme(android_dir)
    patch_android_build_gradle_signing(android_dir)
    return verify_android_project(tauri_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify or synchronize Monika Tauri v2 Android overlay.")
    parser.add_argument(
        "--tauri-dir",
        type=Path,
        default=default_tauri_dir(),
        help="Path to apps/monika-native/src-tauri",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--verify",
        action="store_true",
        help="Run fail-closed static security and parity audit on gen/android.",
    )
    mode.add_argument(
        "--sync-after-init",
        action="store_true",
        help="Run `cargo tauri android init --ci` if gradlew is absent and restore hardened overlay.",
    )
    args = parser.parse_args(argv)

    errors = verify_android_project(args.tauri_dir) if args.verify else sync_after_init(args.tauri_dir)
    if errors:
        for err in errors:
            print(f"[ANDROID AUDIT FAIL] {err}")
        return 1

    print("[OK] Monika Tauri v2 Android overlay verified (4 minimal permissions, fail-closed).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
