import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import re
import time
from typing import Any, AsyncContextManager, Optional
from zoneinfo import ZoneInfo

from monika.application.analysis.strategies.base_strategy import EdgeSignal, StrategyTier
from monika.application.analysis.strategies.decay_monitor import (
    DecayState,
    get_strategy_decay_monitor,
    safe_call_decay,
)
from monika.application.analysis.strategies.pretrade_gate import (
    TOXIC_PAIRS,
    evaluate_pretrade_gate,
)
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.scheduler._edge_strategy_evaluators import (
    arbitrate_and_route_candidates,
    materialize_and_route,
)
from monika.application.validation.data_validator import validate_data_freshness
from monika.core.config.trading_mode import resolve_trading_mode
import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import (
    attach_quant_scorecard,
    build_quant_scorecard,
    resolve_effective_strategy_slot,
)
from monika.domain.market.instrument_identity import is_equity_cfd_symbol
from monika.domain.ports.scheduler_risk_store_port import SchedulerRiskStorePort

logger = logging.getLogger("TradingAgent.EdgeStrategyRunner")
_EXPORTED_SEAMS = (json, math, EdgeSignal, DecayState, attach_quant_scorecard, build_quant_scorecard)


def _risk_store() -> SchedulerRiskStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_risk_store", SchedulerRiskStorePort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerRiskStorePort."""
    return _risk_store().open_tx(read_only=read_only)


_US_EQ_LONG_SLOTS: frozenset[str] = frozenset({"connors_rsi2_equity", "equity_intraday_gap_fade"})
_US_EQ_SHORT_SLOTS: frozenset[str] = frozenset({"equity_gap_fade_bear_short"})


def _is_slot_blocked_by_active(sig_slot: str, blocked_strategies: set[str]) -> bool:
    if sig_slot in blocked_strategies:
        return True
    if sig_slot in _US_EQ_LONG_SLOTS and (blocked_strategies & _US_EQ_SHORT_SLOTS):
        return True
    if sig_slot in _US_EQ_SHORT_SLOTS and (blocked_strategies & _US_EQ_LONG_SLOTS):
        return True
    return False


