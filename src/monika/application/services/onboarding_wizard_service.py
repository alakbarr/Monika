"""Application service orchestrating S1-C guided onboarding probes, profile setup, and Trial-to-Full upgrade."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import time
from typing import Any, Mapping, Optional

import aiohttp

from monika.application.bootstrap import resolve_port
from monika.application.orchestrator._standby_helpers import has_configured_llm_provider
from monika.application.services.model_catalog_service import ModelCatalogService
from monika.application.services.onboarding_service import OnboardingService
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.env_file_manager import EnvFileManager
from monika.core.config.settings import (
    get_installation_tier,
    is_placeholder_secret,
    load_settings,
    resolve_config_path,
)
from monika.core.models.store import ModelCatalogStore
from monika.core.paths import atomic_write_text, get_config_dir
from monika.core.security.device_tokens import get_or_create_node_identity
from monika.domain.ports.device_pairing_port import DevicePairingStorePort
from monika.domain.ports.model_discovery_port import ModelDiscoveryPort
from monika.domain.ports.onboarding_infra_port import (
    BrokerEaInstallerPort,
    TerminalCandidateDTO,
    TierMigrationPort,
)
from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

logger = logging.getLogger("TradingAgent.Services.OnboardingWizard")

_PROVIDER_ENV_FALLBACKS: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "groq": "GROQ_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "zai": "ZAI_API_KEY",
    "opencode": "OPENCODE_API_KEY",
}

_RISK_PRESET_BOUNDS: dict[str, tuple[float, float, int]] = {
    # preset -> (default_risk_pct, max_daily_dd_pct, max_open_positions)
    "conservative": (0.5, 3.0, 3),
    "balanced": (1.0, 4.0, 5),
    "growth": (2.0, 5.0, 6),
}


def _ea_installer_port() -> BrokerEaInstallerPort:
    return resolve_port("broker_ea_installer_port", BrokerEaInstallerPort)


def _pairing_store() -> DevicePairingStorePort:
    return resolve_port("device_pairing_store", DevicePairingStorePort)


def _tier_migration_port() -> TierMigrationPort:
    return resolve_port("tier_migration_port", TierMigrationPort)


def _discovery_port() -> ModelDiscoveryPort:
    return resolve_port("model_discovery_port", ModelDiscoveryPort)


def _active_enabled_providers() -> list[str]:
    active: list[str] = []
    snap = ModelCatalogStore.get_instance().get_snapshot()
    for pid, spec in sorted(snap.document.providers.items()):
        if not spec.enabled:
            continue
        env_names = [k for k in (spec.api_key_env, *spec.fallback_api_key_envs) if k]
        if env_names:
            if any((val := os.environ.get(name, "").strip()) and not is_placeholder_secret(val) for name in env_names):
                active.append(pid)
        elif spec.auth_mode == "none":
            active.append(pid)
    return active


def _resolve_provider_env_var(provider_id: str) -> Optional[str]:
    clean = provider_id.strip().lower()
    snap = ModelCatalogStore.get_instance().get_snapshot()
    spec = snap.document.providers.get(clean)
    if spec is not None and spec.api_key_env:
        return spec.api_key_env
    return _PROVIDER_ENV_FALLBACKS.get(clean)


def _safe_pairing_store() -> Optional[DevicePairingStorePort]:
    try:
        return _pairing_store()
    except Exception as exc:
        logger.debug("[OnboardingWizard] Pairing store unavailable: %s", exc)
        return None


class OnboardingWizardService:
    """Application facade backing all 9 S1-C guided onboarding REST & CLI workflows."""

    @staticmethod
    async def get_status(
        *,
        settings: Optional[Mapping[str, Any]] = None,
        agent: Any = None,
        settings_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Collect complete onboarding readiness diagnostics asynchronously without blocking."""
        eff_settings = dict(settings) if isinstance(settings, Mapping) else load_settings(settings_path)
        node = get_or_create_node_identity()
        active_providers = _active_enabled_providers()
        ai_ready = bool(active_providers) and has_configured_llm_provider()

        ea_port = _ea_installer_port()
        terminals: tuple[TerminalCandidateDTO, ...] = await asyncio.to_thread(ea_port.discover_terminals)
        ea_installed = any(t.ea_installed for t in terminals)
        ea_alive, ea_magic_ok = await asyncio.to_thread(ea_port.check_ea_heartbeat)

        mt5_acc = os.getenv("MT5_ACCOUNT", "").strip()
        mt5_srv = os.getenv("MT5_SERVER", "").strip()
        mt5_connected = bool(mt5_acc and mt5_srv and not is_placeholder_secret(mt5_acc))
        algo_trading_enabled = bool(ea_alive and ea_magic_ok)

        paired_count = 0
        tour_completed = False
        store = _safe_pairing_store()
        if store is not None:
            paired_count = len(await store.list_devices())
            ob_state = await store.get_onboarding_state()
            tour_completed = bool(ob_state.tour_completed)

        tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        tg_chat = os.getenv("TELEGRAM_ADMIN_CHAT_ID", "").strip()
        telegram_ready = bool(tg_token and tg_chat and not is_placeholder_secret(tg_token))

        trading_cfg = eff_settings.get("trading")
        risk_cfg = trading_cfg.get("risk") if isinstance(trading_cfg, Mapping) else None
        soul_path = get_config_dir() / "TRADING_SOUL.md"
        trader_profile_ready = bool(isinstance(risk_cfg, Mapping) and risk_cfg.get("risk_percent_per_trade")) or (
            soul_path.is_file()
        )

        standby_mode = (
            bool(getattr(agent, "standby_mode", False))
            if agent is not None
            else (not ai_ready and node.deployment_mode != "remote_only")
        )

        return {
            "standby_mode": standby_mode,
            "ai_ready": ai_ready,
            "active_providers": active_providers,
            "mt5_terminals": [
                {
                    "data_dir": t.data_dir,
                    "install_dir": t.install_dir,
                    "terminal_exe": t.terminal_exe,
                    "experts_dir": t.experts_dir,
                    "ea_installed": t.ea_installed,
                    "ea_sha256_match": t.ea_sha256_match,
                }
                for t in terminals
            ],
            "mt5_connected": mt5_connected,
            "algo_trading_enabled": algo_trading_enabled,
            "ea_installed": ea_installed,
            "ea_heartbeat_alive": ea_alive,
            "ea_magic_match": ea_magic_ok,
            "paired_devices_count": paired_count,
            "telegram_ready": telegram_ready,
            "trader_profile_ready": trader_profile_ready,
            "installation_tier": get_installation_tier(eff_settings),
            "deployment_mode": node.deployment_mode,
            "paper_trading_enabled": resolve_paper_trading_enabled(eff_settings),
            "tour_completed": tour_completed,
        }

    @staticmethod
    async def probe_llm(
        *,
        provider: str,
        api_key: str,
        model: Optional[str] = None,
        save: bool = True,
        settings_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Probe an LLM provider key, persist to `.env`, and auto-reconcile `models.yaml` (`G33`)."""
        pid = provider.strip().lower()
        clean_key = (api_key or "").strip()
        if not pid:
            return {
                "ok": False,
                "latency_ms": 0.0,
                "message": "Provider ID is required.",
                "reconciled_disabled_providers": [],
            }

        env_var = _resolve_provider_env_var(pid)
        snap = ModelCatalogStore.get_instance().get_snapshot()
        spec = snap.document.providers.get(pid)
        if spec is None:
            return {
                "ok": False,
                "latency_ms": 0.0,
                "message": f"Unknown provider '{pid}' in model catalog.",
                "reconciled_disabled_providers": [],
            }
        if spec.auth_mode != "none" and not clean_key:
            return {
                "ok": False,
                "latency_ms": 0.0,
                "message": f"API key is required for provider '{pid}'.",
                "reconciled_disabled_providers": [],
            }

        prev_env: Optional[str] = os.environ.get(env_var) if env_var else None
        if env_var and clean_key:
            os.environ[env_var] = clean_key

        t0 = time.monotonic()
        try:
            port = _discovery_port()
            async with asyncio.timeout(15.0):
                if model:
                    res = await port.probe_model(model.strip(), provider_id=pid, timeout=15.0)
                    ok = bool(res.ok)
                    msg = (
                        f"Model {res.model_id} connected ({res.latency_ms:.0f} ms)"
                        if ok
                        else (res.error or "Model probe failed")
                    )
                else:
                    disc = await port.discover_provider(pid, include_cli=True, timeout=15.0)
                    ok = disc.status == "ok"
                    msg = (
                        f"Provider '{pid}' verified ({len(disc.models)} model(s) discovered)"
                        if ok
                        else (disc.error or f"Provider probe returned status={disc.status}")
                    )
        except Exception as exc:
            ok = False
            msg = f"LLM probe failed: {exc}"
        latency_ms = round((time.monotonic() - t0) * 1000.0, 2)

        if not ok:
            if env_var:
                if prev_env is None:
                    os.environ.pop(env_var, None)
                else:
                    os.environ[env_var] = prev_env
            return {
                "ok": False,
                "latency_ms": latency_ms,
                "message": msg,
                "reconciled_disabled_providers": [],
            }

        reconciled: list[str] = []
        if save:
            if env_var and clean_key:
                await asyncio.to_thread(
                    EnvFileManager.update_env_values,
                    {env_var: clean_key},
                    EnvFileManager.get_active_env_path(),
                )
            patches: dict[str, dict[str, Any]] = {}
            for cand_pid, cand_spec in sorted(snap.document.providers.items()):
                if cand_spec.enabled:
                    continue
                if cand_pid == pid:
                    patches[cand_pid] = {"enabled": True}
                    reconciled.append(cand_pid)
                    continue
                cand_envs = [k for k in (cand_spec.api_key_env, *cand_spec.fallback_api_key_envs) if k]
                if cand_envs and any(
                    (val := os.environ.get(name, "").strip()) and not is_placeholder_secret(val) for name in cand_envs
                ):
                    patches[cand_pid] = {"enabled": True}
                    reconciled.append(cand_pid)
            if patches:
                await ModelCatalogService.update_provider_rate_limits(
                    patches,
                    store=ModelCatalogStore.get_instance(),
                    settings_path=settings_path,
                )
            store = _safe_pairing_store()
            if store is not None:
                await store.upsert_onboarding_state(steps_patch={"ai": True})

        return {
            "ok": True,
            "latency_ms": latency_ms,
            "message": msg,
            "reconciled_disabled_providers": reconciled,
        }

    @staticmethod
    async def list_mt5_terminals() -> list[dict[str, Any]]:
        """Discover installed MetaTrader 5 terminals using `origin.txt`."""
        terminals = await asyncio.to_thread(_ea_installer_port().discover_terminals)
        return [
            {
                "data_dir": t.data_dir,
                "install_dir": t.install_dir,
                "terminal_exe": t.terminal_exe,
                "experts_dir": t.experts_dir,
                "ea_installed": t.ea_installed,
                "ea_sha256_match": t.ea_sha256_match,
            }
            for t in terminals
        ]

    @staticmethod
    async def probe_mt5(
        *,
        login: int,
        password: str,
        server: str,
        terminal_exe: Optional[str] = None,
        save: bool = True,
        auto_install_ea: bool = True,
    ) -> dict[str, Any]:
        """Probe MT5 account credentials, save `.env`, and optionally auto-install `AIAgent_EA.ex5`."""
        if login <= 0 or not (password or "").strip() or not (server or "").strip():
            return {
                "ok": False,
                "algo_trading_enabled": False,
                "ea_installed": False,
                "message": "Valid numeric login, password, and broker server are required.",
            }

        async with asyncio.timeout(15.0):
            probe = await asyncio.to_thread(
                OnboardingService.probe_mt5_connection,
                str(login),
                password,
                server.strip(),
                (terminal_exe or "").strip(),
            )

        if not bool(probe.get("ok")):
            return {
                "ok": False,
                "algo_trading_enabled": False,
                "ea_installed": False,
                "message": str(probe.get("error") or probe.get("stage") or "MT5 connection probe failed"),
            }

        ea_installed = False
        ea_port = _ea_installer_port()
        terminals = await asyncio.to_thread(ea_port.discover_terminals)
        if auto_install_ea and terminals:
            matched = terminals[0]
            if terminal_exe:
                norm_exe = os.path.normcase(terminal_exe.strip())
                for cand in terminals:
                    if cand.terminal_exe and os.path.normcase(cand.terminal_exe) == norm_exe:
                        matched = cand
                        break
            inst = await asyncio.to_thread(ea_port.install_ea, terminal_data_dir=matched.data_dir)
            ea_installed = inst.installed
        elif terminals:
            ea_installed = any(t.ea_installed for t in terminals)

        if save:
            updates = {
                "MT5_ACCOUNT": str(login),
                "MT5_PASSWORD": password,
                "MT5_SERVER": server.strip(),
            }
            if terminal_exe and terminal_exe.strip():
                updates["MT5_PATH"] = terminal_exe.strip().replace("\\", "/")
            await asyncio.to_thread(
                EnvFileManager.update_env_values,
                updates,
                EnvFileManager.get_active_env_path(),
            )
            os.environ["MT5_ACCOUNT"] = str(login)
            os.environ["MT5_SERVER"] = server.strip()
            store = _safe_pairing_store()
            if store is not None:
                await store.upsert_onboarding_state(steps_patch={"mt5": True, "ea": ea_installed})

        raw_balance = probe.get("balance")
        balance_val = float(raw_balance) if isinstance(raw_balance, (int, float)) else None
        return {
            "ok": True,
            "account_name": str(probe.get("company") or "") or None,
            "balance": balance_val,
            "currency": str(probe.get("currency") or "USD"),
            "algo_trading_enabled": bool(probe.get("trade_allowed", False)),
            "ea_installed": ea_installed,
            "message": "MT5 account connected cleanly.",
        }

    @staticmethod
    async def install_ea(
        *,
        terminal_data_dir: str,
        magic_number: Optional[int] = None,
    ) -> dict[str, Any]:
        """Atomically install bundled `AIAgent_EA.ex5` into selected terminal `MQL5/Experts`."""
        res = await asyncio.to_thread(
            _ea_installer_port().install_ea,
            terminal_data_dir=terminal_data_dir,
            magic_number=magic_number,
        )
        if res.installed:
            store = _safe_pairing_store()
            if store is not None:
                await store.upsert_onboarding_state(steps_patch={"ea": True})
        return {
            "installed": res.installed,
            "target_path": res.target_path,
            "sha256": res.sha256,
            "ea_heartbeat_alive": res.ea_heartbeat_alive,
            "ea_magic_match": res.ea_magic_match,
            "message": res.message,
        }

    @staticmethod
    async def sync_ea(
        *,
        compile_if_needed: bool = True,
        force_compile: bool = False,
        auto_restart: bool = True,
        allow_restart_with_open_positions: bool = False,
        terminal_path: Optional[str] = None,
        common_files_dir: Optional[str] = None,
    ) -> dict[str, Any]:
        """Compile AIAgent_EA.mq5 if needed, sync to MT5 terminals, and safely restart if updated."""
        res = await asyncio.to_thread(
            _ea_installer_port().sync_and_deploy_ea,
            compile_if_needed=compile_if_needed,
            force_compile=force_compile,
            auto_restart=auto_restart,
            allow_restart_with_open_positions=allow_restart_with_open_positions,
            terminal_path=terminal_path,
            common_files_dir=Path(common_files_dir) if common_files_dir else None,
        )
        comp = res.compile_result
        return {
            "compile_result": (
                {
                    "compiled": comp.compiled,
                    "skipped_up_to_date": comp.skipped_up_to_date,
                    "source_path": comp.source_path,
                    "output_binary": comp.output_binary,
                    "binary_sha256": comp.binary_sha256,
                    "editor_path": comp.editor_path,
                    "message": comp.message,
                }
                if comp is not None
                else None
            ),
            "terminals": [
                {
                    "data_dir": t.data_dir,
                    "terminal_exe": t.terminal_exe,
                    "ex5_updated": t.ex5_updated,
                    "mq5_updated": t.mq5_updated,
                    "sha256": t.sha256,
                    "restarted": t.restarted,
                    "restart_skipped_reason": t.restart_skipped_reason,
                    "ea_heartbeat_alive": t.ea_heartbeat_alive,
                    "ea_magic_match": t.ea_magic_match,
                    "message": t.message,
                }
                for t in res.terminals
            ],
            "any_updated": res.any_updated,
            "any_restarted": res.any_restarted,
            "message": res.message,
        }

    @staticmethod
    async def probe_telegram(
        *,
        bot_token: str,
        admin_chat_id: str,
        save: bool = True,
    ) -> dict[str, Any]:
        """Verify Telegram bot token via `getMe` (never logs raw token) and optionally persist `.env`."""
        clean_tok = (bot_token or "").strip()
        clean_chat = (admin_chat_id or "").strip()
        if not clean_tok or ":" not in clean_tok or not clean_chat:
            return {
                "ok": False,
                "latency_ms": 0.0,
                "message": "Valid Telegram bot token and admin chat ID are required.",
                "reconciled_disabled_providers": [],
            }

        t0 = time.monotonic()
        ok = False
        msg = "Telegram probe failed"
        status_code = 0
        data: Any = None
        try:
            async with (
                asyncio.timeout(10.0),
                aiohttp.ClientSession() as client,
                client.get(f"https://api.telegram.org/bot{clean_tok}/getMe") as resp,
            ):
                status_code = resp.status
                data = await resp.json(content_type=None)
        except Exception as exc:
            msg = f"Telegram connection error: {type(exc).__name__}"
        else:
            if status_code == 200 and isinstance(data, dict) and data.get("ok"):
                uname = (data.get("result") or {}).get("username") or "bot"
                ok = True
                msg = f"Telegram bot @{uname} verified"
            else:
                msg = f"Telegram API returned HTTP {status_code}"
        latency_ms = round((time.monotonic() - t0) * 1000.0, 2)

        if ok and save:
            await asyncio.to_thread(
                EnvFileManager.update_env_values,
                {"TELEGRAM_BOT_TOKEN": clean_tok, "TELEGRAM_ADMIN_CHAT_ID": clean_chat},
                EnvFileManager.get_active_env_path(),
            )
            os.environ["TELEGRAM_BOT_TOKEN"] = clean_tok
            os.environ["TELEGRAM_ADMIN_CHAT_ID"] = clean_chat
            store = _safe_pairing_store()
            if store is not None:
                await store.upsert_onboarding_state(steps_patch={"telegram": True})

        return {
            "ok": ok,
            "latency_ms": latency_ms,
            "message": msg,
            "reconciled_disabled_providers": [],
        }

    @staticmethod
    async def save_trader_profile(
        *,
        risk_preset: str,
        risk_per_trade_pct: float,
        trading_style: str,
        notes: str = "",
        settings_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Validate RiskGate-safe preset bounds and write risk settings + `TRADING_SOUL.md`."""
        preset = risk_preset.strip().lower()
        if preset not in _RISK_PRESET_BOUNDS:
            raise ValueError(f"Invalid risk_preset '{risk_preset}'.")
        if risk_per_trade_pct <= 0.0 or risk_per_trade_pct > 5.0:
            raise ValueError("risk_per_trade_pct must stay within hard safety bounds (0.0, 5.0].")
        clean_style = (trading_style or "").strip()
        if not clean_style:
            raise ValueError("trading_style is required.")

        _def_risk, max_daily_dd, max_open_pos = _RISK_PRESET_BOUNDS[preset]
        patch = {
            "trading": {
                "risk": {
                    "risk_percent_per_trade": round(float(risk_per_trade_pct), 2),
                    "max_daily_drawdown_percent": max_daily_dd,
                    "max_open_positions": max_open_pos,
                }
            }
        }
        target_cfg = Path(settings_path) if settings_path else Path(resolve_config_path())
        await asyncio.to_thread(AtomicConfigWriter.update_in_place, target_cfg, patch)

        soul_dir = target_cfg.parent if settings_path else get_config_dir()
        soul_dir.mkdir(parents=True, exist_ok=True)
        soul_path = soul_dir / "TRADING_SOUL.md"
        existing_soul = soul_path.read_text(encoding="utf-8") if soul_path.is_file() else "# Trading Soul\n"
        section_header = "## Onboarding Trader Profile"
        prefix = existing_soul.split(section_header, 1)[0].rstrip()
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        profile_block = (
            f"{prefix}\n\n{section_header}\n"
            f"- Risk Preset: {preset}\n"
            f"- Risk Per Trade: {risk_per_trade_pct:.2f}%\n"
            f"- Trading Style: {clean_style}\n"
            f"- Updated: {stamp}\n"
        )
        if notes.strip():
            profile_block += f"- Operator Notes: {notes.strip()}\n"
        await asyncio.to_thread(atomic_write_text, soul_path, profile_block)

        store = _safe_pairing_store()
        if store is not None:
            await store.upsert_onboarding_state(steps_patch={"trader_profile": True})

        return {
            "status": "ok",
            "message": "Trader profile and RiskGate limits saved cleanly.",
            "details": {"risk_preset": preset, "risk_percent_per_trade": risk_per_trade_pct},
        }

    @staticmethod
    async def complete_onboarding(
        *,
        mark_tour_completed: bool = False,
        promote_engine: bool = True,
        agent: Any = None,
    ) -> dict[str, Any]:
        """Persist completion state and optionally promote standby engine to active trading cycles."""
        store = _safe_pairing_store()
        if store is not None:
            await store.upsert_onboarding_state(
                tour_completed=True if mark_tour_completed else None,
                mark_completed=True,
            )

        if not promote_engine or agent is None:
            standby = bool(getattr(agent, "standby_mode", False)) if agent is not None else False
            return {"promoted": False, "standby_mode": standby, "startup_warnings": []}

        promoted, warnings = await agent.promote_from_onboarding()
        return {
            "promoted": bool(promoted),
            "standby_mode": bool(getattr(agent, "standby_mode", False)),
            "startup_warnings": list(warnings),
        }

    @staticmethod
    async def upgrade_trial_to_full(
        *,
        target_database_url: Optional[str] = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Run atomic Trial (SQLite) -> Full (PostgreSQL 16) upgrade via `TierMigrationPort`."""
        outcome = await _tier_migration_port().upgrade_trial_to_full(
            target_database_url=target_database_url,
            dry_run=dry_run,
        )
        if outcome.upgraded and not dry_run:
            store = _safe_pairing_store()
            if store is not None:
                await store.upsert_onboarding_state(installation_tier="full", steps_patch={"tier": "full"})
        return {
            "upgraded": outcome.upgraded,
            "backup_path": outcome.backup_path,
            "backup_sha256": outcome.backup_sha256,
            "tables_migrated": outcome.tables_migrated,
            "rows_migrated": outcome.rows_migrated,
            "sequences_reset": outcome.sequences_reset,
            "tsvectors_recomputed": outcome.tsvectors_recomputed,
            "warnings": list(outcome.warnings),
        }


__all__ = ["OnboardingWizardService"]
