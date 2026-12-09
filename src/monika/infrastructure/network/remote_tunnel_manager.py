"""ECDSA P-256 TLS pinning, Tailscale detection, Windows network guard, and Cloudflare tunnel config."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from typing import Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from monika.core.config.env_file_manager import EnvFileManager
from monika.core.paths import atomic_write_text, get_data_dir
from monika.domain.ports.onboarding_infra_port import NetworkProfileType, TunnelStatusDTO

logger = logging.getLogger("TradingAgent.Network.RemoteTunnel")


def get_tls_dir() -> Path:
    """Return directory inside `MONIKA_HOME` storing local ECDSA TLS identity and tunnel state."""
    return get_data_dir() / "tls"


def get_tls_identity_paths() -> tuple[Path, Path, Path]:
    """Return `(cert_path, key_path, state_path)` inside `MONIKA_HOME/tls/`."""
    tls_dir = get_tls_dir()
    return (
        tls_dir / "monika_server.crt",
        tls_dir / "monika_server.key",
        tls_dir / "tunnel_state.json",
    )


def compute_cert_pin_b64url(cert_pem: bytes) -> str:
    """Compute the 43-character unpadded Base64URL SHA-256 fingerprint of a PEM certificate."""
    cert = x509.load_pem_x509_certificate(cert_pem)
    digest = cert.fingerprint(hashes.SHA256())
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _collect_local_lan_ips() -> tuple[str, ...]:
    ips: list[str] = ["127.0.0.1", "::1"]
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None):
            addr = str(info[4][0]).split("%", 1)[0]
            if addr not in ips:
                ips.append(addr)
    except OSError as exc:
        logger.debug("[RemoteTunnel] Host address enumeration skipped: %s", exc)
    return tuple(ips)


def _restrict_private_key_permissions(key_path: Path) -> None:
    try:
        from monika.core.security.credential_vault import _EncryptedFileVault

        _EncryptedFileVault._restrict_file_permissions(key_path)
    except Exception as exc:
        logger.debug("[RemoteTunnel] Key permission restriction skipped: %s", exc)


def generate_ecdsa_p256_certificate(
    *,
    cert_path: Path,
    key_path: Path,
    hostnames: tuple[str, ...] = ("localhost", "monika.local"),
    ips: Optional[tuple[str, ...]] = None,
) -> str:
    """Generate a self-signed ECDSA P-256 certificate with SANs and return its 43-char SHA-256 pin."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Monika Self-Hosted"),
            x509.NameAttribute(NameOID.COMMON_NAME, "monika.local"),
        ]
    )

    san_entries: list[x509.GeneralName] = []
    seen_dns: set[str] = set()
    for name in hostnames:
        clean = name.strip()
        if clean and clean not in seen_dns:
            seen_dns.add(clean)
            san_entries.append(x509.DNSName(clean))

    raw_ips = list(_collect_local_lan_ips())
    if ips:
        raw_ips.extend(ips)
    seen_ips: set[str] = set()
    for raw_ip in raw_ips:
        clean_ip = raw_ip.strip()
        if not clean_ip or clean_ip in seen_ips:
            continue
        try:
            ip_obj = ipaddress.ip_address(clean_ip)
        except ValueError:
            continue
        seen_ips.add(clean_ip)
        san_entries.append(x509.IPAddress(ip_obj))

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=825))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=False,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(private_key, hashes.SHA256())
    )

    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )

    cert_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(cert_path, cert_pem.decode("utf-8"))
    atomic_write_text(key_path, key_pem.decode("utf-8"))
    _restrict_private_key_permissions(key_path)
    return compute_cert_pin_b64url(cert_pem)


def detect_windows_network_profile() -> NetworkProfileType:
    """Inspect active Windows firewall network category (`private` | `public` | `unknown`)."""
    if sys.platform != "win32":
        return "unknown"
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-NetConnectionProfile | Select-Object -ExpandProperty NetworkCategory",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0:
            return "unknown"
        cats = [line.strip().lower() for line in proc.stdout.splitlines() if line.strip()]
        if "public" in cats:
            return "public"
        if "private" in cats or "domainauthenticated" in cats:
            return "private"
    except Exception as exc:
        logger.debug("[RemoteTunnel] Network profile probe failed: %s", exc)
    return "unknown"


