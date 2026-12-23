# ==============================================================================
# File: application/orchestrator/builder.py
# ==============================================================================

"""
Component initialization and wiring mixin for TradingAgent.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    from monika.application.analysis.stages.fundamental_stage import FundamentalStage
    from monika.application.analysis.stages.per_asset import PerAssetStage
    from monika.application.execution.execution_service import ExecutionService
    from monika.application.scheduler.active_calendar_poller import ActiveCalendarPoller
    from monika.application.scheduler.alpha_discovery_scheduler import AlphaDiscoveryScheduler
    from monika.application.scheduler.digest_slice_scheduler import DigestSliceScheduler
    from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
    from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
    from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
    from monika.application.scheduler.macro_brief_scheduler import MacroBriefScheduler
    from monika.application.scheduler.macro_data_scheduler import MacroDataScheduler
    from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
    from monika.application.scheduler.model_sync_scheduler import ModelSyncScheduler
    from monika.application.scheduler.news_watcher import NewsWatcher
    from monika.application.scheduler.order_reconciler import OrderReconciler
    from monika.application.scheduler.position_exit_reviewer import PositionExitReviewer
    from monika.application.scheduler.position_guardian import PositionGuardian
    from monika.application.scheduler.position_state_cache import ActivePositionStateCache
    from monika.application.scheduler.position_supervisor import PositionSupervisor
    from monika.application.scheduler.post_release_analyzer import PostReleaseAnalyzer
    from monika.application.scheduler.strategy_synthesis_scheduler import StrategySynthesisScheduler
    from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
    from monika.application.scheduler.trigger_checker import TriggerChecker
    from monika.core.telemetry.activity_logger import ActivityLogger
    from monika.domain.ports.notifier import NotifierPort

logger = logging.getLogger("TradingAgent.Main")


class AgentBuilderComponent:
    """Mixin responsible for instantiating and wiring all subsystems."""

    settings: dict[str, Any]
    dry_run: bool
    shutdown_event: asyncio.Event
    _recovery_complete: asyncio.Event
    _initial_scrape_complete: asyncio.Event
    _initial_macro_complete: asyncio.Event
    _activity_log: ActivityLogger
    event_bus: Optional[Any]
    task_registry: Optional[Any]
    mt5_client: Optional[Any]
    mt5_health_checker: Optional[Any]
    market_data_scheduler: Optional[MarketDataScheduler]
    macro_data_scheduler: Optional[MacroDataScheduler]
    execution_service: Optional[ExecutionService]
    heartbeat_mgr: Optional[Any]
    ea_watchdog: Optional[Any]
    edge_strategy_runner: Optional[EdgeStrategyRunner]
    fundamental_stage: Optional[FundamentalStage]
    per_asset_stage: Optional[PerAssetStage]
    position_exit_reviewer: Optional[PositionExitReviewer]
    position_guardian: Optional[PositionGuardian]
    order_reconciler: Optional[OrderReconciler]
    active_calendar_poller: Optional[ActiveCalendarPoller]
    position_state_cache: Optional[ActivePositionStateCache]
    trailing_stop_manager: Optional[TrailingStopManager]
    position_supervisor: Optional[PositionSupervisor]
    digest_slice_scheduler: Optional[DigestSliceScheduler]
    macro_brief_scheduler: Optional[MacroBriefScheduler]
    model_sync_scheduler: Optional[ModelSyncScheduler]
    cycle_scheduler: Optional[GraphCycleScheduler]
    turn_lease_manager: Optional[Any]
    news_watcher: Optional[NewsWatcher]
    post_release_analyzer: Optional[PostReleaseAnalyzer]
    trigger_checker: Optional[TriggerChecker]
    telegram_bot: Optional[Any]
    notifier: Optional[NotifierPort]
    flash_crash_detector: Optional[FlashCrashDetector]
    risk_parameter_reloader: Optional[Any]
    config_manager: Optional[Any]
    alpha_discovery_scheduler: Optional[AlphaDiscoveryScheduler]
    strategy_synthesis_scheduler: Optional[StrategySynthesisScheduler]
    background_review_engine: Optional[Any]
    playbook_curator: Optional[Any]
    harness_service: Optional[Any]
    container: Optional[Any]
    plugin_engine: Optional[Any]
    universal_cron: Optional[Any]
    guardian_supervisor: Optional[Any]
    request_fallback_consent: Callable[[str], Any]

    def _init_learning_and_curator(self, container: Any, warmup_evt: Any) -> None:
        """Instantiate BackgroundReviewEngine (registered in DI) and PlaybookCurator."""
        from monika.application.analysis.memory.background_review import BackgroundReviewEngine
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
        from monika.application.scheduler.playbook_curator import PlaybookCurator

        crystallizer = SkillCrystallizer(self.settings)
        self.background_review_engine = BackgroundReviewEngine(self.settings, crystallizer=crystallizer)
        if not container.has("background_review_engine"):
            container.register_instance("background_review_engine", self.background_review_engine)
        self.playbook_curator = PlaybookCurator(self.settings)
        self.playbook_curator._warmup_complete = warmup_evt

    def _init_components(self) -> None:
        """Instantiate all components with their dependencies."""
        if not hasattr(self, "container") or self.container is None:
            from monika.application.bootstrap import bootstrap_application

            self.container = bootstrap_application(settings=self.settings)

        container = self.container
        assert container is not None

        if not container.has("shutdown_event"):
            container.register_instance("shutdown_event", self.shutdown_event)
        if hasattr(self, "_recovery_complete") and not container.has("recovery_complete_event"):
            container.register_instance("recovery_complete_event", self._recovery_complete)

        from monika.application.agent.task_registry import TaskRegistry
        from monika.application.analysis.stages.fundamental_stage import FundamentalStage
        from monika.application.analysis.stages.per_asset import PerAssetStage
        from monika.core.primitives.event_bus import get_event_bus
        from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
        from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
        from monika.application.scheduler.macro_data_scheduler import MacroDataScheduler
        from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
        from monika.application.scheduler.news_watcher import NewsWatcher
        from monika.application.scheduler.position_guardian import PositionGuardian
        from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
        from monika.application.scheduler.trigger_checker import TriggerChecker
        from monika.core.container import resolve_port
        from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
        from monika.domain.ports.notification_port import NotificationPort

        broker_gateway = resolve_port("broker_gateway_port", BrokerGatewayPort)
        notification_port = resolve_port("notification_port", NotificationPort)

        if not container.has("task_registry"):
            self.task_registry = TaskRegistry(self.shutdown_event)
            container.register_instance("task_registry", self.task_registry)
        else:
            self.task_registry = container.get("task_registry")

        if not container.has("event_bus"):
            self.event_bus = get_event_bus()
            container.register_instance("event_bus", self.event_bus)
        else:
            self.event_bus = container.get("event_bus")

        if not container.has("mt5_client"):
            if container.has("singleton:mt5_client"):
                self.mt5_client = container.get("singleton:mt5_client")
            else:
                self.mt5_client = broker_gateway.create_terminal_client(self.settings)
            container.register_instance("mt5_client", self.mt5_client)
        else:
            self.mt5_client = container.get("mt5_client")
        if not container.has("singleton:mt5_client"):
            container.register_instance("singleton:mt5_client", self.mt5_client)
        from monika.application.execution.health_check import FlakeTolerantHealthChecker

        self.mt5_health_checker = FlakeTolerantHealthChecker(self.mt5_client, ttl_seconds=30.0, grace_seconds=60.0)
        self.market_data_scheduler = MarketDataScheduler(
            self.settings, mt5_client=self.mt5_client, event_bus=self.event_bus
        )
        warmup_evt = getattr(self, "_warmup_complete", self._recovery_complete)
        self.macro_data_scheduler = MacroDataScheduler(self.settings, recovery_event=warmup_evt)
        self.macro_data_scheduler._initial_macro_complete = self._initial_macro_complete

        container.register("dry_run", self.dry_run)

        broker_adapter = container.get("broker_adapter")
        if broker_adapter is None:
            broker_adapter = broker_gateway.resolve_broker(self.settings)
            if broker_adapter is not None:
                container.register_instance("broker_adapter", broker_adapter)

        if broker_adapter is not None:
            logger.info(
                f"ExecutionService configured with {type(broker_adapter).__name__} ({getattr(broker_adapter, 'gateway_url', 'custom')})"
            )

        from monika.application.bootstrap import (
            resolve_shared_execution_service,
            resolve_shared_position_sizer,
            resolve_shared_risk_gate,
        )

        shared_position_sizer = container.get("position_sizer")
        if shared_position_sizer is None:
            shared_position_sizer = resolve_shared_position_sizer(settings=self.settings, mt5_client=self.mt5_client)
            container.register_instance("position_sizer", shared_position_sizer)

        shared_risk_gate = container.get("risk_gate")
        if shared_risk_gate is None:
            shared_risk_gate = resolve_shared_risk_gate(settings=self.settings, mt5_client=self.mt5_client)
            container.register_instance("risk_gate", shared_risk_gate)

        self.execution_service = container.get("execution_service")
        if self.execution_service is None:
            self.execution_service = resolve_shared_execution_service(
                settings=self.settings,
                mt5_client=self.mt5_client,
                dry_run=self.dry_run,
                broker_adapter=broker_adapter,
                risk_gate=shared_risk_gate,
                position_sizer=shared_position_sizer,
            )
            container.register_instance("execution_service", self.execution_service)
        else:
            self.execution_service.dry_run = self.dry_run
        if shared_risk_gate is None:
            shared_risk_gate = getattr(self.execution_service, "risk_gate", None)
        from monika.core.config.settings import resolve_mt5_magic

        mt5_common = self.settings.get("execution", {}).get("mt5_common_dir", "")
        expected_magic = resolve_mt5_magic(self.settings, default=None)
        hb_mgr: Any = broker_gateway.create_heartbeat_manager(common_path=mt5_common, expected_magic=expected_magic)
        self.heartbeat_mgr = hb_mgr
        ea_wd: Any = hb_mgr.get_watchdog()
        ea_wd.paper_trading = bool(self.dry_run)
        ea_wd.startup_grace_seconds = 45.0
        self.ea_watchdog = ea_wd

        self.edge_strategy_runner = EdgeStrategyRunner(
            self.settings,
            execution_service=self.execution_service,
            market_data_scheduler=self.market_data_scheduler,
            recovery_event=warmup_evt,
        )

        self.fundamental_stage = FundamentalStage(self.settings)
        self.per_asset_stage = PerAssetStage(self.settings, mt5_client=self.mt5_client)
        self.fundamental_stage.consent_callback = self.request_fallback_consent
        self.per_asset_stage.consent_callback = self.request_fallback_consent
        self.fundamental_stage.is_fallback_always_approved = lambda: getattr(self, "_fallback_always_approved", False)
        self.per_asset_stage.is_fallback_always_approved = lambda: getattr(self, "_fallback_always_approved", False)

        from monika.application.scheduler.position_exit_reviewer import PositionExitReviewer

        self.position_exit_reviewer = PositionExitReviewer(
            self.settings,
            per_asset_stage=self.per_asset_stage,
            execution_service=self.execution_service,
            recovery_event=self._recovery_complete,
        )

        from monika.application.scheduler.position_state_cache import get_position_state_cache
        from monika.core.paths import get_data_dir

        self.position_state_cache = get_position_state_cache()
        self.position_state_cache.update_snapshot(
            open_symbols=set(),
            orphan_symbols=set(),
            disk_kill_active=(get_data_dir() / "kill_switch.flag").exists(),
        )

        self.position_guardian = PositionGuardian(
            self.settings,
            execution_service=self.execution_service,
            recovery_event=self._recovery_complete,
            state_cache=self.position_state_cache,
        )
        from monika.application.scheduler.order_reconciler import OrderReconciler

        self.order_reconciler = OrderReconciler(
            self.settings,
            mt5_client=self.mt5_client,
            execution_service=self.execution_service,
            broker_adapter=getattr(self.execution_service, "broker_adapter", None),
            recovery_event=self._recovery_complete,
            shutdown_event=self.shutdown_event,
            dry_run=self.dry_run,
        )
        from monika.application.scheduler.active_calendar_poller import ActiveCalendarPoller

        self.active_calendar_poller = ActiveCalendarPoller(self.settings)

        self.trailing_stop_manager = TrailingStopManager(
            self.settings,
            execution_service=self.execution_service,
            recovery_event=self._recovery_complete,
            state_cache=self.position_state_cache,
        )

        try:
            from monika.application.scheduler.position_supervisor import PositionSupervisor

            self.position_supervisor = PositionSupervisor(
                mt5_client=self.mt5_client,
                settings=self.settings,
                recovery_event=self._recovery_complete,
            )
            if self.position_guardian is not None and hasattr(self.position_guardian, "check_and_protect"):
                guardian = self.position_guardian
                _last_guardian_time = [0.0]
                _last_pos_count = [0]

                async def _guardian_eval(pos: Any, acct: Any) -> None:
                    # Deduplicate 10s evaluation: run at most once per 60s unless position count changes
                    import time

                    now_m = time.monotonic()
                    pos_count = len(pos) if pos else 0
                    if pos_count != _last_pos_count[0] or (now_m - _last_guardian_time[0]) >= 60.0:
                        _last_guardian_time[0] = now_m
                        _last_pos_count[0] = pos_count
                        await guardian.check_and_protect(prefetched_positions=pos, prefetched_account=acct)

                self.position_supervisor.register_evaluator(
                    "position_guardian",
                    _guardian_eval,
                )
            if self.trailing_stop_manager is not None and hasattr(self.trailing_stop_manager, "run_once"):
                trailing_mgr = self.trailing_stop_manager
                _trailing_inflight = asyncio.Lock()
                _last_trailing_time = [0.0]
                _last_trailing_count = [-1]

                async def _trailing_eval(pos: Any, acct: Any) -> None:
                    import time

                    # Ensure state cache stays fresh across 10s supervisor cycles (including paper-trading DB positions)
                    if not trailing_mgr.state_cache.is_fresh():
                        await trailing_mgr.state_cache.ensure_fresh()
                    # Deduplicate: if no open positions in MT5 and no open positions in DB cache, skip redundant polling
                    if not pos and not trailing_mgr.state_cache.has_any_open_positions:
                        _last_trailing_count[0] = 0
                        if trailing_mgr.order_emulator and trailing_mgr.order_emulator.get_all_tracked():
                            await trailing_mgr.order_emulator.sync_positions([])
                        return

                    # Merge MT5 snapshot symbols into state cache
                    if pos:
                        open_syms = trailing_mgr.state_cache.open_symbols | {
                            str(p.get("symbol", "")).strip().upper().replace("/", "")
                            for p in pos
                            if isinstance(p, dict) and p.get("symbol")
                        }
                        trailing_mgr.state_cache.update_snapshot(open_symbols=open_syms)

                    # Single-flight + 30s cadence throttle (ClientOrderEmulator already evaluates every tick in RAM)
                    if _trailing_inflight.locked():
                        return
                    now_m = time.monotonic()
                    eff_count = len(pos) if pos else len(trailing_mgr.state_cache.open_symbols)
                    if (
                        _last_trailing_time[0] > 0.0
                        and eff_count == _last_trailing_count[0]
                        and (now_m - _last_trailing_time[0]) < 30.0
                    ):
                        return

                    async with _trailing_inflight:
                        _last_trailing_time[0] = time.monotonic()
                        _last_trailing_count[0] = eff_count
                        await trailing_mgr.run_once(prefetched_mt5_positions=pos)

                self.position_supervisor.register_evaluator(
                    "trailing_stop_manager",
                    _trailing_eval,
                )
        except Exception as e:
            logger.warning(f"PositionSupervisor initialization failed: {e}")
            self.position_supervisor = None

        from monika.application.scheduler.digest_slice_scheduler import DigestSliceScheduler
        from monika.application.scheduler.macro_brief_scheduler import MacroBriefScheduler
        from monika.application.scheduler.model_sync_scheduler import ModelSyncScheduler

        self.digest_slice_scheduler = DigestSliceScheduler(self.settings)
        self.digest_slice_scheduler._initial_scrape_complete = self._initial_scrape_complete
        self.macro_brief_scheduler = MacroBriefScheduler(
            self.settings,
            fundamental_stage=self.fundamental_stage,
        )
        self.macro_brief_scheduler._initial_scrape_complete = self._initial_scrape_complete
        self.macro_brief_scheduler._initial_macro_complete = self._initial_macro_complete
        self.model_sync_scheduler = ModelSyncScheduler(self.settings)

        self.cycle_scheduler = GraphCycleScheduler(
            self.settings,
            mt5_client=self.mt5_client,
            fundamental_stage=self.fundamental_stage,
            per_asset_stage=self.per_asset_stage,
            dry_run=self.dry_run,
            recovery_event=warmup_evt,
            macro_data_scheduler=self.macro_data_scheduler,
            execution_service=self.execution_service,
            risk_gate=shared_risk_gate,
            position_sizer=shared_position_sizer,
        )
        # Wire ActivityLogger to key components
        self.cycle_scheduler._activity_log = self._activity_log

        from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager

        self.turn_lease_manager = SymbolTurnLeaseManager.get_instance()

        self.news_watcher = NewsWatcher(
            self.settings,
            cycle_scheduler=self.cycle_scheduler,
            fundamental_stage=self.fundamental_stage,
            per_asset_stage=self.per_asset_stage,
            position_guardian=self.position_guardian,
            execution_service=self.execution_service,
        )
        self.news_watcher._activity_log = self._activity_log

        from monika.application.scheduler.post_release_analyzer import PostReleaseAnalyzer

        self.post_release_analyzer = PostReleaseAnalyzer(
            self.settings,
            per_asset_stage=self.per_asset_stage,
            fundamental_stage=self.fundamental_stage,
            execution_service=self.execution_service,
            mt5_client=self.mt5_client,
            dry_run=self.dry_run,
            cycle_scheduler=self.cycle_scheduler,
        )
        self.active_calendar_poller._news_watcher = self.news_watcher
        self.news_watcher._post_release_analyzer = self.post_release_analyzer
        self.active_calendar_poller._post_release_analyzer = self.post_release_analyzer

        self.trigger_checker = TriggerChecker(
            self.settings,
            per_asset_stage=self.per_asset_stage,
            execution_service=self.execution_service,
            cycle_scheduler=self.cycle_scheduler,
            recovery_event=self._recovery_complete,
        )

        # Telegram Bot (Presentation Interface injected via InterfacePort / ServiceContainer)
        bot_instance = self.container.get("telegram_bot") if self.container else None
        if bot_instance is not None:
            self.telegram_bot = bot_instance
        else:
            bot_factory = self.container.get("telegram_bot_factory") if self.container else None
            if callable(bot_factory):
                try:
                    self.telegram_bot = bot_factory(
                        settings=self.settings,
                        execution_service=self.execution_service,
                        cycle_scheduler=self.cycle_scheduler,
                    )
                except Exception as tg_err:
                    logger.warning(f"TelegramBot factory error: {tg_err}")
                    self.telegram_bot = None
            else:
                self.telegram_bot = None

        if self.telegram_bot is not None:
            self.telegram_bot._activity_log = self._activity_log
            self.telegram_bot.task_registry = self.task_registry
            self.telegram_bot.macro_brief_scheduler = self.macro_brief_scheduler

        self.notifier = notification_port.create_notifier()

        fc_det = container.get("flash_crash_detector") if container.has("flash_crash_detector") else None
        if fc_det is None:
            from monika.application.scheduler.flash_crash_detector import FlashCrashDetector

            fc_det = FlashCrashDetector(
                self.settings,
                notifier=self.notifier,
                mt5_client=self.mt5_client,
            )
            container.register_instance("flash_crash_detector", fc_det)
        else:
            fc_det.notifier = self.notifier
        if self.execution_service is not None:
            fc_det.execution_service = self.execution_service
            if hasattr(fc_det, "set_breakeven_callback"):
                fc_det.set_breakeven_callback(
                    self.execution_service.modify_position_sl_tp,
                    mt5_client=self.mt5_client,
                )
        self.flash_crash_detector = fc_det
        if self.execution_service is not None:
            if hasattr(self.execution_service, "gate") and getattr(self.execution_service, "gate", None):
                self.execution_service.gate.flash_crash_detector = self.flash_crash_detector
            if hasattr(self.execution_service, "risk_gate") and getattr(self.execution_service, "risk_gate", None):
                self.execution_service.risk_gate.flash_crash_detector = self.flash_crash_detector

        # Hot-Reload Risk Parameters (M-4)
        from monika.core.config.hot_reload import RiskParameterReloader
        from monika.core.config.settings import resolve_config_path

        settings_yaml_path = resolve_config_path()
        rg = getattr(self.execution_service, "risk_gate", None)
        if rg:
            self.risk_parameter_reloader = RiskParameterReloader(
                config_path=settings_yaml_path,
                risk_gate=rg,
                notifier=self.notifier,
                check_interval_seconds=15.0,
            )
        else:
            self.risk_parameter_reloader = None

        # Universal ConfigManager Pub/Sub Subscriptions
        from monika.core.config.config_manager import ConfigManager

        self._settings_lock = threading.Lock()
        self.config_manager = ConfigManager.get_instance()

        def _on_config_risk_update(payload: dict):
            if rg and hasattr(rg, "update_parameters"):
                try:
                    rg.update_parameters(payload)
                    logger.info("ConfigManager dispatched risk parameter reload to RiskGate")
                except Exception as ex:
                    logger.warning(f"Error applying ConfigManager risk update: {ex}")

        def _on_config_scheduler_update(payload: dict):
            cs = getattr(self, "cycle_scheduler", None)
            if cs:
                raw_hours = payload.get("analysis_cycle_hours", payload.get("cycle_interval_hours"))
                if raw_hours is not None:
                    try:
                        hours = float(raw_hours)
                        if hours > 0:
                            if hasattr(cs, "update_schedule"):
                                cs.update_schedule(cycle_hours=hours)
                            else:
                                cs.cycle_hours = hours
                            logger.info(f"ConfigManager updated cycle_hours to {hours}")
                    except Exception as ex:
                        logger.warning(f"Error applying ConfigManager scheduler update: {ex}")

        def _apply_scraping_runtime(scraping_payload: Any) -> None:
            if not isinstance(scraping_payload, dict) or not scraping_payload:
                return
            try:
                from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

                resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).configure_browser_runtime(scraping_payload)
            except Exception as ex:
                logger.debug(f"Scraping runtime config note: {ex}")

        _apply_scraping_runtime(self.settings.get("scraping"))

        def _on_config_scraping_update(payload: dict):
            _apply_scraping_runtime(payload)

        def _on_config_all_update(payload: dict):
            if isinstance(payload, dict):
                with self._settings_lock:
                    self.settings.clear()
                    self.settings.update(payload)
                _apply_scraping_runtime(payload.get("scraping"))
                mt5_cli = getattr(self, "mt5_client", None)
                if mt5_cli is not None and hasattr(mt5_cli, "_broker_utc_offset_seconds"):
                    mt5_cli._broker_utc_offset_seconds = None

        self.config_manager.subscribe("risk", _on_config_risk_update)
        self.config_manager.subscribe("scheduler", _on_config_scheduler_update)
        self.config_manager.subscribe("scraping", _on_config_scraping_update)
        self.config_manager.subscribe("all", _on_config_all_update)

        # Wire EventBus subscribers for sub-second reactive protection & live observability
        if self.event_bus:
            from monika.core.primitives.event_bus import OrderStateChangedEvent, TickPriceEvent
            from monika.domain.market.candle_ring_buffer import RingBufferHub
            from monika.application.scheduler.position_state_cache import get_position_state_cache

            pos_cache = get_position_state_cache()

            async def _on_order_state_change(evt: OrderStateChangedEvent):
                status = str(getattr(evt, "new_state", "") or getattr(evt, "to_state", "") or "").lower()
                sym = str(getattr(evt, "symbol", "") or "")
                if status in ("closed", "cancelled", "rejected", "expired") and sym:
                    pos_cache.mark_symbol_closed(sym)
                elif status in ("filled", "open") and sym:
                    pos_cache.mark_symbol_open(sym)
                pos_cache.invalidate()

            self.event_bus.subscribe(OrderStateChangedEvent, _on_order_state_change, priority=100)

            async def _on_ring_buffer_tick(evt: TickPriceEvent):
                RingBufferHub.get_instance().on_tick(
                    symbol=evt.symbol,
                    bid=evt.bid,
                    ask=evt.ask,
                    last=evt.last,
                    timestamp=evt.timestamp,
                )

            self.event_bus.subscribe(TickPriceEvent, _on_ring_buffer_tick, priority=20)

            if self.flash_crash_detector and hasattr(self.flash_crash_detector, "on_tick"):
                self.event_bus.subscribe(TickPriceEvent, self.flash_crash_detector.on_tick, priority=10)
            if self.position_guardian and hasattr(self.position_guardian, "on_tick"):
                self.event_bus.subscribe(TickPriceEvent, self.position_guardian.on_tick, priority=8)
            if self.trailing_stop_manager and hasattr(self.trailing_stop_manager, "on_tick"):
                self.event_bus.subscribe(TickPriceEvent, self.trailing_stop_manager.on_tick, priority=5)

            from collections import deque
            import time as _time
            from monika.core.primitives.event_bus import CircuitBreakerEvent, RiskBreachEvent

            fc_quorum_window: deque[tuple[float, str]] = deque()

            async def _on_circuit_breaker(evt: CircuitBreakerEvent):
                comp = str(getattr(evt, "component", "") or "global")
                is_active = bool(getattr(evt, "is_active", True))
                scope = str(getattr(evt, "scope", "global") or "global")
                symbol = getattr(evt, "symbol", None)
                cooldown_s = int(getattr(evt, "cooldown_seconds", 300) or 300)
                logger.warning(f"[EventBus] Circuit breaker received from {comp}: {evt.reason} (active={is_active})")
                if not (self.execution_service and hasattr(self.execution_service, "trigger_circuit_breaker")):
                    return

                if comp == "MQL5_EA_Bridge" and self.dry_run and is_active:
                    logger.warning("[EventBus] Ignoring MQL5_EA_Bridge trip in paper_trading mode.")
                    return

                if scope == "symbol" and comp.startswith("flash_crash"):
                    sym_key = str(symbol or comp.split(":", 1)[-1]).strip().upper()
                    now_m = _time.monotonic()
                    if is_active:
                        fc_quorum_window.append((now_m, sym_key))
                    while fc_quorum_window and (now_m - fc_quorum_window[0][0]) > 60.0:
                        fc_quorum_window.popleft()
                    distinct_syms = {s for _, s in fc_quorum_window}
                    if not is_active or len(distinct_syms) < 3:
                        logger.warning(
                            f"[SymbolQuarantine] {comp} isolated ({len(distinct_syms)}/3 distinct symbols in 60s)"
                        )
                        return
                    comp = "flash_crash_quorum"
                    scope = "global"
                    cooldown_s = max(cooldown_s, 300)

                try:
                    await self.execution_service.trigger_circuit_breaker(
                        f"{comp}: {evt.reason}",
                        cooldown_seconds=cooldown_s,
                        component=comp,
                        scope=scope,
                        symbol=symbol,
                        is_active=is_active,
                    )
                except Exception as cb_err:
                    logger.error(f"[EventBus] Failed to dispatch circuit breaker to ExecutionService: {cb_err}")

            async def _on_risk_breach(evt: RiskBreachEvent):
                logger.warning(f"[EventBus] Risk breach received: {evt.breach_type} (severity={evt.severity})")
                if getattr(evt, "severity", "").lower() in ("critical", "emergency") and self.execution_service:
                    try:
                        await self.execution_service.trigger_circuit_breaker(
                            f"Risk breach {evt.breach_type}: {getattr(evt, 'details', '')}",
                            component=f"risk_breach:{evt.breach_type}",
                        )
                    except Exception as rb_err:
                        logger.error(f"[EventBus] Failed to trip circuit breaker on risk breach: {rb_err}")

            self.event_bus.subscribe(CircuitBreakerEvent, _on_circuit_breaker, priority=10)
            self.event_bus.subscribe(RiskBreachEvent, _on_risk_breach, priority=10)
            logger.info("  [OK] EventBus CircuitBreakerEvent and RiskBreachEvent subscribed for safety protection")

        from monika.application.scheduler.alpha_discovery_scheduler import AlphaDiscoveryScheduler

        self.alpha_discovery_scheduler = AlphaDiscoveryScheduler(
            self.settings,
            recovery_event=warmup_evt,
            notifier=self.notifier,
            edge_strategy_runner=self.edge_strategy_runner,
        )

        from monika.application.scheduler.strategy_synthesis_scheduler import StrategySynthesisScheduler

        self.strategy_synthesis_scheduler = StrategySynthesisScheduler(
            self.settings,
            recovery_event=warmup_evt,
            notifier=self.notifier,
            edge_strategy_runner=self.edge_strategy_runner,
        )

        self._init_learning_and_curator(container, warmup_evt)

        # Initialize Universal PluginEngine Harness
        try:
            from monika.application.plugins.engine.engine import PluginEngine

            if not container.has("settings"):
                container.register_instance("settings", self.settings)

            # Initialize RecursiveHarnessService
            try:
                from monika.application.analysis.prompt.prompt_section_registry import (
                    get_prompt_section_registry,
                )
                from monika.application.analysis.recursive_harness.service import get_harness_service

                self.harness_service = get_harness_service(container=container, settings=self.settings)
                container.register_instance("harness_service", self.harness_service)

                psr = get_prompt_section_registry()

                def _inject_harness_lessons(ctx: Any = None) -> str:
                    svc = getattr(self, "harness_service", None)
                    if not svc:
                        return ""
                    ctx_map = ctx if isinstance(ctx, dict) else {}
                    domain = ctx_map.get("domain") or ctx_map.get("symbol") or "GENERAL"
                    return svc.library.format_domain_lessons_for_prompt(str(domain), max_lessons=2)

                psr.register(
                    section_id="harness_domain_lessons",
                    content=_inject_harness_lessons,
                    position="after_memory",
                    max_chars=2048,
                    plugin_id="harness_recursive_engine",
                )
                logger.info("[Builder] RecursiveHarnessService wired into container and PromptSectionRegistry.")
            except Exception as h_err:
                logger.debug(f"[Builder] Harness wiring notice: {h_err}")

            self.plugin_engine = PluginEngine(
                container=container,
                event_bus=self.event_bus,
                task_registry=self.task_registry,
            )
            from monika.core.paths import PACKAGE_ROOT

            plugins_dir = os.path.join(PACKAGE_ROOT, "application", "plugins")
            self.plugin_engine.discover_directory(plugins_dir)
            self.plugin_engine.discover_entrypoints()
            logger.info(f"[PluginEngine] Discovered {len(self.plugin_engine.registry)} plugins.")
            if self.risk_parameter_reloader:
                self.risk_parameter_reloader.subscribe(self.plugin_engine)
        except Exception as e:
            logger.warning(f"PluginEngine initialization error: {e}")

        # Initialize Universal Cron Scheduler
        try:
            from monika.application.scheduler.unified_cron_engine import get_unified_cron_engine

            self.universal_cron = get_unified_cron_engine()
            logger.info("  [OK] UnifiedCronEngine initialized")
        except Exception as e:
            logger.warning(f"UnifiedCronEngine initialization error: {e}")
        # Initialize Multi-Process Guardian Supervisor
        try:
            from monika.application.agent.monitors.process_guardian import GuardianSupervisor

            self.guardian_supervisor = GuardianSupervisor(settings=self.settings)
            logger.info("  [OK] Multi-Process GuardianSupervisor initialized")
        except Exception as e:
            logger.warning(f"GuardianSupervisor initialization error: {e}")
            self.guardian_supervisor = None

        logger.info("All components initialized")


__all__ = ["AgentBuilderComponent", "AgentBuilderMixin"]

AgentBuilderMixin = AgentBuilderComponent
