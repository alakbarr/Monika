# ==============================================================================
# File: interfaces/dashboard/ui_bridge_adapter.py
# ==============================================================================

"""Structured AI-to-Dashboard UI Bridge with WS Real-Time Relay & Atomic Persistence."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Optional
import uuid

import yaml

from monika.core.config._schemas_trading import UiPreferencesConfig
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.domain.ports.ui_bridge_port import UiBridgeCommandResult, UiBridgePort
from monika.interfaces.dashboard.routes.common import _get_settings_path
from monika.interfaces.dashboard.routes.config_profiles import _SETTINGS_FILE_LOCK
from monika.interfaces.dashboard.routes.ws.agent_chat import dispatch_ui_command_to_ws

logger = logging.getLogger("TradingAgent.Interfaces.UiBridge")

VALID_UI_THEMES: frozenset[str] = frozenset({"light", "dark"})
VALID_UI_TIMEFRAMES: frozenset[str] = frozenset({"M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"})
VALID_UI_INDICATORS: frozenset[str] = frozenset(
    {
        "ema",
        "sma",
        "bollinger",
        "keltner",
        "donchian",
        "vwap",
        "supertrend",
        "ichimoku",
        "pivot_points",
        "smc_order_blocks",
        "smc_fvg",
        "smc_bos",
        "smc_liquidity",
        "volume_profile",
        "timesfm_cone",
        "rsi",
        "macd",
        "stochastic",
        "atr",
        "volume",
    }
)
_INDICATOR_ALIASES: dict[str, str] = {
    "bb": "bollinger",
    "smc": "smc_bos",
    "fvg": "smc_fvg",
    "order_blocks": "smc_order_blocks",
    "liquidity": "smc_liquidity",
}
_TAB_ALIASES: dict[str, str] = {
    "brief_data": "macro",
    "terminal": "trading_terminal",
    "overview": "trading_terminal",
    "positions": "trading_terminal",
    "performance": "performance_metrics",
    "lab": "strategy_backtest",
    "settings": "settings_trade_risk",
    "system_obs": "sys_risk_monitor",
    "journal": "asset_analysis",
    "analysis": "asset_analysis",
    "brief": "macro",
    "signals": "trade_signals",
    "market": "vix",
    "memory": "memories",
    "risk": "sys_risk_monitor",
    "graph": "sys_dag",
    "observability": "sys_observability",
    "system": "sys_diagnostics",
    "backtest": "strategy_backtest",
    "benchmark": "llm_benchmark",
    "plugins": "settings_plugins_mcp",
    "engine_data": "settings_engine_data",
    "system_settings": "settings_engine_data",
}
VALID_DASHBOARD_TABS: frozenset[str] = frozenset(
    {
        "chat",
        "sessions",
        "subagents",
        "memories",
        "skills",
        "macro",
        "asset_analysis",
        "trade_signals",
        "news",
        "twitter",
        "vix",
        "fedwatch",
        "sentiment",
        "calendar_cot",
        "trading_terminal",
        "performance_metrics",
        "trade_history",
        "strategy_backtest",
        "llm_benchmark",
        "settings_trade_risk",
        "settings_engine_data",
        "settings_app",
        "settings_llm",
        "settings_budget",
        "settings_plugins_mcp",
        "settings_credential",
        "sys_risk_monitor",
        "sys_dag",
        "sys_observability",
        "sys_diagnostics",
        "sys_pty",
    }
)
ALLOWED_UI_ACTIONS: frozenset[str] = frozenset(
    {
        "set_theme",
        "navigate_tab",
        "set_chart_view",
        "toggle_indicator",
        "capture_chart_canvas",
        "refresh_drawings",
        "get_ui_state",
    }
)
_SYMBOL_RE = re.compile(r"^[A-Z0-9._-]{1,32}$")


def _read_yaml_dict(settings_path: Path) -> dict[str, Any]:
    if not settings_path.exists():
        return {}
    raw = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    return dict(raw) if isinstance(raw, dict) else {}


def load_persisted_ui_preferences(settings_path: Optional[Path] = None) -> dict[str, Any]:
    """Load validated `ui_preferences` section from settings YAML with safe defaults."""
    target = settings_path or Path(_get_settings_path())
    raw_cfg = _read_yaml_dict(target)
    raw_prefs = raw_cfg.get("ui_preferences")
    model = UiPreferencesConfig.model_validate(raw_prefs if isinstance(raw_prefs, Mapping) else {})
    return model.model_dump()


async def save_persisted_ui_preferences(
    updates: Mapping[str, Any],
    settings_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Atomically merge and persist validated `ui_preferences` to settings YAML."""
    target = settings_path or Path(_get_settings_path())

    def _sync_update() -> dict[str, Any]:
        from monika.core.config.settings import save_lkg_good_backup

        cfg = _read_yaml_dict(target)
        existing_raw = cfg.get("ui_preferences")
        merged = dict(existing_raw) if isinstance(existing_raw, Mapping) else UiPreferencesConfig().model_dump()
        for k, v in updates.items():
            merged[k] = v
        merged["updated_at"] = datetime.now(timezone.utc).isoformat()
        validated = UiPreferencesConfig.model_validate(merged).model_dump()
        cfg["ui_preferences"] = validated
        AtomicConfigWriter.write(target, cfg, create_backup=False)
        save_lkg_good_backup(str(target))
        return validated

    async with _SETTINGS_FILE_LOCK:
        return await asyncio.to_thread(_sync_update)


