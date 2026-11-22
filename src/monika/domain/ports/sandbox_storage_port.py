# ==============================================================================
# File: domain/ports/sandbox_storage_port.py
# ==============================================================================

"""
Canonical Domain Port #7: Sandbox, Storage & Neural ML Runtime Port.

Unifies container/PTY/Win32-Job sandboxes, redacted artifact SpillStore,
workspace trade journaling, cryptographic audit ledger, and TimesFM ML runtime.
"""

from __future__ import annotations

from typing import Any, Optional, Protocol, runtime_checkable


@runtime_checkable
class SandboxAndStoragePort(Protocol):
    """Canonical gateway for sandboxes, artifact storage, workspace journaling, and ML sidecars."""

    def get_docker_backend_class(self) -> Any:
        """Return DockerTerminalBackend class."""
        ...

    def get_pty_bridge_manager(self) -> Any:
        """Return singleton PtyBridgeManager."""
        ...

    def get_pty_query_responder_class(self) -> Any:
        """Return PtyQueryResponder class."""
        ...

    def get_win32_job_facade(self) -> Any:
        """Return Win32 Job Object confinement helpers."""
        ...

    def get_spill_store_facade(self) -> Any:
        """Return canonical SpillStore, SpillRef, get_spill_store, encode_safe_segment, get_default_spill_dir."""
        ...

    def get_journal_helper(self) -> Any:
        """Return workspace trade journal recording helper."""
        ...

    def get_crypto_audit_ledger(self) -> Any:
        """Return CryptographicAuditLedger class/instance."""
        ...

    def get_timesfm_facade(self) -> Any:
        """Return TimesFMEngine & ensure_timesfm_sidecar_running facade."""
        ...


_SANDBOX_STORAGE_PORT: Optional[SandboxAndStoragePort] = None


def register_sandbox_storage_port(port: SandboxAndStoragePort) -> None:
    """Register the canonical SandboxAndStoragePort from bootstrap."""
    global _SANDBOX_STORAGE_PORT
    _SANDBOX_STORAGE_PORT = port


def get_sandbox_storage_port() -> SandboxAndStoragePort:
    """Return the registered SandboxAndStoragePort (fail-closed if unregistered)."""
    if _SANDBOX_STORAGE_PORT is None:
        raise RuntimeError("SandboxAndStoragePort is not registered in domain.ports.sandbox_storage_port")
    return _SANDBOX_STORAGE_PORT


__all__ = [
    "SandboxAndStoragePort",
    "register_sandbox_storage_port",
    "get_sandbox_storage_port",
]
