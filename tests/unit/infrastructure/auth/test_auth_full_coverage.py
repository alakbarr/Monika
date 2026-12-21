"""Comprehensive unit tests achieving 100% statement and branch coverage for monika.infrastructure.auth."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import queue
import sys
import threading
import types
import urllib.error
from typing import Any

import pytest

import monika.infrastructure.auth as auth_pkg
import monika.infrastructure.auth.antigravity_bridge_launcher as launcher
import monika.infrastructure.auth.acp_protocol as acp_proto
import monika.infrastructure.auth.antigravity_bridge as ag_bridge
import monika.infrastructure.auth.codex_device_flow as codex_flow
import monika.infrastructure.auth.oauth_store as oauth_store


def _make_jwt(claims: dict[str, Any]) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).decode("ascii").rstrip("=")
    return f"hdr.{payload}.sig"


class _DummyResp:
    def __init__(self, body: bytes | str, status: int = 200) -> None:
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _DummyResp:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


# ---------------------------------------------------------------------------
# __init__.py: detect_subscription_provider_flags
# ---------------------------------------------------------------------------


def test_detect_subscription_provider_flags_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.security.credential_vault as cv

    # 1. All providers active
    monkeypatch.setattr(cv.vault, "get_secret", lambda k: "secret" if k == "OPENCODE_API_KEY" else None)
    monkeypatch.setattr(auth_pkg, "get_oauth_tokens", lambda p: {"access_token": "tok"} if p == "codex" else None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / ".credentials.json").write_text("{}", encoding="utf-8")
    flags = auth_pkg.detect_subscription_provider_flags(env={"CLAUDE_CLI_PATH": "/usr/bin/claude"})
    assert flags == {"opencode": True, "codex": True, "claude_agent": True}

    # 2. All providers raise exceptions -> fail closed to False
    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(cv.vault, "get_secret", _boom)
    monkeypatch.setattr(auth_pkg, "get_oauth_tokens", _boom)
    monkeypatch.setattr(auth_pkg, "get_codex_cli_auth_path", _boom)
    monkeypatch.setattr(Path, "home", classmethod(_boom))
    flags_err = auth_pkg.detect_subscription_provider_flags(env={})
    assert flags_err == {"opencode": False, "codex": False, "claude_agent": False}

    # 3. Default env=None path with missing credentials
    monkeypatch.setattr(cv.vault, "get_secret", lambda _k: None)
    monkeypatch.setattr(auth_pkg, "get_oauth_tokens", lambda _p: None)
    monkeypatch.setattr(auth_pkg, "get_codex_cli_auth_path", lambda: tmp_path / "missing_codex.json")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "no_home"))
    import shutil

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.delenv("CODEX_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("CLAUDE_CLI_PATH", raising=False)
    monkeypatch.delenv("OPENCODE_CLAUDE_PATH", raising=False)
    flags_none = auth_pkg.detect_subscription_provider_flags()
    assert flags_none == {"opencode": False, "codex": False, "claude_agent": False}


# ---------------------------------------------------------------------------
# oauth_store.py
# ---------------------------------------------------------------------------


def test_oauth_store_lock_paths_and_platform_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.paths as paths_mod

    # Normal get_data_dir path
    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: tmp_path)
    p = oauth_store._get_lock_file_path("My-Auth!")
    assert p == tmp_path / "locks" / "my-auth_.lock"
    assert p.parent.is_dir()

    # Fallback when get_data_dir fails + non-win32 chmod (ok and OSError)
    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: (_ for _ in ()).throw(RuntimeError("no dir")))
    monkeypatch.setattr(oauth_store.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    monkeypatch.setattr(oauth_store.sys, "platform", "linux")
    chmod_calls: list[tuple[Path, int]] = []
    monkeypatch.setattr(oauth_store.os, "chmod", lambda d, m: chmod_calls.append((Path(d), m)))
    p2 = oauth_store._get_lock_file_path("codex")
    assert p2.parent == tmp_path / "tmp" / "monika_auth_locks"
    assert chmod_calls

    monkeypatch.setattr(oauth_store.os, "chmod", lambda _d, _m: (_ for _ in ()).throw(OSError("denied")))
    p3 = oauth_store._get_lock_file_path("codex")
    assert p3.name == "codex.lock"

    # Non-win32 fcntl lock/unlock branches
    fake_fcntl = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8)
    flock_calls: list[tuple[int, int]] = []

    def _flock_ok(fd: int, op: int) -> None:
        flock_calls.append((fd, op))

    fake_fcntl.flock = _flock_ok
    monkeypatch.setitem(sys.modules, "fcntl", fake_fcntl)
    fh = open(tmp_path / "flock.lock", "a+b")
    try:
        assert oauth_store._try_acquire_file_lock(fh) is True
        oauth_store._release_file_lock(fh)
        assert len(flock_calls) == 2

        def _flock_fail(_fd: int, _op: int) -> None:
            raise OSError("busy")

        fake_fcntl.flock = _flock_fail
        assert oauth_store._try_acquire_file_lock(fh) is False
        oauth_store._release_file_lock(fh)
    finally:
        fh.close()


def test_oauth_store_win32_locks_and_context_managers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        import msvcrt
    else:
        from types import ModuleType

        fake_msvcrt: Any = ModuleType("msvcrt")
        fake_msvcrt.LK_NBLCK = 2
        fake_msvcrt.LK_UNLCK = 0
        fake_msvcrt.locking = lambda _fd, _mode, _nbytes: None
        monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
        msvcrt = fake_msvcrt

    monkeypatch.setattr(oauth_store, "_get_lock_file_path", lambda name: tmp_path / f"{name}.lock")
    monkeypatch.setattr(oauth_store.sys, "platform", "win32")

    # Contention then success in cross_process_auth_lock
    attempts = {"n": 0}
    real_locking = msvcrt.locking

    def _flaky_locking(fd: int, mode: int, nbytes: int) -> None:
        if mode == msvcrt.LK_NBLCK:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise OSError("contended")
        return real_locking(fd, mode, nbytes)

    monkeypatch.setattr(msvcrt, "locking", _flaky_locking)
    monkeypatch.setattr(oauth_store.time, "sleep", lambda _s: None)
    with oauth_store.cross_process_auth_lock("codex", timeout_seconds=1.0):
        assert attempts["n"] == 2

    # Second enter on already-initialized file (tell != 0 after seek or pre-populated)
    lock_file = tmp_path / "prepop.lock"
    lock_file.write_bytes(b"\0")
    with oauth_store.cross_process_auth_lock("prepop", timeout_seconds=1.0):
        assert lock_file.exists()

    # Timeout in cross_process_auth_lock
    monkeypatch.setattr(oauth_store, "_try_acquire_file_lock", lambda _fh: False)
    mono_calls = {"n": 0}

    def _mono_timeout() -> float:
        mono_calls["n"] += 1
        return 0.0 if mono_calls["n"] == 1 else 10.0

    monkeypatch.setattr(oauth_store.time, "monotonic", _mono_timeout)
    with pytest.raises(TimeoutError, match="Timed out waiting"):
        with oauth_store.cross_process_auth_lock("busy", timeout_seconds=0.5):
            pass

    # _release_file_lock OSError branch
    monkeypatch.setattr(msvcrt, "locking", lambda *_a: (_ for _ in ()).throw(OSError("unlock err")))
    fh = open(lock_file, "a+b")
    try:
        oauth_store._release_file_lock(fh)
    finally:
        fh.close()
    assert lock_file.exists()


@pytest.mark.asyncio
async def test_oauth_store_async_auth_refresh_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth_store, "_get_lock_file_path", lambda name: tmp_path / f"{name}.lock")
    # 1. Success twice (covers creating loop dict + reusing existing loop dict & lock, and pre-populated lock file)
    async with oauth_store.async_auth_refresh_lock("codex", timeout_seconds=2.0):
        assert (tmp_path / "codex.lock").exists()
    async with oauth_store.async_auth_refresh_lock("codex", timeout_seconds=2.0):
        assert (tmp_path / "codex.lock").exists()

    # 2. Contention + TimeoutError
    calls = {"n": 0}

    def _never_lock(_fh: Any) -> bool:
        calls["n"] += 1
        return False

    monkeypatch.setattr(oauth_store, "_try_acquire_file_lock", _never_lock)
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "time", lambda: 0.0)
    mono_calls = {"n": 0}

    def _mono_async() -> float:
        mono_calls["n"] += 1
        return 0.0 if mono_calls["n"] <= 2 else 100.0

    async def _fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(oauth_store.asyncio, "sleep", _fast_sleep)
    monkeypatch.setattr(oauth_store.time, "monotonic", _mono_async)
    with pytest.raises(TimeoutError, match="async cross-process auth lock"):
        async with oauth_store.async_auth_refresh_lock("contended", timeout_seconds=0.5):
            pass
    assert calls["n"] >= 1
    # Also cover win32 non-lock release branch in _release_file_lock
    monkeypatch.setattr(oauth_store.sys, "platform", "linux")
    fake_fcntl_err = types.SimpleNamespace(
        LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=lambda *_a: (_ for _ in ()).throw(OSError("un"))
    )
    monkeypatch.setitem(sys.modules, "fcntl", fake_fcntl_err)
    fh2 = open(tmp_path / "rel.lock", "a+b")
    try:
        oauth_store._release_file_lock(fh2)
    finally:
        fh2.close()


def test_oauth_store_jwt_crud_and_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, str] = {}
    registered: list[str] = []

    class _FakeVault:
        def register_secret(self, s: str) -> None:
            registered.append(s)

        def get_secret(self, k: str) -> str | None:
            return store.get(k)

        def set_secret(self, k: str, v: str, persist_to_os: bool = True) -> bool:
            store[k] = v
            return True

        def delete_secret(self, k: str) -> bool:
            return store.pop(k, None) is not None

    fake_vault = _FakeVault()
    monkeypatch.setattr(oauth_store, "vault", fake_vault)

    # decode_jwt_claims branches
    assert oauth_store.decode_jwt_claims("") == {}
    assert oauth_store.decode_jwt_claims("nodot") == {}
    # Single dot with 2 parts vs invalid base64 vs non-dict json vs padded mod 0/2/3
    assert oauth_store.decode_jwt_claims("a.b") == {}
    arr_b64 = base64.urlsafe_b64encode(b"[1, 2]").decode("ascii").rstrip("=")
    assert oauth_store.decode_jwt_claims(f"h.{arr_b64}.s") == {}
    # mod 0 payload (len 4 -> {"a":1} is 7 bytes -> 12 b64 chars, no padding needed)
    p0 = base64.urlsafe_b64encode(b'{"a": 1}').decode("ascii").rstrip("=")
    assert oauth_store.decode_jwt_claims(f"h.{p0}.s") == {"a": 1}
    # Force len(parts) < 2 branch via str subclass / monkeypatch isn't needed if split(".") < 2 -> impossible if "." in jwt_token unless "." stripped; still test valid JWT
    jwt_with_exp = _make_jwt({"exp": 9999999999})
    assert oauth_store.decode_jwt_claims(jwt_with_exp) == {"exp": 9999999999}

    # save_oauth_tokens / get_oauth_tokens / delete_oauth_tokens validation & errors
    assert oauth_store.save_oauth_tokens("", {"access_token": "12345678"}) is False
    assert oauth_store.get_oauth_tokens("") is None
    assert oauth_store.delete_oauth_tokens("") is False
    assert oauth_store.save_oauth_account("", {}) is False
    assert oauth_store.get_oauth_accounts("") == []
    assert oauth_store.delete_oauth_account("", "1") is False
    assert oauth_store.clear_oauth_accounts("") is False

    # Sync accounts on save_oauth_tokens with email (new + update + untouched other account)
    assert oauth_store.save_oauth_account("gemini", {"email": "other@example.com", "access_token": "tok_other_123"})
    assert oauth_store.save_oauth_tokens(
        "gemini",
        {"email": "me@example.com", "access_token": "tok_me_123456", "tier": "paid"},
    )
    assert oauth_store.save_oauth_tokens(
        "gemini",
        {"email": "me@example.com", "access_token": "tok_me_updated"},
    )
    accs = oauth_store.get_oauth_accounts("gemini")
    assert len(accs) == 2

    # save_oauth_account without target_id (adds directly), with account_id but no email, and update existing
    assert oauth_store.save_oauth_account("gemini", {"access_token": "anon_tok_123"})
    assert oauth_store.save_oauth_account("gemini", {"access_token": "new_by_id_123"}, account_id="new_id@example.com")
    assert oauth_store.save_oauth_account("gemini", {"access_token": "updated_other"}, account_id="other@example.com")

    # save_oauth_tokens when set_secret returns False or raises
    monkeypatch.setattr(fake_vault, "set_secret", lambda *_a, **_kw: False)
    assert oauth_store.save_oauth_tokens("gemini", {"access_token": "12345678"}) is False
    assert oauth_store.save_oauth_account("gemini", {"email": "x@y.com"}) is False

    monkeypatch.setattr(fake_vault, "set_secret", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("vault err")))
    assert oauth_store.save_oauth_tokens("gemini", {"access_token": "12345678"}) is False
    assert oauth_store.save_oauth_account("gemini", {"email": "x@y.com"}) is False

    # Restore set_secret
    monkeypatch.setattr(fake_vault, "set_secret", _FakeVault.set_secret.__get__(fake_vault, _FakeVault))

    # Corrupt stored tokens / accounts
    store["OAUTH_TOKEN_BAD"] = "[1,2]"
    assert oauth_store.get_oauth_tokens("bad") is None
    store["OAUTH_TOKEN_BAD2"] = "{not-json"
    assert oauth_store.get_oauth_tokens("bad2") is None

    store["OAUTH_ACCOUNTS_LEGACY"] = "{not-json"
    store["OAUTH_TOKEN_LEGACY"] = json.dumps({"access_token": "legacy_tok_1234"})
    assert len(oauth_store.get_oauth_accounts("legacy")) == 1
    store["OAUTH_ACCOUNTS_NOTLIST"] = json.dumps({"a": 1})
    assert oauth_store.get_oauth_accounts("notlist") == []

    # delete_oauth_account: missing pool, delete one leaving others, delete last, exception
    assert oauth_store.delete_oauth_account("empty_prov", "1") is False
    assert oauth_store.delete_oauth_account("gemini", "me@example.com") is True
    assert oauth_store.delete_oauth_account("legacy", "1") is True
    monkeypatch.setattr(fake_vault, "set_secret", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("del err")))
    assert oauth_store.delete_oauth_account("gemini", "1") is False

    # clear_oauth_accounts & list_authenticated_providers
    monkeypatch.setattr(fake_vault, "set_secret", _FakeVault.set_secret.__get__(fake_vault, _FakeVault))
    store["OAUTH_ACCOUNTS_CODEX"] = json.dumps([{"access_token": "cx_acc_1234"}])
    assert "codex" in oauth_store.list_authenticated_providers()
    assert oauth_store.clear_oauth_accounts("codex") is False or oauth_store.get_oauth_accounts("codex") == []

    # get_token_expiry_timestamp & is_token_expiring edge cases
    assert oauth_store.get_token_expiry_timestamp("bad") is None  # type: ignore[arg-type]
    assert oauth_store.get_token_expiry_timestamp({"expires_at": 1_800_000_000_000}) == 1_800_000_000.0
    assert oauth_store.get_token_expiry_timestamp({"access_token": jwt_with_exp}) == 9999999999.0
    assert oauth_store.get_token_expiry_timestamp({"access_token": _make_jwt({"sub": "x"})}) is None
    assert oauth_store.get_token_expiry_timestamp({"access_token": 123, "expires_in": 60, "created_at": 100}) == 160.0
    assert oauth_store.is_token_expiring("bad") is True  # type: ignore[arg-type]
    assert oauth_store.is_token_expiring({}) is True
    assert oauth_store.is_token_expiring({"access_token": "short"}) is True


# ---------------------------------------------------------------------------
# codex_device_flow.py
# ---------------------------------------------------------------------------


def test_codex_device_flow_helpers_and_sync_flows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # extract_codex_account_id
    assert codex_flow.extract_codex_account_id("bad") is None  # type: ignore[arg-type]
    assert codex_flow.extract_codex_account_id({"account_id": "acc_1"}) == "acc_1"
    assert codex_flow.extract_codex_account_id({"tokens": {"account_id": ""}}) is None
    assert codex_flow.extract_codex_account_id({"tokens": {"account_id": "acc_2"}}) == "acc_2"
    jwt_empty_auth = _make_jwt({"https://api.openai.com/auth": {"chatgpt_account_id": ""}})
    assert codex_flow.extract_codex_account_id({"id_token": jwt_empty_auth}) is None
    jwt_auth = _make_jwt({"https://api.openai.com/auth": {"chatgpt_account_id": "acc_3"}})
    assert codex_flow.extract_codex_account_id({"id_token": jwt_auth}) == "acc_3"
    jwt_fb = _make_jwt({"chatgpt_account_id": "acc_4"})
    assert codex_flow.extract_codex_account_id({"access_token": jwt_fb}) == "acc_4"
    assert codex_flow.extract_codex_account_id({"id_token": "no_dot", "access_token": _make_jwt({"sub": "x"})}) is None

    # _parse_last_refresh_ts & _is_last_refresh_stale
    assert codex_flow._parse_last_refresh_ts(1_800_000_000_000) == 1_800_000_000.0
    assert codex_flow._parse_last_refresh_ts(1_700_000_000) == 1_700_000_000.0
    assert codex_flow._parse_last_refresh_ts("2026-01-01T00:00:00Z") is not None
    assert codex_flow._parse_last_refresh_ts("2026-01-01T00:00:00") is not None
    assert codex_flow._parse_last_refresh_ts("not-a-date") is None
    assert codex_flow._parse_last_refresh_ts(None) is None
    assert codex_flow._is_last_refresh_stale({}) is False
    assert codex_flow._is_last_refresh_stale({"last_refresh": 100.0}) is True

    # get_codex_cli_auth_path
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert codex_flow.get_codex_cli_auth_path() == tmp_path / ".codex" / "auth.json"

    # read_codex_cli_credentials branches
    assert codex_flow.read_codex_cli_credentials() is None
    auth_file = tmp_path / ".codex" / "auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text("[1, 2]", encoding="utf-8")
    assert codex_flow.read_codex_cli_credentials() is None
    auth_file.write_text("{bad", encoding="utf-8")
    assert codex_flow.read_codex_cli_credentials() is None
    auth_file.write_text(json.dumps({"access_token": "only_acc"}), encoding="utf-8")
    assert codex_flow.read_codex_cli_credentials() is None
    auth_file.write_text(
        json.dumps(
            {
                "access_token": "tok_a",
                "refresh_token": "tok_r",
                "id_token": jwt_auth,
                "last_refresh": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    cli_creds = codex_flow.read_codex_cli_credentials()
    assert cli_creds is not None and cli_creds["id_token"] == jwt_auth and cli_creds["account_id"] == "acc_3"
    auth_file.write_text(json.dumps({"access_token": "tok_a", "refresh_token": "tok_r"}), encoding="utf-8")
    cli_minimal = codex_flow.read_codex_cli_credentials()
    assert cli_minimal is not None and "id_token" not in cli_minimal and "account_id" not in cli_minimal

    # poll_codex_authorization branches: 403 -> 500 -> generic exc -> non-200 -> 200 -> timeout
    monkeypatch.setattr(codex_flow.time, "sleep", lambda _s: None)
    seq = iter(
        [
            urllib.error.HTTPError("u", 403, "pending", {}, None),  # type: ignore[arg-type]
            urllib.error.HTTPError("u", 500, "err", {}, None),  # type: ignore[arg-type]
            RuntimeError("transient"),
            _DummyResp("{}", status=204),
            _DummyResp(json.dumps({"authorization_code": "c1", "code_verifier": "v1"}), status=200),
        ]
    )

    def _poll_urlopen(*_a: Any, **_kw: Any) -> Any:
        item = next(seq)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(codex_flow.urllib.request, "urlopen", _poll_urlopen)
    polled = codex_flow.poll_codex_authorization("d1", "u1", poll_interval=0, timeout=10)
    assert polled["authorization_code"] == "c1"

    poll_ticks = {"n": 0}

    def _poll_mono() -> float:
        poll_ticks["n"] += 1
        return 0.0 if poll_ticks["n"] == 1 else 20.0

    monkeypatch.setattr(codex_flow.time, "monotonic", _poll_mono)
    with pytest.raises(TimeoutError, match="timed out"):
        codex_flow.poll_codex_authorization("d1", "u1", timeout=5)
    monkeypatch.setattr(codex_flow.time, "monotonic", codex_flow.time.monotonic)

    # exchange_codex_code branches
    with pytest.raises(ValueError, match="Missing authorization_code"):
        codex_flow.exchange_codex_code({})
    monkeypatch.setattr(codex_flow.urllib.request, "urlopen", lambda *_a, **_kw: _DummyResp(json.dumps({})))
    with pytest.raises(ValueError, match="missing access_token"):
        codex_flow.exchange_codex_code({"authorization_code": "c", "code_verifier": "v"})

    saved: list[dict[str, Any]] = []
    monkeypatch.setattr(codex_flow, "save_oauth_tokens", lambda _p, rec: saved.append(rec) or True)
    monkeypatch.setattr(
        codex_flow.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _DummyResp(
            json.dumps({"access_token": "at_1", "refresh_token": "rt_1", "id_token": jwt_auth})
        ),
    )
    ex = codex_flow.exchange_codex_code({"authorization_code": "c", "code_verifier": "v"})
    assert ex["id_token"] == jwt_auth and ex["account_id"] == "acc_3"

    # refresh_codex_token branches
    assert codex_flow.refresh_codex_token("") is None
    monkeypatch.setattr(codex_flow, "cross_process_auth_lock", lambda _n: contextlib.nullcontext())
    fresh_rec = {
        "access_token": "fresh_tok",
        "refresh_token": "rt",
        "expires_at": codex_flow.time.time() + 3600,
        "last_refresh": codex_flow.time.time(),
    }
    monkeypatch.setattr(codex_flow, "get_oauth_tokens", lambda _p: fresh_rec)
    assert codex_flow.refresh_codex_token("rt") == fresh_rec

    monkeypatch.setattr(codex_flow, "get_oauth_tokens", lambda _p: None)
    monkeypatch.setattr(
        codex_flow.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _DummyResp(json.dumps({"not_token": True})),
    )
    assert codex_flow.refresh_codex_token({"refresh_token": "rt"}) is None
    monkeypatch.setattr(
        codex_flow.urllib.request,
        "urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("net down")),
    )
    assert codex_flow.refresh_codex_token("rt") is None

    # _build_refreshed_record previous_record fallback
    rec_prev = codex_flow._build_refreshed_record(
        {"access_token": "new_at"},
        "fb_rt",
        previous_record={"id_token": jwt_auth, "account_id": "acc_prev"},
    )
    assert rec_prev["id_token"] == jwt_auth and rec_prev["account_id"] == "acc_3"

    # _record_to_credentials & resolve_codex_credentials & resolve_codex_access_token
    assert codex_flow._record_to_credentials({"access_token": "only"}) is None
    monkeypatch.setattr(codex_flow, "get_oauth_tokens", lambda _p: None)
    monkeypatch.setattr(codex_flow, "read_codex_cli_credentials", lambda: None)
    assert codex_flow.resolve_codex_credentials() is None
    assert codex_flow.resolve_codex_access_token() is None

    # Adopt from CLI, needs refresh -> refresh fails, token still valid vs expired
    adopted = {
        "access_token": "ad_tok",
        "refresh_token": "ad_rt",
        "account_id": "acc_1",
        "expires_at": codex_flow.time.time() + 60,
    }
    monkeypatch.setattr(codex_flow, "read_codex_cli_credentials", lambda: adopted)
    monkeypatch.setattr(codex_flow, "refresh_codex_token", lambda _r: None)
    creds_valid = codex_flow.resolve_codex_credentials(force_refresh=False)
    assert creds_valid is not None and creds_valid.access_token == "ad_tok"
    assert codex_flow.resolve_codex_access_token() == "ad_tok"

    # Expired without refresh_token -> fails closed
    expired_no_rt = {"access_token": "old", "account_id": "acc_1", "expires_at": 100.0}
    monkeypatch.setattr(codex_flow, "get_oauth_tokens", lambda _p: expired_no_rt)
    assert codex_flow.resolve_codex_credentials() is None

    # Fresh in store -> skips refresh
    monkeypatch.setattr(codex_flow, "get_oauth_tokens", lambda _p: fresh_rec)
    res_fresh = codex_flow.resolve_codex_credentials(force_refresh=False)
    # Wait: fresh_rec needs account_id for _record_to_credentials
    fresh_rec["account_id"] = "acc_1"
    fresh_rec["last_refresh"] = codex_flow.time.time()
    res_fresh = codex_flow.resolve_codex_credentials(force_refresh=False)
    assert res_fresh is not None and res_fresh.access_token == "fresh_tok"

    # Refresh succeeds
    refreshed_ok = {"access_token": "ref_ok", "account_id": "acc_1", "expires_at": codex_flow.time.time() + 3600}
    monkeypatch.setattr(
        codex_flow,
        "get_oauth_tokens",
        lambda _p: {"access_token": "old", "refresh_token": "rt", "account_id": "acc_1", "expires_at": 100.0},
    )
    monkeypatch.setattr(codex_flow, "refresh_codex_token", lambda _r: refreshed_ok)
    res_ok = codex_flow.resolve_codex_credentials()
    assert res_ok is not None and res_ok.access_token == "ref_ok"


@pytest.mark.asyncio
async def test_codex_device_flow_async_flows(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await codex_flow.async_refresh_codex_token("") is None

    @contextlib.asynccontextmanager
    async def _noop_lock(_name: str) -> Any:
        yield

    monkeypatch.setattr(codex_flow, "async_auth_refresh_lock", _noop_lock)
    fresh_rec = {
        "access_token": "fresh_tok",
        "refresh_token": "rt",
        "expires_at": codex_flow.time.time() + 3600,
        "last_refresh": codex_flow.time.time(),
    }
    monkeypatch.setattr(codex_flow, "get_oauth_tokens", lambda _p: fresh_rec)
    assert await codex_flow.async_refresh_codex_token("rt", force=False) == fresh_rec

    class _FakeResp:
        def __init__(self, status: int, body_text: str = "", json_data: Any = None) -> None:
            self.status = status
            self._body_text = body_text
            self._json_data = json_data

        async def text(self) -> str:
            return self._body_text

        async def json(self) -> Any:
            return self._json_data

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

    class _FakeSession:
        def __init__(self, resp_or_exc: Any) -> None:
            self._resp_or_exc = resp_or_exc

        def post(self, *_a: Any, **_kw: Any) -> _FakeResp:
            if isinstance(self._resp_or_exc, Exception):
                raise self._resp_or_exc
            return self._resp_or_exc

        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(codex_flow, "save_oauth_tokens", lambda *_a: True)

    # HTTP 400
    monkeypatch.setattr(codex_flow.aiohttp, "ClientSession", lambda **_kw: _FakeSession(_FakeResp(400, "bad req")))
    assert await codex_flow.async_refresh_codex_token("rt", force=True) is None

    # HTTP 200 missing access_token
    monkeypatch.setattr(codex_flow.aiohttp, "ClientSession", lambda **_kw: _FakeSession(_FakeResp(200, json_data={})))
    assert await codex_flow.async_refresh_codex_token("rt", force=True) is None

    # HTTP 200 valid
    monkeypatch.setattr(
        codex_flow.aiohttp,
        "ClientSession",
        lambda **_kw: _FakeSession(_FakeResp(200, json_data={"access_token": "async_at", "expires_in": 3600})),
    )
    refreshed = await codex_flow.async_refresh_codex_token({"refresh_token": "rt", "account_id": "acc_1"}, force=True)
    assert refreshed is not None and refreshed["access_token"] == "async_at"

    # Exception in session
    monkeypatch.setattr(
        codex_flow.aiohttp,
        "ClientSession",
        lambda **_kw: _FakeSession(RuntimeError("conn error")),
    )
    assert await codex_flow.async_refresh_codex_token("rt", force=True) is None

    # async_resolve_codex_credentials
    monkeypatch.setattr(codex_flow, "_load_or_adopt_codex_record", lambda: None)
    assert await codex_flow.async_resolve_codex_credentials() is None

    valid_rec = {
        "access_token": "ok_at",
        "refresh_token": "rt",
        "account_id": "acc_1",
        "expires_at": codex_flow.time.time() + 3600,
        "last_refresh": codex_flow.time.time(),
    }
    monkeypatch.setattr(codex_flow, "_load_or_adopt_codex_record", lambda: valid_rec)
    c1 = await codex_flow.async_resolve_codex_credentials()
    assert c1 is not None and c1.access_token == "ok_at"

    expired_rec = {"access_token": "old", "refresh_token": "rt", "account_id": "acc_1", "expires_at": 100.0}
    monkeypatch.setattr(codex_flow, "_load_or_adopt_codex_record", lambda: expired_rec)

    async def _async_ref_ok(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"access_token": "new_at", "account_id": "acc_1"}

    monkeypatch.setattr(codex_flow, "async_refresh_codex_token", _async_ref_ok)
    c2 = await codex_flow.async_resolve_codex_credentials()
    assert c2 is not None and c2.access_token == "new_at"

    async def _async_ref_none(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(codex_flow, "async_refresh_codex_token", _async_ref_none)
    assert await codex_flow.async_resolve_codex_credentials() is None

    # No refresh token, near expiry but not yet expired -> returns record
    near_rec = {"access_token": "near", "account_id": "acc_1", "expires_at": codex_flow.time.time() + 60}
    monkeypatch.setattr(codex_flow, "_load_or_adopt_codex_record", lambda: near_rec)
    c3 = await codex_flow.async_resolve_codex_credentials()
    assert c3 is not None and c3.access_token == "near"


# ---------------------------------------------------------------------------
# antigravity_bridge.py & antigravity_bridge_launcher.py
# ---------------------------------------------------------------------------


def test_antigravity_bridge_paths_env_and_pid_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.paths as paths_mod

    # _safe_path_home & get_antigravity_home
    monkeypatch.setattr(ag_bridge.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    monkeypatch.setattr(ag_bridge.Path, "home", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("no home"))))
    assert ag_bridge.get_antigravity_home() == tmp_path / "temp" / "antigravity-cli"

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(ag_bridge.Path, "home", classmethod(lambda cls: home))
    # Neither exists -> defaults to cli_home
    assert ag_bridge.get_antigravity_home() == home / ".gemini" / "antigravity-cli"
    # .antigravity exists
    (home / ".antigravity").mkdir()
    assert ag_bridge.get_antigravity_home() == home / ".antigravity"
    # .gemini/antigravity-cli exists
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    assert ag_bridge.get_antigravity_home() == home / ".gemini" / "antigravity-cli"

    # get_antigravity_run_dir (exception fallback + non-win32 chmod ok & OSError)
    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: (_ for _ in ()).throw(RuntimeError("no data")))
    monkeypatch.setattr(ag_bridge.sys, "platform", "linux")
    monkeypatch.setattr(ag_bridge.os, "chmod", lambda _p, _m: None)
    rdir = ag_bridge.get_antigravity_run_dir()
    assert rdir == tmp_path / "temp" / "monika_antigravity_run"
    monkeypatch.setattr(ag_bridge.os, "chmod", lambda _p, _m: (_ for _ in ()).throw(OSError("chmod")))
    assert ag_bridge.get_antigravity_run_dir() == rdir
    from monika.infrastructure.auth.antigravity_profiles import resolve_profile_paths

    default_paths = resolve_profile_paths("default", run_dir=rdir)
    assert ag_bridge.get_antigravity_sandbox_dir() == default_paths.sandbox_dir
    assert ag_bridge.get_antigravity_gemini_dir() == default_paths.profile_root

    # get_antigravity_bridge_token
    sbx = tmp_path / "sbx_tok"
    sbx.mkdir()
    assert ag_bridge.get_antigravity_bridge_token(sbx) is None
    tok_file = sbx / ".bridge_token"
    tok_file.write_text("  ", encoding="utf-8")
    assert ag_bridge.get_antigravity_bridge_token(sbx) is None
    tok_file.write_text("abc-tok\n", encoding="utf-8")
    assert ag_bridge.get_antigravity_bridge_token(sbx) == "abc-tok"
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("read fail")))
    assert ag_bridge.get_antigravity_bridge_token(sbx) is None
    monkeypatch.undo()

    # find_agy_binary win32 & linux candidates
    monkeypatch.delenv("ANTIGRAVITY_CLI_PATH", raising=False)
    monkeypatch.setattr(ag_bridge.shutil, "which", lambda _n: None)
    monkeypatch.setattr(ag_bridge.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(ag_bridge.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    win_bin = tmp_path / "lad" / "agy" / "bin" / "agy.exe"
    win_bin.parent.mkdir(parents=True)
    win_bin.write_text("bin", encoding="utf-8")
    assert ag_bridge.find_agy_binary() == win_bin

    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(ag_bridge.Path, "home", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("no home"))))
    assert ag_bridge.find_agy_binary() is None

    # Non-win32 candidate & which returning non-file & home=None
    monkeypatch.setattr(ag_bridge.sys, "platform", "linux")
    monkeypatch.setattr(ag_bridge.shutil, "which", lambda _n: str(tmp_path / "does_not_exist"))
    monkeypatch.setattr(ag_bridge.Path, "home", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("no home"))))
    assert ag_bridge.find_agy_binary() is None
    monkeypatch.setattr(ag_bridge.Path, "home", classmethod(lambda cls: home))
    lin_bin = home / ".local" / "bin" / "agy"
    lin_bin.parent.mkdir(parents=True)
    lin_bin.write_text("bin", encoding="utf-8")
    assert ag_bridge.find_agy_binary() == lin_bin

    # _role_uses_antigravity & is_antigravity_needed_in_settings branches
    assert ag_bridge._role_uses_antigravity({"provider": "agy"}) is True
    assert ag_bridge.is_antigravity_needed_in_settings({"llm": "bad"}) is False
    assert (
        ag_bridge.is_antigravity_needed_in_settings({"llm": {"providers": {"antigravity": "bad"}, "task_roles": "bad"}})
        is False
    )
    assert (
        ag_bridge.is_antigravity_needed_in_settings(
            {
                "llm": {
                    "task_roles": {
                        "bad_role": "not_dict",
                        "other": {"provider": {"p": "openai"}, "primary": "openai:gpt-5"},
                    }
                }
            }
        )
        is False
    )

    # _normalize_bridge_urls
    with pytest.raises(ValueError):
        ag_bridge._normalize_bridge_urls("ftp://localhost:8877")
    assert ag_bridge._normalize_bridge_urls("https://localhost")[3] == 443
    assert ag_bridge._normalize_bridge_urls("http://localhost")[3] == 80

    # check_antigravity_bridge_health branches
    bad_res = ag_bridge.check_antigravity_bridge_health("ftp://bad")
    assert bad_res["running"] is False

    monkeypatch.setattr(ag_bridge.urllib.request, "urlopen", lambda *_a, **_kw: _DummyResp("[1, 2]"))
    assert ag_bridge.check_antigravity_bridge_health("http://127.0.0.1:8877")["healthy"] is False

    monkeypatch.setattr(ag_bridge.urllib.request, "urlopen", lambda *_a, **_kw: _DummyResp(""))
    assert ag_bridge.check_antigravity_bridge_health("http://127.0.0.1:8877")["running"] is True

    http_err_json = urllib.error.HTTPError(
        "http://127.0.0.1:8877/v1/health",
        503,
        "Service Unavailable",
        {},
        io.BytesIO(b'{"authenticated": false, "message": "not ready"}'),
    )
    monkeypatch.setattr(ag_bridge.urllib.request, "urlopen", lambda *_a, **_kw: (_ for _ in ()).throw(http_err_json))
    h_err = ag_bridge.check_antigravity_bridge_health("http://127.0.0.1:8877")
    assert h_err["status_code"] == 503 and h_err["running"] is True

    http_err_bad = urllib.error.HTTPError("http://127.0.0.1:8877/v1/health", 500, "Err", {}, io.BytesIO(b"not-json"))
    monkeypatch.setattr(ag_bridge.urllib.request, "urlopen", lambda *_a, **_kw: (_ for _ in ()).throw(http_err_bad))
    assert ag_bridge.check_antigravity_bridge_health("http://127.0.0.1:8877")["status_code"] == 500

    http_err_list = urllib.error.HTTPError("http://127.0.0.1:8877/v1/health", 500, "Err", {}, io.BytesIO(b"[1, 2]"))
    monkeypatch.setattr(ag_bridge.urllib.request, "urlopen", lambda *_a, **_kw: (_ for _ in ()).throw(http_err_list))
    assert ag_bridge.check_antigravity_bridge_health("http://127.0.0.1:8877")["status_code"] == 500

    monkeypatch.setattr(
        ag_bridge.urllib.request,
        "urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("refused")),
    )
    assert ag_bridge.check_antigravity_bridge_health("http://127.0.0.1:8877")["running"] is False

    # terminate_pid_tree branches
    assert ag_bridge.terminate_pid_tree(None) is False
    assert ag_bridge.terminate_pid_tree(os.getpid()) is False

    monkeypatch.setattr(ag_bridge.sys, "platform", "win32")
    monkeypatch.setattr(ag_bridge.subprocess, "run", lambda *_a, **_kw: None)
    assert ag_bridge.terminate_pid_tree(12345) is True

    monkeypatch.setattr(ag_bridge.sys, "platform", "linux")
    monkeypatch.setattr(ag_bridge.os, "getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr(ag_bridge.os, "killpg", lambda _pg, _sig: None, raising=False)
    assert ag_bridge.terminate_pid_tree(12345, kill_process_group=True) is True

    monkeypatch.setattr(
        ag_bridge.os, "killpg", lambda _pg, _sig: (_ for _ in ()).throw(OSError("no pg")), raising=False
    )
    killed: list[int] = []
    monkeypatch.setattr(ag_bridge.os, "kill", lambda pid, _sig: killed.append(pid))
    assert ag_bridge.terminate_pid_tree(12345, kill_process_group=True) is True
    assert killed == [12345]

    monkeypatch.setattr(ag_bridge.os, "kill", lambda _pid, _sig: (_ for _ in ()).throw(OSError("no proc")))
    assert ag_bridge.terminate_pid_tree(12345) is False

    # _is_antigravity_bridge_pid & _kill_tracked_bridge_pid
    assert ag_bridge._is_antigravity_bridge_pid(0) is False
    assert ag_bridge._is_antigravity_bridge_pid(os.getpid()) is False
    import psutil

    monkeypatch.setattr(psutil, "Process", lambda _p: (_ for _ in ()).throw(RuntimeError("no proc")))
    assert ag_bridge._is_antigravity_bridge_pid(12345) is False

    sbx2 = tmp_path / "sbx2"
    sbx2.mkdir()
    assert ag_bridge._kill_tracked_bridge_pid(sbx2) is False
    (sbx2 / ".bridge.pid").write_text("not_an_int", encoding="utf-8")
    assert ag_bridge._kill_tracked_bridge_pid(sbx2) is False
    (sbx2 / ".bridge.pid").write_text("98765", encoding="utf-8")
    monkeypatch.setattr(ag_bridge, "_is_antigravity_bridge_pid", lambda _p: False)
    assert ag_bridge._kill_tracked_bridge_pid(sbx2) is False

    # safe_unlink_private_file: PermissionError self-heal ok, retry OSError, and direct OSError
    import monika.infrastructure.auth.antigravity_profiles as ag_profiles

    heal_file = tmp_path / "heal.pid"
    heal_file.write_text("1", encoding="utf-8")
    orig_unlink = Path.unlink
    unlink_state = {"calls": 0}
    hardened: list[Path] = []
    monkeypatch.setattr(ag_profiles, "harden_private_path", lambda p, **_kw: hardened.append(p))

    def _perm_then_ok(self_p: Path, *args: Any, **kwargs: Any) -> None:
        unlink_state["calls"] += 1
        if unlink_state["calls"] == 1:
            raise PermissionError("legacy (R,W) ACL")
        orig_unlink(self_p, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _perm_then_ok)
    ag_bridge.safe_unlink_private_file(heal_file)
    assert hardened == [heal_file] and not heal_file.exists()

    stuck_file = tmp_path / "stuck.pid"
    stuck_file.write_text("2", encoding="utf-8")
    monkeypatch.setattr(Path, "unlink", lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("locked")))
    ag_bridge.safe_unlink_private_file(stuck_file)

    monkeypatch.setattr(Path, "unlink", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("io err")))
    ag_bridge.safe_unlink_private_file(stuck_file)
    monkeypatch.setattr(Path, "unlink", orig_unlink)

    # _build_agy_clean_env & _build_bridge_process_env with empty extra key & agy_path=None
    monkeypatch.setenv("EMPTY_EXTRA", "")
    monkeypatch.setenv("NONEMPTY_EXTRA", "val1")
    clean = ag_bridge._build_agy_clean_env(extra_keys=("EMPTY_EXTRA", "NONEMPTY_EXTRA"))
    assert "EMPTY_EXTRA" not in clean and clean["NONEMPTY_EXTRA"] == "val1"
    benv = ag_bridge._build_bridge_process_env(8877, None)
    assert "ANTIGRAVITY_CLI_PATH" not in benv


def test_launcher_cleanup_probe_and_ensure_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # cleanup_ephemeral_session_artifacts branches
    gem = tmp_path / "gem"
    cli = gem / "antigravity-cli"
    conv = cli / "conversations"
    brain = cli / "brain"
    conv.mkdir(parents=True)
    brain.mkdir(parents=True)

    # Traversal session_id ignored
    launcher.cleanup_ephemeral_session_artifacts(gem, "../bad")
    launcher.cleanup_ephemeral_session_artifacts(gem, "")

    # Valid session_id with unlink OSError
    (conv / "s1.db").write_text("x", encoding="utf-8")
    (brain / "s1").mkdir()
    orig_unlink = Path.unlink

    def _fail_unlink(self: Path, missing_ok: bool = False) -> None:
        if "fail_sid" in self.name or "fail_file" in self.name:
            raise OSError("locked")
        return orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _fail_unlink)
    launcher.cleanup_ephemeral_session_artifacts(gem, "fail_sid")

    # session_id=None pruning dirs, files, subdirs, non-files, OSErrors
    (conv / "a.db").write_text("1", encoding="utf-8")
    (conv / "fail_file.db").write_text("2", encoding="utf-8")
    (conv / "subdir.db").mkdir()
    (brain / "d1").mkdir()
    (brain / "f1").write_text("3", encoding="utf-8")
    (brain / "fail_file_brain").write_text("4", encoding="utf-8")
    launcher.cleanup_ephemeral_session_artifacts(gem, None)
    assert not (conv / "a.db").exists()
    assert not (brain / "d1").exists()
    assert not (brain / "f1").exists()
    monkeypatch.setattr(Path, "unlink", orig_unlink)

    # ensure_isolated_sandbox_dir non-win32 chmod ok & OSError
    sbx = tmp_path / "sbx"
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setattr(launcher.os, "chmod", lambda _p, _m: None)
    assert launcher.ensure_isolated_sandbox_dir(sbx) == sbx
    monkeypatch.setattr(launcher.os, "chmod", lambda _p, _m: (_ for _ in ()).throw(OSError("chmod")))
    assert launcher.ensure_isolated_sandbox_dir(sbx) == sbx

    # _wait_rpc_response branches
    q: queue.Queue[dict[str, Any] | None] = queue.Queue()
    q.put({"id": 99})
    q.put({"id": 1, "ok": True})
    assert launcher._wait_rpc_response(q, 1, ag_bridge.time.monotonic() + 5.0)["ok"] is True

    q.put(None)
    with pytest.raises(EOFError):
        launcher._wait_rpc_response(q, 1, ag_bridge.time.monotonic() + 5.0)

    with pytest.raises(TimeoutError):
        launcher._wait_rpc_response(q, 1, ag_bridge.time.monotonic() - 1.0)

    # probe_agy_cli_auth_status branches
    monkeypatch.setattr(ag_bridge, "find_agy_binary", lambda: None)
    assert launcher.probe_agy_cli_auth_status()["installed"] is False

    fake_agy = tmp_path / "agy"
    fake_agy.write_text("x", encoding="utf-8")
    monkeypatch.setattr(ag_bridge, "find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr(ag_bridge, "get_antigravity_gemini_dir", lambda: gem)
    monkeypatch.setattr(ag_bridge, "get_antigravity_sandbox_dir", lambda: sbx)
    monkeypatch.setattr(ag_bridge, "_terminate_pid_tree", lambda _pid: True)

    # stdin/stdout None
    class _NonePipeProc:
        pid = 111
        stdin = None
        stdout = None

        def poll(self) -> int | None:
            return None

    monkeypatch.setattr(ag_bridge.subprocess, "Popen", lambda *_a, **_kw: _NonePipeProc())
    res_none_pipe = launcher.probe_agy_cli_auth_status()
    assert res_none_pipe["installed"] is True and res_none_pipe["authenticated"] is False

    # session/new error + non-JSON/blank/non-dict stdout + non-win32
    def _make_fake_proc(on_new: Any, *, close_raises: bool = False, still_alive: bool = False) -> Any:
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()

        class _P:
            pid = 222

            def __init__(self) -> None:
                self.stdin = os.fdopen(in_w, "w", encoding="utf-8", buffering=1)
                self.stdout = os.fdopen(out_r, "r", encoding="utf-8", buffering=1)
                self._ci = os.fdopen(in_r, "r", encoding="utf-8", buffering=1)
                self._co = os.fdopen(out_w, "w", encoding="utf-8", buffering=1)
                self._rc: int | None = None if still_alive else 0
                threading.Thread(target=self._run, daemon=True).start()

            def _run(self) -> None:
                while True:
                    line = self._ci.readline()
                    if not line:
                        break
                    req = json.loads(line)
                    m = req.get("method")
                    rid = req.get("id")
                    if m == "initialize":
                        self._co.write(
                            "\nnot-json\n[1,2]\n" + json.dumps({"jsonrpc": "2.0", "id": rid, "result": {}}) + "\n"
                        )
                        self._co.flush()
                    elif m == "session/new":
                        on_new(self._co, rid)
                    elif m == "session/close":
                        self._co.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {}}) + "\n")
                        self._co.flush()
                with contextlib.suppress(OSError):
                    self._co.close()
                with contextlib.suppress(OSError):
                    self._ci.close()

            def poll(self) -> int | None:
                return self._rc

        proc = _P()
        if close_raises:
            orig_close = proc.stdin.close
            orig_write = proc.stdin.write

            def _write_err(s: str) -> int:
                if "session/close" in s:
                    raise OSError("broken pipe")
                return orig_write(s)

            def _close_err() -> None:
                orig_close()
                raise OSError("close fail")

            proc.stdin.write = _write_err  # type: ignore[method-assign]
            proc.stdin.close = _close_err  # type: ignore[method-assign]
        return proc

    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setattr(
        ag_bridge.subprocess,
        "Popen",
        lambda *_a, **_kw: _make_fake_proc(
            lambda co, rid: (
                co.write(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"message": "auth required"}}) + "\n"),
                co.flush(),
            )
        ),
    )
    err_res = launcher.probe_agy_cli_auth_status()
    assert err_res["authenticated"] is False and "auth required" in err_res["message"]

    # Empty sessionId branch
    monkeypatch.setattr(
        ag_bridge.subprocess,
        "Popen",
        lambda *_a, **_kw: _make_fake_proc(
            lambda co, rid: (
                co.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": ""}}) + "\n"),
                co.flush(),
            ),
        ),
    )
    empty_sid_res = launcher.probe_agy_cli_auth_status()
    assert empty_sid_res["authenticated"] is False and empty_sid_res["message"] == "Empty ACP sessionId"

    # Valid sessionId + close OSError + still alive terminate + unlink OSError
    monkeypatch.setattr(
        ag_bridge.subprocess,
        "Popen",
        lambda *_a, **_kw: _make_fake_proc(
            lambda co, rid: (
                co.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "fail_sid"}}) + "\n"),
                co.flush(),
            ),
            close_raises=True,
            still_alive=True,
        ),
    )
    monkeypatch.setattr(Path, "unlink", _fail_unlink)
    (conv / "fail_sid.db").write_text("x", encoding="utf-8")
    ok_res = launcher.probe_agy_cli_auth_status()
    assert ok_res["authenticated"] is True
    monkeypatch.setattr(Path, "unlink", orig_unlink)

    # Exception during Popen
    monkeypatch.setattr(ag_bridge.subprocess, "Popen", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("spawn fail")))
    exc_res = launcher.probe_agy_cli_auth_status()
    assert exc_res["authenticated"] is False and "spawn fail" in exc_res["message"]

    # ensure_antigravity_bridge_running branches
    assert launcher.ensure_antigravity_bridge_running("ftp://bad") is False

    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: {"healthy": True})
    assert launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8877") is True

    monkeypatch.setattr(
        ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: {"healthy": False, "message": "down"}
    )
    assert launcher.ensure_antigravity_bridge_running("http://example.com:8877") is False

    monkeypatch.setattr(ag_bridge, "find_agy_binary", lambda: None)
    assert launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8877") is False

    monkeypatch.setattr(ag_bridge, "find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr(ag_bridge, "cross_process_auth_lock", lambda _n: contextlib.nullcontext())
    monkeypatch.setattr(ag_bridge, "get_antigravity_sandbox_dir", lambda: sbx)
    monkeypatch.setattr(ag_bridge, "get_antigravity_run_dir", lambda: tmp_path / "run")
    (tmp_path / "run").mkdir(exist_ok=True)
    monkeypatch.setattr(ag_bridge.time, "sleep", lambda _s: None)

    # Recheck healthy
    seq_h = iter([{"healthy": False}, {"healthy": True}])
    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: next(seq_h))
    assert launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8877") is True

    # Running same version unauthenticated
    seq_unauth = iter(
        [
            {"healthy": False},
            {"healthy": False, "running": True, "version": ag_bridge.BRIDGE_PROTOCOL_VERSION, "authenticated": False},
        ]
    )
    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: next(seq_unauth))
    assert launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8877") is False

    # Stale running with no tracked pid
    seq_stale = iter([{"healthy": False}, {"healthy": False, "running": True, "version": "1.0.0"}])
    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: next(seq_stale))
    monkeypatch.setattr(ag_bridge, "_kill_tracked_bridge_pid", lambda _d: False)
    assert launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8877") is False

    # Popen OSError
    monkeypatch.setattr(
        ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: {"healthy": False, "running": False}
    )
    monkeypatch.setattr(ag_bridge.subprocess, "Popen", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("no exec")))
    assert launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8877") is False

    # Spawn succeeds -> probe returns running & unauthenticated
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    monkeypatch.setattr(ag_bridge.subprocess, "Popen", lambda *_a, **_kw: None)
    seq_probe_unauth = iter(
        [
            {"healthy": False, "running": False},
            {"healthy": False, "running": False},
            {
                "healthy": False,
                "running": True,
                "version": ag_bridge.BRIDGE_PROTOCOL_VERSION,
                "authenticated": False,
                "tier": "free",
            },
        ]
    )
    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: next(seq_probe_unauth))
    assert launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8877", wait_seconds=5.0) is False

    # Spawn succeeds -> timeout
    monkeypatch.setattr(
        ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: {"healthy": False, "running": False}
    )
    ens_calls = {"n": 0}

    def _mono_ens() -> float:
        ens_calls["n"] += 1
        return 0.0 if ens_calls["n"] <= 2 else 100.0

    monkeypatch.setattr(ag_bridge.time, "monotonic", _mono_ens)
    assert launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8877", wait_seconds=1.0) is False


# ---------------------------------------------------------------------------
# acp_protocol.py
# ---------------------------------------------------------------------------


def test_acp_protocol_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # _extract_model_family
    assert acp_proto._extract_model_family("gemini-4-argon-high") == "gemini-4-argon"
    assert acp_proto._extract_model_family("custom-model") == "custom-model"

    # resolve_model_with_effort
    assert acp_proto.resolve_model_with_effort("", {"thinking": {"effort": "max"}}) == ("gemini-3.8-flash-high", "high")
    assert acp_proto.resolve_model_with_effort("gemini-3.8-flash", {"effort": "bogus"}) == (
        "gemini-3.8-flash-medium",
        "medium",
    )
    assert acp_proto.resolve_model_with_effort("gemini-3.8-flash-high", {"effort": "bogus"}) == (
        "gemini-3.8-flash-high",
        "high",
    )

    # write_bridge_token & _write_pid_file on win32 and linux with chmod ok & OSError
    monkeypatch.setattr(acp_proto.sys, "platform", "win32")
    assert len(acp_proto.write_bridge_token(tmp_path)) > 10
    assert acp_proto._write_pid_file(tmp_path).exists()
    monkeypatch.setattr(acp_proto.sys, "platform", "linux")
    monkeypatch.setattr(acp_proto.os, "chmod", lambda _p, _m: None)
    assert len(acp_proto.write_bridge_token(tmp_path)) > 10
    assert acp_proto._write_pid_file(tmp_path).exists()
    monkeypatch.setattr(acp_proto.os, "chmod", lambda _p, _m: (_ for _ in ()).throw(OSError("chmod")))
    assert len(acp_proto.write_bridge_token(tmp_path)) > 10
    assert acp_proto._write_pid_file(tmp_path).exists()

    # _kill_process_tree
    monkeypatch.setattr(acp_proto, "terminate_pid_tree", lambda pid, kill_process_group=False: True)
    acp_proto._kill_process_tree(123)

    # _parse_reset_seconds & _is_quota_banner_text
    assert acp_proto._parse_reset_seconds("no match", default_sec=42) == 42
    assert acp_proto._is_quota_banner_text("", None) == (False, 0)
    assert acp_proto._is_quota_banner_text("Upgrade your subscription resets in 1m", {"outputTokens": 0}) == (True, 60)
    assert acp_proto._is_quota_banner_text("Upgrade your subscription resets in 1m", {"outputTokens": 5}) == (False, 0)

    # _convert_messages_to_acp_prompt
    blocks = acp_proto._convert_messages_to_acp_prompt(
        messages=[
            "not-a-dict",  # type: ignore[list-item]
            {"role": "system", "content": "sys"},
            {"role": "user", "content": None},
            {"role": "developer", "content": ""},
            {
                "role": "user",
                "content": [
                    "not-dict-part",
                    {"type": "unknown", "text": "skip"},
                    {"type": "text", "text": "hello"},
                    {"type": "text", "text": ""},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                    {"type": "image_url", "image_url": "https://evil.test/a.png"},
                ],
            },
            {
                "role": "assistant",
                "content": "thinking",
                "tool_calls": ["bad-tc", {"function": {"name": "fn1", "arguments": "{}"}}],
            },
            {"role": "tool", "name": "fn1", "content": "res"},
        ],
        tools=None,
        response_format={"type": "json_object"},
    )
    assert any(b.get("type") == "image" for b in blocks)
    assert "<output_format>" in blocks[0]["text"]
    assert '<tool_result name="fn1">' in blocks[0]["text"]

    # _extract_tool_calls
    assert acp_proto._extract_tool_calls("") == ([], "")
    tc, txt = acp_proto._extract_tool_calls('```\n   \n```\n```json\n{bad\n```\n```json\n{"foo": 1}\n```\nhello')
    assert tc == [] and "hello" in txt
    tc2, txt2 = acp_proto._extract_tool_calls(
        'before\n```tool_call\n[{"name": "t1", "arguments": {"x": 1}}]\n```\nafter'
    )
    assert len(tc2) == 1 and "before" in txt2 and "after" in txt2

    # _normalize_usage
    assert acp_proto._normalize_usage(None)["total_tokens"] == 0
    assert acp_proto._normalize_usage({"inputTokens": 3, "outputTokens": 4})["total_tokens"] == 7

    # _select_deny_option with non-dict entry
    assert acp_proto._select_deny_option(["bad"]) == {"outcome": {"outcome": "cancelled"}}  # type: ignore[list-item]


def test_antigravity_bridge_v3_and_launcher_remaining_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _orig_monotonic = ag_bridge.time.monotonic
    from types import SimpleNamespace
    from unittest.mock import patch
    from monika.core.config.antigravity_spec import AntigravityProfileConfig

    # get_antigravity_bridge_token fallback to run_dir
    run_dir = tmp_path / "run_tok"
    run_dir.mkdir()
    (run_dir / ".bridge_token").write_text("run-dir-tok\n", encoding="utf-8")
    monkeypatch.setattr(ag_bridge, "get_antigravity_run_dir", lambda: run_dir)
    assert ag_bridge.get_antigravity_bridge_token() == "run-dir-tok"
    assert ag_bridge.get_antigravity_bridge_token(tmp_path / "empty_sbx") == "run-dir-tok"
    # Same path deduplication in candidates
    assert ag_bridge.get_antigravity_bridge_token(run_dir) == "run-dir-tok"

    # _role_uses_antigravity with non-string items
    assert ag_bridge._role_uses_antigravity({"fallbacks": [123, "", "openai:gpt-5"]}) is False

    # _wait_pid_exit POSIX early return & timeout SIGKILL fallback
    orig_platform = ag_bridge.sys.platform
    monkeypatch.setattr(ag_bridge.sys, "platform", "linux")
    monkeypatch.setattr(ag_bridge.time, "sleep", lambda _s: None)
    kill_calls: list[tuple[int, int]] = []

    def _kill_gone(pid: int, sig: int) -> None:
        kill_calls.append((pid, sig))
        if len(kill_calls) >= 2:
            raise OSError("gone")

    monkeypatch.setattr(ag_bridge.os, "kill", _kill_gone)
    ag_bridge._wait_pid_exit(999, timeout_sec=1.0)
    assert len(kill_calls) == 2

    # Deadline expired -> killpg OSError -> kill SIGKILL OSError
    ticks = iter([0.0, 0.1, 5.0])
    monkeypatch.setattr(ag_bridge.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(ag_bridge.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(
        ag_bridge.os, "kill", lambda pid, sig: (_ for _ in ()).throw(OSError("no")) if sig == 9 else None
    )
    monkeypatch.setattr(ag_bridge.os, "getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr(
        ag_bridge.os, "killpg", lambda pgid, sig: (_ for _ in ()).throw(OSError("no pg")), raising=False
    )
    ag_bridge._wait_pid_exit(999, timeout_sec=1.0)
    monkeypatch.setattr(ag_bridge.sys, "platform", orig_platform)

    # _kill_tracked_bridge_pid missing file, duplicate candidate, and killed=False
    assert ag_bridge._kill_tracked_bridge_pid(run_dir) is False
    (run_dir / ".bridge.pid").write_text("4321", encoding="utf-8")
    monkeypatch.setattr(ag_bridge, "_is_antigravity_bridge_pid", lambda _pid: True)
    monkeypatch.setattr(ag_bridge, "_terminate_pid_tree", lambda _pid: False)
    assert ag_bridge._kill_tracked_bridge_pid(run_dir) is False

    # _build_bridge_process_env forwards MONIKA_VAULT_KEY
    monkeypatch.setenv("MONIKA_VAULT_KEY", "vault-secret-for-test")
    benv = ag_bridge._build_bridge_process_env(8877, None)
    assert benv["MONIKA_VAULT_KEY"] == "vault-secret-for-test"

    # ensure_isolated_gemini_dir(prune_existing=False)
    g2 = tmp_path / "gem_noprune"
    assert launcher.ensure_isolated_gemini_dir(g2, prune_existing=False) == g2

    # probe_agy_cli_auth_status: v2->v1 fallback + gemini-api-key authenticate ok & error
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("x", encoding="utf-8")
    monkeypatch.setattr(ag_bridge, "find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr(ag_bridge, "_terminate_pid_tree", lambda _pid: True)
    monkeypatch.setattr(ag_bridge.time, "monotonic", _orig_monotonic)
    monkeypatch.setattr("monika.infrastructure.auth.antigravity_profiles.harden_private_path", lambda *a, **kw: None)

    def _run_probe_case(auth_err: bool, both_init_fail: bool = False) -> dict[str, Any]:
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()

        class _P:
            pid = 555

            def __init__(self) -> None:
                self.stdin = os.fdopen(in_w, "w", encoding="utf-8", buffering=1)
                self.stdout = os.fdopen(out_r, "r", encoding="utf-8", buffering=1)
                self._ci = os.fdopen(in_r, "r", encoding="utf-8", buffering=1)
                self._co = os.fdopen(out_w, "w", encoding="utf-8", buffering=1)
                threading.Thread(target=self._loop, daemon=True).start()

            def poll(self) -> int | None:
                return 0

            def _loop(self) -> None:
                while True:
                    line = self._ci.readline()
                    if not line:
                        break
                    req = json.loads(line)
                    m, rid = req.get("method"), req.get("id")
                    if m == "initialize" and (both_init_fail or req["params"]["protocolVersion"] == 2):
                        resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "v2 unsupported"}}
                    elif m == "initialize":
                        resp = {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1}}
                    elif m == "authenticate":
                        resp = (
                            {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "invalid api key"}}
                            if auth_err
                            else {"jsonrpc": "2.0", "id": rid, "result": {}}
                        )
                    elif m == "session/new":
                        resp = {
                            "jsonrpc": "2.0",
                            "id": rid,
                            "result": {"sessionId": "s1", "_meta": {"antigravity": {"tier": {"name": "API"}}}},
                        }
                    else:
                        resp = {"jsonrpc": "2.0", "id": rid, "result": {}}
                    self._co.write(json.dumps(resp) + "\n")
                    self._co.flush()
                self._ci.close()
                self._co.close()

        monkeypatch.setenv("ANTIGRAVITY_GEMINI_API_KEY", "AIzaProbeTestKey123")
        spec_api = AntigravityProfileConfig(auth_method="gemini-api-key", api_key_env="ANTIGRAVITY_GEMINI_API_KEY")
        monkeypatch.setattr(ag_bridge.subprocess, "Popen", lambda *_a, **_kw: _P())
        return launcher.probe_agy_cli_auth_status(timeout=5.0, profile=spec_api, profile_id="api_p")

    r_auth_err = _run_probe_case(auth_err=True)
    assert r_auth_err["authenticated"] is False and "invalid api key" in r_auth_err["message"]
    r_both_fail = _run_probe_case(auth_err=False, both_init_fail=True)
    assert r_both_fail["authenticated"] is True
    r_auth_ok = _run_probe_case(auth_err=False)
    assert r_auth_ok["authenticated"] is True and r_auth_ok["tier"] == "API"

    # ensure_antigravity_bridge_running swallows retire_stale_runtime_temp_dirs exception
    with (
        patch(
            "monika.infrastructure.auth.antigravity_profiles.retire_stale_runtime_temp_dirs", side_effect=OSError("tmp")
        ),
        patch.object(
            ag_bridge,
            "check_antigravity_bridge_health",
            side_effect=[{"running": False}, {"running": False}, {"running": True, "healthy": True}],
        ),
        patch.object(ag_bridge.subprocess, "Popen", return_value=SimpleNamespace(pid=777, poll=lambda: None)),
        patch.object(ag_bridge.time, "sleep", lambda _s: None),
    ):
        assert launcher.ensure_antigravity_bridge_running() is True
