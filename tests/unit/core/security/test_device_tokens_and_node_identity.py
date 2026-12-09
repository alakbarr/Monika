"""Unit tests for device tokens, OTP hashing, NodeIdentity, comment tags, IP limiter, and http_auth async."""

from __future__ import annotations

from pathlib import Path
import socket
import pytest

from monika.core.security import device_tokens as dt_mod
from monika.core.security import http_auth as http_auth_mod


def test_device_token_and_otp_cryptography() -> None:
    tok = dt_mod.generate_device_token()
    assert tok.startswith(dt_mod.DEVICE_TOKEN_PREFIX)
    assert dt_mod.is_device_token(tok) is True
    assert dt_mod.is_device_token("mkd_a") is False
    assert dt_mod.is_device_token(None) is False

    salt = dt_mod.generate_salt()
    assert len(salt) == 32
    digest = dt_mod.hash_device_token(tok, salt)
    assert dt_mod.verify_device_token_hash(tok, salt, digest) is True
    assert dt_mod.verify_device_token_hash("mkd_wrong_token_value", salt, digest) is False
    assert dt_mod.verify_device_token_hash("not_a_device_token", salt, digest) is False
    assert dt_mod.verify_device_token_hash("", "", digest) is False

    otp = dt_mod.generate_pairing_otp()
    assert len(otp) == 9 and otp[4] == "-"
    norm = dt_mod.normalize_otp(f" {otp.lower()} ")
    assert len(norm) == 8 and all(ch in dt_mod.OTP_ALPHABET for ch in norm)

    otp_salt = dt_mod.generate_salt()
    otp_digest = dt_mod.hash_otp(otp, otp_salt)
    assert dt_mod.verify_otp_hash(otp.lower().replace("-", " "), otp_salt, otp_digest) is True
    assert dt_mod.verify_otp_hash("SHORT", otp_salt, otp_digest) is False
    assert dt_mod.verify_otp_hash("22223333", otp_salt, otp_digest) is False


def test_node_identity_persistence_and_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome"))
    monkeypatch.delenv("MONIKA_DEPLOYMENT_MODE", raising=False)

    created = dt_mod.get_or_create_node_identity()
    assert created.node_id.startswith("nd_") and len(created.node_id) == 15
    assert created.node_tag == created.node_id[3:7]
    assert created.deployment_mode == "local"

    # Second read reloads identical identity cleanly
    reloaded = dt_mod.get_or_create_node_identity()
    assert reloaded == created

    # Override label/mode persists atomically
    updated = dt_mod.get_or_create_node_identity(label="VPS Singapore", deployment_mode="vps")
    assert updated.node_id == created.node_id
    assert updated.label == "VPS Singapore"
    assert updated.deployment_mode == "vps"

    # Marker file fallback & OSError path + MONIKA_DEPLOYMENT_MODE override
    marker = tmp_path / "mhome" / ".monika_mode"
    marker.write_text("remote_only", encoding="utf-8")
    assert dt_mod._resolve_default_deployment_mode(explicit_mode="unknown_mode") == "remote_only"
    marker.write_text("bogus_mode", encoding="utf-8")
    assert dt_mod._resolve_default_deployment_mode() == "local"

    orig_read_text = Path.read_text

    def _err_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self.name == ".monika_mode":
            raise OSError("locked")
        return orig_read_text(self, str(kwargs.get("encoding") or "utf-8"))

    monkeypatch.setattr(Path, "read_text", _err_read_text)
    assert dt_mod._resolve_default_deployment_mode() == "local"
    monkeypatch.undo()

    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome"))
    monkeypatch.setenv("MONIKA_DEPLOYMENT_MODE", "vps")
    assert dt_mod._resolve_default_deployment_mode() == "vps"

    # Corrupt file or non-dict JSON triggers fresh identity creation; empty hostname fallback works
    bad_path = tmp_path / "bad_node.json"
    bad_path.write_text("not-json", encoding="utf-8")
    monkeypatch.setattr(socket, "gethostname", lambda: "")
    fresh = dt_mod.get_or_create_node_identity(identity_path=bad_path)
    assert fresh.label == "VPS Node"

    list_path = tmp_path / "list_node.json"
    list_path.write_text("[]", encoding="utf-8")
    fresh2 = dt_mod.get_or_create_node_identity(identity_path=list_path)
    assert fresh2.node_id.startswith("nd_")

    invalid_id_path = tmp_path / "bad_id.json"
    invalid_id_path.write_text('{"node_id": "invalid"}', encoding="utf-8")
    fresh3 = dt_mod.get_or_create_node_identity(identity_path=invalid_id_path)
    assert fresh3.node_id.startswith("nd_")


