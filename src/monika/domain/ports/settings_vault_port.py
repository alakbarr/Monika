# ==============================================================================
# File: domain/ports/settings_vault_port.py
# Description: Domain Port for Settings Runtime Sync, Model Probes, MCP & Cookie Vault
# ==============================================================================

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from pathlib import Path
from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class SettingsRuntimeOpsPort(Protocol):
    """Domain boundary isolating Dashboard Settings, MCP Client, Model Probe & Cookie Vault ops."""

    def refresh_llm_runtime_on_credential_change(self, *, settings: Mapping[str, object]) -> None: ...

    def register_vault_secret(self, value: str) -> None: ...

    def test_llm_model(
        self,
        *,
        model_id: str,
        settings: Mapping[str, object],
        timeout_seconds: float = 15.0,
    ) -> Awaitable[dict[str, object]]: ...

    def get_mcp_clients_status(self, *, settings: Mapping[str, object]) -> dict[str, dict[str, object]]: ...

    def reload_mcp_clients(
        self,
        *,
        settings: Mapping[str, object],
        initialize_enabled: bool = False,
    ) -> Awaitable[int]: ...

    def test_mcp_client(
        self,
        *,
        server_name: str,
        server_cfg: Mapping[str, object],
        timeout_seconds: float = 10.0,
    ) -> Awaitable[dict[str, object]]: ...

    def normalize_and_write_cookies(
        self,
        *,
        target_path: Path,
        raw_cookies: object,
        default_domain: str,
    ) -> dict[str, object]: ...

    def inspect_cookie_file(self, *, target_path: Path) -> dict[str, object]: ...

    def get_budget_status(self, *, settings: Mapping[str, object]) -> Awaitable[dict[str, object]]: ...

    def clear_budget_pause(self, *, bucket: Optional[str] = None) -> Awaitable[None]: ...


__all__ = ["SettingsRuntimeOpsPort"]
