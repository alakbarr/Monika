"""Partition pruning, post-cleanup VACUUM/WAL maintenance, and paper trading reset helpers."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import delete, or_, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from monika.infrastructure.database.sql_identifiers import quote_sql_identifier

logger = logging.getLogger("TradingAgent.DBCleanup")


async def drop_expired_partitions(session: AsyncSession, older_than_days: int = 180) -> int:
    """
    Drop PostgreSQL partitions from price_ohlcv_partitioned whose upper bound is older than cutoff.
    Eliminates MVCC dead-tuples and vacuum bloat via instantaneous DDL DROP.
    """
    try:
        bind = getattr(session, "bind", None) or (session.get_bind() if hasattr(session, "get_bind") else None)
        if not bind or getattr(getattr(bind, "dialect", None), "name", "") != "postgresql":
            return 0

        from sqlalchemy import text

        query = text("""
            SELECT c.relname AS partition_name
            FROM pg_inherits i
            JOIN pg_class c ON c.oid = i.inhrelid
            JOIN pg_class p ON p.oid = i.inhparent
            WHERE p.relname = 'price_ohlcv_partitioned'
              AND c.relname != 'price_ohlcv_part_default';
        """)
        rows = (await session.execute(query)).fetchall()
        from monika.core.primitives import clock

        now = clock.now()
        cutoff_year = (now - timedelta(days=older_than_days)).year
        cutoff_month = (now - timedelta(days=older_than_days)).month

        dropped_count = 0
        for row in rows:
            part_name = row[0]
            parts = part_name.split("_")
            if len(parts) >= 3 and parts[-2].startswith("y") and parts[-1].startswith("m"):
                try:
                    p_year = int(parts[-2][1:])
                    p_month = int(parts[-1][1:])
                    if (p_year < cutoff_year) or (p_year == cutoff_year and p_month < cutoff_month):
                        quoted_part = quote_sql_identifier(str(part_name))
                        logger.warning(f"[PartitionPruning] Dropping expired partition: {part_name}")
                        await session.execute(text(f"DROP TABLE IF EXISTS {quoted_part} CASCADE;"))
                        dropped_count += 1
                except Exception as parse_err:
                    logger.debug(f"Partition parse skip: {parse_err}")
        return dropped_count
    except Exception as e:
        logger.debug(f"drop_expired_partitions failed (non-fatal): {e}")
        return 0


async def run_post_cleanup_maintenance(engine: Optional[AsyncEngine] = None, force: bool = False) -> dict[str, Any]:
    """
    Run storage hygiene and physical optimization (VACUUM ANALYZE for Postgres,
    wal_checkpoint(TRUNCATE) & optimize for SQLite) in an autocommit connection
    outside of an active transaction.

    PostgreSQL VACUUM is gated to weekend/market-closed windows (unless force=True)
    to protect MT5 tick ingestion and order execution latency from disk I/O spikes.
    """
    if engine is None:
        from monika.infrastructure.database.db import get_engine

        engine = get_engine()

    results: dict[str, Any] = {"status": "ok", "operations": []}
    try:
        async with engine.connect() as conn:
            autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            dialect_name = getattr(conn.dialect, "name", "")
            if dialect_name == "postgresql":
                market_closed = False
                try:
                    from monika.core.primitives import clock
                    from monika.core.validation.market_calendar import is_forex_market_closed

                    now_utc = clock.now()
                    market_closed = bool(is_forex_market_closed(now_utc))
                except Exception as cal_err:
                    logger.warning(
                        f"[DBMaintenance] Market calendar check failed (fail-closed; assuming markets OPEN): {cal_err}"
                    )
                    market_closed = False

                from monika.infrastructure.database.db import is_running_under_test_suite

                if not force and not market_closed and not is_running_under_test_suite():
                    logger.info(
                        "[DBMaintenance] PostgreSQL VACUUM (ANALYZE) deferred: Financial markets are currently OPEN. "
                        "Maintenance scheduled for weekend market closure."
                    )
                    results["operations"].append("DEFERRED: Markets are OPEN (weekend maintenance only)")
                    return results
                tables = [
                    "technical_indicators",
                    "price_ohlcv",
                    "activity_log",
                    "token_usage_log",
                    "asset_analysis",
                    "news_items",
                ]
                for tbl in tables:
                    try:
                        await autocommit_conn.execute(text(f"VACUUM (ANALYZE) {tbl};"))
                        results["operations"].append(f"VACUUM (ANALYZE) {tbl}")
                        logger.info(f"[DBMaintenance] VACUUM (ANALYZE) {tbl} completed.")
                    except Exception as e:
                        logger.warning(f"[DBMaintenance] VACUUM on {tbl} skipped: {e}")
                        results["operations"].append(f"SKIP {tbl}: {e}")
            elif dialect_name == "sqlite":
                try:
                    await autocommit_conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE);"))
                    await autocommit_conn.execute(text("PRAGMA optimize;"))
                    await autocommit_conn.execute(text("PRAGMA shrink_memory;"))
                    results["operations"].extend(
                        ["PRAGMA wal_checkpoint(TRUNCATE)", "PRAGMA optimize", "PRAGMA shrink_memory"]
                    )
                    logger.info(
                        "[DBMaintenance] SQLite WAL checkpoint (TRUNCATE), optimize, and shrink_memory completed."
                    )
                except Exception as e:
                    logger.debug(f"[DBMaintenance] SQLite optimize skipped: {e}")
                    results["operations"].append(f"SKIP sqlite optimize: {e}")
    except Exception as e:
        logger.warning(f"[DBMaintenance] Maintenance run failed (non-fatal): {e}")
        results["status"] = "failed"
        results["error"] = str(e)
    return results


async def reset_paper_trading_history(
    session: AsyncSession,
    create_backup: bool = True,
    backup_dir: Optional[str] = None,
    unlock_all: bool = True,
) -> dict:
    """
    Mereset seluruh riwayat paper trading (simulasi) dan data terkait secara aman.

    Tindakan:
    1. Mencadangkan data paper trade, posisi paper, sinyal, refleksi, dan autopsi ke file JSON.
    2. Menghapus rekaman paper trade dari database:
       - ConfluenceFactorOutcome (paper_trade_id IS NOT NULL)
       - PaperTradeRecord (menyebabkan loss streak otomatis reset ke 0)
       - Position (is_paper == True)
       - MT5Signal (terkait tiket atau analisis paper)
       - DecisionReflection (terkait analisis paper)
    3. Jika unlock_all=True:
       - Menghapus key autopsy_* dan position_exit_review_last_* di SystemConfig
       - Menghapus key flash_crash_blocked_* di SystemConfig
       - Mengosongkan suspended_symbols di SystemConfig
       - Mereset adaptive_threshold_* ke adjustment 0
       - Mereset RiskState.trading_paused ke False
       - Mereset pause flags sistem ke 'false'

    Args:
        session: AsyncSession SQLAlchemy aktif.
        create_backup: Apakah membuat backup JSON sebelum penghapusan.
        backup_dir: Direktori penyimpanan backup. Jika None, gunakan 'data/backups'.
        unlock_all: Apakah membuka seluruh kuncian/suspensi dan mereset streak.

    Returns:
        dict ringkasan operasi pembersihan dan backup.
    """
    import json
    import os

    from sqlalchemy import select, update

    from monika.infrastructure.database.models import (
        ConfluenceFactorOutcome,
        DecisionReflection,
        MT5Signal,
        PaperTradeRecord,
        Position,
        RiskState,
        SystemConfig,
        TradeOutcome,
        TradePlanLeg,
    )

    now = datetime.now(timezone.utc)
    summary = {
        "status": "success",
        "backup_file": None,
        "paper_trades_deleted": 0,
        "positions_deleted": 0,
        "signals_deleted": 0,
        "reflections_deleted": 0,
        "factor_outcomes_deleted": 0,
        "autopsies_deleted": 0,
        "exit_reviews_deleted": 0,
        "flash_crash_blocks_deleted": 0,
        "symbols_unsuspended": [],
        "adaptive_thresholds_reset": 0,
        "trading_unpaused": False,
    }

    try:
        # 1. Kumpulkan data untuk dicadangkan
        paper_trades = (await session.execute(select(PaperTradeRecord))).scalars().all()
        positions = (await session.execute(select(Position).where(Position.is_paper.is_(True)))).scalars().all()

        paper_analysis_ids = [p.analysis_id for p in paper_trades if p.analysis_id is not None]
        for pos in positions:
            if pos.analysis_id is not None and pos.analysis_id not in paper_analysis_ids:
                paper_analysis_ids.append(pos.analysis_id)

        paper_tickets = [p.mt5_ticket for p in positions if p.mt5_ticket is not None]

        signal_conds = []
        if paper_tickets:
            signal_conds.append(MT5Signal.mt5_ticket.in_(paper_tickets))
        if paper_analysis_ids:
            signal_conds.append(MT5Signal.asset_analysis_id.in_(paper_analysis_ids))

        signals = []
        if signal_conds:
            signals_query = select(MT5Signal).where(or_(*signal_conds))
            signals = (await session.execute(signals_query)).scalars().all()

        reflections = []
        if paper_analysis_ids:
            reflections = (
                (
                    await session.execute(
                        select(DecisionReflection).where(DecisionReflection.analysis_id.in_(paper_analysis_ids))
                    )
                )
                .scalars()
                .all()
            )

        factor_outcomes = (
            (
                await session.execute(
                    select(ConfluenceFactorOutcome).where(ConfluenceFactorOutcome.paper_trade_id.isnot(None))
                )
            )
            .scalars()
            .all()
        )

        autopsies = (
            (await session.execute(select(SystemConfig).where(SystemConfig.key.like("autopsy_%")))).scalars().all()
        )

        exit_reviews = (
            (await session.execute(select(SystemConfig).where(SystemConfig.key.like("position_exit_review_last_%"))))
            .scalars()
            .all()
        )

        flash_crash_blocks = (
            (await session.execute(select(SystemConfig).where(SystemConfig.key.like("flash_crash_blocked_%"))))
            .scalars()
            .all()
        )

        # 2. Buat backup file JSON jika diminta
        if create_backup:
            from monika.core.paths import atomic_write_text, get_data_dir

            if not backup_dir:
                backup_dir = str(get_data_dir() / "backups")
            os.makedirs(backup_dir, exist_ok=True)

            timestamp_str = now.strftime("%Y%m%d_%H%M%S")
            backup_filename = f"paper_trades_backup_{timestamp_str}.json"
            backup_filepath = os.path.join(backup_dir, backup_filename)

            def _dt(v):
                return v.isoformat() if isinstance(v, datetime) else v

            backup_payload = {
                "created_at": now.isoformat(),
                "paper_trades": [
                    {
                        "id": p.id,
                        "analysis_id": p.analysis_id,
                        "symbol": p.symbol,
                        "direction": p.direction,
                        "entry_price": p.entry_price,
                        "stop_loss": p.stop_loss,
                        "take_profit": p.take_profit,
                        "opened_at": _dt(p.opened_at),
                        "filled_at": _dt(p.filled_at),
                        "closed_at": _dt(p.closed_at),
                        "exit_price": p.exit_price,
                        "exit_reason": p.exit_reason,
                        "detection_method": p.detection_method,
                        "risk_pct": p.risk_pct,
                        "pnl_pct": p.pnl_pct,
                        "status": p.status,
                    }
                    for p in paper_trades
                ],
                "positions": [
                    {
                        "id": pos.id,
                        "order_id": pos.order_id,
                        "analysis_id": pos.analysis_id,
                        "mt5_ticket": pos.mt5_ticket,
                        "symbol": pos.symbol,
                        "direction": pos.direction,
                        "volume": pos.volume,
                        "entry_price": pos.entry_price,
                        "sl": pos.sl,
                        "tp": pos.tp,
                        "opened_at": _dt(pos.opened_at),
                        "closed_at": _dt(pos.closed_at),
                        "status": pos.status,
                        "is_paper": pos.is_paper,
                    }
                    for pos in positions
                ],
                "mt5_signals": [
                    {
                        "id": s.id,
                        "analysis_id": s.asset_analysis_id,
                        "symbol": s.symbol,
                        "action": s.action,
                        "status": s.status,
                        "mt5_ticket": s.mt5_ticket,
                        "created_at": _dt(s.created_at),
                        "executed_at": _dt(s.executed_at),
                    }
                    for s in signals
                ],
                "decision_reflections": [
                    {
                        "id": r.id,
                        "analysis_id": r.analysis_id,
                        "symbol": r.symbol,
                        "status": r.status,
                        "created_at": _dt(r.created_at),
                    }
                    for r in reflections
                ],
                "confluence_factor_outcomes": [
                    {
                        "id": c.id,
                        "paper_trade_id": c.paper_trade_id,
                        "symbol": c.symbol,
                        "factor_name": c.factor_name,
                    }
                    for c in factor_outcomes
                ],
                "autopsies": [{c.key: c.value} for c in autopsies],
                "exit_reviews": [{c.key: c.value} for c in exit_reviews],
                "flash_crash_blocks": [{c.key: c.value} for c in flash_crash_blocks],
            }

            import asyncio

            payload_json = json.dumps(backup_payload, indent=2)
            await asyncio.to_thread(atomic_write_text, backup_filepath, payload_json, "utf-8")

            summary["backup_file"] = backup_filepath
            logger.info(f"[ResetPaper] Backup saved to: {backup_filepath}")

        # 3. Hapus data paper trades secara berurutan
        res_cfo = await session.execute(
            delete(ConfluenceFactorOutcome).where(ConfluenceFactorOutcome.paper_trade_id.isnot(None))
        )
        summary["factor_outcomes_deleted"] = getattr(res_cfo, "rowcount", 0) or len(factor_outcomes)

        res_pt = await session.execute(delete(PaperTradeRecord))
        summary["paper_trades_deleted"] = getattr(res_pt, "rowcount", 0) or len(paper_trades)

        paper_pos_ids = [pos.id for pos in positions if pos.id is not None]
        if paper_pos_ids:
            # Nullify FK references to paper positions to prevent FK constraint violations
            await session.execute(
                update(TradeOutcome).where(TradeOutcome.position_id.in_(paper_pos_ids)).values(position_id=None)
            )
            await session.execute(
                update(TradePlanLeg).where(TradePlanLeg.position_id.in_(paper_pos_ids)).values(position_id=None)
            )
            await session.execute(
                update(DecisionReflection)
                .where(DecisionReflection.position_id.in_(paper_pos_ids))
                .values(position_id=None)
            )

        res_pos = await session.execute(delete(Position).where(Position.is_paper.is_(True)))
        summary["positions_deleted"] = getattr(res_pos, "rowcount", 0) or len(positions)

        if signal_conds:
            res_sig = await session.execute(delete(MT5Signal).where(or_(*signal_conds)))
            summary["signals_deleted"] = getattr(res_sig, "rowcount", 0) or len(signals)

        if paper_analysis_ids:
            res_ref = await session.execute(
                delete(DecisionReflection).where(DecisionReflection.analysis_id.in_(paper_analysis_ids))
            )
            summary["reflections_deleted"] = getattr(res_ref, "rowcount", 0) or len(reflections)

        # 4. Buka seluruh kuncian & suspensi jika unlock_all=True
        if unlock_all:
            res_auto = await session.execute(delete(SystemConfig).where(SystemConfig.key.like("autopsy_%")))
            summary["autopsies_deleted"] = getattr(res_auto, "rowcount", 0) or len(autopsies)

            res_ex = await session.execute(
                delete(SystemConfig).where(SystemConfig.key.like("position_exit_review_last_%"))
            )
            summary["exit_reviews_deleted"] = getattr(res_ex, "rowcount", 0) or len(exit_reviews)

            res_fc = await session.execute(delete(SystemConfig).where(SystemConfig.key.like("flash_crash_blocked_%")))
            summary["flash_crash_blocks_deleted"] = getattr(res_fc, "rowcount", 0) or len(flash_crash_blocks)

            # Kosongkan suspended_symbols
            susp_cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "suspended_symbols"))
            ).scalar_one_or_none()
            if susp_cfg:
                try:
                    old_susp = json.loads(susp_cfg.value or "[]")
                    summary["symbols_unsuspended"] = [s.get("symbol") for s in old_susp if s.get("symbol")]
                except Exception as exc:
                    logger.debug("[DBCleanup] Ignoring invalid suspended symbols JSON during reset: %s", exc)
                susp_cfg.value = "[]"
            else:
                session.add(SystemConfig(key="suspended_symbols", value="[]"))

            # Reset adaptive_threshold_* ke 0
            adapt_cfgs = (
                (await session.execute(select(SystemConfig).where(SystemConfig.key.like("adaptive_threshold_%"))))
                .scalars()
                .all()
            )
            for ac in adapt_cfgs:
                ac.value = json.dumps({"adjustment": 0, "set_at": now.isoformat()})
            summary["adaptive_thresholds_reset"] = len(adapt_cfgs)

            # Reset RiskState.trading_paused
            recent_risk = (
                (await session.execute(select(RiskState).order_by(RiskState.date.desc()).limit(10))).scalars().all()
            )
            for r in recent_risk:
                r.trading_paused = False
            summary["trading_unpaused"] = True

            # Reset pause flags operasional tanpa menyentuh kill_switch (AGENTS.md §1)
            for pkey in ("system_paused", "budget_pause", "trading_paused", "manual_trading_paused"):
                pcfg = (
                    await session.execute(select(SystemConfig).where(SystemConfig.key == pkey))
                ).scalar_one_or_none()
                if pcfg:
                    pcfg.value = "false"
                else:
                    session.add(SystemConfig(key=pkey, value="false"))

        await session.commit()
        logger.info(
            f"[ResetPaper] Reset complete: {summary['paper_trades_deleted']} paper trades deleted, "
            f"{summary['positions_deleted']} positions deleted, all locks cleared."
        )
        return summary

    except Exception as e:
        logger.error(f"[ResetPaper] Failed to reset paper trading history: {e}")
        await session.rollback()
        raise