def test_order_comment_node_tagging_and_ip_rate_limiter() -> None:
    tagged = dt_mod.format_node_order_comment("A1B2", "TRIG#42_LONG_ANALYSIS_COMMENT_TEXT")
    assert tagged.startswith("N:a1b2|")
    assert len(tagged) <= 31
    assert dt_mod.parse_node_tag_from_comment(tagged) == "a1b2"

    # Avoid double-prefixing on retry and fallback invalid tag to 0000
    re_tagged = dt_mod.format_node_order_comment("ZZZZ", tagged)
    assert re_tagged.startswith("N:0000|")
    assert "N:a1b2|" not in re_tagged

    # Preserves m:<nonce> byte-0 marker while still parseable by parse_node_tag_from_comment
    nonce_tagged = dt_mod.format_node_order_comment("cafe", "m:deadbeef AI#99")
    assert nonce_tagged.startswith("m:deadbeef N:cafe|")
    assert len(nonce_tagged) <= 31
    assert dt_mod.parse_node_tag_from_comment(nonce_tagged) == "cafe"
    assert dt_mod.parse_node_tag_from_comment("") is None
    assert dt_mod.parse_node_tag_from_comment("manual trade FX:1234|") is None

    # Rate limiter with monotonic clock
    now = [100.0]
    limiter = dt_mod.PairingIpRateLimiter(
        max_attempts=3, lockout_seconds=300.0, max_tracked_ips=16, clock=lambda: now[0]
    )
    assert limiter.is_locked_out("10.0.0.5") == (False, 0.0)
    assert limiter.record_failure("10.0.0.5") == (False, 2)
    assert limiter.record_failure("10.0.0.5") == (False, 1)
    assert limiter.record_failure("10.0.0.5") == (True, 0)
    assert limiter.record_failure("10.0.0.5") == (True, 0)
    locked, rem = limiter.is_locked_out("10.0.0.5")
    assert locked is True and rem == 300.0

    # Advance past expiry unlocks cleanly
    now[0] = 450.0
    assert limiter.is_locked_out("10.0.0.5") == (False, 0.0)
    assert limiter.record_failure("10.0.0.5") == (False, 2)

    # Relock and reset via record_success / clear / eviction
    for idx in range(20):
        limiter.record_failure(f"10.0.1.{idx}")
    assert limiter.record_failure("10.0.1.99") == (False, 2)
    limiter.record_success("10.0.1.99")
    assert limiter.record_failure("10.0.1.99") == (False, 2)
    now[0] = 500.0
    limiter.record_failure("10.0.2.1")
    limiter.record_failure("10.0.2.1")
    limiter.record_failure("10.0.2.1")
    now[0] = 900.0
    assert limiter.record_failure("10.0.2.1") == (False, 2)
    limiter.clear()
    assert dt_mod.get_pairing_ip_limiter() is not None


@pytest.mark.asyncio
async def test_http_auth_async_and_native_trusted_origins() -> None:
    assert http_auth_mod.is_trusted_native_origin("tauri://localhost") is True
    assert http_auth_mod.is_trusted_native_origin("https://appassets.androidplatform.net") is True
    assert http_auth_mod.is_trusted_native_origin("https://evil.example") is False

    # Empty / API key / sync device / local session
    assert (
        await http_auth_mod.verify_owner_credential_async("", is_localhost=True, configured_api_key=None)
    ).authenticated is False
    api_ok = await http_auth_mod.verify_owner_credential_async(
        "adm_key", is_localhost=False, configured_api_key="adm_key"
    )
    assert api_ok.authenticated is True and api_ok.auth_mode == "api_key"

    async def _dev_ok(tok: str) -> str | None:
        return "dev_1" if tok == "mkd_valid_device" else None

    dev_res = await http_auth_mod.verify_owner_credential_async(
        "mkd_valid_device",
        is_localhost=False,
        configured_api_key=None,
        async_device_verifier=_dev_ok,
    )
    assert dev_res.authenticated is True and dev_res.auth_mode == "device_token" and dev_res.device_id == "dev_1"

    dev_bad = await http_auth_mod.verify_owner_credential_async(
        "mkd_invalid_device",
        is_localhost=False,
        configured_api_key=None,
        async_device_verifier=_dev_ok,
    )
    assert dev_bad.authenticated is False

    local_ok = await http_auth_mod.verify_owner_credential_async(
        "local_tok",
        is_localhost=True,
        configured_api_key=None,
        local_token_verifier=lambda tok: tok == "local_tok",
    )
    assert local_ok.authenticated is True and local_ok.auth_mode == "local_session"

    sync_dev = http_auth_mod.verify_owner_credential(
        "mkd_sync_tok",
        is_localhost=False,
        configured_api_key=None,
        device_verifier=lambda _tok: "dev_sync",
    )
    assert sync_dev.authenticated is True and sync_dev.device_id == "dev_sync"
