"""Breaking-news reanalysis, Decision Model shock evaluation, and SL-tightening responder helpers."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from monika.core.config.strategy_profiles import is_classic_stage2_disabled
from monika.core.risk.trailing_math import is_exempt_news_sl_modification
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

logger = logging.getLogger("TradingAgent.NewsWatcher")


def _is_noul_yes(val: Any) -> bool:
    """Parse Noul YES/NO/bool output safely without treating string 'NO' as truthy."""
    if val is True:
        return True
    if isinstance(val, str):
        return val.strip().upper() in ("YES", "TRUE", "1")
    return False


def _shock_requires_protection(shock: Any) -> tuple[bool, bool, bool]:
    """Return `(threatens, breaker, tighten_sl)` booleans from a shock classification dict."""
    if not isinstance(shock, dict) or not shock:
        return False, False, False
    from monika.core.primitives.decision_primitives import extract_binary_prob

    threatens = _is_noul_yes(shock.get("threatens_positions"))
    breaker = _is_noul_yes(shock.get("requires_circuit_breaker"))
    p_tight = extract_binary_prob(shock, "should_tighten_stop")
    tighten = _is_noul_yes(shock.get("should_tighten_stop")) or (p_tight is not None and p_tight >= 0.65)
    return threatens, breaker, tighten


def _build_catalyst_summary_and_ccys(high_items: list[Any], affected_symbols: list[str]) -> tuple[str, list[str]]:
    catalyst_summary = f"{high_items[0].title}: {high_items[0].summary}" if high_items else "Major breaking news"
    affected_ccys = list(
        {sym[:3] for sym in affected_symbols} | {sym[3:6] for sym in affected_symbols if len(sym) >= 6}
    )
    return catalyst_summary, affected_ccys


async def trigger_reanalysis(
    watcher: Any,
    high_items: list[Any],
    affected_symbols: list[str],
    fallback_mode: bool = False,
) -> None:
    from monika.application.scheduler import news_watcher as _nw

    store = _nw._market_store()
    try:
        async with _nw.get_session(deferred=True) as session_inner:
            try:
                from monika.application.analysis.memory.chronicle_writer import ChronicleWriter
                from monika.application.analysis.prefetch.digest_slice_generator import DigestSliceGenerator

                c_writer = ChronicleWriter(watcher.settings)
                slice_gen = DigestSliceGenerator(watcher.settings)
                for h_item in high_items:
                    await c_writer.maybe_record_news_event(session_inner, h_item)
                now_u = datetime.now(timezone.utc)
                await slice_gen.generate_slice(session_inner, now_u - timedelta(hours=2), now_u, trigger="breaking")
            except Exception as e:
                logger.debug(f"NewsWatcher chronicle/slice generation on breaking event failed (non-fatal): {e}")

            open_pos_count = await store.count_open_positions(tx=session_inner)
            logger.info(
                f"NewsWatcher: Triggering re-analysis for {len(high_items)} high-impact items. Open positions: {open_pos_count}"
            )

            if open_pos_count > 0:
                try:
                    active_syms = await store.list_open_position_symbols(tx=session_inner)
                    has_shock_override = "evaluate_realtime_news_shock" in getattr(watcher, "__dict__", {})
                    if len(high_items) > 1 and not has_shock_override:
                        shocks = await evaluate_realtime_news_shocks_batch(
                            watcher, high_items, open_positions=active_syms
                        )
                    else:
                        shocks = [
                            await watcher.evaluate_realtime_news_shock(h_item, open_positions=active_syms)
                            for h_item in high_items
                        ]
                    for shock in shocks:
                        threatens, breaker, tighten = _shock_requires_protection(shock)
                        if threatens or breaker or tighten:
                            logger.warning(
                                f"[NewsWatcher DecisionShock] Critical headline threat to positions {active_syms} "
                                f"(threatens={threatens}, breaker={breaker}, tighten={tighten}). "
                                "Activating emergency protection."
                            )
                            if breaker and watcher._position_guardian:
                                await watcher._position_guardian.check_and_protect(emergency=True)
                            await watcher._tighten_sl_on_breaking_news(active_syms)
                            break
                except Exception as shock_err:
                    logger.debug(f"NewsWatcher Decision Model shock check error (non-fatal): {shock_err}")

            try:
                if await store.is_ai_budget_paused(settings=watcher.settings, tx=session_inner):
                    logger.info("NewsWatcher: Paid AI budget is paused. Running news re-analysis in free-tier mode.")

                cost_cfg = watcher.settings.get("cost_tracking", {})
                from monika.core.config.settings import DEFAULT_DAILY_BUDGET_USD, DEFAULT_WEEKLY_BUDGET_USD

                budget_summary: dict[str, Any] = await store.evaluate_ai_budget(
                    settings=watcher.settings, tx=session_inner
                )
                daily_budget = float(
                    budget_summary.get(
                        "daily_budget",
                        budget_summary.get("daily_limit", cost_cfg.get("daily_budget_usd", DEFAULT_DAILY_BUDGET_USD)),
                    )
                )
                weekly_budget = float(
                    budget_summary.get(
                        "weekly_budget",
                        budget_summary.get(
                            "weekly_limit", cost_cfg.get("weekly_budget_usd", DEFAULT_WEEKLY_BUDGET_USD)
                        ),
                    )
                )
                daily_cost = float(budget_summary.get("daily_cost", 0.0) or 0.0)
                weekly_cost = float(budget_summary.get("weekly_cost", 0.0) or 0.0)
                is_near_daily = daily_budget > 0 and daily_cost >= 0.90 * daily_budget
                is_near_weekly = weekly_budget > 0 and weekly_cost >= 0.90 * weekly_budget
                if is_near_daily or is_near_weekly:
                    symbols_with_pos = set(
                        await store.list_open_position_symbols(symbols=affected_symbols, tx=session_inner)
                    )
                    filtered = [s for s in affected_symbols if s in symbols_with_pos]
                    if len(filtered) < len(affected_symbols):
                        dropped = [s for s in affected_symbols if s not in symbols_with_pos]
                        reasons = []
                        if is_near_daily:
                            reasons.append(
                                f"Daily AI budget near ceiling (${daily_cost:.2f} >= ${0.90 * daily_budget:.2f})"
                            )
                        if is_near_weekly:
                            reasons.append(
                                f"Weekly AI budget near ceiling (${weekly_cost:.2f} >= ${0.90 * weekly_budget:.2f})"
                            )
                        logger.warning(
                            f"NewsWatcher: {'; '.join(reasons)}. Throttling news re-analysis for idle assets: {dropped}"
                        )
                        affected_symbols = filtered
                    if not affected_symbols:
                        logger.info(
                            "NewsWatcher: No affected symbols have open positions. Re-analysis suppressed under budget throttle."
                        )
                        return
            except Exception as budget_err:
                logger.error(f"NewsWatcher budget guard failed (failing closed): {budget_err}")
                return

            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            today_end = today_start + timedelta(days=1)
            today_trades = await store.count_trade_outcomes_between(
                start_at=today_start,
                end_at=today_end,
                tx=session_inner,
            )

        max_daily_trades = watcher.settings.get("trading", {}).get("risk", {}).get("max_daily_trades", 3)

        if today_trades >= max_daily_trades:
            logger.info(
                f"NewsWatcher: Daily trade limit reached ({today_trades}/{max_daily_trades}). "
                f"Skipping Stage 2 reanalysis to save tokens — risk gate would block execution anyway."
            )
            if watcher._fundamental_stage:
                logger.info(
                    "NewsWatcher: Running Stage 1 delta revision only (trade limit reached) to update macro brief."
                )
                catalyst_summary, affected_ccys = _build_catalyst_summary_and_ccys(high_items, affected_symbols)
                async with _nw.get_session(deferred=True) as session:
                    await watcher._fundamental_stage.patch_brief(
                        session,
                        catalyst_text=catalyst_summary,
                        catalyst_type="breaking_news",
                        affected_currencies=affected_ccys,
                    )
            return
    except Exception as e:
        logger.debug(f"NewsWatcher daily count check failed (non-fatal): {e}")

    if getattr(watcher, "_post_release_analyzer", None):
        calendar_items = [n for n in high_items if getattr(n, "source", "") == "calendar_poller"]
        non_calendar = [n for n in high_items if getattr(n, "source", "") != "calendar_poller"]
        if calendar_items and not non_calendar:
            logger.info(
                "[NewsWatcher] All breaking items from calendar_poller — "
                "PostReleaseAnalyzer handles targeted Stage 2 re-analysis. "
                "Running emergency position protection only."
            )
            if watcher._position_guardian:
                await watcher._position_guardian.check_and_protect(emergency=True)
            await watcher._tighten_sl_on_breaking_news(affected_symbols)
            return
        if non_calendar:
            high_items = non_calendar

    watcher._check_day_rollover()

    try:
        from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager

        lease_mgr = SymbolTurnLeaseManager.get_instance()
        top_title = high_items[0].title if high_items else "Breaking News Shock"
        coalesce_msg = (
            f"[BREAKING NEWS SHOCK] {top_title}. "
            f"Immediate market volatility catalyst detected. "
            f"Re-evaluate current bias, technical validity, and risk parameters."
        )
        coalesced_symbols = []
        for sym in list(affected_symbols):
            if await lease_mgr.coalesce_event(sym, coalesce_msg, sender="news_watcher"):
                coalesced_symbols.append(sym)
        if coalesced_symbols:
            logger.info(
                f"NewsWatcher: Successfully coalesced breaking shock into active analysis turns for {coalesced_symbols}."
            )
            affected_symbols = [s for s in affected_symbols if s not in coalesced_symbols]
            if not affected_symbols:
                logger.info("NewsWatcher: All affected symbols coalesced into active turns. Skipping redundant rerun.")
                return
    except Exception as lease_err:
        logger.debug(f"NewsWatcher: Event coalescence check non-fatal error: {lease_err}")

    POST_EVENT_DELAY_MINUTES = 15
    now = datetime.now(timezone.utc)
    pub_time = None
    if high_items:
        pub_raw = getattr(high_items[0], "published_at", None)
        if isinstance(pub_raw, datetime):
            pub_time = pub_raw if pub_raw.tzinfo is not None else pub_raw.replace(tzinfo=timezone.utc)
    target_settle = (pub_time or now) + timedelta(minutes=POST_EVENT_DELAY_MINUTES)
    remaining_wait = max(0.0, (target_settle - now).total_seconds()) if isinstance(target_settle, datetime) else 0.0

    if watcher._position_guardian:
        logger.info("Breaking news: running emergency position check...")
        await watcher._position_guardian.check_and_protect(emergency=True)
    await watcher._tighten_sl_on_breaking_news(affected_symbols)

    if is_classic_stage2_disabled(watcher.settings):
        logger.info(
            "[NewsWatcher] Classic Stage 2 disabled for active profile/engine; "
            "skipping PerAssetStage reanalysis (applying Stage-1 brief delta patch only)."
        )
        if watcher._fundamental_stage:
            catalyst_summary, affected_ccys = _build_catalyst_summary_and_ccys(high_items, affected_symbols)
            async with _nw.get_session(deferred=True) as session:
                await watcher._fundamental_stage.patch_brief(
                    session,
                    catalyst_text=catalyst_summary,
                    catalyst_type="breaking_news",
                    affected_currencies=affected_ccys,
                )
        return

    now = datetime.now(timezone.utc)
    symbols_to_reanalyze = []

    for sym in affected_symbols:
        last_time = watcher._last_reanalysis.get(sym)
        if last_time is None:
            symbols_to_reanalyze.append(sym)
            watcher._last_reanalysis[sym] = now
        else:
            elapsed_minutes = (now - last_time).total_seconds() / 60
            if elapsed_minutes >= watcher._min_reanalysis_interval_minutes:
                symbols_to_reanalyze.append(sym)
                watcher._last_reanalysis[sym] = now
            else:
                logger.info(
                    f"News watcher: Skipping {sym} reanalysis "
                    f"({elapsed_minutes:.0f}min < {watcher._min_reanalysis_interval_minutes}min cooldown)"
                )

    if not symbols_to_reanalyze:
        logger.info("NewsWatcher: All affected symbols in cooldown. Skipping settling delay and rerun.")
        return

    await watcher._save_persistent_state_async()

    if remaining_wait > 0:
        logger.info(
            f"Breaking news settling window target: {target_settle.strftime('%H:%M:%S UTC')} "
            f"(waiting {remaining_wait / 60:.1f}min)..."
        )
        await asyncio.sleep(remaining_wait)
        if getattr(watcher, "_stop_event", None) and watcher._stop_event.is_set():
            return

    catalyst_summary, affected_ccys = _build_catalyst_summary_and_ccys(high_items, affected_symbols)

    async def _do_stage1_patch() -> None:
        if watcher._fundamental_stage:
            async with _nw.get_session(deferred=True) as session:
                await watcher._fundamental_stage.patch_brief(
                    session,
                    catalyst_text=catalyst_summary,
                    catalyst_type="breaking_news",
                    affected_currencies=affected_ccys,
                )

    if watcher._targeted_reruns_today >= watcher._max_targeted_reruns:
        logger.warning(
            f"Breaking news: targeted rerun budget exhausted "
            f"({watcher._targeted_reruns_today}/{watcher._max_targeted_reruns}). "
            f"Skipping targeted Stage-2 reruns for {symbols_to_reanalyze} to preserve budget."
        )
        await _do_stage1_patch()
        return

    watcher._targeted_reruns_today += 1
    watcher._targeted_rerun_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    watcher._save_persistent_state()

    logger.info(
        f"Breaking news: running Stage 1 delta revision + Stage 2 for {symbols_to_reanalyze}. "
        f"Targeted rerun budget: {watcher._targeted_reruns_today}/{watcher._max_targeted_reruns}."
    )

    post_event_context = (
        f"\n\nPOST-EVENT CONTEXT: This analysis is triggered {POST_EVENT_DELAY_MINUTES} minutes "
        f"after breaking news: {high_items[0].title[:100] if high_items else 'Unknown shock'}. "
        f"This is a POST-EVENT window — highest quality entry opportunity. "
        f"Look for: (1) Initial spike reversal, (2) Re-test of pre-news level, "
        f"(3) Structure reset with fresh FVG/OB created by the news spike."
    )

    cycle_lock = getattr(watcher._cycle_scheduler, "_cycle_lock", None) if watcher._cycle_scheduler else None
    if cycle_lock:
        async with cycle_lock:
            await _do_stage1_patch()
            if watcher._per_asset_stage and symbols_to_reanalyze:
                await watcher._run_targeted_reanalysis_and_route(
                    symbols=symbols_to_reanalyze, context=post_event_context
                )
    else:
        await _do_stage1_patch()
        if watcher._per_asset_stage and symbols_to_reanalyze:
            await watcher._run_targeted_reanalysis_and_route(symbols=symbols_to_reanalyze, context=post_event_context)


async def run_targeted_reanalysis_and_route(watcher: Any, symbols: list[str], context: str) -> None:
    """Run targeted per-asset reanalysis and route actionable trades to execution."""
    from monika.application.scheduler import news_watcher as _nw

    if watcher._per_asset_stage is None:
        return
    from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager

    lease_mgr = SymbolTurnLeaseManager.get_instance()
    holder_id = f"news_watcher_{int(datetime.now(timezone.utc).timestamp())}"
    acquired_symbols = []

    try:
        for sym in symbols:
            if await lease_mgr.acquire_lease(sym, holder_id=holder_id, ttl_seconds=300.0):
                acquired_symbols.append(sym)

        if not acquired_symbols:
            logger.info(f"[NewsWatcher] No symbol leases acquired from candidate list {symbols}; skipping reanalysis.")
            return

        pa_results = await watcher._per_asset_stage.run_all(
            session_factory=_nw.get_session,
            symbols=acquired_symbols,
            is_secondary=True,
            use_session_trigger_client=True,
            extra_context=context,
            skip_cooldown=True,
        )
        actionable = (
            [
                (sym, r)
                for sym, r in pa_results.items()
                if isinstance(r, dict) and r.get("decision") in ("buy", "sell") and r.get("analysis_id")
            ]
            if isinstance(pa_results, dict)
            else []
        )
        if actionable:
            trade_summary = ", ".join(
                f"{sym} {r.get('decision', '').upper()} @ {r.get('entry_price')} "
                f"(SL: {r.get('stop_loss')}, TP: {r.get('take_profit')}, ID: {r.get('analysis_id')})"
                if isinstance(r, dict)
                else str(sym)
                for sym, r in actionable
            )
            logger.info(
                f"[NewsWatcher] Found {len(actionable)} actionable trade(s) from news reanalysis: [{trade_summary}]"
            )
            try:
                from monika.application.graph.reactive_graph import get_reactive_graph

                reactive_graph = get_reactive_graph()
                scheduler_ctx = watcher._cycle_scheduler or watcher
                reactive_state = {
                    "symbols": symbols,
                    "actionable_trades": actionable,
                    "event_type": "news_event",
                    "extra_context": context,
                    "event_data": {"source": "news_watcher", "symbols": symbols},
                    "market_regime": "normal",
                    "summary": {},
                    "errors": [],
                    "should_pause": False,
                }
                config = {"configurable": {"scheduler": scheduler_ctx}}
                logger.info("[NewsWatcher] Routing actionable trades through LangGraph ReactiveStateGraph...")
                await reactive_graph.ainvoke(reactive_state, config=config)
            except Exception as e:
                logger.error(f"[NewsWatcher] LangGraph reactive execution failed: {e}", exc_info=True)
    except Exception as e:
        logger.error(f"[NewsWatcher] Targeted reanalysis failed: {e}")
    finally:
        for sym in acquired_symbols:
            await lease_mgr.release_lease(sym, holder_id=holder_id)


async def tighten_sl_on_breaking_news(watcher: Any, affected_symbols: list[str]) -> None:
    """Tighten SL to breakeven (+ spread buffer) for open positions on affected symbols."""
    from monika.application.scheduler import news_watcher as _nw

    if not watcher._execution_service or not affected_symbols:
        return
    try:
        async with _nw.get_session(read_only=True) as session:
            positions = await _nw._market_store().list_open_positions_for_symbols(
                symbols=affected_symbols,
                tx=session,
            )

            for pos in positions:
                if not pos.ticket:
                    continue
                if is_exempt_news_sl_modification(
                    getattr(pos, "trailing_override_json", None),
                    source_strategy_id=getattr(pos, "source_strategy_id", None),
                    decision_source=getattr(pos, "decision_source", None),
                ):
                    logger.info(
                        f"NewsWatcher: Skipping SL tighten for exempt/fixed-horizon position "
                        f"{pos.symbol} ticket={pos.ticket}"
                    )
                    continue
                direction = (pos.direction or "").lower()
                entry = pos.entry_price
                current_sl = pos.sl

                if not entry:
                    continue

                current_price = None
                if hasattr(watcher._execution_service, "get_current_price"):
                    try:
                        current_price = await watcher._execution_service.get_current_price(pos.symbol)
                    except Exception as exc:
                        logger.debug("NewsResponder live price probe skipped for %s: %s", pos.symbol, exc)
                if current_price is None and hasattr(watcher._execution_service, "mt5"):
                    try:
                        tick = await watcher._execution_service.mt5.get_current_price(pos.symbol)
                        if isinstance(tick, dict):
                            current_price = tick.get("bid") if direction == "buy" else tick.get("ask")
                    except Exception as exc:
                        logger.debug("NewsResponder MT5 quote probe skipped for %s: %s", pos.symbol, exc)
                pos_curr_price = pos.current_price
                if current_price is None and pos_curr_price is not None:
                    current_price = float(pos_curr_price)

                pip_size = 0.0001
                if "JPY" in pos.symbol.upper():
                    pip_size = 0.01
                elif "XAU" in pos.symbol.upper() or "BTC" in pos.symbol.upper():
                    pip_size = 0.1

                spread_buffer = pip_size * 2.0
                if hasattr(watcher._execution_service, "mt5") and watcher._execution_service.mt5:
                    try:
                        s_info = await watcher._execution_service.mt5.get_symbol_info(pos.symbol)
                        if s_info:
                            p_point = float(s_info.get("point") or pip_size)
                            p_spread = float(s_info.get("spread") or 20)
                            spread_buffer = max(spread_buffer, p_point * p_spread * 1.5)
                    except Exception as exc:
                        logger.debug("NewsResponder spread buffer calculation skipped for %s: %s", pos.symbol, exc)

                should_tighten = False
                new_sl: Optional[float] = None
                if current_price is not None:
                    from monika.domain.risk.instruments.instruments import get_instrument_spec

                    spec = get_instrument_spec(pos.symbol)
                    decimals = (
                        int(spec.digits)
                        if spec is not None and isinstance(getattr(spec, "digits", None), int) and spec.digits >= 0
                        else (2 if any(c in pos.symbol.upper() for c in ("XAU", "BTC", "ETH", "JPY")) else 5)
                    )
                    if direction == "buy" and current_price > (entry + spread_buffer):
                        target_sl = round(entry + spread_buffer, decimals)
                        if current_sl is None or current_sl < target_sl:
                            should_tighten = True
                            new_sl = target_sl
                    elif direction == "sell" and current_price < (entry - spread_buffer):
                        target_sl = round(entry - spread_buffer, decimals)
                        if current_sl is None or current_sl > target_sl:
                            should_tighten = True
                            new_sl = target_sl

                if (
                    should_tighten
                    and new_sl is not None
                    and hasattr(watcher._execution_service, "modify_position_sl_tp")
                ):
                    try:
                        await watcher._execution_service.modify_position_sl_tp(
                            ticket=pos.ticket, sl=new_sl, tp=pos.tp, requested_by="news_watcher"
                        )
                        logger.info(
                            f"NewsWatcher: Tightened SL to breakeven ({new_sl}) for {pos.symbol} ticket={pos.ticket} due to breaking news"
                        )
                    except Exception as e:
                        logger.warning(f"NewsWatcher: Failed tightening SL for {pos.symbol}: {e}")
    except Exception as e:
        logger.debug(f"NewsWatcher SL tighten error (non-fatal): {e}")


async def evaluate_realtime_news_shock(watcher: Any, news_item: Any, open_positions: Optional[list] = None) -> dict:
    """Instant sub-100ms news impact & position threat assessment via Decision Model."""
    try:
        from monika.core.container import resolve_port
        from monika.core.primitives.decision_primitives import build_realtime_news_questions

        client: Any = resolve_port("model_provider_port", ModelProviderGatewayPort).resolve_client_for_role(
            "decision_news_realtime", watcher.settings
        )
        questions = build_realtime_news_questions(open_positions=open_positions)
        state = {
            "title": str(getattr(news_item, "title", "") or "")[:300],
            "summary": str(getattr(news_item, "summary", "") or "")[:1000],
            "open_positions": open_positions or [],
        }
        async with asyncio.timeout(10.0):
            res = await client.classify_json(
                prompt="",
                state=state,
                decision_questions=questions,
                task_role="decision_news_realtime",
            )
        return res or {}
    except Exception as e:
        logger.debug(f"Realtime news shock evaluation bypassed: {e}")
        return {}


async def evaluate_realtime_news_shocks_batch(
    watcher: Any,
    news_items: list[Any],
    open_positions: Optional[list] = None,
) -> list[dict]:
    """Evaluate all breaking news items in one prefill batch via `run_batched_decision_items`."""
    if not news_items:
        return []
    try:
        from monika.core.container import resolve_port
        from monika.core.primitives._decision_batch import run_batched_decision_items
        from monika.core.primitives.decision_primitives import build_realtime_news_questions

        client: Any = resolve_port("model_provider_port", ModelProviderGatewayPort).resolve_client_for_role(
            "decision_news_realtime", watcher.settings
        )
        if not callable(getattr(client, "classify_json", None)):
            return [{} for _ in news_items]
        base_qs = build_realtime_news_questions(open_positions=open_positions)
        batch_res = await run_batched_decision_items(
            items=news_items,
            client=client,
            build_item_questions=lambda _k, _it: dict(base_qs),
            build_batch_state=lambda chunk: {
                "open_positions": open_positions or [],
                "breaking_news_items": [
                    {
                        "index": idx,
                        "title": str(getattr(it, "title", "") or "")[:300],
                        "summary": str(getattr(it, "summary", "") or "")[:800],
                    }
                    for idx, it in enumerate(chunk, start=1)
                ],
            },
            task_role="decision_news_realtime",
            chunk_size=12,
            timeout_seconds=12.0,
        )
        return batch_res.items
    except Exception as e:
        logger.debug(f"Batched realtime news shock evaluation bypassed: {e}")
        return [{} for _ in news_items]