class EdgeStrategyRunner:
    def __init__(
        self,
        settings: dict,
        execution_service=None,
        poll_seconds: int = 60,
        market_data_scheduler=None,
        recovery_event: Optional[asyncio.Event] = None,
    ):
        self.settings = settings
        self.execution_service = execution_service
        self.poll_seconds = poll_seconds
        self.market_data_scheduler = market_data_scheduler
        self.recovery_event = recovery_event
        self._running = False
        self._stop_event = asyncio.Event()
        self._last_stale_warn_time = 0.0
        self._signal_cooldowns: dict[tuple[str, str], float] = {}
        self._consecutive_stops: dict[tuple[str, str], int] = {}
        self._gate_rejection_log_time: dict[tuple[str, str, str], float] = {}
        self.cooldown_seconds = float(
            self.settings.get("trading", {}).get("edge_strategy", {}).get("signal_cooldown_seconds", 3600)
        )

    async def start(self):
        self._running = True
        logger.info("EdgeStrategyRunner started")

        # Tunggu recovery selesai sebelum siklus pertama
        if self.recovery_event:
            from monika.application.orchestrator.startup_choreography import wait_cancellable_event

            if not await wait_cancellable_event(self.recovery_event, timeout=180.0, stop_events=(self._stop_event,)):
                return
        try:
            async with get_session() as session:
                await self.reload_strategies_from_db(session)
        except Exception as db_err:
            logger.debug(f"[EdgeStrategyRunner] Initial DB reload non-fatal: {db_err}")

        from monika.application.orchestrator.startup_choreography import wait_cancellable_sleep

        while self._running:
            try:
                await self.run_once()
            except Exception as e:
                logger.error(f"EdgeStrategyRunner cycle error: {e}")
            if not await wait_cancellable_sleep(self.poll_seconds, stop_events=(self._stop_event,)):
                break

    def stop(self):
        self._running = False
        if hasattr(self, "_stop_event"):
            self._stop_event.set()

    def hot_reload_strategy(self, strategy_id: str, parameters: dict, symbol: Optional[str] = None) -> None:
        """Dynamically hot-reloads strategy parameters without restarting the runner."""
        if not isinstance(parameters, dict):
            return
        edge_cfg = self.settings.setdefault("trading", {}).setdefault("edge_strategy", {})
        if symbol:
            sym_key = f"{strategy_id}_{symbol.upper()}"
            edge_cfg.setdefault(sym_key, {}).update(parameters)
        edge_cfg.setdefault(strategy_id, {}).update(parameters)
        try:
            from monika.application.analysis.strategies.registry import StrategyRegistry

            StrategyRegistry.hot_reload(strategy_id, parameters, symbol=symbol)
        except Exception as e:
            logger.debug(f"StrategyRegistry hot_reload non-fatal: {e}")
        target = f"'{strategy_id}' ({symbol.upper()})" if symbol else f"'{strategy_id}'"
        logger.info(f"[EdgeStrategyRunner] Hot-reloaded parameters for strategy {target}: {parameters}")

    async def reload_strategies_from_db(self, session) -> dict[str, dict]:
        """Loads all dynamic strategy parameter configurations and candidate alphas from DB."""
        try:
            from monika.application.analysis.strategies.registry import StrategyRegistry

            loaded = await StrategyRegistry._call_load_dynamic_parameters(
                session,
                settings=getattr(self, "settings", None),
            )
            edge_cfg = self.settings.setdefault("trading", {}).setdefault("edge_strategy", {})
            for strat_id, params in loaded.items():
                edge_cfg.setdefault(strat_id, {}).update(params)
            logger.info(f"[EdgeStrategyRunner] Reloaded {len(loaded)} strategy parameters from DB SystemConfig.")
            return loaded
        except Exception as e:
            logger.warning(f"[EdgeStrategyRunner] Failed to reload strategies from DB: {e}")
            return {}

    async def _is_in_cooldown(
        self,
        session,
        strategy_id: str,
        symbol: str,
        now_ts: float,
        cooldown_override: float | None = None,
    ) -> bool:
        """Cek cooldown sinyal menggunakan in-memory cache dengan fallback persistent ke database."""
        eff_cooldown = max(300.0, float(cooldown_override)) if cooldown_override is not None else self.cooldown_seconds
        # Dynamic Stoploss Guard: inspect consecutive stops from recent closed positions in DB
        key = (strategy_id, symbol)
        store = _risk_store()
        if key not in self._consecutive_stops:
            try:
                recent_closed = await store.list_recent_closed_positions(symbol=symbol, limit=5, tx=session)
                stops = 0
                for raw_reason, pnl in recent_closed:
                    reason = raw_reason.lower()
                    if "sl" in reason or "stop" in reason or pnl < 0:
                        stops += 1
                    else:
                        break
                self._consecutive_stops[key] = stops
            except Exception as exc:
                logger.debug("EdgeStrategyRunner consecutive stop tally skipped: %s", exc)

        if self._consecutive_stops.get(key, 0) >= 2:
            eff_cooldown = max(eff_cooldown * 2.0, 7200.0)

        last_sig_time = self._signal_cooldowns.get((strategy_id, symbol), 0.0)
        if now_ts - last_sig_time < eff_cooldown:
            return True

        # Fallback ke database jika in-memory cache kosong (mis. setelah restart)
        cutoff = clock.now() - timedelta(seconds=eff_cooldown)
        recent_analysis = await store.get_recent_strategy_analysis_time(
            symbol=symbol,
            strategy_id=strategy_id,
            cutoff=cutoff,
            tx=session,
        )

        if recent_analysis:
            if recent_analysis.tzinfo is None:
                recent_analysis = recent_analysis.replace(tzinfo=timezone.utc)
            self._signal_cooldowns[(strategy_id, symbol)] = recent_analysis.timestamp()
            return True

        return False

    @staticmethod
    def _is_nyse_equity_open_window(now_utc: datetime) -> bool:
        """Return True strictly during the 09:30-09:45 ET NYSE opening evaluation window."""
        from monika.application.validation.data_validator import _is_nyse_holiday

        utc_dt = now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc)
        et_dt = utc_dt.astimezone(ZoneInfo("America/New_York"))
        if et_dt.weekday() >= 5 or _is_nyse_holiday(et_dt.date()):
            return False
        mins = et_dt.hour * 60 + et_dt.minute
        return (9 * 60 + 30) <= mins <= (9 * 60 + 45)

    async def _poll_equity_open_snapshots(self, symbols: list[str], now_utc: datetime) -> int:
        """Populate (SYMBOL, 'OPEN_QUOTE') MarketSnapshotService with live NYSE open quotes without overwriting D1."""
        if not symbols:
            return 0
        mt5_client = (
            getattr(self.market_data_scheduler, "_mt5", None)
            or getattr(self.execution_service, "mt5", None)
            or getattr(self.execution_service, "mt5_client", None)
        )
        if mt5_client is None or not hasattr(mt5_client, "get_current_price"):
            return 0

        from monika.application.services.market_snapshot_service import MarketSnapshotService

        snap_svc = MarketSnapshotService.get_instance()
        targets = ["US500", *symbols] if "US500" not in symbols else list(symbols)
        sem = asyncio.Semaphore(16)
        updated = 0

        async def _fetch_one(sym: str) -> None:
            nonlocal updated
            async with sem:
                try:
                    quote = await mt5_client.get_current_price(sym)
                    if not isinstance(quote, dict):
                        return
                    bid = float(quote.get("bid", 0.0) or 0.0)
                    ask = float(quote.get("ask", 0.0) or 0.0)
                    last = float(quote.get("last", 0.0) or 0.0)
                    mid = last if last > 0 else ((bid + ask) / 2.0 if bid > 0 and ask > 0 else max(bid, ask))
                    if mid <= 0:
                        return
                    eff_ask = ask if ask > 0 else mid
                    eff_bid = bid if bid > 0 else mid
                    snap_svc.set_snapshot(
                        sym,
                        "OPEN_QUOTE",
                        timestamp=now_utc,
                        open_=mid,
                        high=mid,
                        low=mid,
                        close=mid,
                        volume=0.0,
                        indicators={"ask": eff_ask, "bid": eff_bid},
                    )
                    updated += 1
                except Exception as exc:
                    logger.debug(f"[EdgeStrategyRunner] Open quote poll skipped for {sym}: {exc}")

        await asyncio.gather(*(_fetch_one(s) for s in targets))
        return updated

    @staticmethod
    def _resolve_quant_universe_list(trading_cfg: dict[str, Any]) -> list[str]:
        explicit_qu = trading_cfg.get("quant_universe")
        if isinstance(explicit_qu, list) and explicit_qu:
            return list(explicit_qu)
        raw_file = str(trading_cfg.get("quant_universe_file") or "").strip()
        if raw_file:
            from pathlib import Path

            from monika.core.paths import get_repo_root, resolve_config_path

            cand_paths = [Path(raw_file)]
            if not Path(raw_file).is_absolute():
                rel_cfg = raw_file[7:] if raw_file.startswith("config/") else raw_file
                cand_paths.extend([get_repo_root() / raw_file, resolve_config_path(rel_cfg)])
            for cand in cand_paths:
                if cand.is_file():
                    try:
                        parsed = json.loads(cand.read_text(encoding="utf-8"))
                        items = parsed.get("symbols", parsed) if isinstance(parsed, dict) else parsed
                        loaded = [
                            str(it.get("symbol") if isinstance(it, dict) else it).strip()
                            for it in (items or ())
                            if (it.get("symbol") if isinstance(it, dict) else it)
                        ]
                        if loaded:
                            return loaded
                    except Exception as exc:
                        logger.warning(f"[EdgeStrategyRunner] Failed loading quant_universe_file {cand}: {exc}")
        return []

    async def run_once(self):
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
        decision_mode = str(trading_cfg.get("decision_mode") or "").lower()
        if decision_mode == "ai_only":
            logger.debug("EdgeStrategyRunner: skipping cycle (decision_mode=ai_only)")
            return

        tier1_universe = list(trading_cfg.get("asset_universe", []) or [])
        quant_universe = self._resolve_quant_universe_list(trading_cfg)
        universe: list[str] = []
        seen_u: set[str] = set()
        for raw_sym in [*tier1_universe, *quant_universe]:
            sym_str = str(raw_sym).strip()
            if sym_str and sym_str.upper() not in seen_u:
                seen_u.add(sym_str.upper())
                universe.append(sym_str)

        if not universe:
            return

        tier1_upper = {str(s).strip().upper() for s in tier1_universe if s}
        tier2_equities = [s for s in universe if is_equity_cfd_symbol(s) and s.upper() not in tier1_upper]
        tier1_non_eq = [s for s in universe if s not in tier2_equities]
        now_utc = clock.now()
        active_tier2 = tier2_equities if (tier2_equities and self._is_nyse_equity_open_window(now_utc)) else []
        active_universe = [*tier1_non_eq, *active_tier2]
        if not active_universe:
            return

        data_quality_cfg = self.settings.get("data_quality", {}) if isinstance(self.settings, dict) else {}
        max_ohlcv = data_quality_cfg.get("max_ohlcv_age_hours", {"H4": 8.0})
        from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

        eff_is_paper = resolve_paper_trading_enabled(self.settings)

        def _extract_stale(errors: list[str], candidates_syms: list[str]) -> set[str]:
            found: set[str] = set()
            for err in errors or []:
                err_str = str(err)
                for u in candidates_syms:
                    if re.search(rf"(?:^|\s){re.escape(u)}(?:/|\s|$)", err_str):
                        found.add(u)
            return found

        async with get_session() as session:
            stale_symbols: set[str] = set()
            errors_accum: list[str] = []

            if tier1_non_eq:
                t1_tfs = ["H4"]
                for strat_cls in StrategyRegistry._registry.values():
                    if getattr(strat_cls, "_custom_spec", None):
                        ctf = str(getattr(strat_cls, "timeframe", "") or "").strip().upper()
                        if ctf and ctf not in t1_tfs:
                            t1_tfs.append(ctf)
                freshness = await validate_data_freshness(
                    session,
                    symbols=tier1_non_eq,
                    timeframes=t1_tfs,
                    max_ohlcv_age_hours=max_ohlcv,
                    log_warning=False,
                )
                t1_errs = list(freshness.get("errors", []) or [])
                errors_accum.extend(t1_errs)
                stale_symbols.update(_extract_stale(t1_errs, tier1_non_eq))

            if active_tier2:
                d1_max_age = dict(max_ohlcv) if isinstance(max_ohlcv, dict) else {}
                d1_max_age.setdefault("D1", 96.0)
                t2_freshness = await validate_data_freshness(
                    session,
                    symbols=active_tier2,
                    timeframes=["D1"],
                    max_ohlcv_age_hours=d1_max_age,
                    log_warning=False,
                )
                t2_errs = list(t2_freshness.get("errors", []) or [])
                errors_accum.extend(t2_errs)
                stale_symbols.update(_extract_stale(t2_errs, active_tier2))

            valid_symbols = [s for s in active_universe if s not in stale_symbols]
            if active_tier2 and valid_symbols:
                valid_tier2 = [s for s in valid_symbols if s in set(active_tier2)]
                if valid_tier2:
                    await self._poll_equity_open_snapshots(valid_tier2, now_utc)
            if not valid_symbols:
                # Trigger on-demand sync jika semua data stale
                if self.market_data_scheduler and hasattr(self.market_data_scheduler, "sync_now"):
                    if not hasattr(self, "_bg_tasks"):
                        self._bg_tasks: set[asyncio.Task] = set()
                    _sync_task = asyncio.create_task(self.market_data_scheduler.sync_now())
                    self._bg_tasks.add(_sync_task)
                    _sync_task.add_done_callback(self._bg_tasks.discard)

                now_ts = time.time()
                if now_ts - self._last_stale_warn_time >= 3600:
                    self._last_stale_warn_time = now_ts
                    logger.warning(f"EdgeStrategyRunner: all symbols stale, skipping cycle: {errors_accum}")
                else:
                    logger.debug(f"EdgeStrategyRunner: all symbols stale, skipping cycle: {errors_accum}")
                return
            elif stale_symbols:
                logger.debug(
                    f"EdgeStrategyRunner: skipping stale symbols {len(stale_symbols)}, evaluating valid {len(valid_symbols)}"
                )

            pending_routes: list[tuple[float, float, str, list[Any], float, Any]] = []
            for symbol in valid_symbols:
                # 1. Pre-check: Scope duplicate position guard ke (symbol, is_paper, source_strategy_id)
                slot_res = await _risk_store().list_active_symbol_slots(
                    symbol=symbol,
                    is_paper=bool(eff_is_paper),
                    tx=session,
                )
                blocked_strategies: set[str] = set()
                legacy_block_all = slot_res.legacy_block_all
                for sid, dec_src in slot_res.blocked_slots:
                    slot = resolve_effective_strategy_slot(sid, dec_src)
                    if slot:
                        blocked_strategies.add(slot)
                    else:
                        legacy_block_all = True

                if legacy_block_all:
                    logger.debug(f"Active unattributed position/paper exists for {symbol}, skipping edge signal.")
                    continue

                # 2. Ambil Regime Info terkini untuk filter kompatibilitas rezim (skip untuk Tier-2 equity ALL-regime)
                regime_dict = None
                current_regime = None
                if not is_equity_cfd_symbol(symbol):
                    try:
                        from monika.application.analysis.calculators.technical_regime_calculator import (
                            classify_market_regime,
                        )

                        regime_dict = await classify_market_regime(session, symbol, self.settings)
                        current_regime = regime_dict.get("regime") if regime_dict else None
                    except Exception as reg_err:
                        logger.debug(f"classify_market_regime failed for {symbol}: {reg_err}")

                try:
                    signals = await StrategyRegistry.evaluate_all(
                        session, symbol, self.settings, current_regime=current_regime
                    )
                except Exception as e:
                    logger.error(f"evaluate_all failed for {symbol}: {e}")
                    await session.rollback()
                    continue

                # 3. Kumpulkan kandidat sinyal yang lolos gate dasar dan cooldown
                now_ts = time.time()
                candidates = []
                for sig in signals:
                    try:
                        if not sig.direction:
                            continue
                        if (sig.strategy_id, symbol.upper()) in TOXIC_PAIRS:
                            logger.debug(f"[{sig.strategy_id}] Suppressed toxic strategy/pair on {symbol}.")
                            continue
                        sig_slot = resolve_effective_strategy_slot(sig.strategy_id, "edge_registry") or sig.strategy_id
                        if _is_slot_blocked_by_active(sig_slot, blocked_strategies):
                            logger.debug(f"[{sig.strategy_id}] Active position already exists for {symbol}, skipping.")
                            continue
                        if await self._is_disabled(session, sig.strategy_id, symbol):
                            continue

                        # Check StrategyDecayMonitor
                        is_paper = resolve_trading_mode(self.settings).is_paper
                        decay_mon = get_strategy_decay_monitor()
                        if not safe_call_decay(decay_mon.is_tradeable, sig.strategy_id, is_paper=is_paper):
                            peeked = safe_call_decay(decay_mon.peek_health, sig.strategy_id, is_paper=is_paper)
                            st_lbl = peeked.state.value if peeked is not None else "unmonitored"
                            logger.debug(f"[{sig.strategy_id}] Suppressed by StrategyDecayMonitor (state={st_lbl})")
                            continue

                        tier = safe_call_decay(
                            StrategyRegistry.get_tier, sig.strategy_id, symbol=symbol, is_paper=is_paper
                        )
                        if tier == StrategyTier.QUARANTINED:
                            logger.debug(f"[{sig.strategy_id}] Suppressed: Strategy is QUARANTINED.")
                            continue

                        is_live_mode = not is_paper
                        if tier == StrategyTier.EXPERIMENTAL and is_live_mode:
                            logger.warning(
                                f"[{sig.strategy_id}] Suppressed in live mode: StrategyTier is EXPERIMENTAL (paper-shadow only)."
                            )
                            continue

                        # Incubation Gate: Synthesized alphas starting with 'alpha_' must have passed incubation
                        if sig.strategy_id.startswith("alpha_"):
                            strat_health = decay_mon.get_health(sig.strategy_id)
                            if not strat_health.is_incubation_passed:
                                logger.debug(
                                    f"[{sig.strategy_id}] Suppressed: Synthesized alpha has not passed incubation gate."
                                )
                                continue

                        # Cooldown check: Cegah materialisasi sinyal berulang dalam interval cooldown
                        sig_meta = getattr(sig, "meta", None) or {}
                        raw_cd = getattr(sig, "cooldown_seconds", None)
                        if raw_cd is None:
                            raw_cd = sig_meta.get("cooldown_seconds")
                        cd_override = max(300.0, float(raw_cd)) if raw_cd is not None else None
                        if await self._is_in_cooldown(
                            session, sig.strategy_id, symbol, now_ts, cooldown_override=cd_override
                        ):
                            logger.debug(f"[{sig.strategy_id}] Signal for {symbol} in cooldown, skipping.")
                            continue

                        strat_type = (
                            "mean_reversion"
                            if "mean_reversion" in sig.tags
                            else "trend"
                            if "trend" in sig.tags
                            else getattr(sig, "factor_family", None)
                        )
                        allowed, reason = await evaluate_pretrade_gate(
                            session, symbol, self.settings, strat_type, signal=sig
                        )
                        if not allowed:
                            gate_key = (sig.strategy_id, symbol, str(reason))
                            last_rej = self._gate_rejection_log_time.get(gate_key, 0.0)
                            if now_ts - last_rej >= self.cooldown_seconds:
                                if len(self._gate_rejection_log_time) > 500:
                                    self._gate_rejection_log_time = dict(
                                        list(self._gate_rejection_log_time.items())[-250:]
                                    )
                                self._gate_rejection_log_time[gate_key] = now_ts
                                logger.info(
                                    f"[{sig.strategy_id}/{symbol}] pretrade gate: {reason} (throttled {self.cooldown_seconds:.0f}s)"
                                )
                            else:
                                logger.debug(f"[{sig.strategy_id}/{symbol}] pretrade gate: {reason}")
                            continue

                        candidates.append(sig)
                    except Exception as e:
                        logger.error(f"[{sig.strategy_id}] candidate filtering failed for {symbol}: {e}")

                if not candidates:
                    continue

                best_rank = max(
                    float((getattr(c, "meta", None) or {}).get("ranking_score", getattr(c, "confidence", 0.0) or 0.0))
                    for c in candidates
                )
                best_conf = max(float(getattr(c, "confidence", 0.0) or 0.0) for c in candidates)
                pending_routes.append((best_rank, best_conf, symbol, candidates, now_ts, regime_dict))

            # Phase 1b: On-Demand TimesFM 3-frame market-neutral gate & 50/50 blend slot re-ranking
            pending_routes = await self._apply_timesfm_3frame_gate(session, pending_routes)

            # Phase 2: Dispatch cross-sectionally by Priority Tier (T1>T2>T3>T4>T5), then descending ranking_score
            from monika.core.risk.sleeve_policy import get_priority_tier

            pending_routes.sort(
                key=lambda item: (
                    min(get_priority_tier(getattr(c, "strategy_id", None)) for c in item[3]),
                    -item[0],
                    -item[1],
                    item[2],
                )
            )
            for _, _, sym_out, cands_out, ts_out, reg_out in pending_routes:
                await arbitrate_and_route_candidates(self, session, sym_out, cands_out, ts_out, reg_out)

    @staticmethod
    def _resolve_live_benchmark_quote(settings: dict[str, Any]) -> tuple[float, datetime] | None:
        """Read fresh live benchmark quote (default US500) from MarketSnapshotService."""
        from monika.application.services.market_snapshot_service import MarketSnapshotService
        from monika.core.config.settings import get_timesfm_config

        tfm_cfg = get_timesfm_config(settings)
        mr_cfg = tfm_cfg.get("mean_reversion_gate")
        bench_sym = str((mr_cfg if isinstance(mr_cfg, dict) else {}).get("benchmark_symbol", "US500"))
        snap_svc = MarketSnapshotService.get_instance()
        for tf_try in ("OPEN_QUOTE", "D1", "M15", "H1"):
            snap = snap_svc.get_snapshot(bench_sym, tf_try, max_age_seconds=900.0)
            if snap is not None and math.isfinite(snap.close) and snap.close > 0.0:
                return (float(snap.close), snap.timestamp)
        return None

    async def _apply_timesfm_3frame_gate(
        self,
        session: Any,
        pending_routes: list[tuple[float, float, str, list[Any], float, Any]],
    ) -> list[tuple[float, float, str, list[Any], float, Any]]:
        if not pending_routes:
            return pending_routes
        try:
            from monika.domain.ports.runtime_ports import get_timesfm_engine

            _tfm_cls = get_timesfm_engine()
            if _tfm_cls is None:
                return pending_routes
            _tfm_engine = _tfm_cls(self.settings)
            if not hasattr(_tfm_engine, "apply_equity_3frame_gate_and_rerank"):
                return pending_routes
            bench_quote = self._resolve_live_benchmark_quote(self.settings)
            return await _tfm_engine.apply_equity_3frame_gate_and_rerank(
                session, pending_routes, benchmark_live_quote=bench_quote
            )
        except Exception as tfm_mr_err:
            logger.warning(f"[EdgeStrategyRunner] TimesFM 3-frame MR gate skipped (non-fatal): {tfm_mr_err}")
            return pending_routes

    async def _is_disabled(self, session, strategy_id: str, symbol: str) -> bool:
        val = await _risk_store().get_system_config_value(
            key=f"strategy_disabled_{strategy_id}_{symbol}",
            tx=session,
        )
        return bool(val == "true")

    async def _resolve_reference_price(self, session, sig) -> float | None:
        if sig.strategy_id == "liquidity_sweep" and sig.meta.get("sweep_price"):
            return float(sig.meta["sweep_price"])
        last_bar = await _risk_store().get_latest_price_bar(
            symbol=sig.symbol,
            timeframe="H4",
            tx=session,
        )
        return float(last_bar[0]) if last_bar is not None else None

    async def _materialize_and_route(self, session, sig, regime_dict: Optional[dict] = None) -> None:
        await materialize_and_route(self, session, sig, regime_dict=regime_dict)
