"""
File: core/config/protected_env_catalog.py
CredentialEnvSpec dataclass and Host-Protected read-only .env variable catalog.

Host-protected variables (infrastructure, auth, path, SSRF-sensitive, and cryptographic
trust anchors) are surfaced strictly as Read-Only status (full-masked, zero suffix leak)
in the Dashboard Settings UI.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CredentialInputKind = Literal["secret", "key_pool", "text", "number"]
CredentialCategory = Literal[
    "llm",
    "broker",
    "search_data",
    "notifications",
    "social_workspace",
    "system_protected",
]


@dataclass(frozen=True)
class CredentialEnvSpec:
    key: str
    category: CredentialCategory
    group: str
    label: str
    description: str
    input_kind: CredentialInputKind = "secret"
    doc_url: str | None = None
    is_sensitive: bool = True
    read_only: bool = False
    protection_reason: str | None = None
    allowed_url_hosts: tuple[str, ...] = ()


PROTECTED_SYSTEM_ENV_SPECS: tuple[CredentialEnvSpec, ...] = (
    CredentialEnvSpec(
        key="DATABASE_URL",
        category="system_protected",
        group="Core & Storage",
        label="Database Connection URL",
        description="Primary PostgreSQL / SQLite connection string.",
        read_only=True,
        protection_reason="Host-locked: prevents redirecting ledger storage from the browser.",
    ),
    CredentialEnvSpec(
        key="PAPER_TRADING_MODE",
        category="system_protected",
        group="Safety & Live Locks",
        label="Paper Trading Startup Flag",
        description="Startup paper-mode guardrail (live requires CLI --mode live --confirm-live).",
        read_only=True,
        protection_reason="Safety lock: cannot be toggled via browser API.",
    ),
    CredentialEnvSpec(
        key="MT5_EXPECTED_TRADE_MODE",
        category="system_protected",
        group="Safety & Live Locks",
        label="MT5 Expected Trade Mode",
        description="Verifies MT5 terminal matches expected 'demo' or 'real' mode.",
        read_only=True,
        protection_reason="Safety lock: prevents weakening live-account mismatch protection.",
    ),
    CredentialEnvSpec(
        key="MONIKA_ORDER_SIGNING_SECRET",
        category="system_protected",
        group="Cryptographic Trust Anchors",
        label="Live Order Signing Secret",
        description="HMAC-SHA256 secret signing live order previews and authorizations.",
        read_only=True,
        protection_reason="Trust anchor: edit directly in host .env to prevent browser signing forgery.",
    ),
    CredentialEnvSpec(
        key="DASHBOARD_API_KEY",
        category="system_protected",
        group="Dashboard Authentication",
        label="Dashboard Admin API Key",
        description="Primary Admin authentication key for remote dashboard access.",
        read_only=True,
        protection_reason="Auth lock: prevents accidental browser lockout or key hijacking.",
    ),
    CredentialEnvSpec(
        key="DASHBOARD_API_KEYS",
        category="system_protected",
        group="Dashboard Authentication",
        label="Dashboard Multi-Role RBAC Keys",
        description="Role-scoped Admin/Operator/Viewer dashboard token list.",
        read_only=True,
        protection_reason="Auth lock: managed on host .env.",
    ),
    CredentialEnvSpec(
        key="DASHBOARD_ELEVATE_PIN",
        category="system_protected",
        group="Dashboard Authentication",
        label="Safe-Mode Elevation PIN",
        description="Optional PIN required to restore Admin privileges from Safe Mode.",
        read_only=True,
        protection_reason="Auth lock: managed on host .env.",
    ),
    CredentialEnvSpec(
        key="MONIKA_VAULT_KEY",
        category="system_protected",
        group="Cryptographic Trust Anchors",
        label="Encrypted Vault Master Key",
        description="32-byte base64 key encrypting local credential/cookie vault storage.",
        read_only=True,
        protection_reason="Encryption root: rotating from browser would invalidate existing vault data.",
    ),
    CredentialEnvSpec(
        key="MONIKA_MANDATE_SECRET",
        category="system_protected",
        group="Cryptographic Trust Anchors",
        label="Mandate Signing Secret",
        description="HMAC secret verifying signed operator mandates.",
        read_only=True,
        protection_reason="Trust anchor: managed directly in host .env.",
    ),
    CredentialEnvSpec(
        key="MONIKA_AUDIT_SECRET",
        category="system_protected",
        group="Cryptographic Trust Anchors",
        label="Audit Ledger HMAC Secret",
        description="Cryptographic key sealing immutable activity/audit logs.",
        read_only=True,
        protection_reason="Audit integrity: cannot be rotated via Web UI.",
    ),
    CredentialEnvSpec(
        key="ACP_AUTH_TOKEN",
        category="system_protected",
        group="Dashboard Authentication",
        label="ACP Server Auth Token",
        description="Authentication token protecting the Agent Client Protocol endpoint.",
        read_only=True,
        protection_reason="Auth lock: managed directly in host .env.",
    ),
    CredentialEnvSpec(
        key="MONIKA_ENABLE_WEB_PTY",
        category="system_protected",
        group="Host & Runtime Paths",
        label="Web PTY Shell Toggle",
        description="Controls whether the browser OS PTY terminal is enabled.",
        read_only=True,
        protection_reason="Privilege lock: prevents enabling OS shell access from the browser.",
    ),
    CredentialEnvSpec(
        key="MT5_PATH",
        category="system_protected",
        group="Host & Runtime Paths",
        label="MT5 Terminal Executable Path",
        description="Filesystem path to MetaTrader 5 terminal64.exe.",
        read_only=True,
        protection_reason="Executable path: host-managed to prevent arbitrary binary launch.",
    ),
    CredentialEnvSpec(
        key="GOOGLE_APPLICATION_CREDENTIALS",
        category="system_protected",
        group="Host & Runtime Paths",
        label="Google Service Account JSON Path",
        description="Host filesystem path to Google service account credentials JSON.",
        read_only=True,
        protection_reason="Filesystem path: host-managed to prevent path traversal.",
    ),
    CredentialEnvSpec(
        key="OBSIDIAN_VAULT_PATH",
        category="system_protected",
        group="Host & Runtime Paths",
        label="Obsidian Vault Path",
        description="Host filesystem path for Obsidian markdown journaling.",
        read_only=True,
        protection_reason="Filesystem path: host-managed outside browser write scope.",
    ),
    CredentialEnvSpec(
        key="EXCEL_JOURNAL_PATH",
        category="system_protected",
        group="Host & Runtime Paths",
        label="Excel Journal File Path",
        description="Host filesystem path for Excel trade workbook exports.",
        read_only=True,
        protection_reason="Filesystem path: host-managed outside browser write scope.",
    ),
    CredentialEnvSpec(
        key="POSTGRES_PASSWORD",
        category="system_protected",
        group="Core & Storage",
        label="Docker PostgreSQL Password",
        description="Password for optional local Docker Compose PostgreSQL service.",
        read_only=True,
        protection_reason="Infrastructure secret: managed alongside DATABASE_URL in host .env.",
    ),
    CredentialEnvSpec(
        key="EXECUTION_SERVICE_URL",
        category="system_protected",
        group="Network & Proxy Endpoints",
        label="Remote Execution Service URL",
        description="Base URL for optional remote execution service.",
        read_only=True,
        protection_reason="SSRF guard: outbound endpoint URLs are managed in host .env.",
    ),
    CredentialEnvSpec(
        key="TELEGRAM_PROXY",
        category="system_protected",
        group="Network & Proxy Endpoints",
        label="Telegram Proxy URL",
        description="Optional SOCKS5/HTTPS proxy for Telegram bot traffic.",
        read_only=True,
        protection_reason="SSRF guard: network proxy routes are managed in host .env.",
    ),
)

PROTECTED_SPEC_BY_KEY: dict[str, CredentialEnvSpec] = {spec.key: spec for spec in PROTECTED_SYSTEM_ENV_SPECS}

__all__ = [
    "CredentialCategory",
    "CredentialEnvSpec",
    "CredentialInputKind",
    "PROTECTED_SPEC_BY_KEY",
    "PROTECTED_SYSTEM_ENV_SPECS",
]
