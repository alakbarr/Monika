"""Application service for Node identity, 185B QR OTP pairing, mkd_* device management, and tunnels."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import platform
import secrets
from typing import Any, Mapping, Optional
from urllib.parse import quote

import monika
from monika.application.bootstrap import resolve_port
from monika.core.config.settings import get_installation_tier, load_settings
from monika.core.security.device_tokens import (
    generate_device_token,
    generate_pairing_otp,
    generate_salt,
    get_or_create_node_identity,
    get_pairing_ip_limiter,
    hash_device_token,
    hash_otp,
)
from monika.domain.ports.device_pairing_port import DevicePairingStorePort, DeviceWsSessionPort
from monika.domain.ports.onboarding_infra_port import RemoteTunnelPort
from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

logger = logging.getLogger("TradingAgent.Services.RemoteDevice")

MAX_QR_URI_BYTES = 200


def _pairing_store() -> DevicePairingStorePort:
    return resolve_port("device_pairing_store", DevicePairingStorePort)


def _tunnel_port() -> RemoteTunnelPort:
    return resolve_port("remote_tunnel_port", RemoteTunnelPort)


def _ws_session_port() -> Optional[DeviceWsSessionPort]:
    try:
        return resolve_port("device_ws_session_port", DeviceWsSessionPort)
    except Exception as exc:
        logger.debug("[RemoteDevice] DeviceWsSessionPort unavailable: %s", exc)
        return None


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return aware.isoformat()


def _build_compact_qr_uri(*, endpoints: list[str], otp_code: str, cert_pin: str) -> str:
    """Encode pairing URI (`monika://pair?e=...&c=...&p=...`) strictly bounded <= 200 bytes."""
    clean_pin = (cert_pin or "").strip()
    clean_otp = otp_code.strip()
    primary = endpoints[0] if endpoints else "https://127.0.0.1:8000"
    enc_ep = quote(primary, safe=":/")
    candidate = f"monika://pair?e={enc_ep}&c={clean_otp}&p={clean_pin}"
    if len(candidate.encode("utf-8")) <= MAX_QR_URI_BYTES:
        return candidate
    minimal = f"monika://pair?c={clean_otp}&p={clean_pin}"
    if len(minimal.encode("utf-8")) <= MAX_QR_URI_BYTES:
        return minimal
    return minimal[:MAX_QR_URI_BYTES]


class RemoteDeviceService:
    """Application service backing remote node identity, OTP QR pairing, and device revocation."""

    @staticmethod
    def get_node_identity(
        *,
        settings: Optional[Mapping[str, Any]] = None,
        agent: Any = None,
    ) -> dict[str, Any]:
        """Return immutable node identity and current runtime mode snapshot."""
        eff_settings = dict(settings) if isinstance(settings, Mapping) else load_settings()
        node = get_or_create_node_identity()
        tier = get_installation_tier(eff_settings)
        standby = bool(getattr(agent, "standby_mode", False)) if agent is not None else False
        app_version = str(getattr(monika, "__version__", "1.0.0") or "1.0.0")
        return {
            "node_id": node.node_id,
            "node_tag": node.node_tag,
            "label": node.label,
            "deployment_mode": node.deployment_mode,
            "installation_tier": tier,
            "os_name": platform.system().lower(),
            "app_version": app_version,
            "standby_mode": standby,
            "paper_trading_enabled": resolve_paper_trading_enabled(eff_settings),
        }

    @staticmethod
    async def create_pair_challenge(*, port: int = 8000, ttl_seconds: int = 120) -> dict[str, Any]:
        """Create a single-use OTP pairing challenge with ECDSA pin and <=200B QR payload."""
        tunnel = _tunnel_port()
        _cert, _key, pin = await asyncio.to_thread(tunnel.ensure_lan_tls_identity)
        status = await asyncio.to_thread(tunnel.get_status, port=port)

        endpoints: list[str] = []
        for raw_ep in (status.tailscale_https_url, status.cloudflare_url, status.lan_url):
            if raw_ep and raw_ep not in endpoints:
                endpoints.append(raw_ep)
        if not endpoints:
            endpoints.append(f"https://127.0.0.1:{int(port)}")

        otp_code = generate_pairing_otp()
        salt = generate_salt()
        otp_hash = hash_otp(otp_code, salt)
        challenge_id = f"chg_{secrets.token_hex(8)}"
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=max(30, int(ttl_seconds)))

        dto = await _pairing_store().create_challenge(
            challenge_id=challenge_id,
            otp_salt=salt,
            otp_hash=otp_hash,
            expires_at=expires_at,
        )
        qr_uri = _build_compact_qr_uri(endpoints=endpoints, otp_code=otp_code, cert_pin=pin)
        return {
            "challenge_id": dto.id,
            "otp_code": otp_code,
            "qr_uri": qr_uri,
            "expires_at": _iso_utc(dto.expires_at) or expires_at.isoformat(),
            "endpoints": endpoints,
            "cert_pin_sha256": pin,
        }

    @staticmethod
    async def exchange_pair_challenge(
        *,
        otp_code: str,
        device_name: str,
        platform_name: str,
        client_ip: str = "unknown",
        public_key_b64: Optional[str] = None,
        settings: Optional[Mapping[str, Any]] = None,
        agent: Any = None,
    ) -> dict[str, Any]:
        """Validate single-use OTP against IP lockout (`3/5m`) and mint `mkd_*` device token."""
        clean_ip = (client_ip or "unknown").strip() or "unknown"
        limiter = get_pairing_ip_limiter()
        blocked, retry_after = limiter.is_locked_out(clean_ip)
        if blocked:
            raise PermissionError(f"Pairing temporarily locked due to repeated invalid OTPs ({int(retry_after)}s).")

        clean_name = (device_name or "").strip()
        if not clean_name:
            raise ValueError("device_name is required.")

        store = _pairing_store()
        ok, _cid, reason = await store.consume_challenge(otp_code=otp_code, max_attempts=3)
        if not ok:
            limiter.record_failure(clean_ip)
            raise PermissionError(f"OTP verification failed: {reason}")

        limiter.record_success(clean_ip)
        device_id = f"dev_{secrets.token_hex(8)}"
        raw_token = generate_device_token()
        salt = generate_salt()
        tok_hash = hash_device_token(raw_token, salt)
        await store.create_device(
            device_id=device_id,
            device_name=clean_name,
            platform=platform_name.strip().lower(),
            token_salt=salt,
            token_hash=tok_hash,
            public_key_b64=public_key_b64.strip() if public_key_b64 else None,
            last_ip=clean_ip if clean_ip != "unknown" else None,
        )
        return {
            "device_id": device_id,
            "device_token": raw_token,
            "node_identity": RemoteDeviceService.get_node_identity(settings=settings, agent=agent),
        }

    @staticmethod
    async def list_devices() -> list[dict[str, Any]]:
        """List non-revoked paired devices enriched with active WebSocket channel counts."""
        devices = await _pairing_store().list_devices(include_revoked=False)
        ws_port = _ws_session_port()
        items: list[dict[str, Any]] = []
        for dev in devices:
            ws_cnt = ws_port.count_device_sockets(dev.id) if ws_port is not None else 0
            items.append(
                {
                    "id": dev.id,
                    "device_name": dev.device_name,
                    "platform": dev.platform,
                    "last_seen_at": _iso_utc(dev.last_seen_at),
                    "last_ip": dev.last_ip,
                    "active_ws_count": ws_cnt,
                    "created_at": _iso_utc(dev.created_at) or "",
                }
            )
        return items

    @staticmethod
    async def revoke_device(*, device_id: str) -> dict[str, Any]:
        """Revoke device token in DB and close all 4 WS channels (`code=1008`, <100ms)."""
        clean_id = (device_id or "").strip()
        if not clean_id:
            raise ValueError("device_id is required.")
        revoked = await _pairing_store().revoke_device(clean_id)
        if not revoked:
            raise LookupError(f"Active paired device '{clean_id}' not found.")

        closed_ws = 0
        ws_port = _ws_session_port()
        if ws_port is not None:
            closed_ws = await ws_port.close_device_sockets(clean_id, code=1008, reason="Device revoked")

        return {
            "status": "ok",
            "message": f"Device '{clean_id}' revoked.",
            "details": {"device_id": clean_id, "closed_ws_channels": closed_ws},
        }

    @staticmethod
    async def register_push_token(*, device_id: str, push_token: str) -> dict[str, Any]:
        """Register or refresh FCM push token for the authenticated paired device."""
        clean_id = (device_id or "").strip()
        clean_tok = (push_token or "").strip()
        if not clean_id:
            raise PermissionError("A paired mkd_* device session is required to update push tokens.")
        if not clean_tok:
            raise ValueError("push_token cannot be empty.")

        updated = await _pairing_store().update_push_token(device_id=clean_id, push_token=clean_tok)
        if not updated:
            raise LookupError(f"Active paired device '{clean_id}' not found.")
        return {
            "status": "ok",
            "message": "Push notification token updated.",
            "details": {"device_id": clean_id},
        }

    @staticmethod
    async def get_tunnel_status(*, port: int = 8000) -> dict[str, Any]:
        """Return current LAN ECDSA pin, network profile, Tailscale, and Cloudflare status."""
        status = await asyncio.to_thread(_tunnel_port().get_status, port=port)
        return {
            "lan_enabled": status.lan_enabled,
            "lan_url": status.lan_url,
            "lan_cert_pin": status.lan_cert_pin,
            "lan_network_profile": status.lan_network_profile,
            "tailscale_installed": status.tailscale_installed,
            "tailscale_connected": status.tailscale_connected,
            "tailscale_ip": status.tailscale_ip,
            "tailscale_https_url": status.tailscale_https_url,
            "cloudflare_enabled": status.cloudflare_enabled,
            "cloudflare_url": status.cloudflare_url,
        }

    @staticmethod
    async def configure_tunnel(
        *,
        enable_lan_tls: Optional[bool] = None,
        enable_tailscale_serve: Optional[bool] = None,
        cloudflare_tunnel_token: Optional[str] = None,
        port: int = 8000,
    ) -> dict[str, Any]:
        """Configure remote transport options safely via `RemoteTunnelPort`."""
        status = await asyncio.to_thread(
            _tunnel_port().configure,
            enable_lan_tls=enable_lan_tls,
            enable_tailscale_serve=enable_tailscale_serve,
            cloudflare_tunnel_token=cloudflare_tunnel_token,
            port=port,
        )
        return {
            "lan_enabled": status.lan_enabled,
            "lan_url": status.lan_url,
            "lan_cert_pin": status.lan_cert_pin,
            "lan_network_profile": status.lan_network_profile,
            "tailscale_installed": status.tailscale_installed,
            "tailscale_connected": status.tailscale_connected,
            "tailscale_ip": status.tailscale_ip,
            "tailscale_https_url": status.tailscale_https_url,
            "cloudflare_enabled": status.cloudflare_enabled,
            "cloudflare_url": status.cloudflare_url,
        }


__all__ = ["MAX_QR_URI_BYTES", "RemoteDeviceService"]
