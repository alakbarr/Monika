"""REST API endpoints for multi-node identity, OTP pairing, device revocation, tunnels, and G45 sync."""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from monika.application.services.node_coordination_service import NodeCoordinationService
from monika.application.services.remote_device_service import RemoteDeviceService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas.remote_devices import (
    ApplyConfigSyncRequest,
    ApplyConfigSyncResponse,
    ConfigSyncBundleResponse,
    ExecutionLeaseStatusResponse,
    NodeIdentityResponse,
    PairChallengeResponse,
    PairedDevicesListResponse,
    PairExchangeRequest,
    PairExchangeResponse,
    PushTokenRequest,
    TunnelConfigureRequest,
    TunnelStatusResponse,
)
from monika.interfaces.dashboard.schemas.system import ActionStatusResponse

logger = logging.getLogger("TradingAgent.DashboardAPI.RemoteDevices")

router = APIRouter(prefix="/api/v1/remote", tags=["Remote & Devices"])
remote_devices_router = router


def _resolve_settings_and_agent(container: ServiceContainer) -> tuple[Optional[dict[str, Any]], Any]:
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    raw_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    settings_dict = raw_settings if isinstance(raw_settings, dict) else None
    agent = resolve_container_dependency(eff_container, "trading_agent", get_dashboard_dependency)
    return settings_dict, agent


def _resolve_request_port(request: Request) -> int:
    url_port = getattr(getattr(request, "url", None), "port", None)
    if url_port:
        return int(url_port)
    return int(os.getenv("DASHBOARD_PORT", "8000") or 8000)


def _resolve_client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip() if request.headers else ""
    if forwarded:
        return forwarded
    return request.client.host if request.client else "unknown"


@router.get(
    "/node/identity",
    response_model=NodeIdentityResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def get_node_identity(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> dict[str, Any]:
    """Return this Monika instance's immutable node ID, tag, and mode metadata."""
    _ = request
    settings_dict, agent = _resolve_settings_and_agent(container)
    return RemoteDeviceService.get_node_identity(settings=settings_dict, agent=agent)


@router.get(
    "/node/execution-lease",
    response_model=ExecutionLeaseStatusResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def get_execution_lease_status(
    request: Request,
    account_key: Optional[str] = Query(default=None, max_length=128),
) -> dict[str, Any]:
    """Inspect active live broker execution lease state (Anti-Double-Order Layer 1/2)."""
    _ = request
    return await NodeCoordinationService.get_execution_lease_status(account_key=account_key)


@router.post(
    "/pair/challenge",
    response_model=PairChallengeResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def post_pair_challenge(
    request: Request,
    ttl_seconds: int = Query(default=120, ge=30, le=600),
) -> dict[str, Any]:
    """Generate a single-use OTP, ECDSA cert pin, and <=200B pairing QR URI."""
    return await RemoteDeviceService.create_pair_challenge(
        port=_resolve_request_port(request),
        ttl_seconds=ttl_seconds,
    )


@router.post("/pair/exchange", response_model=PairExchangeResponse)
async def post_pair_exchange(
    payload: PairExchangeRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> dict[str, Any]:
    """Exchange a single-use OTP (`XXXX-XXXX`) for a long-lived `mkd_*` device token."""
    settings_dict, agent = _resolve_settings_and_agent(container)
    client_ip = _resolve_client_ip(request)
    try:
        return await RemoteDeviceService.exchange_pair_challenge(
            otp_code=payload.otp_code,
            device_name=payload.device_name,
            platform_name=payload.platform,
            client_ip=client_ip,
            public_key_b64=payload.public_key_b64,
            settings=settings_dict,
            agent=agent,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PermissionError as exc:
        msg = str(exc)
        status = 429 if "temporarily locked" in msg else 401
        raise HTTPException(status_code=status, detail=msg) from exc


@router.get(
    "/devices",
    response_model=PairedDevicesListResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def get_paired_devices(request: Request) -> dict[str, Any]:
    """List all active paired mobile and remote desktop devices."""
    _ = request
    return {"devices": await RemoteDeviceService.list_devices()}


@router.delete(
    "/devices/{device_id}",
    response_model=ActionStatusResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def delete_paired_device(device_id: str, request: Request) -> dict[str, Any]:
    """Revoke a paired device token and close its 4 WebSocket channels immediately."""
    _ = request
    try:
        return await RemoteDeviceService.revoke_device(device_id=device_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/devices/push-token",
    response_model=ActionStatusResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def post_device_push_token(payload: PushTokenRequest, request: Request) -> dict[str, Any]:
    """Register or update the calling paired device's FCM push token."""
    device_id = str(getattr(request.state, "device_id", None) or "")
    try:
        return await RemoteDeviceService.register_push_token(
            device_id=device_id,
            push_token=payload.push_token,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/tunnel/status",
    response_model=TunnelStatusResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def get_tunnel_status(request: Request) -> dict[str, Any]:
    """Return current LAN ECDSA pin, Windows firewall profile, Tailscale, and Cloudflare status."""
    return await RemoteDeviceService.get_tunnel_status(port=_resolve_request_port(request))


@router.post(
    "/tunnel/configure",
    response_model=TunnelStatusResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def post_tunnel_configure(payload: TunnelConfigureRequest, request: Request) -> dict[str, Any]:
    """Configure local pinned LAN HTTPS, Tailscale Serve, or Cloudflare Named Tunnel token."""
    try:
        return await RemoteDeviceService.configure_tunnel(
            enable_lan_tls=payload.enable_lan_tls,
            enable_tailscale_serve=payload.enable_tailscale_serve,
            cloudflare_tunnel_token=payload.cloudflare_tunnel_token,
            port=_resolve_request_port(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post(
    "/config/export-sync",
    response_model=ConfigSyncBundleResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def post_export_config_sync(request: Request) -> dict[str, Any]:
    """Export allowlist-filtered configuration & strategy files from this node."""
    from monika.interfaces.dashboard.routes import config as config_mod

    _ = request
    return await NodeCoordinationService.export_sync_bundle(settings_path=config_mod._resolve_settings_path())


@router.post(
    "/config/apply-sync",
    response_model=ApplyConfigSyncResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def post_apply_config_sync(payload: ApplyConfigSyncRequest, request: Request) -> dict[str, Any]:
    """Validate and atomically apply an incoming allowlist-filtered sync bundle (`G45`)."""
    from monika.interfaces.dashboard.routes import config as config_mod

    _ = request
    return await NodeCoordinationService.apply_sync_bundle(
        settings_patch=payload.bundle.settings_patch,
        markdown_files=payload.bundle.markdown_files,
        dry_run=payload.dry_run,
        settings_path=config_mod._resolve_settings_path(),
    )


__all__ = ["remote_devices_router", "router"]
