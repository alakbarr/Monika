"""Typed RuntimeServices composition container for TradingAgent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class RuntimeServices:
    """Explicitly typed registry of orchestrator runtime subsystems (replaces untyped Mixin bags)."""

    settings: dict[str, Any]
    dry_run: bool = True
    container: Optional[Any] = None
    event_bus: Optional[Any] = None
    task_registry: Optional[Any] = None
    mt5_client: Optional[Any] = None
    risk_gate: Optional[Any] = None
    execution_service: Optional[Any] = None
    cycle_scheduler: Optional[Any] = None
    position_supervisor: Optional[Any] = None
    position_guardian: Optional[Any] = None
    trailing_stop_manager: Optional[Any] = None
    order_reconciler: Optional[Any] = None
    flash_crash_detector: Optional[Any] = None
    news_watcher: Optional[Any] = None
    trigger_checker: Optional[Any] = None
    telegram_bot: Optional[Any] = None
    notifier: Optional[Any] = None
    plugin_engine: Optional[Any] = None
    universal_cron: Optional[Any] = None
    extra: dict[str, Any] = field(default_factory=dict)
