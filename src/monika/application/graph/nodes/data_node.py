import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from langchain_core.runnables.config import RunnableConfig

import monika.core.primitives.clock as clock
from monika.application.graph.state import TradingState
from monika.infrastructure.database.db import get_session

logger = logging.getLogger("TradingAgent.Graph.DataNode")


async def fetch_data_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Node untuk mengambil dan memvalidasi semua data (Scraping, MT5, Indikator).
    Mereplikasi Step 1-5 dari cycle_scheduler.py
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
            from monika.application.scheduler.adhoc_proxy import AdHocSchedulerProxy

            scheduler = AdHocSchedulerProxy(
                settings=configurable.get("settings"),
                symbols=list(state.get("symbols") or [s for s, _ in state.get("actionable_trades", [])] or ["XAUUSD"]),
            )
        else:
            logger.error("Scheduler instance not found in config['configurable']['scheduler']")
            return {"summary": summary, "should_pause": True, "stale_assets": []}

    # Step 1: Eksekusi scrapers (Scraping berat sekarang dilakukan di latar belakang setiap 1 jam via main.py)
    logger.info("[DataNode 1/8] Scraping & news metrics check...")
    try:
        scraping_info: Dict[str, Any] = {"status": "moved to background loop"}
        summary["scraping"] = scraping_info
        from monika.application.analysis.calculators.economic_surprise import compute_surprise_scores

        async with get_session() as session:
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
        from sqlalchemy import func
        from sqlalchemy import select as _sel

        from monika.infrastructure.database.models import EconomicCalendar, SystemConfig

        async with get_session() as session:
            latest_cal = None
            now_curr = clock.now()
            cfg = (
                await session.execute(_sel(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
            ).scalar_one_or_none()
            if cfg and cfg.value:
                try:
                    dt = datetime.fromisoformat(cfg.value)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    latest_cal = dt
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            if latest_cal is None:
                max_fetched = (
                    await session.execute(
                        _sel(func.max(EconomicCalendar.fetched_at)).where(EconomicCalendar.fetched_at <= now_curr)
                    )
                ).scalar_one_or_none()
                if max_fetched is not None:
                    latest_cal = max_fetched.replace(tzinfo=timezone.utc) if max_fetched.tzinfo is None else max_fetched

            if latest_cal is None:
                logger.error("CRITICAL: No calendar data in DB. Risk gate will block all trades.")
            else:
                cal_age = (now_curr - latest_cal).total_seconds() / 3600
                future_cov = (
                    await session.execute(
                        _sel(EconomicCalendar.id)
                        .where(EconomicCalendar.event_time >= now_curr - timedelta(hours=1))
                        .where(EconomicCalendar.event_time <= now_curr + timedelta(hours=12))
                        .limit(1)
                    )
                ).scalar_one_or_none()

                if cal_age > 8 and future_cov is None:
                    logger.warning(
                        f"Calendar data is {cal_age:.1f}h old with no future coverage — risk gate protection reduced"
                    )
                    try:
                        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                        await AgentNotifier().send_warning(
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
        from monika.application.analysis.prefetch.news_digest import NewsDigestProcessor

        processor = NewsDigestProcessor(scheduler.settings)
        async with get_session() as session:
            classified = await processor.classify_unscored_news(session, hours_back=8)
            logger.info(f"LLM classified {classified} news items")
        async with get_session() as session:
            digest = await processor.create_news_digest(session, hours_back=12)
            if digest:
                logger.info("News digest created for Stage 1")

        # Health report and auto-tightening
        async with get_session() as session:
            from sqlalchemy import select

            from monika.application.analysis.prefetch.news_digest import get_classification_health_report
            from monika.infrastructure.database.models import SystemConfig

            health = await get_classification_health_report(session)
            if health.get("anomaly_alert"):
                logger.warning(
                    f"News anomaly detected! Breaking rate={health.get('breaking_rate_pct')}%. Auto-tightening breaking threshold."
                )
                cfg = (
                    await session.execute(select(SystemConfig).where(SystemConfig.key == "news_auto_tighten"))
                ).scalar_one_or_none()
                if cfg:
                    cfg.value = "1"
                else:
                    session.add(SystemConfig(key="news_auto_tighten", value="1"))
                await session.commit()
                try:
                    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                    await AgentNotifier().send_warning(
                        f"[PERINGATAN] <b>News Classification Anomaly</b>\nHigh breaking rate detected: {health.get('breaking_rate_pct')}%. Auto-tightening activated."
                    )
                except Exception as notif_err:
                    logger.warning(f"Failed to send news anomaly alert: {notif_err}")
            else:
                cfg = (
                    await session.execute(select(SystemConfig).where(SystemConfig.key == "news_auto_tighten"))
                ).scalar_one_or_none()
                if cfg and cfg.value == "1":
                    cfg.value = "0"
                    await session.commit()
    except Exception as e:
        logger.warning(f"News processing failed (non-fatal): {e}")

    # Step 2: External API Refresh
    import inspect

    logger.info("[DataNode 2/8] Refreshing API data sources...")
    refresh_fn = getattr(scheduler, "_refresh_data_sources", None)
    refresh_call = refresh_fn() if callable(refresh_fn) else {}
    summary["data_refresh"] = await refresh_call if inspect.isawaitable(refresh_call) else refresh_call

    # Resolve target symbols respecting weekend crypto mode
    target_symbols = list(state.get("weekend_symbols_override") or state.get("symbols") or scheduler.asset_universe)

    # Step 3: MT5 price fetch
    logger.info(f"[DataNode 3/8] Fetching MT5 price data for {len(target_symbols)} symbols...")
    if scheduler._mt5:
        try:
            async with get_session() as session:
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
    logger.info(f"[DataNode 4/8] Computing technical indicators for {len(target_symbols)} symbols (delta-cached)...")
    try:
        from monika.application.services.technical_indicator_service import (
            TechnicalIndicatorService as TechnicalIndicatorCalculator,
        )

        async with get_session() as session:
            calc = TechnicalIndicatorCalculator(session, scheduler.settings.get("trading", {}))
            indicator_timeframes = [tf for tf in scheduler.mt5_timeframes if tf != "M15"]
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

        async with get_session() as session:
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
                    else:
                        from sqlalchemy import func, select
                        from monika.infrastructure.database.models import SwingPoint

                        has_struct = (
                            await session.execute(
                                select(func.count(SwingPoint.id)).where(
                                    SwingPoint.symbol == s, SwingPoint.timeframe == tf
                                )
                            )
                        ).scalar_one()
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

        processor = MacroPreprocessor(settings=scheduler.settings)
        async with get_session() as session:
            await processor.run_all_and_save(session, scheduler.asset_universe, scheduler.mt5_timeframes)
        logger.info("Macro pre-computations completed successfully")
        summary["macro_precompute"] = "success"
    except Exception as e:
        logger.error(f"Macro pre-computations failed: {e}")
        summary["macro_precompute"] = {"error": str(e)}

    # Step 7: Adaptation & Factor Overrides
    logger.info("[DataNode 7/8] Checking if performance notes need regeneration...")
    try:
        async with get_session() as session:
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
            if should_regen_fund and not should_regen:
                fund_content = await generate_fundamental_performance_review(session)
                if fund_content:
                    from sqlalchemy import select

                    from monika.infrastructure.database.models import SystemConfig

                    cfg = (
                        await session.execute(
                            select(SystemConfig).where(SystemConfig.key == "fundamental_notes_last_gen")
                        )
                    ).scalar_one_or_none()
                    now_iso = clock.now().isoformat()
                    if cfg:
                        cfg.value = now_iso
                    else:
                        session.add(SystemConfig(key="fundamental_notes_last_gen", value=now_iso))
                    await session.commit()
                    logger.info(f"Fundamental performance notes regenerated independently (Reason: {fund_reason})")

            if should_regen:
                logger.info(f"Regenerating performance notes (Reason: {reason})")
                from monika.application.analytics.performance_reviewer import generate_weekly_review

                review_content = await generate_weekly_review(session, scheduler.settings)

                # Regenerate fundamental performance notes as well
                fund_content = await generate_fundamental_performance_review(session)

                if review_content:
                    import json

                    from sqlalchemy import select

                    from monika.infrastructure.database.models import SystemConfig

                    last_gen_key = "performance_notes_last_gen"
                    stats = (await tracker.get_statistics(session)) if tracker is not None else {}
                    gen_data = {
                        "timestamp": clock.now().isoformat(),
                        "total_trades": stats.get("total_trades", 0),
                        "reason": reason,
                    }
                    cfg = (
                        await session.execute(select(SystemConfig).where(SystemConfig.key == last_gen_key))
                    ).scalar_one_or_none()
                    if cfg:
                        cfg.value = json.dumps(gen_data)
                    else:
                        session.add(SystemConfig(key=last_gen_key, value=json.dumps(gen_data)))
                    await session.commit()
                    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                    await AgentNotifier().send_info(
                        f"[LAPORAN] <b>Performance Notes Regenerated</b>\nReason: {reason}\nUpdated in skills/trading/performance_notes.md and fundamental_performance_notes.md"
                    )
                summary["performance_notes"] = {"regenerated": True, "reason": reason}
            else:
                summary["performance_notes"] = {"regenerated": False, "reason": reason}
    except Exception as e:
        logger.error(f"Performance notes check failed: {e}")
        summary["performance_notes"] = {"error": str(e)}

    logger.info("[DataNode 7/8] Running score inflation drift check (lightweight, every cycle)...")
    try:
        import json as _json_infl

        from sqlalchemy import select as _sel_infl

        from monika.application.analytics.analysis_tracker import detect_score_inflation
        from monika.infrastructure.database.models import SystemConfig

        async with get_session() as session:
            inflation_data = await detect_score_inflation(session, days_back=14)
            if not inflation_data.get("insufficient_data") and inflation_data.get("alert"):
                direction = inflation_data.get("direction")
                drift = inflation_data.get("drift", 0)
                second_avg = inflation_data.get("second_half_avg_score", 0)
                if direction == "INFLATING" and drift > 2.0:
                    correction_threshold = min(int(second_avg) - 1, 12)
                    cfg_key = "score_inflation_correction_threshold"
                    cfg = (
                        await session.execute(_sel_infl(SystemConfig).where(SystemConfig.key == cfg_key))
                    ).scalar_one_or_none()
                    correction_data = _json_infl.dumps(
                        {
                            "threshold": correction_threshold,
                            "set_at": clock.now().isoformat(),
                            "drift": round(drift, 2),
                            "expires_days": 3,
                        }
                    )
                    if cfg:
                        cfg.value = correction_data
                    else:
                        session.add(SystemConfig(key=cfg_key, value=correction_data))
                    await session.commit()
                    logger.warning(
                        f"[DataNode 7/8] Intra-cycle score inflation correction applied: threshold={correction_threshold} (drift={drift:.1f})"
                    )
    except Exception as e:
        logger.error(f"Score inflation detection failed: {e}")

    logger.info("[DataNode 7/8] Computing factor point overrides...")
    try:
        from monika.application.analytics.analysis_tracker import compute_and_persist_factor_point_overrides

        async with get_session() as session:
            await compute_and_persist_factor_point_overrides(session)
    except Exception as e:
        logger.error(f"Factor point override computation failed: {e}")

    # Step 8: Validasi kesegaran data & Active In-Cycle Recovery
    logger.info("[DataNode 8/8] Validating data freshness and executing active recovery...")
    from monika.application.validation.data_validator import validate_data_freshness

    weekend_symbols_override = state.get("weekend_symbols_override")
    target_symbols = (
        weekend_symbols_override
        if (weekend_symbols_override and len(weekend_symbols_override) > 0)
        else scheduler.asset_universe
    )
    async with get_session() as session:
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
                sym_tf = parts[0]
                if "/" in sym_tf:
                    sym, tf = sym_tf.split("/", 1)
                    item_type = parts[1]
                    if item_type == "OHLCV":
                        ohlcv_refetch_targets.setdefault(tf, set()).add(sym)
                    elif item_type == "Indicator":
                        ind_recompute_targets.setdefault(tf, set()).add(sym)

        recovery_updated = False
        async with get_session() as rec_session:
            # 1. Targeted re-fetch OHLCV from MT5
            if ohlcv_refetch_targets:
                for tf, syms in ohlcv_refetch_targets.items():
                    try:
                        rec_res = await mt5_client.fetch_and_save_all(
                            rec_session, symbols=list(syms), timeframes=[tf], count=100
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

                    rec_calc = TechnicalIndicatorCalculator(rec_session, scheduler.settings.get("trading", {}))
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

        # 3. Re-run validation if recovery updated DB
        if recovery_updated:
            async with get_session() as reval_session:
                validation = await validate_data_freshness(
                    reval_session,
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
                logger.warning(f"[DataNode 8/8] Active recovery finished with {len(reval_errors)} remaining errors.")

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
        logger.error(f"Critical data freshness failure ({reason})! Skipping Stage 2. Errors: {validation['errors']}")
        try:
            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

            await AgentNotifier().send_critical(
                f"[DARURAT] <b>CRITICAL: Data Freshness Failure ({reason})!</b>\nStage 2 analysis SKIPPED this cycle.\n"
                f"Errors: {', '.join(validation['errors'][:3])}\nCheck MT5 connection and data fetching."
            )
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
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
        from sqlalchemy import select as _sel2

        from monika.infrastructure.database.models import VIXData

        eod_cutoff = clock.get_eod_cutoff(clock.now())
        async with get_session() as vix_check_session:
            vix_latest = (
                await vix_check_session.execute(
                    _sel2(VIXData).where(VIXData.date <= eod_cutoff).order_by(VIXData.date.desc()).limit(1)
                )
            ).scalar_one_or_none()

            if vix_latest:
                risk_cfg = scheduler.settings.get("trading", {}).get("risk", {})
                vix_pause_threshold = float(risk_cfg.get("vix_thresholds", {}).get("pause", 40.0))

                if vix_latest.close >= vix_pause_threshold:
                    logger.critical(
                        f"[VIX HALT] VIX={vix_latest.close:.1f} >= pause threshold {vix_pause_threshold}. "
                        f"Aborting cycle — no analysis will be performed."
                    )
                    summary["vix_halt"] = {"triggered": True, "vix": vix_latest.close, "threshold": vix_pause_threshold}
                    try:
                        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                        await AgentNotifier().send_warning(
                            f"[PERINGATAN] <b>VIX System Halt</b>\n"
                            f"VIX={vix_latest.close:.1f} >= {vix_pause_threshold} (pause threshold)\n"
                            f"Full analysis cycle skipped. Trading blocked.\n"
                            f"Will retry next scheduled cycle."
                        )
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                    return {"summary": summary, "should_pause": True, "stale_assets": list(scheduler.asset_universe)}
    except Exception as e:
        logger.error(f"VIX halt check failed (non-fatal, continuing): {e}")

    # === GLOBAL MACRO REGIME ASSESSMENT ===
    macro_regime = "normal"
    macro_regime_reason = ""
    vix_latest_close = None

    try:
        from sqlalchemy import select as _sel3

        from monika.infrastructure.database.models import DXYData, VIXData

        eod_cutoff = clock.get_eod_cutoff(clock.now())
        async with get_session() as session:
            vix_row = (
                await session.execute(
                    _sel3(VIXData).where(VIXData.date <= eod_cutoff).order_by(VIXData.date.desc()).limit(1)
                )
            ).scalar_one_or_none()

            if vix_row:
                vix_latest_close = vix_row.close
                if vix_row.close >= 35:
                    macro_regime = "extreme_risk_off"
                    macro_regime_reason = f"VIX={vix_row.close:.1f} >= 35 (extreme fear)"
                elif vix_row.close >= 28:
                    macro_regime = "risk_off"
                    macro_regime_reason = f"VIX={vix_row.close:.1f} >= 28 (elevated fear)"
                elif vix_row.close <= 12:
                    macro_regime = "risk_on_complacent"
                    macro_regime_reason = f"VIX={vix_row.close:.1f} <= 12 (extreme complacency, reversal risk)"

            # DXY extreme movement check
            dxy_rows = (
                (
                    await session.execute(
                        _sel3(DXYData).where(DXYData.date <= eod_cutoff).order_by(DXYData.date.desc()).limit(5)
                    )
                )
                .scalars()
                .all()
            )

            if len(dxy_rows) >= 5:
                dxy_5d_change = (dxy_rows[0].close - dxy_rows[4].close) / dxy_rows[4].close * 100
                if abs(dxy_5d_change) > 2.5:  # DXY moved > 2.5% in 5 days
                    if macro_regime == "normal":
                        macro_regime = "dxy_extreme_move"
                        macro_regime_reason = f"DXY moved {dxy_5d_change:+.1f}% in 5 days (unusual)"

        summary["macro_regime"] = {"regime": macro_regime, "reason": macro_regime_reason, "vix": vix_latest_close}

    except Exception as e:
        logger.debug(f"Macro regime assessment failed: {e}")

    # Fetch Active User Market Intelligence & Directives
    active_user_intel = []
    try:
        from sqlalchemy import and_ as _and_intel
        from sqlalchemy import or_ as _or_intel
        from sqlalchemy import select as _sel_intel

        from monika.infrastructure.database.models import UserMarketIntel

        async with get_session() as session:
            now_intel = clock.now()
            max_age_cutoff = now_intel - timedelta(days=7)
            stmt = (
                _sel_intel(UserMarketIntel)
                .where(
                    UserMarketIntel.is_active == True,
                    UserMarketIntel.created_at <= now_intel,
                    _or_intel(
                        UserMarketIntel.expires_at > now_intel,
                        _and_intel(UserMarketIntel.expires_at.is_(None), UserMarketIntel.created_at >= max_age_cutoff),
                    ),
                )
                .order_by(UserMarketIntel.created_at.desc())
            )
            intel_rows = (await session.execute(stmt)).scalars().all()
            for r in intel_rows:
                active_user_intel.append(
                    {
                        "id": r.id,
                        "intel_type": r.intel_type,
                        "title": r.title,
                        "summary": r.summary,
                        "full_content": r.full_content,
                        "affected_symbols": r.affected_symbols_list
                        if hasattr(r, "affected_symbols_list")
                        else (
                            r.affected_symbols.split(",")
                            if isinstance(r.affected_symbols, str)
                            else (r.affected_symbols or [])
                        ),
                        "directive": r.directive,
                        "target_cycle": r.target_cycle,
                        "created_at": r.created_at.isoformat() if r.created_at else None,
                        "expires_at": r.expires_at.isoformat() if r.expires_at else None,
                        "metadata": r.metadata_dict if hasattr(r, "metadata_dict") else (r.metadata_json or {}),
                    }
                )
        if active_user_intel:
            logger.info(f"Loaded {len(active_user_intel)} active user market intelligence items into cycle state")
    except Exception as intel_err:
        logger.warning(f"Failed to fetch user market intelligence: {intel_err}")

    if macro_regime == "extreme_risk_off":
        logger.critical(f"MACRO REGIME: {macro_regime_reason}. All trading suspended.")
        return {
            "summary": summary,
            "should_pause": True,
            "stale_assets": list(scheduler.asset_universe),
            "market_regime": macro_regime,
            "user_market_intel": active_user_intel,
        }

    try:
        from monika.infrastructure.database.event_store import TradingEventStore

        async with get_session() as ds_session:
            await TradingEventStore.emit(
                session=ds_session,
                event_type="cycle.data_gathered",
                payload={
                    "market_regime": macro_regime,
                    "stale_assets": list(critical_stale_assets),
                    "should_pause": should_pause,
                },
                correlation_id=state.get("cycle_id", "cycle_unknown"),
                actor="data_node",
            )
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    return {
        "summary": summary,
        "stale_assets": list(critical_stale_assets),
        "should_pause": should_pause,
        "market_regime": macro_regime,
        "vix_level": vix_latest_close,
        "user_market_intel": active_user_intel,
    }
