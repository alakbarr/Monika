# ==============================================================================
# File: infrastructure/adapters/sandbox_storage_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #7 (SandboxAndStoragePort)."""

from __future__ import annotations

from typing import Any

from monika.domain.ports.sandbox_storage_port import SandboxAndStoragePort
from monika.infrastructure.ml import timesfm_engine
from monika.infrastructure.sandboxes import docker_backend, pty_bridge, pty_query_responder, win32_job
from monika.infrastructure.storage import crypto_audit_ledger, journal_helper, spill_store


class InfrastructureSandboxStorageAdapter(SandboxAndStoragePort):
    """Concrete SandboxAndStoragePort unifying Docker/PTY/Win32 sandboxes, SpillStore, Journal, and TimesFM."""

    def get_docker_backend_class(self) -> Any:
        return docker_backend.DockerTerminalBackend

    def get_pty_bridge_manager(self) -> Any:
        return pty_bridge.get_pty_bridge_manager()

    def get_pty_query_responder_class(self) -> Any:
        return pty_query_responder.PtyQueryResponder

    def get_win32_job_facade(self) -> Any:
        return win32_job

    def get_spill_store_facade(self) -> Any:
        return spill_store

    def get_journal_helper(self) -> Any:
        return journal_helper

    def get_crypto_audit_ledger(self) -> Any:
        return crypto_audit_ledger.CryptographicAuditLedger

    def get_timesfm_facade(self) -> Any:
        return timesfm_engine


__all__ = ["InfrastructureSandboxStorageAdapter"]
