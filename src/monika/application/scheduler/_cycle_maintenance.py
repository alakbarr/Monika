import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from monika.core.risk.trailing_math import is_exempt_friday_management

logger = logging.getLogger("TradingAgent.CycleScheduler")


async def handle_weekend_positions(scheduler: Any) -> dict:
    from zoneinfo import ZoneInfo

    from monika.application.scheduler import cycle_scheduler as _cs

    ny_now = datetime.now(ZoneInfo("America/New_York"))
    weekday = ny_now.weekday()
    hour = ny_now.hour
    if weekday != 4 or not 14 <= hour <= 17:
        return {}
    weekend_cfg = scheduler.settings.get("trading", {}).get("weekend_management", {})
    if not weekend_cfg.get("enabled", True):
        return {}
    strategy = weekend_cfg.get("strategy", "alert_only")
    exempted_symbols = set(weekend_cfg.get("exempted_symbols", ["BTCUSD"]))
    store = _cs._cycle_store()

    async with _cs.get_session() as session:
        open_positions: list[Any] = await store.list_open_positions(is_paper=bool(scheduler.dry_run), tx=session)
        positions_at_risk = [
            p
            for p in open_positions
            if p.symbol not in exempted_symbols
            and not is_exempt_friday_management(
                getattr(p, "trailing_override_json", None),
                source_strategy_id=getattr(p, "source_strategy_id", None),
                decision_source=getattr(p, "decision_source", None),
            )
        ]
        if not positions_at_risk:
            return {"positions_checked": 0}
        msg_lines = [
            f" <b>Weekend Gap Alert — Friday {hour}:00 ET</b>\n",
            "Open positions exposed to weekend gap risk:\n",
        ]
        for p in positions_at_risk:
            msg_lines.append(
                f"• {p.symbol} {p.direction.upper()} {p.volume}L @ {p.entry_price} | ticket={p.mt5_ticket}"
            )
        if strategy == "close_positions":
            msg_lines.append("\n<b>AUTO-CLOSING non-exempt positions before weekend.</b>")
            from monika.core.container import resolve_shared_execution_service

            exec_svc = (
                getattr(scheduler, "_execution_service", None)
                or getattr(scheduler, "execution_service", None)
                or resolve_shared_execution_service(
                    settings=scheduler.settings,
                    mt5_client=scheduler._mt5,
                    dry_run=scheduler.dry_run,
                )
            )
            for p in positions_at_risk:
                if p.mt5_ticket and exec_svc:
                    try:
                        await exec_svc.close_position_by_ticket(
                            p.mt5_ticket, requested_by="weekend_guardian", reason="Weekend gap protection"
                        )
                    except Exception as e:
                        logger.error(f"Weekend close failed for {p.symbol}: {e}")
        elif strategy == "close_if_profitable":
            msg_lines.append("\n<b>Applying close_if_profitable strategy.</b>")
            threshold = weekend_cfg.get("profit_threshold_pct", 0.5)
            from monika.core.container import resolve_shared_execution_service

            exec_svc = (
                getattr(scheduler, "_execution_service", None)
                or getattr(scheduler, "execution_service", None)
                or resolve_shared_execution_service(
                    settings=scheduler.settings,
                    mt5_client=scheduler._mt5,
                    dry_run=scheduler.dry_run,
                )
            )
            for p in positions_at_risk:
                if p.mt5_ticket and exec_svc and scheduler._mt5:
                    unrealized_pnl = 0.0
                    try:
                        mt5_pos = await scheduler._mt5.get_open_positions()
                        for mp in mt5_pos or []:
                            if mp["ticket"] == p.mt5_ticket:
                                curr = mp["price_current"]
                                if p.entry_price and curr:
                                    if p.direction == "buy":
                                        unrealized_pnl = (curr - p.entry_price) / p.entry_price * 100
                                    else:
                                        unrealized_pnl = (p.entry_price - curr) / p.entry_price * 100
                                break
                    except Exception as e:
                        logger.warning(f"Could not calc pnl for {p.symbol}: {e}")
                    if unrealized_pnl and unrealized_pnl > threshold:
                        msg_lines.append(f"  → Closing {p.symbol} (profit {unrealized_pnl:.2f}% > {threshold}%)")
                        try:
                            await exec_svc.close_position_by_ticket(
                                p.mt5_ticket,
                                requested_by="weekend_guardian",
                                reason=f"Weekend profit lock ({unrealized_pnl:.2f}%)",
                            )
                        except Exception as e:
                            logger.error(f"Weekend close failed for {p.symbol}: {e}")
                    elif p.entry_price and p.sl and (unrealized_pnl > 0.1):
                        msg_lines.append(f"  → Moving SL to breakeven for {p.symbol} (profit {unrealized_pnl:.2f}%)")
                        try:
                            await exec_svc.modify_position_sl_tp(
                                p.mt5_ticket, sl=p.entry_price, tp=p.tp, requested_by="weekend_guardian"
                            )
                        except Exception as e:
                            logger.error(f"Weekend breakeven SL failed for {p.symbol}: {e}")
                    else:
                        msg_lines.append(f"  → Leaving {p.symbol} open (loss/small profit {unrealized_pnl:.2f}%)")
        else:
            msg_lines.append("\nConsider closing positions manually before Forex market close (~21:00 UTC).")
        try:
            await _cs._notification_port().send_warning("\n".join(msg_lines))
        except Exception as e:
            logger.warning(f"Weekend alert failed: {e}")
        return {"positions_alerted": len(positions_at_risk), "strategy": strategy}


