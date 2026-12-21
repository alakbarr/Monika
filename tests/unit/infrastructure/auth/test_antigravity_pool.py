# ==============================================================================
# File: tests/auth/test_antigravity_pool.py
# ==============================================================================

"""
Safety and regression verification confirming OAuth spoofing & account pooling are
permanently removed and replaced by serialized per-model rate shedding & auth halting.
"""

from __future__ import annotations

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from unittest.mock import patch
import urllib.error
import urllib.request

import pytest

import monika.infrastructure.auth as auth_pkg
import monika.infrastructure.auth.acp_server as bridge_srv
import monika.infrastructure.auth.antigravity_bridge as ag_bridge
from monika.infrastructure.auth.oauth_store import list_authenticated_providers, save_oauth_tokens
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error


def test_spoofed_oauth_and_pooling_symbols_permanently_removed():
    removed_symbols = (
        "ANTIGRAVITY_CLIENT_ID",
        "ANTIGRAVITY_CLIENT_SECRET",
        "ANTIGRAVITY_OAUTH_SCOPES",
        "generate_antigravity_pkce",
        "get_antigravity_authorization_url",
        "exchange_antigravity_code",
        "refresh_antigravity_token",
        "mark_antigravity_account_cooldown",
        "get_antigravity_pool_summary",
        "resolve_antigravity_access_token",
        "OAuthCallbackHandler",
    )
    for sym in removed_symbols:
        assert not hasattr(auth_pkg, sym), f"{sym} must be removed from infrastructure.auth"
        assert not hasattr(ag_bridge, sym), f"{sym} must be removed from antigravity_bridge"


def test_list_authenticated_providers_excludes_legacy_antigravity_vault(tmp_path):
    mem_store: dict[str, str] = {}

    with (
        patch(
            "monika.infrastructure.auth.oauth_store.vault.set_secret",
            side_effect=lambda k, v, **kw: mem_store.__setitem__(k, v),
        ),
        patch("monika.infrastructure.auth.oauth_store.vault.get_secret", side_effect=lambda k: mem_store.get(k)),
    ):
        save_oauth_tokens("antigravity", {"access_token": "ya29.legacy"})
        save_oauth_tokens("codex", {"access_token": "cx_valid"})
        provs = list_authenticated_providers()
        assert "antigravity" not in provs
        assert "codex" in provs


def test_serial_execution_lock_overflow_returns_429_rate_limit_model(monkeypatch):
    state = bridge_srv.BridgeState()
    acquired_slots = 0
    for _ in range(bridge_srv.MAX_CONCURRENT_SESSIONS):
        assert state.execution_sem.acquire(blocking=False) is True
        acquired_slots += 1
    monkeypatch.setattr(bridge_srv, "_STATE", state)
    monkeypatch.setattr(bridge_srv, "BUSY_WAIT_SEC", 0.05)
    monkeypatch.setattr(bridge_srv, "_BRIDGE_AUTH_TOKEN", None)

    server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_srv.AntigravityBridgeHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps({"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "hi"}]}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=3.0)
        assert exc.value.code == 429
        assert exc.value.headers.get("Retry-After") == "5"
        body = json.loads(exc.value.read().decode("utf-8"))
        msg = body["error"]["message"]
        reason, _ = classify_error(RuntimeError(msg))
        assert reason == FailoverReason.TRANSIENT_RATE_LIMIT
    finally:
        for _ in range(acquired_slots):
            state.execution_sem.release()
        server.shutdown()
        server.server_close()


def test_403_auth_halted_latch_and_verify_recovery(monkeypatch):
    state = bridge_srv.BridgeState(authenticated=True, tier="Google AI Pro")

    class _FakeWorker:
        def __init__(self) -> None:
            self.recover = False

        def run_turn(self, **kwargs):
            if not self.recover:
                with state.state_lock:
                    state.authenticated = False
                    state.auth_halted = True
                    state.auth_halt_reason = "account disabled"
                raise bridge_srv.BridgeUpstreamError(
                    403,
                    "403 permission denied: Antigravity model_entitlement halted by upstream",
                )
            return bridge_srv.ACPTurnResult(
                text="recovered", reasoning="", usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
            )

        def probe_auth_session(self):
            self.recover = True
            with state.state_lock:
                state.authenticated = True
                state.auth_halted = False
                state.auth_halt_reason = ""
            return {"authenticated": True, "tier": "Google AI Pro"}

    worker = _FakeWorker()
    monkeypatch.setattr(bridge_srv, "_STATE", state)
    monkeypatch.setattr(bridge_srv, "_WORKER", worker)
    monkeypatch.setattr(bridge_srv, "find_agy_binary", lambda: Path(__file__))
    monkeypatch.setattr(bridge_srv, "MIN_SPACING_SEC", 0.0)
    monkeypatch.setattr(bridge_srv, "SPACING_JITTER_SEC", 0.0)
    monkeypatch.setattr(bridge_srv, "_BRIDGE_AUTH_TOKEN", None)

    server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_srv.AntigravityBridgeHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        req1 = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps({"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "hi"}]}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req1, timeout=3.0)
        assert exc.value.code == 403
        msg_403 = json.loads(exc.value.read().decode("utf-8"))["error"]["message"]
        reason, _ = classify_error(RuntimeError(msg_403))
        assert reason == FailoverReason.MODEL_ENTITLEMENT

        # Subsequent request fails fast without calling worker.run_turn while halted
        with pytest.raises(urllib.error.HTTPError) as exc2:
            urllib.request.urlopen(req1, timeout=3.0)
        assert exc2.value.code == 403

        # POST /v1/auth/verify probes and resets auth_halted latch
        verify_req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/auth/verify", data=b"{}", method="POST")
        with urllib.request.urlopen(verify_req, timeout=3.0) as v_resp:
            v_data = json.loads(v_resp.read().decode("utf-8"))
            assert v_data["healthy"] is True
            assert v_data["auth_halted"] is False

        with urllib.request.urlopen(req1, timeout=3.0) as ok_resp:
            assert json.loads(ok_resp.read().decode("utf-8"))["choices"][0]["message"]["content"] == "recovered"
    finally:
        server.shutdown()
        server.server_close()


def test_worker_epoch_guard_prevents_stale_recycle(monkeypatch):
    state = bridge_srv.BridgeState()
    worker = bridge_srv.AntigravityACPWorker(state, max_requests=2)
    shutdown_calls: list[int] = []

    def _rec():
        shutdown_calls.append(worker._epoch)

    worker._epoch = 5
    monkeypatch.setattr(worker, "shutdown", _rec)
    worker._epoch = 6
    worker.recycle_if_epoch(5)
    assert shutdown_calls == []
    worker.recycle_if_epoch(6)
    assert shutdown_calls == [6]


def test_apply_model_cooldown_clamps_bounds(monkeypatch):
    state = bridge_srv.BridgeState()
    monkeypatch.setattr(bridge_srv, "_STATE", state)
    assert bridge_srv._apply_model_cooldown("gemini-4-argon", 5) == 15
    assert bridge_srv._apply_model_cooldown("gemini-4-argon", 99999) == 1800
    assert state.model_cooldowns["gemini-4-argon"] > time.monotonic()


def test_acp_server_default_busy_wait_matches_spec():
    assert bridge_srv.BUSY_WAIT_SEC == 300.0
    assert bridge_srv.DEFAULT_TIMEOUT_SEC == 450
    assert bridge_srv.MAX_QUEUE_DEPTH == 12
