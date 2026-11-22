import asyncio
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select

import monika.core.primitives.clock as clock
from monika.application.analysis.strategies.base_strategy import EdgeSignal, StrategyTier
from monika.application.analysis.strategies.decay_monitor import DecayState, get_strategy_decay_monitor
from monika.application.analysis.strategies.pretrade_gate import (
    TOXIC_PAIRS,
    evaluate_pretrade_gate,
)
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.core.risk.quant_scorecard import (
    attach_quant_scorecard,
    build_quant_scorecard,
    resolve_effective_strategy_slot,
)
from monika.application.validation.data_validator import validate_data_freshness
from monika.domain.market.instrument_identity import is_equity_cfd_symbol
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import (
    AssetAnalysis,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TradeTrigger,
)

logger = logging.getLogger("TradingAgent.EdgeStrategyRunner")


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
            try:
                await asyncio.wait_for(self.recovery_event.wait(), timeout=60.0)
            except asyncio.TimeoutError:
                logger.debug("EdgeStrategyRunner: Recovery wait timed out (60s), proceeding.")
        try:
            async with get_session() as session:
                await self.reload_strategies_from_db(session)
        except Exception as db_err:
            logger.debug(f"[EdgeStrategyRunner] Initial DB reload non-fatal: {db_err}")

        while self._running:
            try:
                await self.run_once()
            except Exception as e:
                logger.error(f"EdgeStrategyRunner cycle error: {e}")
            await asyncio.sleep(self.poll_seconds)

    def stop(self):
        self._running = False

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

            loaded = await StrategyRegistry.load_dynamic_parameters(session)
            edge_cfg = self.settings.setdefault("trading", {}).setdefault("edge_strategy", {})
            for strat_id, params in loaded.items():
                edge_cfg.setdefault(strat_id, {}).update(params)
            logger.info(f"[EdgeStrategyRunner] Reloaded {len(loaded)} strategy parameters from DB SystemConfig.")
            return loaded
        except Exception as e:
            logger.warning(f"[EdgeStrategyRunner] Failed to reload strategies from DB: {e}")
            return {}

    async def _is_in_cooldown(self, session, strategy_id: str, symbol: str, now_ts: float) -> bool:
        """Cek cooldown sinyal menggunakan in-memory cache dengan fallback persistent ke database."""
        eff_cooldown = self.cooldown_seconds
        # Dynamic Stoploss Guard: inspect consecutive stops from recent closed positions in DB
        key = (strategy_id, symbol)
        if key not in self._consecutive_stops:
            try:
                from monika.infrastructure.database.models import Position

                recent_closed = (
                    (
                        await session.execute(
                            select(Position)
                            .where(Position.symbol == symbol, Position.status == "closed")
                            .order_by(Position.closed_at.desc())
                            .limit(5)
                        )
                    )
                    .scalars()
                    .all()
                )
                stops = 0
                for pos in recent_closed:
                    reason = str(pos.exit_reason or "").lower()
                    pnl = float(pos.pnl or 0.0)
                    if "sl" in reason or "stop" in reason or pnl < 0:
                        stops += 1
                    else:
                        break
                self._consecutive_stops[key] = stops
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        if self._consecutive_stops.get(key, 0) >= 2:
            eff_cooldown = max(eff_cooldown * 2.0, 7200.0)

        last_sig_time = self._signal_cooldowns.get((strategy_id, symbol), 0.0)
        if now_ts - last_sig_time < eff_cooldown:
            return True

        # Fallback ke database jika in-memory cache kosong (mis. setelah restart)
        cutoff = clock.now() - timedelta(seconds=eff_cooldown)
        recent_analysis = (
            await session.execute(
                select(AssetAnalysis.generated_at)
                .where(
                    AssetAnalysis.symbol == symbol,
                    AssetAnalysis.source_strategy_id == strategy_id,
                    AssetAnalysis.generated_at >= cutoff,
                )
                .order_by(AssetAnalysis.generated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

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
        """Populate (SYMBOL, 'D1') MarketSnapshotService with live NYSE open quotes in bounded batches."""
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
                        "D1",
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

        await asyncio.gather(*(_fetch_one(s) for s in symbols))
        return updated

    async def run_once(self):
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
        decision_mode = str(trading_cfg.get("decision_mode") or "").lower()
        if decision_mode == "ai_only":
            logger.debug("EdgeStrategyRunner: skipping cycle (decision_mode=ai_only)")
            return

        tier1_universe = list(trading_cfg.get("asset_universe", []) or [])
        quant_universe = list(trading_cfg.get("quant_universe", []) or [])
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
                freshness = await validate_data_freshness(
                    session,
                    symbols=tier1_non_eq,
                    timeframes=["H4"],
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

            for symbol in valid_symbols:
                # 1. Pre-check: Scope duplicate position guard ke (symbol, is_paper, source_strategy_id)
                res_pos = await session.execute(
                    select(Position.id, Position.source_strategy_id, Position.decision_source).where(
                        Position.symbol == symbol,
                        Position.status == "open",
                        Position.is_paper == eff_is_paper,
                    )
                )
                res_paper = None
                if eff_is_paper:
                    res_paper = await session.execute(
                        select(
                            PaperTradeRecord.id,
                            PaperTradeRecord.source_strategy_id,
                            PaperTradeRecord.decision_source,
                        ).where(
                            PaperTradeRecord.symbol == symbol,
                            PaperTradeRecord.status.in_(["open", "pending"]),
                        )
                    )

                blocked_strategies: set[str] = set()
                legacy_block_all = False

                def _collect_blocked(res_obj) -> None:
                    nonlocal legacy_block_all
                    if res_obj is None:
                        return
                    rows = res_obj.all() if hasattr(res_obj, "all") else None
                    if isinstance(rows, (list, tuple)):
                        for row in rows:
                            sid = row[1] if len(row) > 1 else None
                            dec_src = row[2] if len(row) > 2 else None
                            slot = resolve_effective_strategy_slot(sid, dec_src)
                            if slot:
                                blocked_strategies.add(slot)
                            else:
                                legacy_block_all = True
                        return
                    scalar = res_obj.scalar_one_or_none() if hasattr(res_obj, "scalar_one_or_none") else None
                    if scalar is not None:
                        legacy_block_all = True

                _collect_blocked(res_pos)
                _collect_blocked(res_paper)

                if legacy_block_all:
                    logger.debug(f"Active unattributed position/paper exists for {symbol}, skipping edge signal.")
                    continue

                # 2. Ambil Regime Info terkini untuk filter kompatibilitas rezim di StrategyRegistry
                regime_dict = None
                current_regime = None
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
                        if sig_slot in blocked_strategies:
                            logger.debug(f"[{sig.strategy_id}] Active position already exists for {symbol}, skipping.")
                            continue
                        if await self._is_disabled(session, sig.strategy_id, symbol):
                            continue

                        # Check StrategyDecayMonitor
                        decay_mon = get_strategy_decay_monitor()
                        if not decay_mon.is_tradeable(sig.strategy_id):
                            peeked = decay_mon.peek_health(sig.strategy_id)
                            state_label = peeked.state.value if peeked is not None else "unmonitored"
                            logger.debug(
                                f"[{sig.strategy_id}] Suppressed by StrategyDecayMonitor (state={state_label})"
                            )
                            continue

                        # Evidence Store & Tier Admission Gate:
                        tier = StrategyRegistry.get_tier(sig.strategy_id, symbol=symbol)
                        if tier == StrategyTier.QUARANTINED:
                            logger.debug(f"[{sig.strategy_id}] Suppressed: Strategy is QUARANTINED.")
                            continue

                        from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

                        is_live_mode = not resolve_paper_trading_enabled(self.settings)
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
                        if await self._is_in_cooldown(session, sig.strategy_id, symbol, now_ts):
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

                # 4. Per-Symbol Signal De-duplicator & Quantitative Weighted Conviction Arbiter
                directions = {c.direction.lower() for c in candidates}
                if "buy" in directions and "sell" in directions:
                    # Separate candidate directions
                    buy_candidates = [c for c in candidates if c.direction.lower() == "buy"]
                    sell_candidates = [c for c in candidates if c.direction.lower() == "sell"]

                    decay_mon = get_strategy_decay_monitor()

                    def _get_strat_weight(s: EdgeSignal) -> float:
                        health = decay_mon.get_health(s.strategy_id)
                        state_val = getattr(health.state, "value", DecayState.ACTIVE.value).lower()
                        multiplier = 1.0
                        if state_val in (DecayState.MONITORING.value.lower(), "incubating"):
                            multiplier = 0.8
                        elif state_val in (DecayState.DECAYED.value.lower(), "degraded"):
                            multiplier = 0.5
                        return float(s.confidence or 0.5) * multiplier

                    w_buy = sum(_get_strat_weight(c) for c in buy_candidates)
                    w_sell = sum(_get_strat_weight(c) for c in sell_candidates)
                    total_w = w_buy + w_sell

                    # Supermajority conviction threshold (>= 70% dominance and significant net difference)
                    buy_ratio = w_buy / total_w if total_w > 0 else 0.5
                    sell_ratio = w_sell / total_w if total_w > 0 else 0.5

                    if buy_ratio >= 0.70 and (w_buy - w_sell) >= 0.35:
                        candidates = buy_candidates
                        logger.info(
                            f"[Ensemble] BUY conviction supermajority ({buy_ratio:.1%}, weight={w_buy:.2f} vs {w_sell:.2f}) "
                            f"overrode dissenting sell signal(s) on {symbol}."
                        )
                    elif sell_ratio >= 0.70 and (w_sell - w_buy) >= 0.35:
                        candidates = sell_candidates
                        logger.info(
                            f"[Ensemble] SELL conviction supermajority ({sell_ratio:.1%}, weight={w_sell:.2f} vs {w_buy:.2f}) "
                            f"overrode dissenting buy signal(s) on {symbol}."
                        )
                    else:
                        conflict_ids = [c.strategy_id for c in candidates]
                        logger.warning(
                            f"[Ensemble] Conflicting buy & sell signals on {symbol} across strategies {conflict_ids} "
                            f"without supermajority (BUY={buy_ratio:.1%}, SELL={sell_ratio:.1%}). "
                            f"Suppressing all to prevent market churn/whip."
                        )
                        continue

                signals_to_route: list[EdgeSignal] = []
                if len(candidates) == 1:
                    signals_to_route = [candidates[0]]
                else:
                    # Multi-signal ranking by (confidence, sharpe) descending
                    ranked = sorted(
                        candidates,
                        key=lambda s: (
                            float(getattr(s, "confidence", 0.0) or 0.0),
                            float(getattr(s, "sharpe", 0.0) or s.meta.get("sharpe", 0.0) or 0.0),
                        ),
                        reverse=True,
                    )
                    orthogonal_multi = any(
                        bool((getattr(c, "meta", None) or {}).get("pretrade_profile"))
                        or c.strategy_id
                        in ("asia_brk_metals", "metals_donchian_trend", "connors_rsi2_equity", "london_gold_breakout")
                        for c in candidates
                    )
                    if orthogonal_multi:
                        seen_sids: set[str] = set()
                        for sig_item in ranked:
                            if sig_item.strategy_id not in seen_sids:
                                seen_sids.add(sig_item.strategy_id)
                                signals_to_route.append(sig_item)
                        logger.info(
                            f"[ParallelQuant] Routing {len(signals_to_route)} orthogonal signals on {symbol}: "
                            f"{[s.strategy_id for s in signals_to_route]}"
                        )
                    else:
                        chosen_signal = ranked[0]
                        # Multi-strategy ensemble confirmation boost
                        base_conf = float(chosen_signal.confidence or 0.5)
                        boosted_conf = min(base_conf + 0.05, 0.95)
                        chosen_signal.confidence = boosted_conf
                        all_ids = [c.strategy_id for c in candidates]
                        chosen_signal.meta["ensemble_confirmed"] = True
                        chosen_signal.meta["ensemble_strategies"] = all_ids
                        logger.info(
                            f"[Ensemble] Multi-strategy concordance on {symbol} ({all_ids}). "
                            f"Selected {chosen_signal.strategy_id} with boosted confidence {boosted_conf:.2f}."
                        )
                        signals_to_route = [chosen_signal]

                # Record cooldown for all agreeing strategies on this symbol
                for c in candidates:
                    self._signal_cooldowns[(c.strategy_id, symbol)] = now_ts

                # 5. Route signal(s)
                for route_sig in signals_to_route:
                    try:
                        await self._materialize_and_route(session, route_sig, regime_dict=regime_dict)
                    except Exception as e:
                        logger.error(f"[{route_sig.strategy_id}] routing failed for {symbol}: {e}")
                        await session.rollback()

    async def _is_disabled(self, session, strategy_id: str, symbol: str) -> bool:
        cfg = (
            await session.execute(
                select(SystemConfig).where(SystemConfig.key == f"strategy_disabled_{strategy_id}_{symbol}")
            )
        ).scalar_one_or_none()
        return bool(cfg and cfg.value == "true")

    async def _resolve_reference_price(self, session, sig) -> float | None:
        if sig.strategy_id == "liquidity_sweep" and sig.meta.get("sweep_price"):
            return float(sig.meta["sweep_price"])
        last_bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == sig.symbol)
                .where(PriceOHLCV.timeframe == "H4")
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return float(last_bar.close) if last_bar else None

    async def _materialize_and_route(self, session, sig, regime_dict: Optional[dict] = None) -> None:
        if sig.entry_price is None:
            sig.entry_price = await self._resolve_reference_price(session, sig)
            if sig.entry_price is None:
                logger.error(f"[{sig.strategy_id}] No reference price for {sig.symbol}, cannot route.")
                return

        if sig.stop_loss is None or sig.take_profit is None:
            exit_style = getattr(sig, "exit_style", "intraday_adr")

            if exit_style == "intraday_adr":
                from monika.application.analysis.calculators.intraday_level_optimizer import compute_optimal_levels

                levels = await compute_optimal_levels(
                    session,
                    sig.symbol,
                    sig.direction,
                    sig.entry_price,
                    self.settings,
                    existing_sl=sig.stop_loss,
                    existing_tp=sig.take_profit,
                )
                if "error" in levels:
                    logger.error(
                        f"[{sig.strategy_id}] compute_optimal_levels failed for {sig.symbol}: {levels['error']}"
                    )
                    return
                if not levels.get("entry_allowed", True):
                    reason = levels.get("rejection_reason", "ADR room exhausted this cycle")
                    logger.info(
                        f"[{sig.strategy_id}] {sig.symbol}: Entry not allowed by level optimizer ({reason}), skipping."
                    )
                    return
                tp_candidates = levels.get("top_tp_candidates") or []
                sl_candidates = levels.get("top_sl_candidates") or []
                if sig.take_profit is None:
                    if not tp_candidates:
                        logger.error(f"[{sig.strategy_id}] No TP candidate for {sig.symbol}.")
                        return
                    sig.take_profit = float(tp_candidates[0]["price"])
                if sig.stop_loss is None:
                    if not sl_candidates:
                        logger.error(f"[{sig.strategy_id}] No SL candidate for {sig.symbol}.")
                        return
                    sig.stop_loss = float(sl_candidates[0]["price"])

            elif exit_style == "trend_trailing":
                from monika.application.analysis.calculators.intraday_level_optimizer import _get_atr

                atr = await _get_atr(session, sig.symbol)
                if atr is None or not math.isfinite(float(atr)) or float(atr) <= 0:
                    logger.error(f"[{sig.strategy_id}] Invalid ATR for {sig.symbol}, cannot compute trend SL.")
                    return

                trend_cfg = self.settings.get("trading", {}).get("edge_strategy", {}).get("trend_trailing") or {}
                risk_cfg = self.settings.get("trading", {}).get("risk", {})
                min_rr = float(risk_cfg.get("min_rr_ratio", 1.5))
                mult_map = risk_cfg.get("min_sl_atr_multiplier_by_symbol", {})
                default_sl_mult = trend_cfg.get("sl_atr_multiplier", 1.5)
                mult = mult_map.get(sig.symbol, mult_map.get("default", default_sl_mult))

                sl_dist = atr * max(mult, 1.0)
                tp_mult = float(trend_cfg.get("tp_sl_multiplier", 2.5))
                tp_dist = sl_dist * max(tp_mult, min_rr)

                # Optional ADR-based upper bound
                if trend_cfg.get("use_adr_cap", True):
                    try:
                        from monika.application.analysis.calculators.daily_range_calculator import (
                            compute_daily_range_context,
                        )

                        adr_ctx = await compute_daily_range_context(session, sig.symbol, self.settings)
                        if "error" not in adr_ctx and adr_ctx.get("adr"):
                            max_tp_adr = adr_ctx["adr"] * float(trend_cfg.get("max_tp_adr_multiple", 1.5))
                            if tp_dist > max_tp_adr and max_tp_adr >= sl_dist * min_rr:
                                tp_dist = max_tp_adr
                    except Exception as e:
                        logger.debug(f"ADR cap calculation failed for {sig.symbol} (non-fatal): {e}")

                if sig.direction == "buy":
                    sig.stop_loss = sig.stop_loss or (sig.entry_price - sl_dist)
                    sig.take_profit = sig.take_profit or (sig.entry_price + tp_dist)
                else:
                    sig.stop_loss = sig.stop_loss or (sig.entry_price + sl_dist)
                    sig.take_profit = sig.take_profit or (sig.entry_price - tp_dist)

        for name, val in [
            ("entry_price", sig.entry_price),
            ("stop_loss", sig.stop_loss),
            ("take_profit", sig.take_profit),
        ]:
            if val is None or not math.isfinite(float(val)) or float(val) <= 0:
                logger.error(
                    f"[{sig.strategy_id}] Failed to fully resolve valid finite entry/SL/TP for {sig.symbol} ({name}={val})."
                )
                return

        # Upstream R:R pre-filter check
        if sig.entry_price is None or sig.stop_loss is None or sig.take_profit is None:
            return
        risk_cfg = (self.settings or {}).get("trading", {}).get("risk", {})
        min_rr = float(risk_cfg.get("min_rr_ratio", 1.5))
        sl_dist = abs(float(sig.entry_price) - float(sig.stop_loss))
        tp_dist = abs(float(sig.take_profit) - float(sig.entry_price))
        if not math.isfinite(sl_dist) or sl_dist <= 0 or not math.isfinite(tp_dist):
            logger.error(f"[{sig.strategy_id}] Invalid zero SL distance for {sig.symbol}. Aborting route.")
            return
        actual_rr = tp_dist / sl_dist
        if not math.isfinite(actual_rr) or actual_rr < min_rr:
            logger.info(
                f"[{sig.strategy_id}] {sig.symbol} suppressed: R:R ratio {actual_rr:.2f} < minimum {min_rr:.2f} "
                f"(Entry={sig.entry_price}, SL={sig.stop_loss}, TP={sig.take_profit})"
            )
            return

        exempt = set(
            self.settings.get("trading", {}).get("edge_strategy", {}).get("macro_gate_exempt_strategies", ["gap_fade"])
        )
        sig_meta = sig.meta if isinstance(getattr(sig, "meta", None), dict) else {}
        if sig.strategy_id not in exempt and not sig_meta.get("macro_gate_exempt"):
            from monika.application.analysis.calculators.macro_bias_filter import evaluate_macro_alignment

            macro = await evaluate_macro_alignment(session, sig.symbol, sig.direction, self.settings)
            if macro.get("strong_conflict"):
                logger.info(
                    f"[{sig.strategy_id}] {sig.symbol} {sig.direction} blocked by macro gate: {macro['reasons']}"
                )
                return

        # Arbitrase dengan sinyal LLM terkini via SignalArbitrator
        from sqlalchemy import or_

        from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator
        from monika.infrastructure.database.models import VIXData

        arbitrator = SignalArbitrator(self.settings)

        # 1. Ambil VIX level terkini
        vix_val = 15.0
        try:
            vix_row = (
                await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))
            ).scalar_one_or_none()
            if vix_row and vix_row.close:
                vix_val = float(vix_row.close)
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        # 2. Ambil Regime Info terkini jika belum tersedia
        if regime_dict is None:
            regime_dict = {}
            try:
                from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime

                regime_dict = await classify_market_regime(session, sig.symbol, self.settings)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        # 3. Query sinyal LLM terkini
        recent_llm = None
        try:
            res = await session.execute(
                select(AssetAnalysis)
                .where(AssetAnalysis.symbol == sig.symbol)
                .where(
                    or_(
                        AssetAnalysis.decision_source.in_(
                            ["llm_debate", "llm_stage2", "langgraph_stage2", "ai_confluence"]
                        ),
                        AssetAnalysis.decision_source.like("%gemini%"),
                        AssetAnalysis.decision_source.like("%claude%"),
                        AssetAnalysis.source_strategy_id == "ai_confluence",
                        AssetAnalysis.source_strategy_id.is_(None),
                    )
                )
                .order_by(AssetAnalysis.generated_at.desc())
                .limit(1)
            )
            if hasattr(res, "scalar_one_or_none"):
                recent_llm = res.scalar_one_or_none()
        except Exception as e:
            logger.debug(f"Could not query recent LLM decision for arbitration (non-fatal): {e}")

        llm_dict = None
        if isinstance(recent_llm, AssetAnalysis) and recent_llm.generated_at:
            gen_at = (
                recent_llm.generated_at.replace(tzinfo=timezone.utc)
                if recent_llm.generated_at.tzinfo is None
                else recent_llm.generated_at
            )
            if (clock.now() - gen_at).total_seconds() < 21600:  # 6 jam siklus
                ez = {}
                try:
                    ez = json.loads(recent_llm.entry_zone) if recent_llm.entry_zone else {}
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                llm_dict = {
                    "decision": recent_llm.decision,
                    "confidence": recent_llm.confidence,
                    "risk_multiplier": recent_llm.risk_multiplier,
                    "entry_price": ez.get("price"),
                    "stop_loss": recent_llm.stop_loss,
                    "take_profit": recent_llm.take_profit,
                    "rationale": recent_llm.rationale,
                    "decision_source": recent_llm.decision_source,
                }

        arb_res = await arbitrator.arbitrate(
            session=session,
            symbol=sig.symbol,
            quant_signal=sig,
            llm_decision=llm_dict,
            vix_level=vix_val,
            regime_info=regime_dict,
        )

        if arb_res.decision in ("avoid", "wait"):
            logger.info(
                f"[{sig.strategy_id}] {sig.symbol} suppressed by SignalArbitrator: {arb_res.arbitration_reason}"
            )
            return

        sig.confidence = arb_res.confidence
        sig.meta["size_multiplier"] = arb_res.risk_multiplier
        sig.rationale = f"{sig.rationale} | [Arbitrator: {arb_res.selected_source}]"

        import uuid

        pair_group_id = None
        if sig.paired_leg:
            pair_group_id = str(uuid.uuid4())

        async def _materialize_leg(leg: EdgeSignal, is_hedge: bool = False):
            entry_type = "market"
            entry_price_val = leg.entry_price
            if hasattr(leg, "meta") and isinstance(leg.meta, dict):
                if leg.meta.get("entry_type") == "limit" and leg.meta.get("limit_price"):
                    entry_type = "limit"
                    entry_price_val = float(leg.meta["limit_price"])

            analysis = AssetAnalysis(
                symbol=leg.symbol,
                generated_at=clock.now(),
                decision=leg.direction,
                confidence=leg.confidence,
                entry_zone=json.dumps({"type": entry_type, "price": entry_price_val}),
                price_at_analysis=leg.entry_price,
                stop_loss=leg.stop_loss,
                take_profit=leg.take_profit,
                invalidation=f"Strategy exit: {leg.strategy_id}",
                rationale=leg.rationale,
                decision_source="edge_registry",
                risk_multiplier=float(leg.meta.get("size_multiplier", 1.0)),
            )
            analysis.source_strategy_id = leg.strategy_id
            if pair_group_id:
                analysis.pair_group_id = pair_group_id
            scorecard = build_quant_scorecard(
                strategy_id=leg.strategy_id,
                direction=leg.direction,
                confidence=leg.confidence,
                entry_price=entry_price_val,
                stop_loss=leg.stop_loss,
                take_profit=leg.take_profit,
                regime=str((leg.meta or {}).get("regime") or "UNKNOWN"),
                evidence_status=StrategyRegistry.get_tier(leg.strategy_id).value,
            )
            attach_quant_scorecard(analysis, scorecard)
            session.add(analysis)
            import inspect

            try:
                if hasattr(session, "flush"):
                    fl_res = session.flush()
                    if inspect.isawaitable(fl_res):
                        await fl_res
            except Exception as e:
                if hasattr(session, "rollback"):
                    rb_res = session.rollback()
                    if inspect.isawaitable(rb_res):
                        await rb_res
                logger.error(f"[{leg.strategy_id}] Failed to flush analysis for {leg.symbol}: {e}")
                return None

            max_hold = getattr(leg, "max_hold_minutes", None)
            if max_hold is not None and max_hold > 0:
                fire_at = (clock.now() + timedelta(minutes=float(max_hold))).isoformat()
                session.add(
                    TradeTrigger(
                        asset_analysis_id=analysis.id,
                        trigger_type="force_close",
                        condition_json=json.dumps(
                            {
                                "fire_at": fire_at,
                                "symbol": leg.symbol,
                                "reason": f"{leg.strategy_id} max_hold_minutes={max_hold} reached "
                                f"(force_session_close={getattr(leg, 'force_session_close', False)})",
                            }
                        ),
                        status="pending",
                    )
                )

            ttl_mins = getattr(leg, "ttl_minutes", None)
            if ttl_mins is not None and ttl_mins > 0:
                expire_at = (clock.now() + timedelta(minutes=float(ttl_mins))).isoformat()
                session.add(
                    TradeTrigger(
                        asset_analysis_id=analysis.id,
                        trigger_type="cancel_pending",
                        condition_json=json.dumps(
                            {
                                "fire_at": expire_at,
                                "symbol": leg.symbol,
                                "reason": f"{leg.strategy_id} ttl_minutes={ttl_mins} reached (order validity expired)",
                            }
                        ),
                        status="pending",
                    )
                )

            return analysis

        import inspect

        try:
            primary_analysis = await _materialize_leg(sig)
            if not primary_analysis:
                return

            sig_by_analysis_id: dict[int, EdgeSignal] = {primary_analysis.id: sig}
            analyses_to_execute = [primary_analysis]
            if sig.paired_leg:
                hedge_analysis = await _materialize_leg(sig.paired_leg, is_hedge=True)
                if not hedge_analysis:
                    logger.error(
                        f"[{sig.strategy_id}] Failed to materialize hedge leg for {sig.symbol}. Aborting pair."
                    )
                    if hasattr(session, "rollback"):
                        rb_res = session.rollback()
                        if inspect.isawaitable(rb_res):
                            await rb_res
                    return
                sig_by_analysis_id[hedge_analysis.id] = sig.paired_leg
                analyses_to_execute.append(hedge_analysis)

            await session.commit()
            if hasattr(session, "refresh"):
                for ana in analyses_to_execute:
                    ref_res = session.refresh(ana)
                    if inspect.isawaitable(ref_res):
                        await ref_res
        except Exception as mat_err:
            if hasattr(session, "rollback"):
                rb_res = session.rollback()
                if inspect.isawaitable(rb_res):
                    await rb_res
            logger.error(f"[{sig.strategy_id}] Atomized leg materialization failed: {mat_err}")
            return

        # Evidence Store Gate: Unvalidated/Experimental Alphas blocked from live execution
        from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

        tier = StrategyRegistry.get_tier(sig.strategy_id, symbol=sig.symbol)
        is_live = not resolve_paper_trading_enabled(self.settings)
        if is_live and tier != StrategyTier.VALIDATED:
            logger.warning(
                f"[{sig.strategy_id}] Blocked from live execution: StrategyTier is {tier.value}. "
                f"Requires VALIDATED status in evidence store. Persisted in shadow analysis mode only."
            )
            primary_analysis.execution_status = "shadow_only"
            primary_analysis.execution_notes = f"Live execution blocked: unvalidated alpha (tier={tier.value})"
            try:
                await session.commit()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            return

        # LangGraph Reactive Entry Point (CRITICAL-01)
        try:
            from monika.application.graph.reactive_graph import get_reactive_graph

            reactive_graph = get_reactive_graph()
            actionable_legs: list[tuple[str, dict[str, Any]]] = []
            for a in analyses_to_execute:
                leg_sig = sig_by_analysis_id.get(a.id, sig)
                raw_meta = getattr(leg_sig, "meta", None) if leg_sig is not None else None
                leg_meta = raw_meta if isinstance(raw_meta, dict) else {}
                leg_payload: dict[str, Any] = {
                    "analysis_id": a.id,
                    "decision": a.decision.lower(),
                    "confidence": a.confidence,
                    "stop_loss": a.stop_loss,
                    "take_profit": a.take_profit,
                    "source_strategy_id": a.source_strategy_id,
                    "decision_source": a.decision_source or "edge_registry",
                    "pair_group_id": pair_group_id,
                    "arbitrated_by": f"edge_strategy_runner:{sig.strategy_id}",
                }
                if isinstance(leg_meta.get("trailing_override"), dict):
                    leg_payload["trailing_override"] = dict(leg_meta["trailing_override"])
                    leg_payload["trailing_override_json"] = json.dumps(leg_meta["trailing_override"])
                for flag_key in ("pretrade_profile", "macro_gate_exempt", "slot_decay_eligible", "atr"):
                    if flag_key in leg_meta and leg_meta[flag_key] is not None:
                        leg_payload[flag_key] = leg_meta[flag_key]
                actionable_legs.append((a.symbol, leg_payload))
            regime_name = (regime_dict.get("regime", "normal") if regime_dict else "normal").lower()
            reactive_state = {
                "symbols": [a.symbol for a in analyses_to_execute],
                "actionable_trades": actionable_legs,
                "event_type": "edge_signal",
                "extra_context": f"Edge strategy execution: {sig.strategy_id}",
                "event_data": {
                    "strategy_id": sig.strategy_id,
                    "analyses": analyses_to_execute,
                    "pair_group_id": pair_group_id,
                    "regime_dict": regime_dict,
                },
                "market_regime": regime_name,
                "summary": {},
                "errors": [],
                "should_pause": False,
            }
            config = {
                "configurable": {
                    "scheduler": self,
                    "session": session,
                    "analyses": analyses_to_execute,
                }
            }
            logger.info(f"[{sig.strategy_id}] Routing edge signal through LangGraph ReactiveStateGraph...")
            await reactive_graph.ainvoke(reactive_state, config=config)
        except Exception as e:
            await session.rollback()
            logger.error(f"[{sig.strategy_id}] Reactive graph execution failed for {sig.symbol}: {e}", exc_info=True)
