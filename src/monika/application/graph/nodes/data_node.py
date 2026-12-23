import inspect
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, Dict, Optional

from langchain_core.runnables.config import RunnableConfig

import monika.core.primitives.clock as clock
from monika.application.graph.state import TradingState
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.DataNode")


def _graph_store() -> GraphStorePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _graph_runtime() -> GraphRuntimePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


def _resolve_target_symbols(
    state: TradingState,
    asset_universe: list[str],
    *,
    use_state_symbols: bool,
) -> list[str]:
    """Resolve active symbol targets respecting weekend crypto exemption."""
    from monika.application.scheduler._market_data_sync_helpers import is_weekend_crypto_symbol
    from monika.application.validation.data_validator import is_forex_market_closed

    override = state.get("weekend_symbols_override")
    if override and len(override) > 0:
        return list(override)
    base = list((state.get("symbols") if use_state_symbols else None) or asset_universe)
    if is_forex_market_closed(clock.now()):
        return [s for s in base if is_weekend_crypto_symbol(s)]
    return base


async def fetch_data_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Node untuk mengambil dan memvalidasi semua data (Scraping, MT5, Indikator).
    Mereplikasi Step 1-5 dari cycle_scheduler.py dalam 1 UnitOfWork / transaksi tunggal.
    """
    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    summary = state.get("summary", {})
    is_ad_hoc = bool(configurable.get("is_ad_hoc") or summary.get("is_ad_hoc"))

    if scheduler is None:
        if is_ad_hoc:
            logger.info("Scheduler not found in config for ad-hoc pipeline, initializing AdHocSchedulerProxy fallback.")
            from monika.core.container import invoke_runtime_hook

            AdHocSchedulerProxy = invoke_runtime_hook("get_adhoc_scheduler_proxy_cls")

            scheduler = AdHocSchedulerProxy(
                settings=configurable.get("settings"),
                symbols=list(state.get("symbols") or [s for s, _ in state.get("actionable_trades", [])] or ["XAUUSD"]),
            )
        else:
            logger.error("Scheduler instance not found in config['configurable']['scheduler']")
            return {"summary": summary, "should_pause": True, "stale_assets": []}

    store = _graph_store()
    runtime = _graph_runtime()

    async with get_session() as session:
        # Step 1: Eksekusi scrapers (Scraping berat sekarang dilakukan di latar belakang setiap 1 jam via main.py)
        logger.info("[DataNode 1/8] Scraping & news metrics check...")
        try:
            scraping_info: Dict[str, Any] = {"status": "moved to background loop"}
            summary["scraping"] = scraping_info
            from monika.application.analysis.calculators.economic_surprise import compute_surprise_scores

            updated = await compute_surprise_scores(session)
            if updated > 0:
                logger.info(f"Computed surprise scores for {updated} economic events")
                scraping_info["economic_surprise_updated"] = updated
                summary["scraping"] = scraping_info
        except Exception as e:
            logger.error(f"Scraper metrics update failed: {e}")
            summary["scraping"] = {"error": str(e)}

        # Cek freshness kalender
        try:
            latest_cal = None
            now_curr = clock.now()
            last_fetch_raw = await store.get_system_config_value("last_calendar_fetch_at", tx=session)
            if last_fetch_raw:
                try:
                    dt = datetime.fromisoformat(last_fetch_raw)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    latest_cal = dt
                except Exception as exc:
                    logger.debug("Calendar latest date parse skipped: %s", exc)
            if latest_cal is None:
                latest_cal = await store.get_latest_calendar_fetch_time(as_of=now_curr, tx=session)

            if latest_cal is None:
                logger.error("CRITICAL: No calendar data in DB. Risk gate will block all trades.")
            else:
                cal_age = (now_curr - latest_cal).total_seconds() / 3600
                has_future_cov = await store.has_calendar_coverage(
                    window_start=now_curr - timedelta(hours=1),
                    window_end=now_curr + timedelta(hours=12),
                    tx=session,
                )

                if cal_age > 8 and not has_future_cov:
                    logger.warning(
                        f"Calendar data is {cal_age:.1f}h old with no future coverage — risk gate protection reduced"
                    )
                    try:
                        await runtime.send_warning(
                            f"[PERINGATAN] Economic calendar data is {cal_age:.1f}h old with no upcoming events in DB.\n"
                            f"Calendar scrapers may have failed. Risk gate will block trades until calendar is refreshed."
                        )
                    except Exception as notif_err:
                        logger.warning(f"Failed to send calendar warning alert: {notif_err}")
                elif cal_age > 8:
                    logger.info(f"Calendar fetch is {cal_age:.1f}h old, but upcoming event coverage exists in DB.")
        except Exception as e:
            logger.debug(f"Calendar freshness check failed: {e}")

        # News Processing
        logger.info("[DataNode 1/8] Processing news digest with LLM...")
        try:
            from monika.application.analysis.prefetch.news_digest import (
                NewsDigestProcessor,
                get_classification_health_report,
            )

            processor = NewsDigestProcessor(scheduler.settings)
            classified = await processor.classify_unscored_news(session, hours_back=8)
            logger.info(f"LLM classified {classified} news items")

            digest = await processor.create_news_digest(session, hours_back=12)
            if digest:
                logger.info("News digest created for Stage 1")

            # Health report and auto-tightening (staged in unified UoW; no mid-flight commit)
            health = await get_classification_health_report(session)
            if health.get("anomaly_alert"):
                logger.warning(
                    f"News anomaly detected! Breaking rate={health.get('breaking_rate_pct')}%. Auto-tightening breaking threshold."
                )
                await store.upsert_system_config("news_auto_tighten", "1", tx=session, commit=False)
                try:
                    await runtime.send_warning(
                        f"[PERINGATAN] <b>News Classification Anomaly</b>\nHigh breaking rate detected: {health.get('breaking_rate_pct')}%. Auto-tightening activated."
                    )
                except Exception as notif_err:
                    logger.warning(f"Failed to send news anomaly alert: {notif_err}")
            else:
                curr_tighten = await store.get_system_config_value("news_auto_tighten", tx=session)
                if curr_tighten == "1":
                    await store.upsert_system_config("news_auto_tighten", "0", tx=session, commit=False)
        except Exception as e:
            logger.warning(f"News processing failed (non-fatal): {e}")

        # Step 2: External API Refresh
        logger.info("[DataNode 2/8] Refreshing API data sources...")
        refresh_fn = getattr(scheduler, "_refresh_data_sources", None)
        refresh_call = refresh_fn() if callable(refresh_fn) else {}
        summary["data_refresh"] = await refresh_call if inspect.isawaitable(refresh_call) else refresh_call

        # Resolve target symbols respecting weekend crypto mode
        target_symbols = _resolve_target_symbols(state, scheduler.asset_universe, use_state_symbols=True)

        # Step 3: MT5 price fetch
        logger.info(f"[DataNode 3/8] Fetching MT5 price data for {len(target_symbols)} symbols...")
        if scheduler._mt5:
            try:
                result = await scheduler._mt5.fetch_and_save_all(
                    session,
                    symbols=target_symbols,
                    timeframes=scheduler.mt5_timeframes,
                    count=500,
                )
                summary["price_fetch"] = result

                # TAMBAHAN: Fetch M15 khusus untuk paper trade detection jika belum termasuk di mt5_timeframes
                if "M15" not in scheduler.mt5_timeframes:
                    m15_result = await scheduler._mt5.fetch_and_save_all(
                        session, symbols=target_symbols, timeframes=["M15"], count=100
                    )
                else:
                    m15_result = {f"{s}/M15": result.get(f"{s}/M15", 0) for s in target_symbols}
                summary["price_fetch_m15"] = m15_result
                logger.debug(f"M15 price fetch for paper trade detection: {m15_result}")
                logger.debug(f"Price fetch: {result}")
            except Exception as e:
                logger.error(f"MT5 price fetch failed: {e}")
                summary["price_fetch"] = {"error": str(e)}
        else:
            logger.warning("MT5 client not available — skipping price fetch")
            summary["price_fetch"] = {"skipped": "no MT5 client"}

        # Step 4: Technical indicators (delta-cached)
        logger.info(
            f"[DataNode 4/8] Computing technical indicators for {len(target_symbols)} symbols (delta-cached)..."
        )
        try:
            from monika.application.services.technical_indicator_service import (
                TechnicalIndicatorService as TechnicalIndicatorCalculator,
            )

            calc = TechnicalIndicatorCalculator(session, scheduler.settings.get("trading", {}))
            indicator_timeframes = list(dict.fromkeys(scheduler.mt5_timeframes))
            ind_result = await calc.compute_all_symbols(target_symbols, indicator_timeframes)
            summary["indicators"] = ind_result
            logger.debug(f"Indicators computed: {ind_result}")
        except Exception as e:
            logger.error(f"Indicator computation failed: {e}")
            summary["indicators"] = {"error": str(e)}

        # Step 5: Structure analysis (delta-cached)
        logger.info(f"[DataNode 5/8] Analyzing market structure for {len(target_symbols)} symbols (swings, SR, FVG)...")
        try:
            from monika.application.services.market_structure_service import (
                MarketStructureService as MarketStructureAnalyzer,
            )

            analyzer = MarketStructureAnalyzer(session, scheduler.settings)
            indicator_timeframes = [tf for tf in scheduler.mt5_timeframes if tf != "M15"]

            # Filter symbols: only analyze symbols that had new price bars or are missing structure in DB
            price_fetch_result = summary.get("price_fetch") or {}
            symbols_to_analyze: list[str] = []

            for s in target_symbols:
                needs_update = False
                for tf in indicator_timeframes:
                    k = f"{s}/{tf}"
                    bars_added = price_fetch_result.get(k, 1) if isinstance(price_fetch_result, dict) else 1
                    if bars_added > 0:
                        needs_update = True
                        break
                    has_struct = await store.count_swing_points(symbol=s, timeframe=tf, tx=session)
                    if has_struct == 0:
                        needs_update = True
                        break

                if needs_update:
                    symbols_to_analyze.append(s)
                else:
                    logger.debug(f"Structure for {s} up-to-date, skipping re-analysis")

            if symbols_to_analyze:
                struct_result = await analyzer.analyze_all(symbols_to_analyze, indicator_timeframes)
                summary["structure"] = {k: sum(v.values()) for k, v in struct_result.items()}
            else:
                logger.info("[DataNode 5/8] All market structures up-to-date. Skipped redundant computation.")
                summary["structure"] = {"cached": True}
            logger.debug(f"Structure analysis complete: {summary['structure']}")
        except Exception as e:
            logger.error(f"Structure analysis failed: {e}")
            summary["structure"] = {"error": str(e)}

        # Step 6: Macro Precomputations
        logger.info("[DataNode 6/8] Running Macro pre-computations...")
        try:
            from monika.application.analysis.prefetch.macro_preprocessor import MacroPreprocessor

            macro_processor = MacroPreprocessor(settings=scheduler.settings)
            await macro_processor.run_all_and_save(session, scheduler.asset_universe, scheduler.mt5_timeframes)
            logger.info("Macro pre-computations completed successfully")
            summary["macro_precompute"] = "success"
        except Exception as e:
            logger.error(f"Macro pre-computations failed: {e}")
            summary["macro_precompute"] = {"error": str(e)}

        # Step 7: Adaptation & Factor Overrides
        logger.info("[DataNode 7/8] Checking if performance notes need regeneration...")
        try:
            tracker = getattr(scheduler, "_paper_tracker", None)
            if tracker is not None:
                should_regen, reason = await tracker.should_regenerate_performance_notes(session)
            else:
                should_regen, reason = False, "no_paper_tracker"

            from monika.application.analytics.performance_reviewer import (
                generate_fundamental_performance_review,
                should_regenerate_fundamental_notes,
            )

            should_regen_fund, fund_reason = await should_regenerate_fundamental_notes(session)
            if should_regen:
                logger.info(f"Regenerating performance notes (Reason: {reason})")
                from monika.application.analytics.performance_reviewer import generate_weekly_review

                review_content = await generate_weekly_review(session, scheduler.settings)

                if review_content:
                    last_gen_key = "performance_notes_last_gen"
                    stats = (await tracker.get_statistics(session)) if tracker is not None else {}
                    gen_data = {
                        "timestamp": clock.now().isoformat(),
                        "total_trades": stats.get("total_trades", 0),
                        "reason": reason,
                    }
                    await store.upsert_system_config(last_gen_key, json.dumps(gen_data), tx=session, commit=False)
                    await runtime.send_info(
                        f"[LAPORAN] <b>Performance Notes Regenerated</b>\nReason: {reason}\nUpdated in skills/trading/performance_notes.md and fundamental_performance_notes.md"
                    )
                summary["performance_notes"] = {"regenerated": True, "reason": reason}
            else:
                summary["performance_notes"] = {"regenerated": False, "reason": reason}

            if should_regen_fund or should_regen:
                fund_content = await generate_fundamental_performance_review(session)
                if fund_content:
                    now_iso = clock.now().isoformat()
                    await store.upsert_system_config("fundamental_notes_last_gen", now_iso, tx=session, commit=False)
                    logger.info(
                        f"Fundamental performance notes regenerated ({'weekly' if should_regen else fund_reason})"
                    )
        except Exception as e:
            logger.error(f"Performance notes check failed: {e}")
            summary["performance_notes"] = {"error": str(e)}

        logger.info("[DataNode 7/8] Running score inflation drift check (lightweight, every cycle)...")
        try:
            from monika.application.analytics.analysis_tracker import detect_score_inflation

            inflation_data = await detect_score_inflation(session, days_back=14)
            if not inflation_data.get("insufficient_data") and inflation_data.get("alert"):
                direction = inflation_data.get("direction")
                drift = inflation_data.get("drift", 0)
                second_avg = inflation_data.get("second_half_avg_score", 0)
                if direction == "INFLATING" and drift > 2.0:
                    correction_threshold = min(int(second_avg) - 1, 12)
                    cfg_key = "score_inflation_correction_threshold"
                    correction_data = json.dumps(
                        {
                            "threshold": correction_threshold,
                            "set_at": clock.now().isoformat(),
                            "drift": round(drift, 2),
                            "expires_days": 3,
                        }
                    )
                    await store.upsert_system_config(cfg_key, correction_data, tx=session, commit=False)
                    logger.warning(
                        f"[DataNode 7/8] Intra-cycle score inflation correction applied: threshold={correction_threshold} (drift={drift:.1f})"
                    )
        except Exception as e:
            logger.error(f"Score inflation detection failed: {e}")

        logger.info("[DataNode 7/8] Computing factor point overrides...")
        try:
            from monika.application.analytics.analysis_tracker import compute_and_persist_factor_point_overrides

            await compute_and_persist_factor_point_overrides(session)
        except Exception as e:
            logger.error(f"Factor point override computation failed: {e}")

        # Step 8: Validasi kesegaran data & Active In-Cycle Recovery
        logger.info("[DataNode 8/8] Validating data freshness and executing active recovery...")
        from monika.application.validation.data_validator import validate_data_freshness

        target_symbols = _resolve_target_symbols(state, scheduler.asset_universe, use_state_symbols=False)
        data_quality_cfg = scheduler.settings.get("data_quality", {})
        validation = await validate_data_freshness(
            session,
            symbols=target_symbols,
            timeframes=scheduler.mt5_timeframes,
            max_ohlcv_age_hours=data_quality_cfg.get("max_ohlcv_age_hours", {}),
            max_indicator_age_hours=data_quality_cfg.get("max_indicator_age_hours", {}),
            max_macro_age_days=data_quality_cfg.get("max_macro_age_days", {}),
            max_calendar_age_hours=float(data_quality_cfg.get("block_analysis_if_calendar_stale_hours", 14.0)),
            max_news_age_hours=float(data_quality_cfg.get("max_news_age_hours", 24.0)),
            require_macro_data=bool(data_quality_cfg.get("require_macro_data", False)),
        )

        # Active in-cycle recovery if errors exist
        val_errors = validation.get("errors") or []
        mt5_client = getattr(scheduler, "_mt5", None)
        if val_errors and mt5_client is not None:
            logger.info(
                f"[DataNode 8/8] Stale data detected ({len(val_errors)} errors). Initiating active in-cycle recovery..."
            )
            ohlcv_refetch_targets: dict[str, set[str]] = {}
            ind_recompute_targets: dict[str, set[str]] = {}

            for err in val_errors:
                parts = err.split(" ")
                if len(parts) >= 2 and "/" in parts[0]:
                    sym, tf = parts[0].split("/", 1)
                    item_type = parts[1]
                    if item_type == "OHLCV":
                        ohlcv_refetch_targets.setdefault(tf, set()).add(sym)
                    elif item_type == "Indicator":
                        ind_recompute_targets.setdefault(tf, set()).add(sym)

            recovery_updated = False
            # 1. Targeted re-fetch OHLCV from MT5
            if ohlcv_refetch_targets:
                for tf, syms in ohlcv_refetch_targets.items():
                    try:
                        rec_res = await mt5_client.fetch_and_save_all(
                            session, symbols=list(syms), timeframes=[tf], count=100
                        )
                        if any(rec_res.get(f"{s}/{tf}", 0) > 0 for s in syms):
                            recovery_updated = True
                            ind_recompute_targets.setdefault(tf, set()).update(syms)
                    except Exception as rec_err:
                        logger.warning(f"[ActiveRecovery] MT5 re-fetch failed for {tf} {syms}: {rec_err}")

            # 2. Targeted recompute indicators
            if ind_recompute_targets:
                try:
                    from monika.application.services.technical_indicator_service import (
                        TechnicalIndicatorService as TechnicalIndicatorCalculator,
                    )

                    rec_calc = TechnicalIndicatorCalculator(session, scheduler.settings.get("trading", {}))
                    for tf, syms in ind_recompute_targets.items():
                        for s in syms:
                            try:
                                await rec_calc.compute_and_save(s, tf)
                                recovery_updated = True
                            except Exception as ind_rec_err:
                                logger.warning(
                                    f"[ActiveRecovery] Indicator recompute failed for {s}/{tf}: {ind_rec_err}"
                                )
                except Exception as ind_init_err:
                    logger.warning(f"[ActiveRecovery] Calculator init failed: {ind_init_err}")

            # 3. Flush & re-run validation inside unified transaction if recovery updated DB
            if recovery_updated:
                await store.flush_tx(tx=session)
                validation = await validate_data_freshness(
                    session,
                    symbols=target_symbols,
                    timeframes=scheduler.mt5_timeframes,
                    max_ohlcv_age_hours=data_quality_cfg.get("max_ohlcv_age_hours", {}),
                    max_indicator_age_hours=data_quality_cfg.get("max_indicator_age_hours", {}),
                    max_macro_age_days=data_quality_cfg.get("max_macro_age_days", {}),
                    max_calendar_age_hours=float(data_quality_cfg.get("block_analysis_if_calendar_stale_hours", 14.0)),
                    max_news_age_hours=float(data_quality_cfg.get("max_news_age_hours", 24.0)),
                    require_macro_data=bool(data_quality_cfg.get("require_macro_data", False)),
                )
                reval_errors = validation.get("errors") or []
                if not reval_errors:
                    logger.info("[DataNode 8/8] Active recovery successful! All stale data resolved.")
                else:
                    logger.warning(
                        f"[DataNode 8/8] Active recovery finished with {len(reval_errors)} remaining errors."
                    )

        critical_stale_assets = set()
        context_stale_assets = set()
        for err in validation.get("errors", []):
            for sym in target_symbols:
                if sym in err:
                    if (
                        "/D1 Indicator is" in err
                        or "/W1 Indicator is" in err
                        or "/D1 OHLCV is" in err
                        or "/W1 OHLCV is" in err
                    ):
                        context_stale_assets.add(sym)
                    else:
                        critical_stale_assets.add(sym)

        should_pause = False
        require_macro = bool(data_quality_cfg.get("require_macro_data", False))
        has_global_macro_error = require_macro and any(
            any(k in err.lower() for k in ("macro", "treasury", "cot", "dxy", "fedwatch", "calendar", "vix", "news"))
            for err in validation.get("errors", [])
        )

        if (len(critical_stale_assets) >= len(target_symbols) and len(target_symbols) > 0) or has_global_macro_error:
            reason = "macro_data_stale" if has_global_macro_error else "all_data_stale"
            logger.error(
                f"Critical data freshness failure ({reason})! Skipping Stage 2. Errors: {validation['errors']}"
            )
            try:
                await runtime.send_critical(
                    f"[DARURAT] <b>CRITICAL: Data Freshness Failure ({reason})!</b>\nStage 2 analysis SKIPPED this cycle.\n"
                    f"Errors: {', '.join(validation['errors'][:3])}\nCheck MT5 connection and data fetching."
                )
            except Exception as exc:
                logger.debug("Data freshness failure alert skipped: %s", exc)
            summary["per_asset"] = {"skipped": True, "reason": reason}
            should_pause = True
        elif critical_stale_assets:
            # Per-asset isolation: Healthy symbols proceed, only stale assets quarantined
            logger.warning(
                f"[DataNode 8/8] Per-asset isolation active: {len(critical_stale_assets)} assets quarantined "
                f"({', '.join(sorted(critical_stale_assets))}). Healthy symbols ({len(target_symbols) - len(critical_stale_assets)}) proceed to Stage 2."
            )
        elif context_stale_assets:
            logger.warning(
                f"HTF context data (D1/W1) aging for {len(context_stale_assets)} assets ({', '.join(sorted(context_stale_assets))}). "
                f"Proceeding with Stage 2 in graceful degradation mode."
            )

        if validation["warnings"]:
            logger.warning(f"Data freshness warnings: {validation['warnings']}")
        summary["data_validation"] = validation

        # === VIX SYSTEM HALT CHECK ===
        try:
            eod_cutoff = clock.get_eod_cutoff(clock.now())
            vix_close_val = await store.get_latest_vix_close(as_of=eod_cutoff, tx=session)

            if vix_close_val is not None:
                risk_cfg = scheduler.settings.get("trading", {}).get("risk", {})
                vix_pause_threshold = float(risk_cfg.get("vix_thresholds", {}).get("pause", 40.0))

                if vix_close_val >= vix_pause_threshold:
                    logger.critical(
                        f"[VIX HALT] VIX={vix_close_val:.1f} >= pause threshold {vix_pause_threshold}. "
                        f"Aborting cycle — no analysis will be performed."
                    )
                    summary["vix_halt"] = {
                        "triggered": True,
                        "vix": vix_close_val,
                        "threshold": vix_pause_threshold,
                    }
                    await store.commit_tx(tx=session)
                    try:
                        await runtime.send_warning(
                            f"[PERINGATAN] <b>VIX System Halt</b>\n"
                            f"VIX={vix_close_val:.1f} >= {vix_pause_threshold} (pause threshold)\n"
                            f"Full analysis cycle skipped. Trading blocked.\n"
                            f"Will retry next scheduled cycle."
                        )
                    except Exception as exc:
                        logger.debug("Stale data block notification skipped: %s", exc)
                    return {"summary": summary, "should_pause": True, "stale_assets": list(scheduler.asset_universe)}
        except Exception as e:
            logger.error(f"VIX halt check failed (non-fatal, continuing): {e}")

        # === GLOBAL MACRO REGIME ASSESSMENT ===
        macro_regime = "normal"
        macro_regime_reason = ""
        vix_latest_close = None

        try:
            eod_cutoff = clock.get_eod_cutoff(clock.now())
            vix_val = await store.get_latest_vix_close(as_of=eod_cutoff, tx=session)

            if vix_val is not None:
                vix_latest_close = vix_val
                if vix_val >= 35:
                    macro_regime = "extreme_risk_off"
                    macro_regime_reason = f"VIX={vix_val:.1f} >= 35 (extreme fear)"
                elif vix_val >= 28:
                    macro_regime = "risk_off"
                    macro_regime_reason = f"VIX={vix_val:.1f} >= 28 (elevated fear)"
                elif vix_val <= 12:
                    macro_regime = "risk_on_complacent"
                    macro_regime_reason = f"VIX={vix_val:.1f} <= 12 (extreme complacency, reversal risk)"

            # DXY extreme movement check
            dxy_closes = await store.list_recent_dxy_closes(as_of=eod_cutoff, limit=5, tx=session)
            if len(dxy_closes) >= 5 and dxy_closes[4] != 0:
                dxy_5d_change = (dxy_closes[0] - dxy_closes[4]) / dxy_closes[4] * 100
                if abs(dxy_5d_change) > 2.5:  # DXY moved > 2.5% in 5 days
                    if macro_regime == "normal":
                        macro_regime = "dxy_extreme_move"
                        macro_regime_reason = f"DXY moved {dxy_5d_change:+.1f}% in 5 days (unusual)"

            summary["macro_regime"] = {
                "regime": macro_regime,
                "reason": macro_regime_reason,
                "vix": vix_latest_close,
            }
        except Exception as e:
            logger.debug(f"Macro regime assessment failed: {e}")

        # Fetch Active User Market Intelligence & Directives
        active_user_intel: list[dict[str, Any]] = []
        try:
            now_intel = clock.now()
            max_age_cutoff = now_intel - timedelta(days=7)
            active_user_intel = await store.list_active_user_market_intel(
                now=now_intel,
                max_age_cutoff=max_age_cutoff,
                tx=session,
            )
            if active_user_intel:
                logger.info(f"Loaded {len(active_user_intel)} active user market intelligence items into cycle state")
        except Exception as intel_err:
            logger.warning(f"Failed to fetch user market intelligence: {intel_err}")

        if macro_regime == "extreme_risk_off":
            logger.critical(f"MACRO REGIME: {macro_regime_reason}. All trading suspended.")
            await store.commit_tx(tx=session)
            return {
                "summary": summary,
                "should_pause": True,
                "stale_assets": list(scheduler.asset_universe),
                "market_regime": macro_regime,
                "user_market_intel": active_user_intel,
            }

        try:
            await store.emit_trading_event(
                event_type="cycle.data_gathered",
                payload={
                    "market_regime": macro_regime,
                    "stale_assets": list(critical_stale_assets),
                    "should_pause": should_pause,
                },
                correlation_id=state.get("cycle_id", "cycle_unknown"),
                actor="data_node",
                tx=session,
            )
        except Exception as exc:
            logger.debug("Cycle data preparation audit log skipped: %s", exc)

        await store.commit_tx(tx=session)

    return {
        "summary": summary,
        "stale_assets": list(critical_stale_assets),
        "should_pause": should_pause,
        "market_regime": macro_regime,
        "vix_level": vix_latest_close,
        "user_market_intel": active_user_intel,
    }
