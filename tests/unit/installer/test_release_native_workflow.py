"""Contract & security invariants tests for `.github/workflows/release-native.yml` (S6-A)."""

from __future__ import annotations

import yaml

from monika.core.paths import REPO_ROOT


def test_release_native_workflow_contract_and_security_invariants() -> None:
    """Verify 3-job $0 Windows + Android release workflow structure, fail-closed updater, and OSS SignPath guards."""
    wf_path = REPO_ROOT / ".github" / "workflows" / "release-native.yml"
    assert wf_path.is_file(), f"Missing native release workflow: {wf_path}"

    raw_text = wf_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text)

    # Top-level least-privilege & deterministic concurrency
    assert data["permissions"] == {"contents": "read"}
    assert data["concurrency"]["cancel-in-progress"] is False
    on_cfg = data[True] if True in data else data["on"]
    assert "v*.*.*" in on_cfg["push"]["tags"]
    assert "workflow_dispatch" in on_cfg

    jobs = data["jobs"]
    assert set(jobs.keys()) == {"windows-native-build", "android-native-build", "release"}
    assert jobs["windows-native-build"]["runs-on"] == "windows-latest"
    assert jobs["android-native-build"]["runs-on"] == "ubuntu-latest"
    assert jobs["release"]["runs-on"] == "ubuntu-latest"
    assert jobs["release"]["permissions"] == {"contents": "write"}
    assert set(jobs["release"]["needs"]) == {"windows-native-build", "android-native-build"}

    # Critical $0 toolchain & binary parity steps
    for required_token in (
        "monika_core_rs.dll",
        "Makefile.win",
        "installer/windows/build_runtime_bundle.py",
        "--mode full",
        "--mode remote_only",
        "--verify-only",
        "AIAgent_EA.ex5",
        "VC_redist.x64.exe",
        "Monika-Setup.exe",
        "Monika-Remote-Setup.exe",
        "prepare_android_project.py --sync-after-init",
        "Monika-Remote.apk",
        "Monika-Remote.aab",
        "SHA256SUMS.txt",
        "latest.json",
        "windows-x86_64",
    ):
        assert required_token in raw_text, f"Missing required workflow directive: {required_token}"

    # SignPath OSS signing must stay strictly gated to public repositories & configured secrets
    signpath_step = next(s for s in jobs["windows-native-build"]["steps"] if s.get("id") == "signpath")
    assert "github.event.repository.private == false" in signpath_step["if"]
    assert signpath_step["uses"].startswith("signpath/github-action-submit-signing-request@")

    # Never fail-open or leak hardcoded secrets/loopback bypass
    assert "continue-on-error: true" not in raw_text
    assert "0.0.0.0" not in raw_text
