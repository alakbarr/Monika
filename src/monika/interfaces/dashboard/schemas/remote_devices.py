"""Pydantic schemas for S1-C remote pairing, paired devices, execution leases, tunnels, and config sync."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class NodeIdentityResponse(ResponseSchema):
    """Immutable node identity and operational posture for multi-node switching."""

    node_id: str
    node_tag: str
    label: str
    deployment_mode: Literal["local", "vps", "remote_only"]
    installation_tier: Literal["trial", "full"]
    os_name: str
    app_version: str
    standby_mode: bool = False
    paper_trading_enabled: bool = True


class ExecutionLeaseStatusResponse(ResponseSchema):
    """Shared broker account execution lease diagnostics."""

    account_key: Optional[str] = None
    holding_live_lease: bool = False
    holder_node_id: Optional[str] = None
    holder_node_tag: Optional[str] = None
    expires_at: Optional[str] = None


class PairChallengeResponse(ResponseSchema):
    """Single-use OTP challenge, ECDSA certificate pin, and <=200B compact QR URI."""

    challenge_id: str
    otp_code: str
    qr_uri: str
    expires_at: str
    endpoints: List[str] = Field(default_factory=list)
    cert_pin_sha256: str


class PairExchangeRequest(BaseSchema):
    """Unauthenticated single-use OTP exchange request protected by IP lockout."""

    otp_code: str = Field(..., min_length=4, max_length=32)
    device_name: str = Field(..., min_length=1, max_length=100)
    platform: Literal["android", "windows", "linux"]
    public_key_b64: Optional[str] = Field(default=None, max_length=1024)


class PairExchangeResponse(ResponseSchema):
    """Paired device credential issuance response returning raw `mkd_*` token once."""

    device_id: str
    device_token: str
    node_identity: NodeIdentityResponse


class PairedDeviceItem(ResponseSchema):
    """Single paired remote device record."""

    id: str
    device_name: str
    platform: str
    last_seen_at: Optional[str] = None
    last_ip: Optional[str] = None
    active_ws_count: int = 0
    created_at: str


class PairedDevicesListResponse(ResponseSchema):
    """List of active paired remote devices."""

    devices: List[PairedDeviceItem] = Field(default_factory=list)


class PushTokenRequest(BaseSchema):
    """FCM / device push registration payload."""

    push_token: str = Field(..., min_length=1, max_length=512)


class TunnelStatusResponse(ResponseSchema):
    """Current status across local pinned TLS, Tailscale, and Cloudflare transports."""

    lan_enabled: bool = False
    lan_url: Optional[str] = None
    lan_cert_pin: Optional[str] = None
    lan_network_profile: Literal["private", "public", "unknown"] = "unknown"
    tailscale_installed: bool = False
    tailscale_connected: bool = False
    tailscale_ip: Optional[str] = None
    tailscale_https_url: Optional[str] = None
    cloudflare_enabled: bool = False
    cloudflare_url: Optional[str] = None


class TunnelConfigureRequest(BaseSchema):
    """Request to configure LAN TLS, Tailscale Serve, or Cloudflare Named Tunnel token."""

    enable_lan_tls: Optional[bool] = None
    enable_tailscale_serve: Optional[bool] = None
    cloudflare_tunnel_token: Optional[str] = Field(default=None, max_length=1024)


class ConfigSyncBundleResponse(ResponseSchema):
    """Allowlist-filtered configuration & strategy sync bundle (`G45`)."""

    source_node_id: str
    source_label: str
    exported_at: str
    settings_patch: Dict[str, Any] = Field(default_factory=dict)
    markdown_files: Dict[str, str] = Field(default_factory=dict)


class ApplyConfigSyncRequest(BaseSchema):
    """Request to preview (`dry_run=True`) or apply an incoming node sync bundle."""

    bundle: ConfigSyncBundleResponse
    dry_run: bool = True


class ApplyConfigSyncResponse(ResponseSchema):
    """Verification report of accepted vs strictly rejected sync keys."""

    applied: bool = False
    dry_run: bool = True
    changed_keys: List[str] = Field(default_factory=list)
    rejected_keys: List[str] = Field(default_factory=list)
    backup_path: Optional[str] = None


__all__ = [
    "ApplyConfigSyncRequest",
    "ApplyConfigSyncResponse",
    "ConfigSyncBundleResponse",
    "ExecutionLeaseStatusResponse",
    "NodeIdentityResponse",
    "PairChallengeResponse",
    "PairExchangeRequest",
    "PairExchangeResponse",
    "PairedDeviceItem",
    "PairedDevicesListResponse",
    "PushTokenRequest",
    "TunnelConfigureRequest",
    "TunnelStatusResponse",
]
