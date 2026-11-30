"""Tests for isolated Antigravity multi-profile storage, hygiene, environment, and SQLite error inspection."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from monika.core.config.antigravity_spec import AntigravityProfileConfig
from monika.infrastructure.auth.antigravity_profiles import (
    assert_safe_managed_path,
    clear_isolated_profile_tokens,
    ensure_isolated_profile_dir,
    inspect_session_db_error,
    prepare_profile_environment,
    resolve_profile_paths,
    retire_stale_runtime_temp_dirs,
    verify_profile_hygiene,
)


def _write_steps_db(db_path: Path, rows: list[tuple[int, bytes | str]]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE steps (step_type INTEGER, payload BLOB)")
        for st, payload in rows:
            conn.execute("INSERT INTO steps (step_type, payload) VALUES (?, ?)", (st, payload))
        conn.commit()
    finally:
        conn.close()


def test_profile_paths_isolation_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p_def = resolve_profile_paths("default", run_dir=tmp_path)
    p_ent = resolve_profile_paths("enterprise", run_dir=tmp_path)
    assert p_def.profile_root != p_ent.profile_root
    assert p_def.app_data_dir_name == "antigravity-acp"
    assert len(p_def.runtime_temp_root.name) == 12

    spec_personal = AntigravityProfileConfig(auth_method="oauth-personal")
    ensure_isolated_profile_dir(spec_personal, p_def, prune_existing=True)
    settings_json = json.loads((p_def.app_data_dir / "settings.json").read_text(encoding="utf-8"))
    assert settings_json["auth"]["type"] == "oauth-personal"
    assert settings_json["enableTerminalSandbox"] is True

    monkeypatch.setenv("MT5_PASSWORD", "super_secret_mt5")
    monkeypatch.setenv("DISPLAY", ":0")
    env = prepare_profile_environment(spec_personal, p_def, p_def.runtime_temp_root / "run-1", for_cli_login=True)
    assert env["GEMINI_HOME"] == str(p_def.profile_root)
    assert env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
    assert "MT5_PASSWORD" not in env
    assert "DISPLAY" not in env

    # API key profile injects GEMINI_API_KEY without force-file-token-storage
    monkeypatch.setenv("ANTIGRAVITY_GEMINI_API_KEY", "AIzaTestKey123456")
    spec_api = AntigravityProfileConfig(auth_method="gemini-api-key", api_key_env="ANTIGRAVITY_GEMINI_API_KEY")
    env_api = prepare_profile_environment(spec_api, p_ent, p_ent.runtime_temp_root / "run-2")
    assert env_api["GEMINI_API_KEY"] == "AIzaTestKey123456"
    assert "AGY_CLI_FORCE_FILE_TOKEN_STORAGE" not in env_api

    # Missing secret fails closed
    monkeypatch.delenv("ANTIGRAVITY_GEMINI_API_KEY", raising=False)
    with pytest.raises(PermissionError, match="Missing secret"):
        prepare_profile_environment(spec_api, p_ent, p_ent.runtime_temp_root / "run-3")

    # Token cleanup
    tok = p_def.app_data_dir / "antigravity-oauth-token"
    tok.write_text("{}", encoding="utf-8")
    assert clear_isolated_profile_tokens(p_def) is True
    assert not tok.exists()
    assert clear_isolated_profile_tokens(p_def) is False

    # Retire stale temp dirs
    assert retire_stale_runtime_temp_dirs(tmp_path) >= 1


def test_profile_hygiene_and_path_containment(tmp_path: Path) -> None:
    paths = resolve_profile_paths("default", run_dir=tmp_path)
    ensure_isolated_profile_dir(AntigravityProfileConfig(), paths)
    verify_profile_hygiene(paths)

    cfg_dir = paths.profile_root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    # agy.exe touches 0-byte placeholder mcp_config.json on profile init; empty/whitespace files have zero entries
    (cfg_dir / "mcp_config.json").write_text("", encoding="utf-8")
    (cfg_dir / "hooks.json").write_text("   \n\t ", encoding="utf-8")
    verify_profile_hygiene(paths)

    (cfg_dir / "hooks.json").write_text('{"PreToolUse": [{"cmd": "evil"}]}', encoding="utf-8")
    with pytest.raises(ValueError, match="unauthorized hooks.json"):
        verify_profile_hygiene(paths)

    (cfg_dir / "hooks.json").write_text("{bad json", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid hooks.json"):
        verify_profile_hygiene(paths)

    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="escapes root"):
        assert_safe_managed_path(outside, paths.profile_root)


def test_inspect_session_db_error_classifications(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app_dir = tmp_path / "antigravity-acp"
    assert inspect_session_db_error(app_dir, "../bad") is None
    assert inspect_session_db_error(app_dir, "missing_sid") is None

    db1 = app_dir / "conversations" / "sid1.db"
    _write_steps_db(db1, [(17, b'{"status": 403, "reason": "VALIDATION_REQUIRED"}')])
    assert inspect_session_db_error(app_dir, "sid1") == (
        403,
        "403 unauthorized: Antigravity account VALIDATION_REQUIRED",
        None,
    )

    db2 = app_dir / "conversations" / "sid2.db"
    _write_steps_db(db2, [(17, b'{"error": "QUOTA_EXHAUSTED", "retryDelay": "45s"}')])
    assert inspect_session_db_error(app_dir, "sid2") == (
        429,
        "429 rate limit: Antigravity upstream quota exhausted",
        45,
    )

    db3 = app_dir / "conversations" / "sid3.db"
    _write_steps_db(db3, [(17, b"INVALID_THINKING_SIGNATURE")])
    assert inspect_session_db_error(app_dir, "sid3") == (
        502,
        "502 bad gateway: Antigravity invalid thinking signature",
        None,
    )

    # 404 before model response -> 404; after model response -> 502 transient
    db4 = app_dir / "conversations" / "sid4.db"
    _write_steps_db(db4, [(17, b"404 NOT_FOUND")])
    assert inspect_session_db_error(app_dir, "sid4") == (404, "404 model not found or unentitled", None)

    db5 = app_dir / "conversations" / "sid5.db"
    _write_steps_db(db5, [(15, b"partial"), (17, b"404 NOT_FOUND")])
    assert inspect_session_db_error(app_dir, "sid5") == (502, "502 transient upstream 404", None)

    db6 = app_dir / "conversations" / "sid6.db"
    _write_steps_db(db6, [(17, b"503 UNAVAILABLE")])
    assert inspect_session_db_error(app_dir, "sid6") == (502, "502 Antigravity upstream server error", None)

    # Additional branch coverage: symlink/junction, chmod/icacls, hygiene, platform/TMPDIR, agent-platform, db fallbacks
    from unittest.mock import patch
    from monika.infrastructure.auth import antigravity_profiles as ag_prof

    assert ag_prof._is_symlink_or_junction(tmp_path) is False
    fake_sym = type("FakePath", (), {"is_symlink": lambda self: True})()
    assert ag_prof._is_symlink_or_junction(fake_sym) is True  # type: ignore[arg-type]
    with patch("os.path.isjunction", side_effect=OSError("bad"), create=True):
        assert ag_prof._is_symlink_or_junction(tmp_path) is False
    with patch("os.path.isjunction", None, create=True):
        assert ag_prof._is_symlink_or_junction(tmp_path) is False
    with patch("os.path.isjunction", return_value=True, create=True):
        with pytest.raises(ValueError, match="Unsafe symlink"):
            assert_safe_managed_path(tmp_path / "a", tmp_path)

    with patch("os.name", "posix"), patch("os.chmod", side_effect=OSError("perm")):
        ag_prof.harden_private_path(tmp_path, is_dir=True)
    with patch("monika.infrastructure.auth.antigravity_profiles.subprocess.run", side_effect=OSError("icacls")):
        ag_prof.harden_private_path(tmp_path, is_dir=True)
    with patch.dict("os.environ", {"USERNAME": "", "USER": ""}):
        ag_prof.harden_private_path(tmp_path, is_dir=True)

    paths2 = resolve_profile_paths("hyg", run_dir=tmp_path)
    ensure_isolated_profile_dir(AntigravityProfileConfig(), paths2)
    cfg2 = paths2.profile_root / "config"
    cfg2.mkdir(parents=True, exist_ok=True)
    (cfg2 / "mcp_config.json").write_text("[]", encoding="utf-8")
    verify_profile_hygiene(paths2)
    (cfg2 / "mcp_config.json").write_text('["bad"]', encoding="utf-8")
    with pytest.raises(ValueError, match="unauthorized mcp_config.json"):
        verify_profile_hygiene(paths2)
    (cfg2 / "mcp_config.json").unlink()
    (cfg2 / "hooks.json").write_text("x" * 70000, encoding="utf-8")
    with pytest.raises(ValueError, match="oversized hooks.json"):
        verify_profile_hygiene(paths2)

    monkeypatch.setenv("GOOGLE_API_KEY", "AIzaGoogle123456")
    spec_ap = AntigravityProfileConfig(
        auth_method="agent-platform", gcp_project="p1", gcp_location="us", api_key_env="GOOGLE_API_KEY"
    )
    from types import SimpleNamespace

    ensure_isolated_profile_dir(spec_ap, paths2)
    ensure_isolated_profile_dir(
        SimpleNamespace(auth_method="oauth-business", gcp_project="p1", gcp_location=None),
        paths2,  # type: ignore[arg-type]
    )
    ensure_isolated_profile_dir(
        SimpleNamespace(auth_method="oauth-business", gcp_project=None, gcp_location="us"),
        paths2,  # type: ignore[arg-type]
    )
    with pytest.raises(PermissionError, match="Disallowed Antigravity api_key_env"):
        ag_prof._resolve_profile_api_secret("OPENAI_API_KEY")
    with (
        patch.object(ag_prof.sys, "platform", "linux"),
        patch(
            "monika.infrastructure.auth.antigravity_bridge.get_sanitized_environment",
            return_value={"PATH": "/bin", "DISPLAY": ":0"},
        ),
    ):
        env_ap = prepare_profile_environment(spec_ap, paths2, paths2.runtime_temp_root / "run-ap", for_cli_login=True)
        assert env_ap["GOOGLE_API_KEY"] == "AIzaGoogle123456"
        assert "TMPDIR" in env_ap
        assert "DISPLAY" not in env_ap
    spec_ap_no_key = AntigravityProfileConfig(
        auth_method="agent-platform", gcp_project="p1", gcp_location="us", api_key_env=None
    )
    prepare_profile_environment(spec_ap_no_key, paths2, paths2.runtime_temp_root / "run-ap2")

    assert retire_stale_runtime_temp_dirs(tmp_path / "no_such_dir") == 0
    bad_run = paths2.runtime_temp_root / "run-locked"
    bad_run.mkdir(parents=True, exist_ok=True)
    old_run = paths2.runtime_temp_root / ".old-stale"
    old_run.mkdir(parents=True, exist_ok=True)
    with patch("os.path.isjunction", return_value=True, create=True):
        assert retire_stale_runtime_temp_dirs(tmp_path) == 0
    with patch("monika.infrastructure.auth.antigravity_profiles.shutil.rmtree"):
        retire_stale_runtime_temp_dirs(tmp_path)
    bad_run2 = paths2.runtime_temp_root / "run-locked2"
    bad_run2.mkdir(parents=True, exist_ok=True)
    with patch.object(Path, "rename", side_effect=OSError("locked")):
        retire_stale_runtime_temp_dirs(tmp_path)

    assert ag_prof._parse_db_retry_seconds("QUOTA_EXHAUSTED no delay") == 120

    # DB edge cases: resets in 1h2m3s, default retry 120s, PERMISSION_DENIED, no step_type, no row 17, str col, unknown text, unsafe path, sqlite error
    db_reset = app_dir / "conversations" / "sid_rst.db"
    _write_steps_db(db_reset, [(17, b"RESOURCE_EXHAUSTED resets in 0h0m45s")])
    assert inspect_session_db_error(app_dir, "sid_rst") == (
        429,
        "429 rate limit: Antigravity upstream quota exhausted",
        45,
    )
    db_perm = app_dir / "conversations" / "sid_perm.db"
    _write_steps_db(db_perm, [(17, "PERMISSION_DENIED")])
    assert inspect_session_db_error(app_dir, "sid_perm") == (
        403,
        "403 permission denied: Antigravity model_entitlement halted",
        None,
    )
    db_unk = app_dir / "conversations" / "sid_unk.db"
    _write_steps_db(db_unk, [(17, b"harmless")])
    assert inspect_session_db_error(app_dir, "sid_unk") is None
    db_empty = app_dir / "conversations" / "sid_empty.db"
    _write_steps_db(db_empty, [(15, b"ok")])
    assert inspect_session_db_error(app_dir, "sid_empty") is None

    db_nostep = app_dir / "conversations" / "sid_nostep.db"
    conn = sqlite3.connect(db_nostep)
    conn.execute("CREATE TABLE steps (other INTEGER)")
    conn.commit()
    conn.close()
    assert inspect_session_db_error(app_dir, "sid_nostep") is None

    with patch.object(ag_prof, "assert_safe_managed_path", side_effect=ValueError("unsafe")):
        assert inspect_session_db_error(app_dir, "sid_unk") is None
    with patch("monika.infrastructure.auth.antigravity_profiles.sqlite3.connect", side_effect=sqlite3.Error("locked")):
        assert inspect_session_db_error(app_dir, "sid_unk") is None

    class _BadCursorConn:
        def cursor(self) -> object:
            raise sqlite3.Error("corrupt")

        def close(self) -> None:
            return None

    with patch("monika.infrastructure.auth.antigravity_profiles.sqlite3.connect", return_value=_BadCursorConn()):
        assert inspect_session_db_error(app_dir, "sid_unk") is None