def _normalize_tab(raw_tab: Any) -> str:
    clean = str(raw_tab or "").strip()
    mapped = _TAB_ALIASES.get(clean.lower(), clean)
    if mapped not in VALID_DASHBOARD_TABS:
        raise ValueError(f"Unsupported dashboard tab '{raw_tab}'. Allowed tabs: {sorted(VALID_DASHBOARD_TABS)}")
    return mapped


def _normalize_indicator(raw_ind: Any) -> str:
    low = str(raw_ind or "").strip().lower()
    canonical = _INDICATOR_ALIASES.get(low, low)
    if canonical not in VALID_UI_INDICATORS:
        raise ValueError(f"Unsupported chart indicator '{raw_ind}'. Allowed: {sorted(VALID_UI_INDICATORS)}")
    return canonical


class InterfacesUiBridgeAdapter(UiBridgePort):
    """Bridges domain UI commands to live `/ws/agent-chat` clients and atomic persistence."""

    def __init__(self, settings_path_resolver: Optional[Callable[[], str | Path]] = None) -> None:
        self._path_resolver = settings_path_resolver or _get_settings_path

    def _target_path(self) -> Path:
        return Path(self._path_resolver())

    async def get_current_preferences(self) -> dict[str, object]:
        prefs = await asyncio.to_thread(load_persisted_ui_preferences, self._target_path())
        return {str(k): v for k, v in prefs.items()}

    async def execute_command(
        self,
        *,
        action: str,
        payload: Mapping[str, object],
    ) -> UiBridgeCommandResult:
        clean_action = str(action or "").strip()
        if clean_action not in ALLOWED_UI_ACTIONS:
            return UiBridgeCommandResult(
                ok=False,
                command=clean_action,
                mode="failed",
                error=f"Action '{clean_action}' is not in UI bridge allowlist.",
            )

        target_path = self._target_path()
        cmd_id = f"uicmd-{uuid.uuid4().hex[:10]}"
        ws_command: dict[str, Any] = {"command_id": cmd_id, "action": clean_action}
        persist_patch: dict[str, Any] = {}

        try:
            if clean_action == "set_theme":
                theme = str(payload.get("theme") or "").strip().lower()
                if theme not in VALID_UI_THEMES:
                    return UiBridgeCommandResult(
                        ok=False,
                        command=clean_action,
                        mode="failed",
                        error=f"Invalid theme '{theme}'; must be 'light' or 'dark'.",
                    )
                ws_command["theme"] = theme
                persist_patch["theme"] = theme

            elif clean_action == "navigate_tab":
                tab = _normalize_tab(payload.get("tab"))
                ws_command["tab"] = tab
                persist_patch["active_tab"] = tab

            elif clean_action == "set_chart_view":
                sym_raw = payload.get("symbol")
                tf_raw = payload.get("timeframe")
                if sym_raw is not None:
                    sym = str(sym_raw).strip().upper().replace("/", "")
                    if not _SYMBOL_RE.fullmatch(sym):
                        return UiBridgeCommandResult(
                            ok=False,
                            command=clean_action,
                            mode="failed",
                            error=f"Invalid symbol '{sym_raw}' for chart view.",
                        )
                    ws_command["symbol"] = sym
                    persist_patch["selected_symbol"] = sym
                if tf_raw is not None:
                    tf = str(tf_raw).strip().upper()
                    if tf not in VALID_UI_TIMEFRAMES:
                        return UiBridgeCommandResult(
                            ok=False,
                            command=clean_action,
                            mode="failed",
                            error=f"Invalid timeframe '{tf_raw}'; allowed {sorted(VALID_UI_TIMEFRAMES)}.",
                        )
                    ws_command["timeframe"] = tf
                    persist_patch["chart_timeframe"] = tf
                if not persist_patch:
                    return UiBridgeCommandResult(
                        ok=False,
                        command=clean_action,
                        mode="failed",
                        error="set_chart_view requires 'symbol' and/or 'timeframe'.",
                    )

            elif clean_action == "toggle_indicator":
                indicator = _normalize_indicator(payload.get("indicator"))
                enabled_opt = payload.get("enabled")
                current = await asyncio.to_thread(load_persisted_ui_preferences, target_path)
                indicators = list(current.get("indicators", []))
                if enabled_opt is None:
                    new_enabled = indicator not in indicators
                else:
                    new_enabled = bool(enabled_opt)
                if new_enabled and indicator not in indicators:
                    indicators.append(indicator)
                elif not new_enabled and indicator in indicators:
                    indicators.remove(indicator)
                ws_command["indicator"] = indicator
                ws_command["enabled"] = new_enabled
                persist_patch["indicators"] = indicators

            elif clean_action == "refresh_drawings":
                if payload.get("symbol") is not None:
                    sym = str(payload.get("symbol") or "").strip().upper().replace("/", "")
                    if not _SYMBOL_RE.fullmatch(sym):
                        return UiBridgeCommandResult(
                            ok=False,
                            command=clean_action,
                            mode="failed",
                            error=f"Invalid symbol '{payload.get('symbol')}' for refresh_drawings.",
                        )
                    ws_command["symbol"] = sym
                if payload.get("timeframe") is not None:
                    tf = str(payload.get("timeframe") or "").strip().upper()
                    if tf not in VALID_UI_TIMEFRAMES:
                        return UiBridgeCommandResult(
                            ok=False,
                            command=clean_action,
                            mode="failed",
                            error=f"Invalid timeframe '{payload.get('timeframe')}' for refresh_drawings.",
                        )
                    ws_command["timeframe"] = tf

        except ValueError as val_err:
            return UiBridgeCommandResult(
                ok=False,
                command=clean_action,
                mode="failed",
                error=str(val_err),
            )

        persisted = False
        persisted_state = await asyncio.to_thread(load_persisted_ui_preferences, target_path)
        if persist_patch:
            persisted_state = await save_persisted_ui_preferences(persist_patch, target_path)
            persisted = True

        sent_count, ack_payload = await dispatch_ui_command_to_ws(ws_command, await_ack=True, timeout_seconds=1.5)
        if clean_action == "capture_chart_canvas" and sent_count == 0:
            return UiBridgeCommandResult(
                ok=False,
                command=clean_action,
                mode="failed",
                clients_notified=0,
                persisted=False,
                ui_state=dict(persisted_state),
                error="No active browser dashboard client connected to capture chart canvas.",
            )

        merged_state: dict[str, object] = dict(persisted_state)
        if isinstance(ack_payload, Mapping):
            snap = ack_payload.get("state")
            if isinstance(snap, Mapping):
                merged_state.update({str(k): v for k, v in snap.items()})
            if "snapshot" in ack_payload and ack_payload.get("snapshot") is not None:
                merged_state["canvas_snapshot"] = ack_payload.get("snapshot")

        mode: str = "live_realtime" if sent_count > 0 else "headless_persisted"
        return UiBridgeCommandResult(
            ok=True,
            command=clean_action,
            mode="live_realtime" if mode == "live_realtime" else "headless_persisted",
            clients_notified=sent_count,
            persisted=persisted,
            ui_state=merged_state,
        )


__all__ = [
    "ALLOWED_UI_ACTIONS",
    "InterfacesUiBridgeAdapter",
    "VALID_DASHBOARD_TABS",
    "VALID_UI_INDICATORS",
    "VALID_UI_THEMES",
    "VALID_UI_TIMEFRAMES",
    "load_persisted_ui_preferences",
    "save_persisted_ui_preferences",
]
