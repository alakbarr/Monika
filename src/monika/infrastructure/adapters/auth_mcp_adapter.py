# ==============================================================================
# File: infrastructure/adapters/auth_mcp_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #8 (AuthAndMcpPort)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Optional

from monika.domain.ports.auth_mcp_port import (
    AlphaCatalogPort,
    AuthAndMcpPort,
    AuthProviderStatus,
    BrowserPageResult,
    GraphCheckpointPort,
    HttpFetchResult,
    LspSymbolLocation,
    McpToolInvocationResult,
)
from monika.infrastructure.auth.oauth_store import (
    get_oauth_accounts,
    get_oauth_tokens,
    get_token_expiry_timestamp,
    is_token_expiring,
    list_authenticated_providers,
)
from monika.infrastructure.catalogs.alpha_catalog_loader import AlphaCatalogLoader
from monika.infrastructure.lsp.lsp_service import get_lsp_service
from monika.infrastructure.mcp.client import McpClientManager
from monika.infrastructure.network.http_client_factory import HttpClientFactory

if TYPE_CHECKING:
    from monika.infrastructure.graph.checkpointers.sqlite_checkpointer import (
        SqliteCheckpointSaver as _SqliteCheckpointSaverType,
    )

get_playwright_browser_controller: Any = None
SqliteCheckpointSaver: Any = None


def _resolve_sqlite_checkpoint_saver() -> Any:
    if SqliteCheckpointSaver is not None:
        return SqliteCheckpointSaver
    from monika.infrastructure.graph.checkpointers.sqlite_checkpointer import SqliteCheckpointSaver as _Saver

    return _Saver


def _resolve_playwright_controller() -> Any:
    if get_playwright_browser_controller is not None:
        return get_playwright_browser_controller()
    from monika.infrastructure.browser.playwright_controller import get_playwright_browser_controller as _getter

    return _getter()


class FileAlphaCatalogAdapter(AlphaCatalogPort):
    """Concrete AlphaCatalogPort wrapping AlphaCatalogLoader without exposing disk I/O to domain."""

    def load_catalog_dict(self, catalog_path: Optional[Path] = None) -> dict[str, object]:
        raw = AlphaCatalogLoader.load_catalog_dict(catalog_path=catalog_path)
        return {str(k): v for k, v in raw.items()}

    def hydrate_factor_registry(self, catalog_path: Optional[Path] = None) -> int:
        return int(AlphaCatalogLoader.hydrate_factor_registry(catalog_path=catalog_path))

    def read_factor_source(self, file_path: Path) -> str:
        return AlphaCatalogLoader.read_factor_source(file_path)

    def discover_factor_sources(self, factors_dir: Path) -> list[tuple[Path, str]]:
        return AlphaCatalogLoader.discover_factor_sources(factors_dir)

    def load_factor_compute(self, module_name: str, file_path: Path) -> object:
        return AlphaCatalogLoader.load_factor_compute(module_name, file_path)


class DurableGraphCheckpointAdapter(GraphCheckpointPort):
    """Concrete GraphCheckpointPort encapsulating durable SQLite graph checkpoint persistence."""

    def __init__(self, saver: Optional["_SqliteCheckpointSaverType"] = None) -> None:
        self._saver = saver

    def _get_saver(self) -> Any:
        if self._saver is None:
            self._saver = _resolve_sqlite_checkpoint_saver()()
        return self._saver

    async def prune_checkpoints(
        self,
        *,
        max_threads: int = 50,
        retention_days: Optional[int] = 3,
    ) -> int:
        return int(
            await self._get_saver().aprune_disk_checkpoints(
                max_threads=max_threads,
                retention_days=retention_days,
            )
        )

    async def has_checkpoint(self, thread_id: str) -> bool:
        tup = await self._get_saver().aget_tuple({"configurable": {"thread_id": thread_id}})
        return tup is not None


