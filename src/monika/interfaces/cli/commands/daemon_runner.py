"""
Daemon Background Process Runner (`monika run` Execution Pipeline).
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import Any

logger = logging.getLogger("TradingAgent.CLI")


async def _acli_run(args: Any) -> None:
    """Asynchronous CLI execution pipeline."""
    from monika.application.agent.monitors.startup_watchdog import global_startup_watchdog
    from monika.application.bootstrap import bootstrap_application
    from monika.application.orchestrator._standby_helpers import has_configured_llm_provider
    from monika.application.services.onboarding_service import OnboardingService
    from monika.core.config.settings import get_installation_tier
    from monika.core.paths import get_data_dir, seed_monika_home_configs
    from monika.interfaces.cli.context import cli_main, silence_cli_console_logs
    from monika.interfaces.runtime_wiring import build_interface_overrides

    silence_cli_console_logs()
    if not cli_main.acquire_single_instance_lock():
        logger.error("Another TradingAgent instance is currently active. Aborting.")
        sys.exit(1)

    seed_monika_home_configs()

    if getattr(args, "config", None):
        if not await asyncio.to_thread(os.path.exists, args.config):
            logger.critical(f"Config file not found at: {args.config}")
            raise FileNotFoundError(f"Custom configuration file not found: {args.config}")
        settings = cli_main.load_all_config(settings_path=args.config)
    else:
        settings = cli_main.load_all_config()

    mode = getattr(args, "mode", "paper")
    is_dry_run = mode == "paper"
    allow_onboarding = bool(getattr(args, "allow_onboarding", False))
    active_tier = get_installation_tier(settings)
    if active_tier == "trial" and mode != "live":
        data_dir = get_data_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        db_path = (data_dir / "monika.db").resolve()
        os.environ["MONIKA_TIER"] = "trial"
        os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
        os.environ["PAPER_TRADING_MODE"] = "true"

    if mode == "live":
        if active_tier == "trial":
            logger.critical(
                "Live capital execution is blocked on 'trial' tier. Run 'monika upgrade' to upgrade to PostgreSQL Full tier."
            )
            sys.exit(1)
        if not getattr(args, "confirm_live", False):
            if sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                confirmation = await asyncio.to_thread(
                    input,
                    "CRITICAL WARNING: Live capital execution deployment requested. Type 'CONFIRM_LIVE' to proceed: ",
                )
                if confirmation.strip() != "CONFIRM_LIVE":
                    logger.warning("Live capital execution cancelled by operator. Aborting.")
                    sys.exit(0)
            else:
                logger.critical(
                    "Live capital execution requires explicit operator confirmation or '--confirm-live' flag. Aborting."
                )
                sys.exit(1)
        settings.setdefault("paper_trading", {})["enabled"] = False
        settings.setdefault("trading", {}).setdefault("paper_trading", {})["enabled"] = False
        os.environ["PAPER_TRADING_MODE"] = "false"
        if getattr(args, "auto_execute", False):
            settings.setdefault("trading", {})["auto_execute"] = True
        logger.warning("[WARNING] Starting in LIVE execution mode. Real capital will be traded via MT5.")
    else:
        settings.setdefault("paper_trading", {})["enabled"] = True
        settings.setdefault("trading", {}).setdefault("paper_trading", {})["enabled"] = True
        os.environ["PAPER_TRADING_MODE"] = "true"
        logger.info(f"Starting in PAPER trading mode (simulation) [Tier: {active_tier.upper()}].")

    OnboardingService.configure_daemon_rate_limiters(settings)
    await OnboardingService.ensure_daemon_sidecars(settings)
    try:
        global_startup_watchdog.report_progress("container_bootstrap", lease_seconds=60.0)
        container = bootstrap_application(
            settings=settings,
            overrides=build_interface_overrides(is_dry_run=is_dry_run),
        )

        global_startup_watchdog.report_progress("database_initialization", lease_seconds=60.0)
        logger.info("Initializing database...")
        await cli_main.init_db()
        await OnboardingService.warm_startup_caches()

        standby_mode = False
        if allow_onboarding and mode != "live" and not has_configured_llm_provider():
            standby_mode = True
            logger.info("[Onboarding] No LLM credentials configured yet; launching in Onboarding Standby Mode.")

        if not standby_mode:
            global_startup_watchdog.report_progress("startup_health_checks", lease_seconds=120.0)
            logger.info("Running startup health checks...")
            checks_ok = await cli_main.run_startup_checks(settings)
            if not checks_ok:
                if allow_onboarding and mode != "live":
                    standby_mode = True
                    logger.warning("[Onboarding] Startup checks incomplete; falling back to Onboarding Standby Mode.")
                else:
                    logger.critical("Startup checks failed. Aborting.")
                    sys.exit(1)

        global_startup_watchdog.report_progress("agent_instantiation", lease_seconds=60.0)
        agent_kwargs: dict[str, Any] = {"settings": settings, "dry_run": is_dry_run, "container": container}
        if standby_mode:
            agent_kwargs["standby_mode"] = True
        agent = cli_main.TradingAgent(**agent_kwargs)
        global_startup_watchdog.report_progress("agent_lifecycle_start", lease_seconds=90.0)
        await agent.start()
    finally:
        await cli_main.close_db()
        await OnboardingService.shutdown_daemon_sidecars()