async def refresh_data_sources(scheduler: Any) -> dict:
    macro_sched = getattr(scheduler, "macro_data_scheduler", None)
    if macro_sched is not None:
        return await macro_sched.refresh_macro_data()
    from monika.application.scheduler.macro_data_scheduler import MacroDataScheduler

    macro_scheduler = MacroDataScheduler(scheduler.settings)
    return await macro_scheduler.refresh_macro_data()


async def update_analysis_ground_truth(scheduler: Any) -> None:
    from monika.application.scheduler import cycle_scheduler as _cs

    now = datetime.now(timezone.utc)
    store = _cs._cycle_store()

    def _ensure_utc(dt: datetime) -> datetime:
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

    async def _find_nearest_bar(
        sess: Any, symbol: str, target_dt: datetime, timeframes: list[str], tol_hours: int
    ) -> Any:
        bars: list[Any] = await store.list_price_bars_in_window(
            symbol=symbol,
            timeframes=timeframes,
            start=target_dt - timedelta(hours=tol_hours),
            end=target_dt + timedelta(hours=tol_hours),
            tx=sess,
        )
        clean_bars = [b for b in bars if b is not None]
        if not clean_bars:
            return None
        t_utc = _ensure_utc(target_dt)
        return min(clean_bars, key=lambda b: abs((_ensure_utc(b.timestamp) - t_utc).total_seconds()))

    async with _cs.get_session() as session:
        pending: list[Any] = await store.list_pending_ground_truth_analyses(
            cutoff=now - timedelta(hours=4),
            tx=session,
        )
        for analysis in pending:
            if not analysis.price_at_analysis:
                continue
            gen_utc = _ensure_utc(analysis.generated_at)
            dec = str(analysis.decision or "").lower()
            if analysis.direction_correct_4h is None:
                price_4h_bar = await _find_nearest_bar(
                    session, analysis.symbol, gen_utc + timedelta(hours=4), ["H4", "H1"], tol_hours=2
                )
                if price_4h_bar is not None:
                    price_change = price_4h_bar.close - analysis.price_at_analysis
                    analysis.price_4h_after = price_4h_bar.close
                    analysis.direction_correct_4h = (dec == "buy" and price_change > 0) or (
                        dec == "sell" and price_change < 0
                    )
            if analysis.direction_correct_24h is None and gen_utc <= now - timedelta(hours=24):
                price_24h_bar = await _find_nearest_bar(
                    session, analysis.symbol, gen_utc + timedelta(hours=24), ["H1", "H4"], tol_hours=3
                )
                if price_24h_bar is not None:
                    price_change_24h = price_24h_bar.close - analysis.price_at_analysis
                    analysis.price_24h_after = price_24h_bar.close
                    analysis.direction_correct_24h = (dec == "buy" and price_change_24h > 0) or (
                        dec == "sell" and price_change_24h < 0
                    )
        await store.commit_tx(tx=session)
        closed_papers_no_price: list[tuple[Any, Any]] = await store.list_closed_papers_with_missing_ground_truth(
            tx=session
        )
        for paper, analysis in closed_papers_no_price:
            if analysis:
                is_win = paper.exit_reason == "tp_hit"
                if analysis.direction_correct_4h is None:
                    analysis.direction_correct_4h = is_win
                    analysis.price_4h_after = paper.exit_price
                if analysis.direction_correct_24h is None:
                    analysis.direction_correct_24h = is_win
                    analysis.price_24h_after = paper.exit_price
        await store.commit_tx(tx=session)
    logger.info(f"Ground truth updated for {len(pending)} analyses")


