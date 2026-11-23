# ==============================================================================
# File: domain/ports/auth_mcp_port.py
# ==============================================================================

"""
Canonical Domain Port #8: Auth, MCP, Graph Checkpointing, Browser, LSP, HTTP & Catalog Port.

Defines strictly typed protocols and immutable DTOs for external OAuth token state,
MCP server tools, persistence-agnostic graph checkpointing, headless browser fetches,
language-server queries, SSRF-guarded HTTP fetches, and static alpha factor catalog loading.
Pure error taxonomy classification lives in `monika.core.errors.taxonomy`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class AuthProviderStatus:
    """Typed OAuth authentication state for an external model/service provider."""

    provider: str
    authenticated: bool
    expiring_soon: bool = False
    expires_at_epoch: Optional[float] = None
    account_count: int = 0


@dataclass(frozen=True)
class McpToolInvocationResult:
    """Typed outcome of invoking an external MCP server tool."""

    succeeded: bool
    content: str = ""
    payload: dict[str, object] = field(default_factory=dict)
    error: Optional[str] = None


@dataclass(frozen=True)
class BrowserPageResult:
    """Typed snapshot returned from a headless browser navigation."""

    url: str
    title: str
    text_content: str
    succeeded: bool
    error: Optional[str] = None


@dataclass(frozen=True)
class LspSymbolLocation:
    """Typed file location returned by an LSP or AST code query."""

    file_path: str
    line: int
    character: int
    preview: str = ""


@dataclass(frozen=True)
class HttpFetchResult:
    """Typed response from an SSRF-checked outbound public HTTP request."""

    status_code: int
    body_text: str
    succeeded: bool
    error: Optional[str] = None


@runtime_checkable
class AlphaCatalogPort(Protocol):
    """Typed port for loading static alpha factor catalogs and sources without direct domain disk I/O."""

    def load_catalog_dict(self, catalog_path: Optional[Path] = None) -> dict[str, object]:
        """Load compiled alpha factor catalog payload."""
        ...

    def hydrate_factor_registry(self, catalog_path: Optional[Path] = None) -> int:
        """Populate domain FactorRegistry from catalog storage and return loaded count."""
        ...

    def read_factor_source(self, file_path: Path) -> str:
        """Read UTF-8 Python source text of a factor module from disk."""
        ...

    def discover_factor_sources(self, factors_dir: Path) -> list[tuple[Path, str]]:
        """Discover non-dunder `.py` factor files under `factors_dir` and return `(path, source)` pairs."""
        ...

    def load_factor_compute(self, module_name: str, file_path: Path) -> object:
        """Dynamically load a factor module from `file_path` and return its `compute` callable."""
        ...


@runtime_checkable
class GraphCheckpointPort(Protocol):
    """Persistence-agnostic port for pruning and inspecting durable graph execution checkpoints."""

    async def prune_checkpoints(
        self,
        *,
        max_threads: int = 50,
        retention_days: Optional[int] = 3,
    ) -> int:
        """Prune old durable graph checkpoints and return deleted count."""
        ...

    async def has_checkpoint(self, thread_id: str) -> bool:
        """Return True if a persisted checkpoint exists for `thread_id`."""
        ...


@runtime_checkable
class AuthAndMcpPort(Protocol):
    """Canonical typed gateway for OAuth status, MCP calls, checkpoints, browser, LSP, HTTP, and catalogs."""

    def get_auth_status(self, provider: str) -> AuthProviderStatus:
        """Inspect OAuth authentication and expiry state for `provider`."""
        ...

    def list_authenticated_providers(self) -> list[str]:
        """Return names of all currently authenticated OAuth providers."""
        ...

    async def invoke_mcp_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Mapping[str, object],
    ) -> McpToolInvocationResult:
        """Execute a tool exposed by a configured external MCP server."""
        ...

    async def navigate_browser(
        self,
        session_id: str,
        url: str,
    ) -> BrowserPageResult:
        """Navigate a managed headless browser session to `url` and capture text."""
        ...

    async def query_lsp(
        self,
        operation: str,
        file_path: Path,
        *,
        line: int = 1,
        character: int = 0,
    ) -> list[LspSymbolLocation]:
        """Execute a language-server code intelligence query (`definition`, `references`, `symbols`)."""
        ...

    async def fetch_public_url(
        self,
        url: str,
        *,
        timeout_seconds: float = 15.0,
    ) -> HttpFetchResult:
        """Perform an SSRF-validated outbound HTTP GET request."""
        ...

    @property
    def checkpoints(self) -> GraphCheckpointPort:
        """Durable graph execution checkpoint maintenance port."""
        ...

    @property
    def alpha_catalog(self) -> AlphaCatalogPort:
        """Static alpha factor catalog loader port."""
        ...


__all__ = [
    "AlphaCatalogPort",
    "AuthAndMcpPort",
    "AuthProviderStatus",
    "BrowserPageResult",
    "GraphCheckpointPort",
    "HttpFetchResult",
    "LspSymbolLocation",
    "McpToolInvocationResult",
]
