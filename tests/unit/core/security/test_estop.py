"""Unit tests achieving 100% statement and branch coverage for monika.core.security.estop."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

import monika.core.security.estop as estop

_ORIG_GET_ESTOP_FILE_PATH = estop.get_estop_file_path
_ORIG_GET_ESTOP_CANDIDATE_PATHS = estop.get_estop_candidate_paths


def _sandbox_estop_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Path]:
    """Isolate all candidate ESTOP paths inside tmp_path so tests never touch real workspace."""
    monika_home = tmp_path / "monika_home"
    repo_root = tmp_path / "repo_root"
    base_dir = tmp_path / "base_dir"
    cwd_dir = tmp_path / "cwd_dir"
    fake_file = tmp_path / "a" / "b" / "c" / "d" / "estop.py"
    for p in (monika_home, repo_root, base_dir, cwd_dir, fake_file.parent):
        p.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MONIKA_HOME", str(monika_home))
    monkeypatch.setattr(estop, "get_estop_file_path", _ORIG_GET_ESTOP_FILE_PATH)
    monkeypatch.setattr(estop, "get_estop_candidate_paths", _ORIG_GET_ESTOP_CANDIDATE_PATHS)
    monkeypatch.setattr(estop, "get_repo_root", lambda: repo_root)
    monkeypatch.setattr(estop, "get_base_dir", lambda: base_dir)
    monkeypatch.setattr(estop, "__file__", str(fake_file))
    monkeypatch.chdir(cwd_dir)
    return {
        "monika_home": monika_home,
        "repo_root": repo_root,
        "base_dir": base_dir,
        "cwd_dir": cwd_dir,
        "parents4": tmp_path,
    }


def test_estop_active_error_attributes() -> None:
    err_default = estop.ESTOPActiveError()
    assert "Emergency Stop" in str(err_default)
    assert err_default.reason == ""

    err_custom = estop.ESTOPActiveError("Blocked", reason="Max drawdown")
    assert str(err_custom) == "Blocked"
    assert err_custom.reason == "Max drawdown"


def test_get_estop_file_path_and_candidates_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dirs = _sandbox_estop_paths(monkeypatch, tmp_path)

    # Branch 1: MONIKA_HOME set
    assert estop.get_estop_file_path() == dirs["monika_home"] / "ESTOP"
    cands = estop.get_estop_candidate_paths()
    assert cands[0] == dirs["monika_home"] / "ESTOP"
    assert len(cands) == 5
    assert len(set(cands)) == 5

    # Branch 2: MONIKA_HOME unset, get_repo_root succeeds (covers deduplication branch too)
    monkeypatch.delenv("MONIKA_HOME", raising=False)
    assert estop.get_estop_file_path() == dirs["repo_root"] / "ESTOP"
    dedup_cands = estop.get_estop_candidate_paths()
    assert dedup_cands[0] == dirs["repo_root"] / "ESTOP"
    assert len(dedup_cands) == 4

    # Branch 3: get_repo_root raises, base_estop does not exist -> parents[4] fallback
    def _boom() -> Path:
        raise RuntimeError("repo root unavailable")

    monkeypatch.setattr(estop, "get_repo_root", _boom)
    assert estop.get_estop_file_path() == dirs["parents4"] / "ESTOP"

    # Branch 4: get_repo_root raises, base_estop exists -> returns base_estop
    base_sentinel = dirs["base_dir"] / "ESTOP"
    base_sentinel.write_text("{}", encoding="utf-8")
    assert estop.get_estop_file_path() == base_sentinel


def test_arm_active_details_check_and_disarm_roundtrip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dirs = _sandbox_estop_paths(monkeypatch, tmp_path)

    assert estop.is_estop_active() is False
    assert estop.get_estop_details() is None
    estop.check_estop_or_raise("Idle check")
    assert estop.disarm_estop() is False

    sentinel_path = estop.arm_estop(reason="Flash crash", actor="guardian")
    assert sentinel_path == dirs["monika_home"] / "ESTOP"
    assert sentinel_path.exists()
    assert estop.is_estop_active() is True

    details = estop.get_estop_details()
    assert details is not None
    assert details["status"] == "ARMED"
    assert details["reason"] == "Flash crash"
    assert details["actor"] == "guardian"
    assert isinstance(details["pid"], int)

    with pytest.raises(estop.ESTOPActiveError) as exc_info:
        estop.check_estop_or_raise("Submit Order")
    assert "Submit Order BLOCKED" in str(exc_info.value)
    assert exc_info.value.reason == "Flash crash"

    assert estop.disarm_estop() is True
    assert not sentinel_path.exists()
    assert estop.is_estop_active() is False


def test_get_estop_details_empty_corrupt_and_unreadable_fallbacks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dirs = _sandbox_estop_paths(monkeypatch, tmp_path)

    # First candidate missing; second candidate (repo_root) has empty payload
    repo_sentinel = dirs["repo_root"] / "ESTOP"
    repo_sentinel.write_text("   \n", encoding="utf-8")
    assert estop.is_estop_active() is True
    details_empty = estop.get_estop_details()
    assert details_empty == {"reason": "ESTOP sentinel file exists (empty payload)", "armed_at": "unknown"}

    # Corrupt JSON payload falls through except Exception to unreadable payload
    repo_sentinel.write_text("{not-valid-json", encoding="utf-8")
    details_corrupt = estop.get_estop_details()
    assert details_corrupt == {"reason": "ESTOP active (unreadable payload)", "armed_at": "unknown"}

    # When is_estop_active is True (e.g. OSError) but no candidate reports exists()
    repo_sentinel.unlink()
    with patch.object(estop, "is_estop_active", return_value=True):
        assert estop.get_estop_details() == {"reason": "ESTOP active (unreadable payload)", "armed_at": "unknown"}
    with (
        patch.object(estop, "is_estop_active", return_value=True),
        patch.object(estop, "get_estop_details", return_value=None),
    ):
        with pytest.raises(estop.ESTOPActiveError) as exc_info:
            estop.check_estop_or_raise("Fallback")
        assert exc_info.value.reason == "ESTOP active"


def test_is_estop_active_oserror_fail_closed_and_disarm_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dirs = _sandbox_estop_paths(monkeypatch, tmp_path)
    primary_sentinel = dirs["monika_home"] / "ESTOP"
    primary_sentinel.write_text(json.dumps({"reason": "armed"}), encoding="utf-8")

    orig_exists = Path.exists
    orig_unlink = Path.unlink

    def _exists_raises(self: Path) -> bool:
        if self == primary_sentinel:
            raise OSError("filesystem I/O error")
        return orig_exists(self)

    with patch.object(Path, "exists", _exists_raises):
        assert estop.is_estop_active() is True
        with pytest.raises(estop.ESTOPActiveError):
            estop.check_estop_or_raise("Order")

    def _unlink_raises(self: Path, missing_ok: bool = False) -> None:
        if self == primary_sentinel:
            raise PermissionError("locked")
        orig_unlink(self, missing_ok=missing_ok)

    with patch.object(Path, "unlink", _unlink_raises):
        assert estop.disarm_estop() is False
        assert primary_sentinel.exists()

    assert estop.disarm_estop() is True
