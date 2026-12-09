"""Unit tests for S1-C ECDSA P-256 TLS pinning, Tailscale detection, network guard, and tunnels."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
import pytest

from monika.infrastructure.network import remote_tunnel_manager as rt_mod
from monika.infrastructure.network.remote_tunnel_manager import (
    RemoteTunnelAdapter,
    compute_cert_pin_b64url,
    detect_windows_network_profile,
    probe_tailscale,
)


def test_ecdsa_p256_certificate_and_43char_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_tls"))
    monkeypatch.setattr(rt_mod, "_collect_local_lan_ips", lambda: ("127.0.0.1", "::1", "192.168.1.50"))

    adapter = RemoteTunnelAdapter()
    assert adapter.get_cert_pin_sha256() is None

    cert_path, key_path, pin = adapter.ensure_lan_tls_identity(
        hostnames=("localhost", "monika.local", " ", "localhost"),
        ips=("100.64.0.12", "not-an-ip", "127.0.0.1", ""),
    )
    assert cert_path.is_file() and key_path.is_file()
    assert len(pin) == 43
    assert "=" not in pin
    assert adapter.get_cert_pin_sha256() == pin

    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    pub_key = cert.public_key()
    assert isinstance(pub_key, ec.EllipticCurvePublicKey)
    assert isinstance(pub_key.curve, ec.SECP256R1)

    # Re-calling reloads exact same identity cleanly
    _, _, pin2 = adapter.ensure_lan_tls_identity()
    assert pin2 == pin

    # Corrupt cert triggers safe automatic regeneration
    cert_path.write_text("CORRUPT PEM", encoding="utf-8")
    assert adapter.get_cert_pin_sha256() is None
    _, _, pin3 = adapter.ensure_lan_tls_identity()
    assert len(pin3) == 43 and compute_cert_pin_b64url(cert_path.read_bytes()) == pin3


def test_windows_network_profile_and_tailscale_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rt_mod.sys, "platform", "linux")
    assert detect_windows_network_profile() == "unknown"

    monkeypatch.setattr(rt_mod.sys, "platform", "win32")
    monkeypatch.setattr(rt_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="Private\n"))
    assert detect_windows_network_profile() == "private"

    monkeypatch.setattr(rt_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="Public\n"))
    assert detect_windows_network_profile() == "public"

    monkeypatch.setattr(rt_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout=""))
    assert detect_windows_network_profile() == "unknown"

    def _boom(*_a: object, **_kw: object) -> object:
        raise OSError("powershell unavailable")

    monkeypatch.setattr(rt_mod.subprocess, "run", _boom)
    assert detect_windows_network_profile() == "unknown"

    # Tailscale CLI missing vs running vs bad JSON vs failure
    monkeypatch.setattr(rt_mod.shutil, "which", lambda _n: None)
    assert probe_tailscale() == (False, False, None, None)

    monkeypatch.setattr(rt_mod.shutil, "which", lambda _n: "/usr/bin/tailscale")
    monkeypatch.setattr(rt_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout=""))
    assert probe_tailscale() == (True, False, None, None)

    monkeypatch.setattr(rt_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="[]"))
    assert probe_tailscale() == (True, False, None, None)

    ts_payload = {
        "BackendState": "Running",
        "Self": {
            "TailscaleIPs": ["fd7a:115c:a1e0::1", "100.88.10.5"],
            "DNSName": "monika-box.tailnet.ts.net.",
        },
    }
    monkeypatch.setattr(
        rt_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=json.dumps(ts_payload))
    )
    assert probe_tailscale() == (True, True, "100.88.10.5", "https://monika-box.tailnet.ts.net")

    monkeypatch.setattr(rt_mod.subprocess, "run", _boom)
    assert probe_tailscale() == (True, False, None, None)


def test_remote_tunnel_adapter_configure_and_public_network_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_tun"))
    monkeypatch.delenv("CLOUDFLARE_TUNNEL_TOKEN", raising=False)
    env_file = tmp_path / "mhome_tun" / ".env"
    monkeypatch.setattr(rt_mod.EnvFileManager, "get_active_env_path", staticmethod(lambda: str(env_file)))
    orig_collect_lan = rt_mod._collect_local_lan_ips
    monkeypatch.setattr(rt_mod, "_collect_local_lan_ips", lambda: ("127.0.0.1", "192.168.10.42"))
    monkeypatch.setattr(rt_mod, "probe_tailscale", lambda: (True, True, "100.64.1.2", "https://node.ts.net"))

    adapter = RemoteTunnelAdapter()

    # Public Wi-Fi rejects LAN TLS exposure fail-closed
    monkeypatch.setattr(rt_mod, "detect_windows_network_profile", lambda: "public")
    with pytest.raises(ValueError, match="Public network profile"):
        adapter.configure(enable_lan_tls=True, port=8443)

    # Private profile allows LAN TLS & preserves ECDSA cert pin
    monkeypatch.setattr(rt_mod, "detect_windows_network_profile", lambda: "private")
    st_lan = adapter.configure(enable_lan_tls=True, cloudflare_tunnel_token="cf_secret_tok_123", port=8443)
    assert st_lan.lan_enabled is True
    assert st_lan.lan_url == "https://192.168.10.42:8443"
    assert st_lan.lan_cert_pin is not None and len(st_lan.lan_cert_pin) == 43
    assert st_lan.cloudflare_enabled is True
    assert "cf_secret_tok_123" in env_file.read_text(encoding="utf-8")

    # Control chars / newlines rejected in Cloudflare token
    with pytest.raises(ValueError, match="Invalid Cloudflare tunnel token"):
        adapter.configure(cloudflare_tunnel_token="bad\ntoken")

    # Real LAN IP collection + OSError fallback + permission fallback
    monkeypatch.setattr(rt_mod, "_collect_local_lan_ips", orig_collect_lan)
    real_ips = rt_mod._collect_local_lan_ips()
    assert "127.0.0.1" in real_ips
    monkeypatch.setattr(rt_mod.socket, "gethostname", lambda: (_ for _ in ()).throw(OSError("no host")))
    assert rt_mod._collect_local_lan_ips() == ("127.0.0.1", "::1")
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.core.security.credential_vault._EncryptedFileVault._restrict_file_permissions",
            staticmethod(lambda _p: (_ for _ in ()).throw(OSError("icacls failed"))),
        )
        rt_mod._restrict_private_key_permissions(tmp_path / "k.pem")

    # Non-Public / UnknownCat / non-dict Self / TailscaleIPs non-IPv4
    monkeypatch.setattr(rt_mod.sys, "platform", "win32")
    monkeypatch.setattr(rt_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="Work\n"))
    assert detect_windows_network_profile() == "unknown"

    monkeypatch.setattr(rt_mod.shutil, "which", lambda _n: "/usr/bin/tailscale")
    monkeypatch.setattr(
        rt_mod.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"BackendState": "Stopped", "Self": "bad"}),
        ),
    )
    assert probe_tailscale() == (True, False, None, None)

    monkeypatch.setattr(
        rt_mod.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"BackendState": "Stopped", "Self": {"TailscaleIPs": ["::1"], "DNSName": ""}}),
        ),
    )
    assert probe_tailscale() == (True, False, None, None)

    monkeypatch.setattr(
        rt_mod.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"BackendState": "Stopped", "Self": {"TailscaleIPs": "bad", "DNSName": ""}}),
        ),
    )
    assert probe_tailscale() == (True, False, None, None)

    monkeypatch.setattr(rt_mod, "detect_windows_network_profile", lambda: "private")
    adapter.configure(enable_lan_tls=False, port=8443)

    # Clearing Cloudflare token & enabling/resetting Tailscale Serve
    calls: list[list[str]] = []
    monkeypatch.setattr(rt_mod.shutil, "which", lambda _n: "tailscale")
    monkeypatch.setattr(
        rt_mod.subprocess,
        "run",
        lambda cmd, **_kw: (
            (calls.append(list(cmd)) if cmd and cmd[0] == "tailscale" else None)
            or SimpleNamespace(returncode=0, stdout="", stderr="")
        ),
    )
    st_ts = adapter.configure(enable_tailscale_serve=True, cloudflare_tunnel_token="", port=8443)
    assert st_ts.cloudflare_enabled is False
    assert calls[-1] == ["tailscale", "serve", "--bg", "https://127.0.0.1:8443"]

    adapter.configure(enable_tailscale_serve=False, port=8443)
    assert calls[-1] == ["tailscale", "serve", "reset"]

    monkeypatch.setattr(rt_mod.shutil, "which", lambda _n: None)
    assert adapter.configure(enable_tailscale_serve=False).lan_enabled is False

    monkeypatch.setattr(rt_mod.shutil, "which", lambda _n: "tailscale")
    monkeypatch.setattr(rt_mod, "probe_tailscale", lambda: (True, True, "100.64.1.2", "https://node.ts.net"))

    monkeypatch.setattr(
        rt_mod.subprocess,
        "run",
        lambda _cmd, **_kw: SimpleNamespace(returncode=1, stdout="", stderr="serve err"),
    )
    with pytest.raises(RuntimeError, match="serve err"):
        adapter.configure(enable_tailscale_serve=True)

    # TailscaleServe blocked cleanly when daemon disconnected
    monkeypatch.setattr(rt_mod, "probe_tailscale", lambda: (True, False, None, None))
    with pytest.raises(ValueError, match="installed and connected"):
        adapter.configure(enable_tailscale_serve=True)

    # Corrupt & non-dict tunnel state JSON recover safely to defaults
    _, _, state_path = rt_mod.get_tls_identity_paths()
    state_path.write_text("{bad json", encoding="utf-8")
    recovered = adapter.get_status(port=8000)
    assert recovered.lan_enabled is False
    state_path.write_text("[]", encoding="utf-8")
    assert adapter.get_status(port=8000).lan_enabled is False
