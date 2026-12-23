import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Callable, Coroutine, Optional, Protocol, runtime_checkable

from monika.application.analysis.stages.fundamental_stage import FundamentalStage
from monika.application.analysis.stages.per_asset import PerAssetStage
from monika.core.container import resolve_port
from monika.application.scheduler import _cycle_maintenance, _cycle_reporting
from monika.domain.ports.llm_runtime_port import LlmRuntimePort
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort
from monika.domain.risk.evaluators.dual_track import graduation_tracks, scoped_blocked_key

logger = logging.getLogger("TradingAgent.CycleScheduler")


async def _set_blocked_flag(
    store: SchedulerCycleStorePort,
    session: Any,
    key: str,
    cfg: Any,
    blocked: bool,
) -> None:
    target = "true" if blocked else "false"
    if cfg is not None:
        if cfg.value != target:
            cfg.value = target
            await store.commit_tx(tx=session)
    elif blocked:
        await store.upsert_system_config(key=key, value=target, tx=session)


async def _evaluate_hybrid_paper_gate(
    store: SchedulerCycleStorePort,
    perf_session: Any,
    settings: dict[str, Any],
    *,
    tracker: Any = None,
    grad_ids: tuple[str, ...] = (),
    is_mt5_demo: bool,
    is_dry_run: bool,
    min_trades: int,
    min_wr: float,
) -> tuple[bool, dict[str, bool], int, float]:
    """Evaluate FR-5.3 and scope ``auto_execute_paper_blocked:{track}`` independently per track."""
    import inspect

    from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
    from monika.domain.risk.evaluators.dual_track import TRACK_QUANT

    order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
    auto_exec_cfg = bool(settings.get("trading", {}).get("auto_execute", False))
    track_allowed: dict[str, bool] = {}
    total_closed = 0
    total_wins = 0
    for track in graduation_tracks(settings):
        strat_scope = grad_ids if (track == TRACK_QUANT and grad_ids) else None
        raw_call = (
            order_store.get_paper_trade_counts(tx=perf_session, track=track, strategy_ids=strat_scope)
            if strat_scope
            else order_store.get_paper_trade_counts(tx=perf_session, track=track)
        )
        if inspect.isawaitable(raw_call):
            try:
                counts = await raw_call
            except TypeError:
                if not strat_scope:
                    raise
                counts = await order_store.get_paper_trade_counts(tx=perf_session, track=track)
            t_closed = counts.closed
            t_wins = counts.wins
            t_wr = (float(t_wins) / float(t_closed) * 100.0) if t_closed > 0 else 0.0
        elif tracker is not None:
            stats = (
                await tracker.get_statistics(perf_session, strategy_ids=grad_ids)
                if grad_ids
                else await tracker.get_statistics(perf_session)
            )
            t_closed = int(stats.get("total_trades", 0) or 0)
            t_wr = float(stats.get("win_rate_pct", 0.0) or 0.0)
            return auto_exec_cfg if is_mt5_demo else False, {track: auto_exec_cfg}, t_closed, t_wr
        else:
            raise TypeError("execution_order_store.get_paper_trade_counts returned non-awaitable")
        total_closed += t_closed
        total_wins += t_wins
        key = scoped_blocked_key(track)
        cfg: Any = await store.get_system_config_row(key=key, tx=perf_session)
        is_blocked = bool(cfg and cfg.value == "true")
        if t_closed >= min_trades and t_wr < min_wr:
            await _set_blocked_flag(store, perf_session, key, cfg, True)
            track_allowed[track] = False
        elif is_mt5_demo:
            await _set_blocked_flag(store, perf_session, key, cfg, False)
            track_allowed[track] = auto_exec_cfg
        elif t_closed < min_trades:
            await _set_blocked_flag(store, perf_session, key, cfg, False)
            track_allowed[track] = False if (not is_dry_run and auto_exec_cfg) else auto_exec_cfg
        elif is_blocked:
            await _set_blocked_flag(store, perf_session, key, cfg, False)
            track_allowed[track] = auto_exec_cfg
        else:
            track_allowed[track] = auto_exec_cfg
    agg_wr = (float(total_wins) / float(total_closed) * 100.0) if total_closed > 0 else 0.0
    return any(track_allowed.values()), track_allowed, total_closed, agg_wr