def probe_tailscale() -> tuple[bool, bool, Optional[str], Optional[str]]:
    """Probe local Tailscale CLI daemon status and return `(installed, connected, ip, https_url)`."""
    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        return False, False, None, None
    try:
        proc = subprocess.run(
            [ts_bin, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return True, False, None, None
        payload = json.loads(proc.stdout)
        if not isinstance(payload, dict):
            return True, False, None, None
        connected = str(payload.get("BackendState") or "").lower() == "running"
        self_node = payload.get("Self")
        tail_ip: Optional[str] = None
        dns_url: Optional[str] = None
        if isinstance(self_node, dict):
            ips = self_node.get("TailscaleIPs")
            if isinstance(ips, list):
                for item in ips:
                    if isinstance(item, str) and "." in item:
                        tail_ip = item.strip()
                        break
            dns_name = str(self_node.get("DNSName") or "").strip().rstrip(".")
            if dns_name:
                dns_url = f"https://{dns_name}"
        return True, connected, tail_ip, dns_url
    except Exception as exc:
        logger.debug("[RemoteTunnel] Tailscale probe failed: %s", exc)
        return True, False, None, None


class RemoteTunnelAdapter:
    """Adapter implementing `RemoteTunnelPort` for ECDSA pinning and Tailscale/Cloudflare setup."""

    def ensure_lan_tls_identity(
        self,
        *,
        hostnames: Optional[tuple[str, ...]] = None,
        ips: Optional[tuple[str, ...]] = None,
    ) -> tuple[Path, Path, str]:
        """Load or generate local ECDSA P-256 certificate and return `(cert_path, key_path, pin_43)`."""
        cert_path, key_path, _ = get_tls_identity_paths()
        if cert_path.is_file() and key_path.is_file():
            try:
                pin = compute_cert_pin_b64url(cert_path.read_bytes())
                return cert_path, key_path, pin
            except Exception as exc:
                logger.warning("[RemoteTunnel] Existing TLS cert unreadable (%s); regenerating", exc)
        pin = generate_ecdsa_p256_certificate(
            cert_path=cert_path,
            key_path=key_path,
            hostnames=hostnames or ("localhost", "monika.local"),
            ips=ips,
        )
        return cert_path, key_path, pin

    def get_cert_pin_sha256(self) -> Optional[str]:
        """Return 43-char Base64URL SHA-256 fingerprint of persisted TLS cert, or None."""
        cert_path, _key_path, _state = get_tls_identity_paths()
        if not cert_path.is_file():
            return None
        try:
            return compute_cert_pin_b64url(cert_path.read_bytes())
        except Exception as exc:
            logger.debug("[RemoteTunnel] Unable to parse TLS cert pin: %s", exc)
            return None

    def _read_state(self) -> dict[str, object]:
        _, _, state_path = get_tls_identity_paths()
        if not state_path.is_file():
            return {"lan_enabled": False, "tailscale_serve_enabled": False, "cloudflare_url": None}
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except Exception as exc:
            logger.debug("[RemoteTunnel] State read failed: %s", exc)
        return {"lan_enabled": False, "tailscale_serve_enabled": False, "cloudflare_url": None}

    def _write_state(self, state: dict[str, object]) -> None:
        _, _, state_path = get_tls_identity_paths()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(state_path, json.dumps(state, indent=2, sort_keys=True))

    def get_status(self, *, port: int = 8000) -> TunnelStatusDTO:
        """Assemble current LAN HTTPS, Windows network profile, Tailscale, and Cloudflare state."""
        state = self._read_state()
        lan_enabled = bool(state.get("lan_enabled", False))
        lan_pin = self.get_cert_pin_sha256()
        net_profile = detect_windows_network_profile()
        lan_ips = [ip for ip in _collect_local_lan_ips() if ip not in ("127.0.0.1", "::1") and ":" not in ip]
        lan_host = lan_ips[0] if lan_ips else "127.0.0.1"
        lan_url = f"https://{lan_host}:{int(port)}" if lan_enabled else None

        ts_installed, ts_connected, ts_ip, ts_url = probe_tailscale()
        cf_token = os.getenv("CLOUDFLARE_TUNNEL_TOKEN", "").strip()
        cf_url_raw = state.get("cloudflare_url")
        cf_url = str(cf_url_raw) if isinstance(cf_url_raw, str) and cf_url_raw.strip() else None

        return TunnelStatusDTO(
            lan_enabled=lan_enabled and net_profile != "public",
            lan_url=lan_url if net_profile != "public" else None,
            lan_cert_pin=lan_pin,
            lan_network_profile=net_profile,
            tailscale_installed=ts_installed,
            tailscale_connected=ts_connected,
            tailscale_ip=ts_ip,
            tailscale_https_url=ts_url,
            cloudflare_enabled=bool(cf_token),
            cloudflare_url=cf_url,
        )

    def configure(
        self,
        *,
        enable_lan_tls: Optional[bool] = None,
        enable_tailscale_serve: Optional[bool] = None,
        cloudflare_tunnel_token: Optional[str] = None,
        port: int = 8000,
    ) -> TunnelStatusDTO:
        """Configure LAN ECDSA TLS, optional Tailscale Serve, and Cloudflare Named Tunnel token."""
        state = self._read_state()
        if enable_lan_tls is not None:
            net_profile = detect_windows_network_profile()
            if enable_lan_tls and net_profile == "public":
                raise ValueError(
                    "LAN HTTPS remote access cannot be enabled on a Public network profile; "
                    "switch Windows Network Profile to Private or use Tailscale."
                )
            if enable_lan_tls:
                self.ensure_lan_tls_identity()
            state["lan_enabled"] = bool(enable_lan_tls)

        if enable_tailscale_serve is not None:
            ts_installed, ts_connected, _ip, _url = probe_tailscale()
            if enable_tailscale_serve and (not ts_installed or not ts_connected):
                raise ValueError("Tailscale must be installed and connected before enabling Tailscale Serve.")
            ts_bin = shutil.which("tailscale")
            if ts_bin:
                args = (
                    [ts_bin, "serve", "--bg", f"https://127.0.0.1:{int(port)}"]
                    if enable_tailscale_serve
                    else [ts_bin, "serve", "reset"]
                )
                proc = subprocess.run(args, capture_output=True, text=True, timeout=5, check=False)
                if proc.returncode != 0:
                    err = (proc.stderr or proc.stdout or "tailscale serve failed").strip()
                    raise RuntimeError(err)
            state["tailscale_serve_enabled"] = bool(enable_tailscale_serve)

        if cloudflare_tunnel_token is not None:
            clean_tok = cloudflare_tunnel_token.strip()
            if clean_tok and ("\n" in clean_tok or "\r" in clean_tok):
                raise ValueError("Invalid Cloudflare tunnel token format.")
            EnvFileManager.update_env_values(
                {"CLOUDFLARE_TUNNEL_TOKEN": clean_tok},
                env_path=EnvFileManager.get_active_env_path(),
                allow_bootstrap_vars=True,
            )
            if clean_tok:
                os.environ["CLOUDFLARE_TUNNEL_TOKEN"] = clean_tok
            else:
                os.environ.pop("CLOUDFLARE_TUNNEL_TOKEN", None)

        self._write_state(state)
        return self.get_status(port=port)


__all__ = [
    "RemoteTunnelAdapter",
    "compute_cert_pin_b64url",
    "detect_windows_network_profile",
    "generate_ecdsa_p256_certificate",
    "get_tls_dir",
    "get_tls_identity_paths",
    "probe_tailscale",
]
