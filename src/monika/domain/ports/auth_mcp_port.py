# ==============================================================================
# File: domain/ports/auth_mcp_port.py
# ==============================================================================

"""
Canonical Domain Port #8: Auth, Credentials, MCP, Browser, LSP, Checkpointer & Catalog Port.

Consolidates remaining infrastructure gateways (OAuth/Antigravity bridge auth,
credential error taxonomy, MCP client/dispatcher, SQLite graph checkpointer,
Playwright browser controller, LSP service, HttpClientFactory, AlphaCatalogLoader).
"""

from __future__ import annotations

from typing import Any, Optional, Protocol, runtime_checkable


@runtime_checkable
class AlphaCatalogPort(Protocol):
    """Port for loading static alpha factor catalogs without direct domain disk I/O."""

    def load_factors_json(self) -> Any:
        """Load compiled alpha factors payload."""
        ...

    def load_catalog_entries(self) -> Any:
        """Load structured alpha catalog entries."""
        ...


@runtime_checkable
class AuthAndMcpPort(Protocol):
    """Canonical gateway for auth/OAuth, error taxonomy, MCP, graph checkpointers, browser, LSP, HTTP, catalogs."""

    def get_auth_facade(self) -> Any:
        """Return OAuth & Antigravity CLI/Bridge auth helpers."""
        ...

    def get_error_taxonomy(self) -> Any:
        """Return credential/provider error classifier & taxonomy facade."""
        ...

    def get_mcp_client_manager_class(self) -> Any:
        """Return McpClientManager class."""
        ...

    def get_mcp_dispatcher_class(self) -> Any:
        """Return MonikaMcpDispatcher class."""
        ...

    def get_sqlite_checkpointer_class(self) -> Any:
        """Return SqliteCheckpointSaver class."""
        ...

    def get_browser_controller_facade(self) -> Any:
        """Return Playwright browser controller & BrowserSessionError facade."""
        ...

    def get_lsp_service(self) -> Any:
        """Return LspService singleton."""
        ...

    def get_http_client_factory(self) -> Any:
        """Return HttpClientFactory class."""
        ...

    def get_alpha_catalog_loader(self) -> Any:
        """Return AlphaCatalogLoader class/adapter."""
        ...


_AUTH_MCP_PORT: Optional[AuthAndMcpPort] = None
_ALPHA_CATALOG_LOADER: Any = None


def register_auth_mcp_port(port: AuthAndMcpPort) -> None:
    """Register the canonical AuthAndMcpPort from bootstrap."""
    global _AUTH_MCP_PORT
    _AUTH_MCP_PORT = port


def get_auth_mcp_port() -> AuthAndMcpPort:
    """Return the registered AuthAndMcpPort (fail-closed if unregistered)."""
    if _AUTH_MCP_PORT is None:
        raise RuntimeError("AuthAndMcpPort is not registered in domain.ports.auth_mcp_port")
    return _AUTH_MCP_PORT


def register_alpha_catalog_loader(loader: Any) -> None:
    """Register the AlphaCatalogLoader implementation for domain/application consumers."""
    global _ALPHA_CATALOG_LOADER
    _ALPHA_CATALOG_LOADER = loader


def get_alpha_catalog_loader() -> Any:
    """Return the registered AlphaCatalogLoader (or None if not yet wired)."""
    if _ALPHA_CATALOG_LOADER is not None:
        return _ALPHA_CATALOG_LOADER
    if _AUTH_MCP_PORT is not None:
        return _AUTH_MCP_PORT.get_alpha_catalog_loader()
    return None


__all__ = [
    "AlphaCatalogPort",
    "AuthAndMcpPort",
    "register_auth_mcp_port",
    "get_auth_mcp_port",
    "register_alpha_catalog_loader",
    "get_alpha_catalog_loader",
]