class InfrastructureAuthMcpAdapter(AuthAndMcpPort):
    """Concrete typed AuthAndMcpPort wrapping OAuth store, MCP, checkpoints, browser, LSP, HTTP, and catalogs."""

    def __init__(
        self,
        *,
        checkpoints_port: Optional[GraphCheckpointPort] = None,
        alpha_catalog_port: Optional[AlphaCatalogPort] = None,
        mcp_manager: Optional[McpClientManager] = None,
        http_factory: Optional[HttpClientFactory] = None,
    ) -> None:
        self._checkpoints = checkpoints_port or DurableGraphCheckpointAdapter()
        self._alpha_catalog = alpha_catalog_port or FileAlphaCatalogAdapter()
        self._mcp_manager = mcp_manager
        self._http_factory = http_factory

    def get_auth_status(self, provider: str) -> AuthProviderStatus:
        tokens = get_oauth_tokens(provider)
        accounts = get_oauth_accounts(provider)
        if not tokens:
            return AuthProviderStatus(
                provider=provider,
                authenticated=bool(accounts),
                account_count=len(accounts),
            )
        expiry = get_token_expiry_timestamp(tokens)
        return AuthProviderStatus(
            provider=provider,
            authenticated=True,
            expiring_soon=bool(is_token_expiring(tokens)),
            expires_at_epoch=expiry,
            account_count=max(len(accounts), 1),
        )

    def list_authenticated_providers(self) -> list[str]:
        return list(list_authenticated_providers())

    async def invoke_mcp_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Mapping[str, object],
    ) -> McpToolInvocationResult:
        mgr = self._mcp_manager or McpClientManager.get_instance()
        try:
            res = await mgr.call_tool(server_name, tool_name, dict(arguments))
            err = res.get("error") if isinstance(res, dict) else None
            payload = {str(k): v for k, v in res.items()} if isinstance(res, dict) else {}
            content = str(res.get("content", res)) if isinstance(res, dict) else str(res)
            return McpToolInvocationResult(
                succeeded=err is None,
                content=content,
                payload=payload,
                error=str(err) if err is not None else None,
            )
        except Exception as exc:
            return McpToolInvocationResult(succeeded=False, error=str(exc))

    async def navigate_browser(
        self,
        session_id: str,
        url: str,
    ) -> BrowserPageResult:
        controller = _resolve_playwright_controller()
        try:
            snap = await controller.navigate(session_id, url)
            return BrowserPageResult(
                url=str(snap.url),
                title=str(snap.title),
                text_content=str(snap.text_excerpt),
                succeeded=True,
            )
        except Exception as exc:
            return BrowserPageResult(url=url, title="", text_content="", succeeded=False, error=str(exc))

    async def query_lsp(
        self,
        operation: str,
        file_path: Path,
        *,
        line: int = 1,
        character: int = 0,
    ) -> list[LspSymbolLocation]:
        svc = get_lsp_service()
        result = await svc.query(operation, file_path, line=line, character=character)
        locations: list[LspSymbolLocation] = []
        for item in result.locations:
            locations.append(
                LspSymbolLocation(
                    file_path=str(item.get("file") or item.get("path") or ""),
                    line=int(item.get("line") or 0),
                    character=int(item.get("character") or 0),
                    preview=str(item.get("preview") or item.get("text") or ""),
                )
            )
        return locations

    async def fetch_public_url(
        self,
        url: str,
        *,
        timeout_seconds: float = 15.0,
    ) -> HttpFetchResult:
        factory = self._http_factory or HttpClientFactory.get_instance()
        try:
            status_code, _content_type, body = await factory.fetch_public_url(
                url,
                timeout_seconds=timeout_seconds,
            )
            return HttpFetchResult(
                status_code=int(status_code),
                body_text=body.decode("utf-8", errors="replace"),
                succeeded=200 <= int(status_code) < 400,
            )
        except Exception as exc:
            return HttpFetchResult(status_code=0, body_text="", succeeded=False, error=str(exc))

    @property
    def checkpoints(self) -> GraphCheckpointPort:
        return self._checkpoints

    @property
    def alpha_catalog(self) -> AlphaCatalogPort:
        return self._alpha_catalog


__all__ = [
    "DurableGraphCheckpointAdapter",
    "FileAlphaCatalogAdapter",
    "InfrastructureAuthMcpAdapter",
]
