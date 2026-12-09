"""Pydantic schemas for S1-C guided onboarding wizard and Trial-to-Full upgrade."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class Mt5TerminalCandidate(ResponseSchema):
    """Detected MetaTrader 5 installation directory and EA checksum verification state."""

    data_dir: str
    install_dir: str = ""
    terminal_exe: str = ""
    experts_dir: str = ""
    ea_installed: bool = False
    ea_sha256_match: bool = False


class Mt5TerminalsResponse(ResponseSchema):
    """List of locally discovered MetaTrader 5 data folders."""

    terminals: List[Mt5TerminalCandidate] = Field(default_factory=list)


class OnboardingStatusResponse(ResponseSchema):
    """Full readiness snapshot driving the post-install guided Onboarding Hub."""

    standby_mode: bool = False
    ai_ready: bool = False
    active_providers: List[str] = Field(default_factory=list)
    mt5_terminals: List[Mt5TerminalCandidate] = Field(default_factory=list)
    mt5_connected: bool = False
    algo_trading_enabled: bool = False
    ea_installed: bool = False
    ea_heartbeat_alive: bool = False
    ea_magic_match: bool = False
    paired_devices_count: int = 0
    telegram_ready: bool = False
    trader_profile_ready: bool = False
    installation_tier: Literal["trial", "full"] = "trial"
    deployment_mode: Literal["local", "vps", "remote_only"] = "local"
    paper_trading_enabled: bool = True
    tour_completed: bool = False


class ProbeLlmRequest(BaseSchema):
    """Request to test an LLM API key and optionally reconcile `config/models.yaml`."""

    provider: str = Field(..., min_length=1, max_length=64)
    api_key: str = Field(default="", max_length=512)
    model: Optional[str] = Field(default=None, max_length=128)
    save: bool = True


class ProbeResultResponse(ResponseSchema):
    """Unified probe response for LLM provider and Telegram connectivity checks."""

    ok: bool = False
    latency_ms: float = 0.0
    message: str = ""
    reconciled_disabled_providers: List[str] = Field(default_factory=list)


class ProbeMt5Request(BaseSchema):
    """Request to verify MetaTrader 5 terminal connectivity and credentials."""

    login: int = Field(..., ge=1)
    password: str = Field(..., min_length=1, max_length=256)
    server: str = Field(..., min_length=1, max_length=128)
    terminal_exe: Optional[str] = Field(default=None, max_length=512)
    save: bool = True
    auto_install_ea: bool = True


class Mt5ProbeResponse(ResponseSchema):
    """Structured MetaTrader 5 broker login and AlgoTrading verification result."""

    ok: bool = False
    account_name: Optional[str] = None
    balance: Optional[float] = None
    currency: Optional[str] = None
    algo_trading_enabled: bool = False
    ea_installed: bool = False
    message: str = ""


class InstallEaRequest(BaseSchema):
    """Request to atomically install `AIAgent_EA.ex5` into a MetaTrader data directory."""

    terminal_data_dir: str = Field(..., min_length=1, max_length=512)
    magic_number: Optional[int] = Field(default=None, ge=1)


class EaInstallResponse(ResponseSchema):
    """Outcome of atomic EA copy, SHA-256 check, and live heartbeat check."""

    installed: bool = False
    target_path: str = ""
    sha256: str = ""
    ea_heartbeat_alive: bool = False
    ea_magic_match: bool = False
    message: str = ""


class ProbeTelegramRequest(BaseSchema):
    """Request to test Telegram bot token and admin chat ID."""

    bot_token: str = Field(..., min_length=1, max_length=256)
    admin_chat_id: str = Field(..., min_length=1, max_length=64)
    save: bool = True


class TraderProfileRequest(BaseSchema):
    """Request to save onboarding risk profile and `TRADING_SOUL.md` preferences."""

    risk_preset: Literal["conservative", "balanced", "growth"]
    risk_per_trade_pct: float = Field(..., gt=0.0, le=5.0)
    trading_style: str = Field(..., min_length=1, max_length=128)
    notes: str = Field(default="", max_length=1000)


class CompleteOnboardingRequest(BaseSchema):
    """Request to finalize onboarding and optionally promote standby TradingAgent."""

    mark_tour_completed: bool = False
    promote_engine: bool = True


class OnboardingCompleteResponse(ResponseSchema):
    """Response confirming onboarding persistence and standby-to-active promotion."""

    promoted: bool = False
    standby_mode: bool = False
    startup_warnings: List[str] = Field(default_factory=list)


class UpgradeTierRequest(BaseSchema):
    """Request to run deterministic Trial (SQLite) to Full (PostgreSQL 16) upgrade."""

    target_database_url: Optional[str] = Field(default=None, max_length=1024)
    dry_run: bool = False


class UpgradeTierResponse(ResponseSchema):
    """Deterministic verification summary for Trial-to-Full database migration."""

    upgraded: bool = False
    backup_path: str = ""
    backup_sha256: str = ""
    tables_migrated: int = 0
    rows_migrated: int = 0
    sequences_reset: int = 0
    tsvectors_recomputed: int = 0
    warnings: List[str] = Field(default_factory=list)


__all__ = [
    "CompleteOnboardingRequest",
    "EaInstallResponse",
    "InstallEaRequest",
    "Mt5ProbeResponse",
    "Mt5TerminalCandidate",
    "Mt5TerminalsResponse",
    "OnboardingCompleteResponse",
    "OnboardingStatusResponse",
    "ProbeLlmRequest",
    "ProbeMt5Request",
    "ProbeResultResponse",
    "ProbeTelegramRequest",
    "TraderProfileRequest",
    "UpgradeTierRequest",
    "UpgradeTierResponse",
]