async def safe_run_once(scheduler: Any) -> None:
    from monika.application.scheduler import cycle_scheduler as _cs

    try:
        from monika.core.config.settings import load_settings

        scheduler.settings = load_settings()
        asset_cfg = scheduler.settings.get("trading", {})
        from monika.domain.market.instrument_identity import filter_unrestricted_symbols

        raw_universe = asset_cfg.get("asset_universe", scheduler.asset_universe)
        new_universe = filter_unrestricted_symbols(
            list(raw_universe) if isinstance(raw_universe, list) else list(scheduler.asset_universe),
            asset_cfg.get("restricted_assets"),
        )
        new_cycle_hours = (
            scheduler.settings.get("trading", {}).get("schedule", {}).get("analysis_cycle_hours", scheduler.cycle_hours)
        )
        if new_universe != scheduler.asset_universe:
            logger.info(f"Asset universe updated: {scheduler.asset_universe} → {new_universe}")
            scheduler.asset_universe = new_universe
        if new_cycle_hours != scheduler.cycle_hours:
            logger.info(f"Cycle hours updated: {scheduler.cycle_hours} → {new_cycle_hours}")
            scheduler.cycle_hours = new_cycle_hours
        sched_cfg_reload = scheduler.settings.get("trading", {}).get("schedule", {})
        new_timezone = sched_cfg_reload.get("timezone", scheduler.timezone_name)
        new_cycle_times = sched_cfg_reload.get(
            "cycle_times_local", scheduler._default_times_from_interval(new_cycle_hours)
        )
        new_daily_report_time = sched_cfg_reload.get("daily_report_time_local", scheduler.daily_report_time_local)
        new_weekly_report_day = sched_cfg_reload.get("weekly_report_weekday", scheduler.weekly_report_day)
        if new_timezone != scheduler.timezone_name:
            logger.info(f"Schedule timezone updated: {scheduler.timezone_name} → {new_timezone}")
            scheduler.timezone_name = new_timezone
        if new_cycle_times != scheduler.cycle_times_local:
            logger.info(f"Schedule cycle_times_local updated: {scheduler.cycle_times_local} → {new_cycle_times}")
            scheduler.cycle_times_local = new_cycle_times
        if new_daily_report_time != scheduler.daily_report_time_local:
            scheduler.daily_report_time_local = new_daily_report_time
        if new_weekly_report_day != scheduler.weekly_report_day:
            scheduler.weekly_report_day = new_weekly_report_day
        if hasattr(scheduler, "_fundamental") and scheduler._fundamental:
            scheduler._fundamental.settings = scheduler.settings
        if hasattr(scheduler, "_per_asset") and scheduler._per_asset:
            scheduler._per_asset.settings = scheduler.settings
            scheduler._per_asset.asset_universe = scheduler.asset_universe
        if hasattr(scheduler, "_execution_service") and scheduler._execution_service:
            scheduler._execution_service.settings = scheduler.settings
        if hasattr(scheduler, "_risk_gate") and scheduler._risk_gate:
            scheduler._risk_gate.settings = scheduler.settings
        try:
            backup_cfg = scheduler.settings.get("database", {}).get("backup", {})
            if backup_cfg.get("enabled", False):
                now = datetime.now(timezone.utc)
                if not hasattr(scheduler, "_last_backup") or (now - scheduler._last_backup).total_seconds() > 86400:
                    backup_result = await _cs._cycle_store().create_database_backup(settings=scheduler.settings)
                    scheduler._last_backup = now
                    if backup_result.get("success"):
                        logger.info(f"Daily backup created: {backup_result.get('backup_file')}")
        except Exception as e:
            logger.warning(f"Backup failed (non-fatal): {e}")
        try:
            from monika.application.scheduler.cppi_nav_sync import refresh_cppi_nav_state

            await refresh_cppi_nav_state(
                is_paper=bool(getattr(scheduler, "dry_run", True)),
                mt5_client=getattr(scheduler, "_mt5", None),
            )
        except Exception as cppi_err:
            logger.debug(f"CPPI NAV state refresh skipped (non-fatal): {cppi_err}")
        await scheduler.run_once()
    except Exception as e:
        logger.exception(f"Unhandled exception in analysis cycle: {e}")
        async with _cs.get_session() as session:
            await scheduler._log(session, f"CYCLE CRASHED: {e}", category="error")
