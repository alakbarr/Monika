# ==============================================================================
# File: application/orchestrator/_standby_helpers.py
# ==============================================================================

"""Onboarding Standby Mode, Watchdog disarm, and live promotion helpers (G17, G33, G34)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
from typing import Any

logger = logging.getLogger("TradingAgent.Standby")


def has_configured_llm_provider() -> bool:
    """Return True if at least one enabled UDMC provider has usable credentials (G33)."""
    from monika.core.config.settings import is_placeholder_secret
    from monika.core.models.store import ModelCatalogStore

    try:
        snap = ModelCatalogStore.get_instance().get_snapshot()
        for spec in snap.document.providers.values():
            if not spec.enabled:
                continue
            env_names = [k for k in (spec.api_key_env, *spec.fallback_api_key_envs) if k]
            if env_names:
                if any(
                    (val := os.environ.get(name, "").strip()) and not is_placeholder_secret(val) for name in env_names
                ):
                    return True
            elif spec.auth_mode == "none":
                return True
    except Exception as exc:
        logger.debug("[Standby] ModelCatalogStore provider check skipped: %s", exc)
    return False


async def run_onboarding_standby(agent: Any) -> bool:
    """Hold agent in Onboarding Standby with Dashboard active until promoted or shutdown (G17, G34)."""
    from monika.application.agent.monitors.startup_watchdog import global_startup_watchdog
    from monika.application.agent.task_registry import _run_with_restart

    global_startup_watchdog.mark_complete()
    logger.info("[Standby] Entering Onboarding Standby Mode — StartupWatchdog disarmed, Dashboard online.")

    dash_task = asyncio.create_task(
        _run_with_restart("Dashboard", agent._run_dashboard, agent.shutdown_event),
        name="dashboard",
    )
    agent._dashboard_task = dash_task
    agent._tasks = [dash_task]

    shutdown_wait = asyncio.create_task(agent.shutdown_event.wait(), name="standby_shutdown_wait")
    promoted_wait = asyncio.create_task(agent._standby_promoted_event.wait(), name="standby_promoted_wait")
    try:
        done, _pending = await asyncio.wait(
            {shutdown_wait, promoted_wait},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in done:
            _ = task.result()
    finally:
        for waiter in (shutdown_wait, promoted_wait):
            if not waiter.done():
                waiter.cancel()
        await asyncio.gather(shutdown_wait, promoted_wait, return_exceptions=True)

    if agent.shutdown_event.is_set():
        return False

    global_startup_watchdog.start(timeout_seconds=120.0)
    logger.info("[Standby] Promoted from Onboarding Standby Mode — starting full trading subsystems.")
    return True


async def promote_agent_from_onboarding(agent: Any) -> tuple[bool, list[str]]:
    """Validate credentials and transition a standby TradingAgent into active operation (fail-closed)."""
    from monika.application.agent.startup_checks import run_startup_checks
    from monika.core.config.settings import load_all_config
    from monika.core.models.store import ModelCatalogStore
    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

    if not getattr(agent, "standby_mode", False):
        return True, []

    try:
        new_settings = await asyncio.to_thread(load_all_config)
        await asyncio.to_thread(ModelCatalogStore.get_instance().reload_active)
    except Exception as exc:
        return False, [f"Failed reloading configuration: {exc}"]

    if not has_configured_llm_provider():
        return False, ["No active LLM provider credential configured."]

    try:
        checks_ok = await run_startup_checks(new_settings)
    except Exception as exc:
        return False, [f"Startup checks raised error: {exc}"]

    if not checks_ok:
        return False, ["Startup health checks did not pass."]

    if isinstance(agent.settings, dict) and isinstance(new_settings, dict):
        agent.settings.clear()
        agent.settings.update(new_settings)
    agent.dry_run = resolve_paper_trading_enabled(agent.settings, dry_run=bool(getattr(agent, "dry_run", True)))
    agent.standby_mode = False
    agent._standby_promoted_event.set()
    return True, []


async def send_startup_notification(agent: Any) -> None:
    """Send startup notification to Telegram admin (best-effort)."""
    try:
        await asyncio.sleep(5)
        if agent.telegram_bot:
            env = agent.settings.get("environment", "dev")
            assets = ", ".join(agent.settings.get("trading", {}).get("asset_universe", []))
            now = datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
            await agent.telegram_bot.send_notification(
                f"[AKTIF] *Agent Online*\n\n"
                f"Environment: `{env}`\n"
                f"Assets: {assets}\n"
                f"Started: {now}\n\n"
                f"Use /status for live dashboard."
            )
    except Exception as e:
        logger.debug("Startup notification failed: %s", e)


def configure_otlp_at_startup(settings: Any) -> None:
    """Configure optional OTLP tracing exporter from settings safely."""
    try:
        from monika.core.telemetry.tracing.otlp_exporter import global_otlp_exporter

        obs_cfg = settings.get("observability", {}) if isinstance(settings, dict) else {}
        otlp_cfg = obs_cfg.get("otlp", {}) if isinstance(obs_cfg, dict) else {}
        if isinstance(otlp_cfg, dict):
            global_otlp_exporter.configure(
                enabled=bool(otlp_cfg.get("enabled", False)),
                endpoint=otlp_cfg.get("endpoint"),
                batch_size=otlp_cfg.get("batch_size"),
                flush_interval_s=otlp_cfg.get("flush_interval_s"),
            )
    except Exception as otlp_err:
        logger.warning("[OTLP] Failed to configure OTLP exporter at startup: %s", otlp_err)


async def hydrate_decision_calibrators_at_startup(settings: dict[str, Any]) -> int:
    """Hydrate DecisionModelCalibrator and RollingBrierTracker from SystemConfig at startup (fail-safe)."""
    del settings
    try:
        from monika.application.calibration.decision_calibrator import get_decision_calibrator
        from monika.core.container import resolve_port
        from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort
        from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort

        store = resolve_port("calibration_validation_store", CalibrationValidationStorePort)
        rt_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
        async with rt_store.open_tx() as raw_session:
            loaded = await get_decision_calibrator().load_from_store(raw_session, store=store)
            if loaded:
                logger.info("[Calibration] Hydrated %d persisted DecisionModelCalibrator bucket(s).", loaded)
            return loaded
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("[Calibration] Startup DecisionModelCalibrator hydration skipped: %s", exc)
        return 0


async def initialize_startup_subsystems(settings: dict[str, Any]) -> int:
    """Configure OTLP exporter and hydrate persisted Decision calibrators at startup."""
    configure_otlp_at_startup(settings)
    return await hydrate_decision_calibrators_at_startup(settings)


__all__ = [
    "configure_otlp_at_startup",
    "has_configured_llm_provider",
    "hydrate_decision_calibrators_at_startup",
    "initialize_startup_subsystems",
    "promote_agent_from_onboarding",
    "run_onboarding_standby",
    "send_startup_notification",
]
