# ==============================================================================
# File: infrastructure/adapters/model_discovery_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter implementing Domain Port `ModelDiscoveryPort`."""

from __future__ import annotations

import asyncio
from typing import Optional

from monika.core.models.resolver import resolve_route
from monika.core.models.store import ModelCatalogStore
from monika.domain.ports.model_discovery_port import (
    ModelDiscoveryPort,
    ModelProbeResult,
    ProviderDiscoveryResult,
)
from monika.infrastructure.discovery.base import (
    HttpFetcher,
    HttpRequester,
    now_utc_iso,
    safe_http_get_json,
    safe_http_request_json,
)
from monika.infrastructure.discovery.harness_probes import AcpLister, CliRunner
from monika.infrastructure.discovery.runner import run_provider_discovery, smoke_probe_model


class InfrastructureModelDiscoveryAdapter(ModelDiscoveryPort):
    """Bridges `ModelCatalogStore` and multi-protocol probes under `ModelDiscoveryPort`."""

    def __init__(
        self,
        *,
        fetcher: HttpFetcher = safe_http_get_json,
        requester: HttpRequester = safe_http_request_json,
        cli_runner: Optional[CliRunner] = None,
        acp_lister: Optional[AcpLister] = None,
        max_concurrency: int = 6,
    ) -> None:
        self._fetcher = fetcher
        self._requester = requester
        self._cli_runner = cli_runner
        self._acp_lister = acp_lister
        self._max_concurrency = max(1, int(max_concurrency))

    async def discover_provider(
        self,
        provider_id: str,
        *,
        allow_local: Optional[bool] = None,
        include_cli: bool = True,
        timeout: float = 15.0,
    ) -> ProviderDiscoveryResult:
        clean_id = provider_id.strip().lower()
        snap = ModelCatalogStore.get_instance().get_snapshot()
        pspec = snap.provider_index.get(clean_id)
        if pspec is None:
            return ProviderDiscoveryResult(
                provider_id=clean_id,
                status="error",
                models=(),
                fetched_at=now_utc_iso(),
                error=f"unknown_provider:{clean_id}",
            )
        effective = (
            pspec.model_copy(update={"allow_local_endpoint": bool(allow_local)}) if allow_local is not None else pspec
        )
        return await run_provider_discovery(
            effective,
            include_cli=include_cli,
            timeout=timeout,
            fetcher=self._fetcher,
            cli_runner=self._cli_runner,
            acp_lister=self._acp_lister,
        )

    async def discover_all(
        self,
        *,
        provider_ids: Optional[tuple[str, ...]] = None,
        include_cli: bool = True,
        timeout: float = 15.0,
    ) -> dict[str, ProviderDiscoveryResult]:
        snap = ModelCatalogStore.get_instance().get_snapshot()
        if provider_ids is not None:
            targets = [pid.strip().lower() for pid in provider_ids if pid.strip()]
        else:
            targets = [pid for pid in sorted(snap.provider_index) if snap.provider_index[pid].enabled]

        sem = asyncio.Semaphore(self._max_concurrency)

        async def _run_one(pid: str) -> tuple[str, ProviderDiscoveryResult]:
            async with sem:
                res = await self.discover_provider(pid, include_cli=include_cli, timeout=timeout)
                return pid, res

        pairs = await asyncio.gather(*(_run_one(pid) for pid in targets))
        return {pid: res for pid, res in pairs}

    async def probe_model(
        self,
        model_id: str,
        *,
        provider_id: Optional[str] = None,
        timeout: float = 15.0,
    ) -> ModelProbeResult:
        snap = ModelCatalogStore.get_instance().get_snapshot()
        route = resolve_route(model_id, snap, provider_hint=provider_id)
        return await smoke_probe_model(route, requester=self._requester, timeout=timeout)


__all__ = ["InfrastructureModelDiscoveryAdapter"]