def _cycle_store() -> SchedulerCycleStorePort:
    return resolve_port("scheduler_cycle_store", SchedulerCycleStorePort)


def _llm_runtime() -> LlmRuntimePort:
    return resolve_port("llm_runtime_port", LlmRuntimePort)


def _model_provider() -> ModelProviderGatewayPort:
    return resolve_port("model_provider_port", ModelProviderGatewayPort)


def _notification_port() -> NotificationPort:
    return resolve_port("notification_port", NotificationPort)


def _to_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


@runtime_checkable
class _TextGenerator(Protocol):
    async def generate_text(self, prompt: str, system_prompt: str = "") -> Optional[str]: ...


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    return _cycle_store().open_tx(read_only=read_only)


class CycleScheduler:
    def __init__(
        self,
        settings: dict,
        mt5_client: Optional[Any] = None,
        fundamental_stage: Optional[Any] = None,
        per_asset_stage: Optional[Any] = None,
        dry_run: bool = False,
        macro_data_scheduler: Optional[Any] = None,
        risk_gate: Optional[Any] = None,
        execution_service: Optional[Any] = None,
        position_sizer: Optional[Any] = None,
    ) -> None:
        self.settings = settings
        self._mt5 = mt5_client
        self.dry_run = dry_run
        self.macro_data_scheduler = macro_data_scheduler
        self._fundamental = fundamental_stage or FundamentalStage(settings)
        self._per_asset = per_asset_stage or PerAssetStage(settings)
        sched_cfg = settings.get("trading", {}).get("schedule", {})
        self.cycle_hours: float = sched_cfg.get("analysis_cycle_hours", 8.0)
        self.timezone_name: str = sched_cfg.get("timezone", "Asia/Jakarta")
        self.cycle_times_local: list[str] = sched_cfg.get("cycle_times_local") or self._default_times_from_interval(
            self.cycle_hours
        )
        self.daily_report_time_local: str = sched_cfg.get("daily_report_time_local", "08:00")
        self.weekly_report_day: int = sched_cfg.get("weekly_report_weekday", 5)
        self.run_immediately_on_first_start: bool = sched_cfg.get("run_immediately_on_first_start", False)
        self.catch_up_missed_cycles: bool = sched_cfg.get("catch_up_missed_cycles", True)
        self.catch_up_overdue_multiplier: float = sched_cfg.get("catch_up_overdue_multiplier", 1.5)
        self._reports_running: bool = False
        asset_cfg = settings.get("trading", {})
        from monika.domain.market.instrument_identity import filter_unrestricted_symbols

        raw_universe = asset_cfg.get("asset_universe", ["XAUUSD", "EURUSD"])
        self.asset_universe: list[str] = filter_unrestricted_symbols(
            list(raw_universe) if isinstance(raw_universe, list) else ["XAUUSD", "EURUSD"],
            asset_cfg.get("restricted_assets"),
        )
        self.mt5_timeframes: list[str] = asset_cfg.get("mt5", {}).get("timeframes", ["H1", "H4", "D1"])
        self._stage1_consecutive_failures = 0
        self._max_stage1_failures_before_alert = 2
        from monika.application.analytics.paper_tracker import PaperTracker

        self._paper_tracker = PaperTracker(settings)
        self._execution_service: Optional[Any] = execution_service
        self._position_sizer: Optional[Any] = position_sizer
        self._risk_gate: Optional[Any] = risk_gate
        self._activity_log: Optional[Any] = None
        self._running = False
        self._stop_event = asyncio.Event()
        self._background_tasks: set[asyncio.Task] = set()

        self.cache_warmer: Any = _llm_runtime().create_cache_warmer(self.settings)

    @property
    def fundamental_stage(self) -> Any:
        return self._fundamental

    @property
    def per_asset_stage(self) -> Any:
        return self._per_asset

    @property
    def paper_tracker(self) -> Any:
        return self._paper_tracker

    @property
    def mt5(self) -> Optional[Any]:
        return self._mt5

    @mt5.setter
    def mt5(self, value: Optional[Any]) -> None:
        self._mt5 = value

    @property
    def risk_gate(self) -> Optional[Any]:
        return self._risk_gate

    @risk_gate.setter
    def risk_gate(self, value: Optional[Any]) -> None:
        self._risk_gate = value

    @property
    def execution_service(self) -> Optional[Any]:
        return self._execution_service

    @execution_service.setter
    def execution_service(self, value: Optional[Any]) -> None:
        self._execution_service = value

    async def should_skip_full_cycle(self) -> tuple[bool, str]:
        return await self._should_skip_full_cycle()

    async def log(self, session: Any, message: str, *args: Any, **kwargs: Any) -> None:
        await self._log(session, message, *args, **kwargs)

    def record_stage1_failure(self) -> int:
        self._stage1_consecutive_failures += 1
        return self._stage1_consecutive_failures

    def reset_stage1_failures(self) -> None:
        self._stage1_consecutive_failures = 0

    @property
    def max_stage1_failures_before_alert(self) -> int:
        return self._max_stage1_failures_before_alert

    @property
    def stage1_consecutive_failures(self) -> int:
        return self._stage1_consecutive_failures

    @staticmethod
    def _default_times_from_interval(cycle_hours: float) -> list[str]:
        """
        Fallback: kalau user tidak mengonfigurasi `cycle_times_local` secara
        eksplisit, auto-generate jam-jam tetap harian yang merata mulai
        00:00 waktu lokal berdasarkan `analysis_cycle_hours`, sehingga
        cadence lama tetap dipertahankan tapi sekarang berupa jam tetap,
        bukan "jalan lalu tidur N jam".
        """
        try:
            ch = float(cycle_hours) if cycle_hours is not None else 8.0
        except ValueError, TypeError:
            ch = 8.0
        if ch <= 0 or ch == 8.0:
            return ["07:00", "15:00", "20:00"]
        n = max(1, int(round(24.0 / ch)))
        times = []
        for i in range(n):
            total_minutes = int(round(i * ch * 60)) % (24 * 60)
            hh, mm = divmod(total_minutes, 60)
            times.append(f"{hh:02d}:{mm:02d}")
        return times

    async def _pre_cycle_setup(self, forced: bool = False) -> dict:
        result = {
            "should_skip": False,
            "skip_reason": None,
            "weekend_symbols_override": None,
            "effective_auto_execute": self.settings.get("trading", {}).get("auto_execute", False),
        }
        store = _cycle_store()
        try:
            async with get_session() as budget_check:
                try:
                    from monika.application.analysis.tools.tool_executor import ToolExecutor

                    executor = ToolExecutor(budget_check, self.settings)
                    await executor._cleanup_stale_caches()
                except Exception as e:
                    logger.debug(f"Cache cleanup failed (non-fatal): {e}")
                if await store.is_budget_paused(settings=self.settings, force_recheck=True, tx=budget_check):
                    logger.warning(
                        "[PreCycleSetup] Paid LLM budget reached. Continuing cycle in ZERO-COST / FREE-TIER ONLY mode (paid models will be skipped)."
                    )
                rolling = await store.get_rolling_7day_cost(tx=budget_check)
                from monika.core.config.settings import DEFAULT_MONTHLY_BUDGET_USD

                budget = self.settings.get("cost_tracking", {}).get("monthly_budget_usd", DEFAULT_MONTHLY_BUDGET_USD)
                proj_monthly = _to_float(rolling.get("projected_monthly", 0.0))
                if proj_monthly > budget * 0.95:
                    logger.info(
                        f"[PreCycleSetup] Projected monthly cost ${proj_monthly:.2f} > 95% of budget ${budget:.2f}. Free fallbacks engaged."
                    )
        except Exception as e:
            logger.debug(f"Pre-cycle budget check failed (non-fatal): {e}")
        if not forced:
            from monika.application.validation.data_validator import validate_data_freshness

            async with get_session() as session:
                symbols_to_check = list(self.asset_universe) if self.asset_universe else ["EURUSD"]
                data_quality_cfg = self.settings.get("data_quality", {})
                max_ohlcv = data_quality_cfg.get("max_ohlcv_age_hours", {"M15": 1.5, "H4": 8.0})
                freshness = await validate_data_freshness(
                    session,
                    symbols_to_check,
                    ["H4", "M15"],
                    max_ohlcv_age_hours=max_ohlcv,
                    settings=self.settings,
                )
                if not freshness["ready"]:
                    msg = f"Data freshness validation failed: {freshness['errors']}. Will attempt to fetch in data_gathering node."
                    logger.warning(msg)
        from monika.core.config.settings import get_paper_graduation_thresholds

        thresholds = get_paper_graduation_thresholds(self.settings)
        paper_trades = 0
        paper_wr = 0.0
        min_paper_trades = thresholds.min_trades
        min_paper_wr = thresholds.min_win_rate_pct
        for attempt in range(2):
            try:
                from monika.application.analytics.paper_tracker import PaperTracker

                async with get_session() as perf_session:
                    from monika.core.config.strategy_profiles import (
                        DETERMINISTIC_QUANT_PROFILE_STRATEGIES,
                        STRATEGY_PROFILES,
                        get_profile_graduation_strategy_ids,
                    )

                    tracker = PaperTracker(self.settings)
                    active_prof = str(self.settings.get("trading", {}).get("strategy_profile") or "").strip()
                    hybrid_tracks = graduation_tracks(self.settings)
                    is_mt5_demo = bool(self._mt5 and getattr(self._mt5, "is_demo_account", False))
                    if hybrid_tracks:
                        eff_auto, track_allowed, paper_trades, paper_wr = await _evaluate_hybrid_paper_gate(
                            store,
                            perf_session,
                            self.settings,
                            tracker=tracker,
                            grad_ids=get_profile_graduation_strategy_ids(self.settings),
                            is_mt5_demo=is_mt5_demo,
                            is_dry_run=bool(getattr(self, "dry_run", False)),
                            min_trades=min_paper_trades,
                            min_wr=min_paper_wr,
                        )
                        result["track_auto_execute"] = track_allowed
                        result["effective_auto_execute"] = eff_auto
                        continue_legacy = False
                    else:
                        continue_legacy = True
                    if continue_legacy:
                        grad_ids = get_profile_graduation_strategy_ids(self.settings)
                        if grad_ids:
                            stats = await tracker.get_statistics(perf_session, strategy_ids=grad_ids)
                        elif active_prof in STRATEGY_PROFILES and active_prof != "ai_only":
                            stats = await tracker.get_statistics(
                                perf_session,
                                strategy_ids=tuple(sorted(DETERMINISTIC_QUANT_PROFILE_STRATEGIES)),
                            )
                        else:
                            stats = await tracker.get_statistics(perf_session)
                        paper_trades = stats.get("total_trades", 0)
                        paper_wr = stats.get("win_rate_pct", 0)
                        blocked_key = scoped_blocked_key(None)
                        blocked_cfg: Any = await store.get_system_config_row(
                            key=blocked_key,
                            tx=perf_session,
                        )
                        is_blocked = blocked_cfg and blocked_cfg.value == "true"

                        if paper_trades >= min_paper_trades and paper_wr < min_paper_wr:
                            if not is_blocked:
                                if blocked_cfg:
                                    blocked_cfg.value = "true"
                                    await store.commit_tx(tx=perf_session)
                                else:
                                    await store.upsert_system_config(
                                        key=blocked_key,
                                        value="true",
                                        tx=perf_session,
                                    )
                            logger.warning(
                                f"[PaperGate] Win-rate gate triggered ({'MT5 Demo' if is_mt5_demo else 'Live'}): "
                                f"{paper_trades}/{min_paper_trades} trades, WR {paper_wr:.1f}% < {min_paper_wr:.1f}%. Blocking auto_execute."
                            )
                            result["effective_auto_execute"] = False
                        elif is_mt5_demo:
                            logger.info(
                                f"[PaperGate] MT5 Demo Account detected ({getattr(self._mt5, 'account', 'active')}). "
                                f"Auto-execute allowed for live demo validation ({paper_trades}/{min_paper_trades} accumulated, WR: {paper_wr:.1f}%)."
                            )
                            if is_blocked and blocked_cfg:
                                blocked_cfg.value = "false"
                                await store.commit_tx(tx=perf_session)
                            result["effective_auto_execute"] = self.settings.get("trading", {}).get(
                                "auto_execute", False
                            )
                        elif paper_trades < min_paper_trades:
                            logger.info(
                                f"[PaperGate] Accumulation phase: {paper_trades}/{min_paper_trades} trades. auto_execute allowed to accumulate paper trade data. Ensure dry_run mode is active."
                            )
                            if is_blocked and blocked_cfg:
                                blocked_cfg.value = "false"
                                await store.commit_tx(tx=perf_session)
                            is_dry_run = bool(getattr(self, "dry_run", False))
                            if not is_dry_run and self.settings.get("trading", {}).get("auto_execute", False):
                                logger.critical(
                                    f"[SAFETY WARNING] auto_execute=True and paper_trades={paper_trades} < {min_paper_trades}. Real account requires {min_paper_trades} paper trades first! Suppressing live execution."
                                )
                                result["effective_auto_execute"] = False
                            if self.settings.get("trading", {}).get("auto_execute", False):
                                logger.warning(
                                    f"AUTO-EXECUTE SUPPRESSED: Performance gate failed. Trades: {paper_trades}/{min_paper_trades}, WR: {paper_wr:.1f}%/{min_paper_wr}%."
                                )
                        elif is_blocked and paper_wr >= min_paper_wr and (paper_trades >= min_paper_trades):
                            blocked_cfg.value = "false"
                            await store.commit_tx(tx=perf_session)
                            logger.info("Paper performance recovered. Unblocking auto-execute.")
                            result["effective_auto_execute"] = self.settings.get("trading", {}).get(
                                "auto_execute", False
                            )
                    if paper_trades >= min_paper_trades:
                        try:
                            from monika.application.analytics.edge_tracker import compute_edge_status

                            edge_status = await compute_edge_status(perf_session)
                            if edge_status.get("status") == "no_edge" and edge_status.get("total_trades", 0) >= 50:
                                result["effective_auto_execute"] = False
                                logger.critical(
                                    f"[EdgeGate] Statistical edge NOT confirmed after {edge_status['total_trades']} trades. Win rate: {edge_status['win_rate']}% (CI: {edge_status['ci_lower']}-{edge_status['ci_upper']}%). Auto-execute suppressed."
                                )
                        except Exception as e:
                            logger.debug(f"Edge status check failed (non-fatal): {e}")
                break
            except Exception as e:
                if attempt == 0:
                    logger.debug(f"Paper performance gate initial session error ({e}), retrying in 1.0s...")
                    await asyncio.sleep(1.0)
                    continue
                logger.error(f"Paper performance gate check failed: {e}. Forcing fail-closed auto_execute=False")
                result["effective_auto_execute"] = False
        if not forced:
            start = datetime.now(timezone.utc)
            weekday = start.weekday()
            hour = start.hour
            is_weekend_close = weekday == 4 and hour >= 21 or weekday == 5 or (weekday == 6 and hour < 21)
            if is_weekend_close:
                always_open = set(self.settings.get("trading", {}).get("24_7_assets", ["BTCUSD"]))
                active = [a for a in self.asset_universe if a in always_open]
                if not active:
                    logger.info("Market closed (weekend). No 24/7 assets. Skipping cycle.")
                    result.update({"should_skip": True, "skip_reason": "market_closed_weekend"})
                    return result
                logger.info(f"Weekend: running analysis for 24/7 assets only: {active}")
                result["weekend_symbols_override"] = active

        try:
            from monika.core.config.risk_defaults import get_timesfm_config

            target_syms = list(result.get("weekend_symbols_override") or self.asset_universe)
            tfm_cfg = get_timesfm_config(self.settings)
            profiles = tfm_cfg.get("schedule_profiles")
            if not isinstance(profiles, list) or not profiles:
                profiles = [{"timeframe": "H1", "horizon_steps": 24, "cache_ttl_hours": 3.5}]
            async with get_session() as tfm_sess:
                open_pos_syms: list[str] = []
                try:
                    open_rows = await _cycle_store().list_open_positions(tx=tfm_sess)
                    open_pos_syms = sorted(
                        {str(getattr(p, "symbol", "") or "") for p in open_rows if getattr(p, "symbol", None)}
                    )
                except Exception as pos_err:
                    logger.debug(f"[PreCycleSetup] Open positions lookup for D1 TimesFM skipped: {pos_err}")
                for prof in profiles:
                    if not isinstance(prof, dict):
                        continue
                    tf_name = str(prof.get("timeframe", "H1"))
                    h_steps = int(prof.get("horizon_steps", 24))
                    ttl_h = float(prof.get("cache_ttl_hours", 3.5))
                    raw_ctx = prof.get("context_length")
                    ctx_len = int(raw_ctx) if isinstance(raw_ctx, (int, float)) and int(raw_ctx) >= 16 else None
                    extra_syms: list[str] = open_pos_syms if tf_name == "D1" else []
                    batch_syms: list[str] = list(dict.fromkeys([*target_syms, *extra_syms]))
                    tfm_kwargs: dict[str, Any] = {
                        "settings": self.settings,
                        "symbols": batch_syms,
                        "tx": tfm_sess,
                        "timeframe": tf_name,
                        "horizon_steps": h_steps,
                        "respect_cache_ttl_hours": ttl_h,
                    }
                    if ctx_len is not None:
                        tfm_kwargs["context_length"] = ctx_len
                    await _llm_runtime().run_timesfm_universe_forecasts(**tfm_kwargs)
                await _cycle_store().commit_tx(tx=tfm_sess)
        except Exception as tfm_setup_err:
            logger.warning(f"[PreCycleSetup] TimesFM universe forecast batch error (non-fatal): {tfm_setup_err}")

        logger.info(
            f"[PreCycleSetup] effective_auto_execute={result['effective_auto_execute']}, paper_trades={paper_trades}/{min_paper_trades}, win_rate={paper_wr:.1f}%/{min_paper_wr}%, should_skip={result['should_skip']}"
        )
        return result

    async def run_once(self, forced: bool = False) -> dict:
        raise NotImplementedError("Use GraphCycleScheduler.run_once()")

    run_cycle = run_once

    async def _get_symbol_paper_stats(self, session: Any, symbol: str) -> dict:
        try:
            records: list[Any] = await _cycle_store().list_closed_paper_trades(
                symbol=symbol,
                exit_reasons=["sl_hit", "tp_hit"],
                limit=20,
                order_desc=True,
                tx=session,
            )
            if len(records) < 5:
                return {"sufficient": False, "trades": len(records)}
            wins = [r for r in records if r.exit_reason == "tp_hit"]
            win_rate = len(wins) / len(records) * 100
            return {
                "sufficient": True,
                "trades": len(records),
                "win_rate": win_rate,
                "blocked": win_rate < 35.0 and len(records) >= 8,
            }
        except Exception as e:
            logger.debug(f"Symbol stats check failed: {e}")
            return {"sufficient": False, "trades": 0}

    async def _should_skip_full_cycle(self) -> tuple[bool, str]:
        store = _cycle_store()
        async with get_session() as session:
            vix: Any = await store.get_latest_vix(tx=session)
            if vix and vix.close > 35:
                logger.warning(
                    f"VIX={vix.close:.1f} > 35 (extreme fear). Running analysis anyway — position protection critical during extreme volatility."
                )
            ranging_count = 0
            for symbol in self.asset_universe:
                adx_row: Any = await store.get_latest_indicator(
                    symbol=symbol,
                    timeframe="D1",
                    indicator_name="ADX_14",
                    tx=session,
                )
                if adx_row:
                    adx_data = json.loads(adx_row.value_json or "{}")
                    adx = adx_data.get("adx", 25) if isinstance(adx_data, dict) else float(adx_data)
                    if adx < 12:
                        ranging_count += 1
        return (False, "")

    async def _handle_weekend_positions(self) -> dict:
        return await _cycle_maintenance.handle_weekend_positions(self)

    async def start(self) -> None:
        self._running = True
        from monika.application.scheduler.wall_clock import parse_time_list, sleep_until_next

        logger.info(
            f"Cycle scheduler starting. Scheduled run times ({self.timezone_name}): "
            f"{self.cycle_times_local} | Assets: {self.asset_universe}"
        )
        if self.run_immediately_on_first_start:
            logger.info(
                "trading.schedule.run_immediately_on_first_start=true — "
                "running one analysis cycle immediately on startup (will consume API tokens)."
            )
            await self._safe_run_once()
        else:
            logger.info(
                "Note: analysis cycle is NOT run immediately on startup. This is intentional "
                "so restarts during development do not waste API budget. Use the Telegram "
                "/run command to trigger a manual cycle at any time."
            )

        while self._running:
            times = parse_time_list(self.cycle_times_local)
            target = await sleep_until_next(
                times, self.timezone_name, label="CycleScheduler", shutdown_event=self._stop_event
            )
            if not self._running:
                break
            logger.info(f"Scheduled time reached ({target.strftime('%Y-%m-%d %H:%M UTC')}). Running analysis cycle...")
            await self._safe_run_once()

    async def run_scheduled_reports_loop(self) -> None:
        """
        Menjalankan laporan harian + kalibrasi pada jam lokal tetap setiap
        hari, dan weekly edge assessment pada hari tertentu. Dipisahkan dari
        loop siklus analisis utama agar waktunya presisi, tidak lagi
        tergantung kapan loop siklus utama kebetulan bangun dari sleep.
        """
        from monika.application.scheduler.wall_clock import get_tzinfo, parse_time_list, sleep_until_next

        self._reports_running = True
        logger.info(
            f"Scheduled reports loop starting. Daily report time: {self.daily_report_time_local} {self.timezone_name}"
        )
        while self._reports_running:
            try:
                from monika.core.config.settings import load_settings

                fresh_settings = load_settings()
                sched_cfg = fresh_settings.get("trading", {}).get("schedule", {})
                self.timezone_name = sched_cfg.get("timezone", self.timezone_name)
                self.daily_report_time_local = sched_cfg.get("daily_report_time_local", self.daily_report_time_local)
                self.weekly_report_day = sched_cfg.get("weekly_report_weekday", self.weekly_report_day)
            except Exception as e:
                logger.debug(f"Reports loop settings reload failed (non-fatal): {e}")

            times = parse_time_list([self.daily_report_time_local])
            await sleep_until_next(times, self.timezone_name, label="DailyReport", shutdown_event=self._stop_event)
            if not self._reports_running:
                break

            try:
                await self._send_daily_report()
            except Exception as e:
                logger.error(f"Daily report failed: {e}")
            try:
                await self._run_daily_calibrations()
            except Exception as e:
                logger.error(f"Daily calibrations failed: {e}")

            from monika.core.primitives import clock as _clock

            local_dt = _clock.now().astimezone(get_tzinfo(self.timezone_name))
            if local_dt.weekday() == self.weekly_report_day:
                try:
                    await self._send_weekly_edge_assessment()
                except Exception as e:
                    logger.error(f"Weekly edge assessment failed: {e}")

    def schedule_cache_warm(
        self,
        session_id: str,
        prompt_tokens: int,
        warm_cost: float,
        miss_cost: float,
        warm_coro_fn: Callable[[], Coroutine[Any, Any, None]],
        phase: str = "active",
        ttl_ms: Optional[float] = None,
    ) -> bool:
        """
        Schedules economic background cache warming for an LLM prompt.
        Guaranteed LLM-only, never places orders, and failures never block cycle execution.
        """
        try:
            if not hasattr(self, "cache_warmer") or not self.cache_warmer:
                return False

            trading_cfg = (
                self.settings.get("trading", {})
                if isinstance(self.settings, dict)
                else getattr(self.settings, "trading", {})
            )
            if trading_cfg is None:
                trading_cfg = {}
            from monika.core.paths import get_data_dir
            from monika.core.security.estop import is_estop_active

            ks_cb = getattr(getattr(self, "_risk_gate", None), "_kill_switch_callback", None)
            kill_switch = (
                bool(
                    trading_cfg.get("kill_switch_active", False)
                    if isinstance(trading_cfg, dict)
                    else getattr(trading_cfg, "kill_switch_active", False)
                )
                or is_estop_active()
                or (get_data_dir() / "kill_switch.flag").exists()
                or (callable(ks_cb) and bool(ks_cb()))
            )
            if kill_switch:
                logger.info(f"[CycleScheduler] Kill-switch active; skipping cache warm for session '{session_id}'")
                return False

            return self.cache_warmer.schedule_warm(
                session_id=session_id,
                prompt_tokens=prompt_tokens,
                warm_cost=warm_cost,
                miss_cost=miss_cost,
                warm_coro_fn=warm_coro_fn,
                phase=phase,
                ttl_ms=ttl_ms,
            )
        except Exception as e:
            logger.warning(f"[CycleScheduler] Cache warming schedule failed for session '{session_id}': {e}")
            return False

    def stop(self) -> None:
        self._running = False
        self._reports_running = False
        self._stop_event.set()
        if hasattr(self, "cache_warmer") and self.cache_warmer:
            try:
                self.cache_warmer.cancel_all()
            except Exception as e:
                logger.warning(f"Error cancelling cache warmer tasks: {e}")
        logger.info("Cycle scheduler stop requested.")

    async def _run_daily_calibrations(self) -> None:
        await _cycle_reporting.run_daily_calibrations(self)

    async def _send_weekly_edge_assessment(self) -> None:
        await _cycle_reporting.send_weekly_edge_assessment(self)

    async def _send_daily_report(self) -> None:
        await _cycle_reporting.send_daily_report(self)

    async def _refresh_data_sources(self) -> dict:
        return await _cycle_maintenance.refresh_data_sources(self)

    async def _update_analysis_ground_truth(self) -> None:
        await _cycle_maintenance.update_analysis_ground_truth(self)

    async def _safe_run_once(self) -> None:
        await _cycle_maintenance.safe_run_once(self)

    async def _log(self, session: Any, description: str, category: str = "analysis") -> None:
        try:
            store = _cycle_store()
            store.add_activity_log(
                category="system",
                description=description,
                actor="cycle_scheduler",
                tx=session,
            )
            await store.commit_tx(tx=session)
        except Exception as e:
            logger.debug(f"Log write failed (non-fatal): {e}")

    async def _log_summary(self, summary: dict) -> None:
        async with get_session() as session:
            await self._log(session, f"Cycle summary: {json.dumps(summary, default=str)[:500]}", category="system")
