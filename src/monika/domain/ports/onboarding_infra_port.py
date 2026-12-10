"""Domain ports for S1-C native onboarding, EA installation, remote TLS/tunnels, and tier upgrades.

Strictly pure domain protocols and immutable DTOs (zero infrastructure imports, zero `Any`,
and zero infrastructure-specific identifier leakage).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional, Protocol, runtime_checkable

NetworkProfileType = Literal["private", "public", "unknown"]


@dataclass(frozen=True)
class TerminalCandidateDTO:
    """Discovered local broker terminal installation & EA verification snapshot."""

    data_dir: str
    install_dir: str
    terminal_exe: str
    experts_dir: str
    ea_installed: bool
    ea_sha256_match: bool


@dataclass(frozen=True)
class EaInstallResultDTO:
    """Outcome of installing and verifying the watchdog Expert Advisor binary."""

    installed: bool
    target_path: str
    sha256: str
    ea_heartbeat_alive: bool
    ea_magic_match: bool
    message: str


@dataclass(frozen=True)
class EaCompileResultDTO:
    """Outcome of conditional or forced MQL5 EA headless compilation."""

    compiled: bool
    skipped_up_to_date: bool
    source_path: str
    output_binary: Optional[str]
    binary_sha256: str
    editor_path: Optional[str]
    log: str
    message: str


@dataclass(frozen=True)
class TerminalSyncItemDTO:
    """Per-terminal deployment and safe restart outcome during EA sync."""

    data_dir: str
    terminal_exe: str
    ex5_updated: bool
    mq5_updated: bool
    sha256: str
    restarted: bool
    restart_skipped_reason: str
    ea_heartbeat_alive: bool
    ea_magic_match: bool
    message: str


@dataclass(frozen=True)
class EaSyncResultDTO:
    """Aggregate result of compiling, deploying, and safely restarting MT5 terminals."""

    compile_result: Optional[EaCompileResultDTO]
    terminals: tuple[TerminalSyncItemDTO, ...]
    any_updated: bool
    any_restarted: bool
    message: str


@dataclass(frozen=True)
class TunnelStatusDTO:
    """Current status across local pinned LAN HTTPS, Tailscale, and Cloudflare transports."""

    lan_enabled: bool
    lan_url: Optional[str]
    lan_cert_pin: Optional[str]
    lan_network_profile: NetworkProfileType
    tailscale_installed: bool
    tailscale_connected: bool
    tailscale_ip: Optional[str]
    tailscale_https_url: Optional[str]
    cloudflare_enabled: bool
    cloudflare_url: Optional[str]


@dataclass(frozen=True)
class TierUpgradeResultDTO:
    """Deterministic result of Trial-to-Full storage & configuration upgrade."""

    upgraded: bool
    backup_path: str
    backup_sha256: str
    tables_migrated: int
    rows_migrated: int
    sequences_reset: int
    tsvectors_recomputed: int
    warnings: tuple[str, ...] = ()


@runtime_checkable
class BrokerEaInstallerPort(Protocol):
    """Port for zero-guess broker terminal discovery and atomic EA installation."""

    def discover_terminals(
        self,
        *,
        search_root: Optional[Path] = None,
        bundled_ea_path: Optional[Path] = None,
    ) -> tuple[TerminalCandidateDTO, ...]:
        """Scan broker terminal data directories and inspect EA binary SHA-256 parity."""
        ...

    def install_ea(
        self,
        *,
        terminal_data_dir: str,
        magic_number: Optional[int] = None,
        bundled_ea_path: Optional[Path] = None,
        common_files_dir: Optional[Path] = None,
    ) -> EaInstallResultDTO:
        """Atomically copy the EA binary, verify SHA-256, and check heartbeat telemetry."""
        ...

    def check_ea_heartbeat(
        self,
        *,
        common_files_dir: Optional[Path] = None,
        expected_magic: Optional[int] = None,
    ) -> tuple[bool, bool]:
        """Inspect EA heartbeat freshness and magic-number parity without side effects."""
        ...

    def compile_ea_if_needed(
        self,
        *,
        source_path: Optional[Path] = None,
        force: bool = False,
        mt5_path: Optional[str] = None,
        stamp_path: Optional[Path] = None,
    ) -> EaCompileResultDTO:
        """Compile `.mq5` -> `.ex5` with fail-closed log verification when outdated or forced."""
        ...

    def sync_and_deploy_ea(
        self,
        *,
        source_path: Optional[Path] = None,
        bundled_ea_path: Optional[Path] = None,
        search_root: Optional[Path] = None,
        common_files_dir: Optional[Path] = None,
        compile_if_needed: bool = True,
        force_compile: bool = False,
        auto_restart: bool = True,
        allow_restart_with_open_positions: bool = False,
        magic_number: Optional[int] = None,
        mt5_path: Optional[str] = None,
        mt5_account: Optional[int] = None,
        mt5_password: Optional[str] = None,
        mt5_server: Optional[str] = None,
    ) -> EaSyncResultDTO:
        """Compile if needed, atomically sync EA files to terminals, and safely restart if updated."""
        ...


@runtime_checkable
class RemoteTunnelPort(Protocol):
    """Port for ECDSA P-256 LAN TLS identity, Tailscale probe, and Cloudflare tunnel setup."""

    def ensure_lan_tls_identity(
        self,
        *,
        hostnames: Optional[tuple[str, ...]] = None,
        ips: Optional[tuple[str, ...]] = None,
    ) -> tuple[Path, Path, str]:
        """Ensure an ECDSA P-256 certificate exists and return `(cert_path, key_path, pin_43)`."""
        ...

    def get_cert_pin_sha256(self) -> Optional[str]:
        """Return the 43-char Base64URL SHA-256 certificate fingerprint if available."""
        ...

    def get_status(self, *, port: int = 8000) -> TunnelStatusDTO:
        """Collect current LAN, Tailscale, and Cloudflare remote transport diagnostics."""
        ...

    def configure(
        self,
        *,
        enable_lan_tls: Optional[bool] = None,
        enable_tailscale_serve: Optional[bool] = None,
        cloudflare_tunnel_token: Optional[str] = None,
        port: int = 8000,
    ) -> TunnelStatusDTO:
        """Update remote transport settings safely and return updated diagnostics."""
        ...


@runtime_checkable
class TierMigrationPort(Protocol):
    """Port for deterministic Trial (SQLite) to Full (PostgreSQL 16) tier upgrades."""

    async def upgrade_trial_to_full(
        self,
        *,
        target_database_url: Optional[str] = None,
        dry_run: bool = False,
    ) -> TierUpgradeResultDTO:
        """Migrate schema, data, FTS vectors, and sequences atomically with full parity check."""
        ...


__all__ = [
    "BrokerEaInstallerPort",
    "EaCompileResultDTO",
    "EaInstallResultDTO",
    "EaSyncResultDTO",
    "NetworkProfileType",
    "RemoteTunnelPort",
    "TerminalCandidateDTO",
    "TerminalSyncItemDTO",
    "TierMigrationPort",
    "TierUpgradeResultDTO",
    "TunnelStatusDTO",
]
