"""REST API endpoints for S1-C Onboarding Hub probes, EA installation, and Trial-to-Full upgrade."""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from monika.application.services.onboarding_wizard_service import OnboardingWizardService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas.onboarding import (
    CompleteOnboardingRequest,
    EaInstallResponse,
    InstallEaRequest,
    Mt5ProbeResponse,
    Mt5TerminalsResponse,
    OnboardingCompleteResponse,
    OnboardingStatusResponse,
    ProbeLlmRequest,
    ProbeMt5Request,
    ProbeResultResponse,
    ProbeTelegramRequest,
    TraderProfileRequest,
    UpgradeTierRequest,
    UpgradeTierResponse,
)
from monika.interfaces.dashboard.schemas.system import ActionStatusResponse

logger = logging.getLogger("TradingAgent.DashboardAPI.Onboarding")

router = APIRouter(
    prefix="/api/v1/onboarding",
    tags=["Onboarding"],
    dependencies=[Depends(require_owner_dep)],
)
onboarding_router = router


def _resolve_settings_and_agent(container: ServiceContainer) -> tuple[Optional[dict[str, Any]], Any]:
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    raw_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    settings_dict = raw_settings if isinstance(raw_settings, dict) else None
    agent = resolve_container_dependency(eff_container, "trading_agent", get_dashboard_dependency)
    return settings_dict, agent


@router.get("/status", response_model=OnboardingStatusResponse)
async def get_onboarding_status(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> dict[str, Any]:
    """Return full onboarding progress across AI, MT5, EA, pairing, Telegram, and tier."""
    from monika.interfaces.dashboard.routes import config as config_mod

    _ = request
    settings_dict, agent = _resolve_settings_and_agent(container)
    return await OnboardingWizardService.get_status(
        settings=settings_dict,
        agent=agent,
        settings_path=config_mod._resolve_settings_path(),
    )


@router.post("/probe-llm", response_model=ProbeResultResponse)
async def post_probe_llm(
    payload: ProbeLlmRequest,
    request: Request,
) -> dict[str, Any]:
    """Validate an LLM provider credential and auto-reconcile `models.yaml` (`G33`)."""
    from monika.interfaces.dashboard.routes import config as config_mod

    _ = request
    return await OnboardingWizardService.probe_llm(
        provider=payload.provider,
        api_key=payload.api_key,
        model=payload.model,
        save=payload.save,
        settings_path=config_mod._resolve_settings_path(),
    )


@router.get("/mt5-terminals", response_model=Mt5TerminalsResponse)
async def get_mt5_terminals(request: Request) -> dict[str, Any]:
    """List detected MetaTrader 5 installations and EA installation parity."""
    _ = request
    return {"terminals": await OnboardingWizardService.list_mt5_terminals()}


@router.post("/probe-mt5", response_model=Mt5ProbeResponse)
async def post_probe_mt5(
    payload: ProbeMt5Request,
    request: Request,
) -> dict[str, Any]:
    """Probe MetaTrader 5 broker login credentials and optionally install the EA binary."""
    _ = request
    return await OnboardingWizardService.probe_mt5(
        login=payload.login,
        password=payload.password,
        server=payload.server,
        terminal_exe=payload.terminal_exe,
        save=payload.save,
        auto_install_ea=payload.auto_install_ea,
    )


@router.post("/install-ea", response_model=EaInstallResponse)
async def post_install_ea(
    payload: InstallEaRequest,
    request: Request,
) -> dict[str, Any]:
    """Atomically install `AIAgent_EA.ex5` into a MetaTrader 5 terminal data folder."""
    _ = request
    return await OnboardingWizardService.install_ea(
        terminal_data_dir=payload.terminal_data_dir,
        magic_number=payload.magic_number,
    )


@router.post("/probe-telegram", response_model=ProbeResultResponse)
async def post_probe_telegram(
    payload: ProbeTelegramRequest,
    request: Request,
) -> dict[str, Any]:
    """Verify Telegram bot token via `getMe` and persist credentials safely."""
    _ = request
    return await OnboardingWizardService.probe_telegram(
        bot_token=payload.bot_token,
        admin_chat_id=payload.admin_chat_id,
        save=payload.save,
    )


@router.post("/trader-profile", response_model=ActionStatusResponse)
async def post_trader_profile(
    payload: TraderProfileRequest,
    request: Request,
) -> dict[str, Any]:
    """Persist validated risk preset and style notes into `settings.yaml` and `TRADING_SOUL.md`."""
    from monika.interfaces.dashboard.routes import config as config_mod

    _ = request
    try:
        return await OnboardingWizardService.save_trader_profile(
            risk_preset=payload.risk_preset,
            risk_per_trade_pct=payload.risk_per_trade_pct,
            trading_style=payload.trading_style,
            notes=payload.notes,
            settings_path=config_mod._resolve_settings_path(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/complete", response_model=OnboardingCompleteResponse)
async def post_complete_onboarding(
    payload: CompleteOnboardingRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> dict[str, Any]:
    """Mark onboarding complete and promote a Standby TradingAgent when ready."""
    _ = request
    _settings_dict, agent = _resolve_settings_and_agent(container)
    return await OnboardingWizardService.complete_onboarding(
        mark_tour_completed=payload.mark_tour_completed,
        promote_engine=payload.promote_engine,
        agent=agent,
    )


@router.post("/upgrade-tier", response_model=UpgradeTierResponse)
async def post_upgrade_tier(
    payload: UpgradeTierRequest,
    request: Request,
) -> dict[str, Any]:
    """Execute deterministic Trial (SQLite) to Full (PostgreSQL 16) tier migration."""
    _ = request
    try:
        return await OnboardingWizardService.upgrade_trial_to_full(
            target_database_url=payload.target_database_url,
            dry_run=payload.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


__all__ = ["onboarding_router", "router"]
