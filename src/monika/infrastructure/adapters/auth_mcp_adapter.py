# ==============================================================================
# File: infrastructure/adapters/auth_mcp_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #8 (AuthAndMcpPort)."""

from __future__ import annotations

from typing import Any

from monika.domain.ports.auth_mcp_port import AuthAndMcpPort
from monika.infrastructure import auth as auth_pkg
from monika.infrastructure.browser import playwright_controller
from monika.infrastructure.catalogs.alpha_catalog_loader import AlphaCatalogLoader
from monika.infrastructure.credentials import error_taxonomy
from monika.infrastructure.graph.checkpointers.sqlite_checkpointer import SqliteCheckpointSaver
from monika.infrastructure.lsp.lsp_service import get_lsp_service
from monika.infrastructure.mcp.client import McpClientManager
from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher
from monika.infrastructure.network.http_client_factory import HttpClientFactory


class InfrastructureAuthMcpAdapter(AuthAndMcpPort):
    """Concrete AuthAndMcpPort unifying auth, error taxonomy, MCP, checkpointers, browser, LSP, HTTP, catalogs."""

    def get_auth_facade(self) -> Any:
        return auth_pkg

    def get_error_taxonomy(self) -> Any:
        return error_taxonomy

    def get_mcp_client_manager_class(self) -> Any:
        return McpClientManager

    def get_mcp_dispatcher_class(self) -> Any:
        return MonikaMcpDispatcher

    def get_sqlite_checkpointer_class(self) -> Any:
        return SqliteCheckpointSaver

    def get_browser_controller_facade(self) -> Any:
        return playwright_controller

    def get_lsp_service(self) -> Any:
        return get_lsp_service()

    def get_http_client_factory(self) -> Any:
        return HttpClientFactory

    def get_alpha_catalog_loader(self) -> Any:
        return AlphaCatalogLoader


__all__ = ["InfrastructureAuthMcpAdapter"]
