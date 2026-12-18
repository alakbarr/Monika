# ==============================================================================
# File: database/cleanup.py
# ==============================================================================

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import and_, delete
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    ConfluenceFactorOutcome,
    CycleEventRecord,
    CyclePerformance,
    DebateTranscript,
    EconomicCalendar,
    FundamentalBrief,
    FVGZone,
    LiquidityZone,
    MacroLiquidityCreditMetric,
    NewsDigest,
    NewsItem,
    OrderBlock,
    OrderEvent,
    OrderLog,
    PatternScreeningCache,
    PrescreenLog,
    PriceOHLCV,
    RiskState,
    StructureBreak,
    SwingPoint,
    TechnicalIndicator,
    TimesFMForecast,
    TokenUsageLog,
    TradingEvent,
    TradingStateLog,
    VIXData,
)

logger = logging.getLogger("TradingAgent.DBCleanup")


async def _chunked_delete(session: AsyncSession, model: Any, condition: Any, chunk_size: int = 5000) -> int:
    """Delete rows matching condition in chunks to prevent locking and WAL bloat."""
    id_col = getattr(model, "id", None)
    if id_col is None:
        result = await session.execute(delete(model).where(condition))
        return getattr(result, "rowcount", 0) or 0

    from sqlalchemy import select

    total = 0
    while True:
        subq = select(id_col).where(condition).limit(chunk_size)
        ids = (await session.execute(subq)).scalars().all()
        if not ids:
            break
        res = await session.execute(delete(model).where(id_col.in_(ids)))
        cnt = getattr(res, "rowcount", 0) or len(ids)
        total += cnt
        if len(ids) < chunk_size:
            break
    return total


async def cleanup_old_data(
    session: AsyncSession, settings: Optional[dict] = None, as_of: Optional[datetime] = None
) -> None:
    """
    Hapus data lama untuk mencegah db bloat, menggunakan kebijakan retensi dari settings['data_retention_days'].

    Catatan Penting: OHLCV D1 disimpan minimal 400 hari agar indikator seperti SMA/EMA 200 (butuh 205 bar)
    memiliki historis yang cukup. OHLCV H1/H4 mengikuti konfigurasi standar (default: 60 hari).

    Args:
        session: Session async SQLAlchemy.
        settings: Dict konfigurasi (opsional). Jika None, gunakan nilai default bawaan.
    """
    retention_cfg = (settings or {}).get("data_retention_days", {})

    # Batas retensi (hari) per tabel. OHLCV ditangani khusus per timeframe.
    # Floor pengaman wajar: D1 >= 205 hari (SMA200 butuh 205 bar), H1/H4 >= 30 hari, M15 >= 3 hari.
    ohlcv_h1_h4_days = max(int(retention_cfg.get("ohlcv_h1_h4", 60)), 30)
    ohlcv_m15_days = max(int(retention_cfg.get("ohlcv_m15", 7)), 3)
    ohlcv_d1_days = max(int(retention_cfg.get("ohlcv_d1", 400)), 205)
    news_days = int(retention_cfg.get("news_items", 30))
    activity_days = int(retention_cfg.get("activity_log", 90))
    analysis_days = int(retention_cfg.get("asset_analysis", 60))
    brief_days = int(retention_cfg.get("fundamental_brief", 60))
    order_log_days = int(retention_cfg.get("order_log", 90))
    calendar_days = int(retention_cfg.get("economic_calendar", 30))
    vix_days = int(retention_cfg.get("vix_data", 60))
    risk_state_days = int(retention_cfg.get("risk_state", 90))
    smc_days = int(retention_cfg.get("smc_zones", 60))
    tech_ind_days = int(retention_cfg.get("technical_indicators", ohlcv_h1_h4_days))
    swing_days = int(retention_cfg.get("swing_points", smc_days))
    liquidity_days = int(retention_cfg.get("liquidity_zones", smc_days))
    fvg_days = int(retention_cfg.get("fvg_zones_filled", smc_days))
    token_log_days = int(retention_cfg.get("token_usage_log", 90))
    prescreen_days = int(retention_cfg.get("prescreen_log", 30))
    digest_days = int(retention_cfg.get("news_digest", 30))
    trading_event_days = int(retention_cfg.get("trading_events", 90))
    cycle_perf_days = int(retention_cfg.get("cycle_performance", 60))
    timesfm_days = int(retention_cfg.get("timesfm_forecasts", 30))
    debate_days = int(retention_cfg.get("debate_transcripts", 30))
    macro_liq_days = int(retention_cfg.get("macro_liquidity_credit_metrics", 90))
    pattern_days = int(retention_cfg.get("pattern_screening_cache", 14))
    cycle_event_days = int(retention_cfg.get("cycle_events", 30))
    order_event_days = int(retention_cfg.get("order_events", 90))
    state_log_days = int(retention_cfg.get("trading_state_logs", 30))

    from monika.core.primitives import clock

    if as_of is None and clock.is_simulated():
        logger.info("[DBCleanup] Skipping database cleanup during simulation/replay run.")
        return

    if as_of is not None:
        now = as_of
    elif hasattr(datetime, "now") and hasattr(getattr(datetime, "now", None), "return_value"):
        # Legacy test suite compat where cleanup.datetime was explicitly patched
        now = datetime.now(timezone.utc)
    else:
        now = clock.now()
    total_deleted = 0

    try:
        # ---- PriceOHLCV: Retensi per timeframe ----
        # Bar M15: retensi sangat pendek untuk akurasi paper trade
        m15_cutoff = now - timedelta(days=ohlcv_m15_days)
        m15_deleted = await _chunked_delete(
            session,
            PriceOHLCV,
            and_(PriceOHLCV.timeframe == "M15", PriceOHLCV.timestamp < m15_cutoff),
        )
        if m15_deleted > 0:
            logger.info(f"Deleted {m15_deleted} old M15 OHLCV rows (kept >= {ohlcv_m15_days} days)")
        total_deleted += m15_deleted

        # Bar D1: simpan >= 400 hari agar SMA_200 bisa dihitung
        d1_cutoff = now - timedelta(days=ohlcv_d1_days)
        d1_deleted = await _chunked_delete(
            session,
            PriceOHLCV,
            and_(PriceOHLCV.timeframe == "D1", PriceOHLCV.timestamp < d1_cutoff),
        )
        if d1_deleted > 0:
            logger.info(f"Deleted {d1_deleted} old D1 OHLCV rows (kept >= {ohlcv_d1_days} days)")
        total_deleted += d1_deleted

        # Bar H1/H4: retensi lebih pendek
        h_cutoff = now - timedelta(days=ohlcv_h1_h4_days)
        h_deleted = await _chunked_delete(
            session,
            PriceOHLCV,
            and_(PriceOHLCV.timeframe.in_(["H1", "H4"]), PriceOHLCV.timestamp < h_cutoff),
        )
        if h_deleted > 0:
            logger.info(f"Deleted {h_deleted} old H1/H4 OHLCV rows (kept >= {ohlcv_h1_h4_days} days)")
        total_deleted += h_deleted

        # ---- Tabel lainnya: satu batasan per tabel ----
        other_targets = [
            (AssetAnalysis, "generated_at", analysis_days, "AssetAnalysis"),
            (FundamentalBrief, "generated_at", brief_days, "FundamentalBrief"),
            (ActivityLog, "timestamp", activity_days, "ActivityLog"),
            (OrderLog, "timestamp", order_log_days, "OrderLog"),
            (NewsItem, "published_at", news_days, "NewsItem"),
            (EconomicCalendar, "event_time", calendar_days, "EconomicCalendar"),
            (VIXData, "date", vix_days, "VIXData"),
            (RiskState, "date", risk_state_days, "RiskState"),
            (TechnicalIndicator, "timestamp", tech_ind_days, "TechnicalIndicator"),
            (ConfluenceFactorOutcome, "recorded_at", analysis_days, "ConfluenceFactorOutcome"),
            (SwingPoint, "timestamp", swing_days, "SwingPoint"),
            (LiquidityZone, "identified_at", liquidity_days, "LiquidityZone"),
            (FVGZone, "formed_at", fvg_days, "FVGZone"),
            (OrderBlock, "formed_at", smc_days, "OrderBlock"),
            (StructureBreak, "formed_at", smc_days, "StructureBreak"),
            (TokenUsageLog, "timestamp", token_log_days, "TokenUsageLog"),
            (PrescreenLog, "checked_at", prescreen_days, "PrescreenLog"),
            (NewsDigest, "generated_at", digest_days, "NewsDigest"),
            (TradingEvent, "ts_created", trading_event_days, "TradingEvent"),
            (CyclePerformance, "cycle_at", cycle_perf_days, "CyclePerformance"),
            (TimesFMForecast, "generated_at", timesfm_days, "TimesFMForecast"),
            (DebateTranscript, "created_at", debate_days, "DebateTranscript"),
            (MacroLiquidityCreditMetric, "record_date", macro_liq_days, "MacroLiquidityCreditMetric"),
            (PatternScreeningCache, "screened_at", pattern_days, "PatternScreeningCache"),
            (CycleEventRecord, "timestamp", cycle_event_days, "CycleEvent"),
            (OrderEvent, "timestamp", order_event_days, "OrderEvent"),
            (TradingStateLog, "recorded_at", state_log_days, "TradingStateLog"),
        ]

        for model, col_name, days, label in other_targets:
            cutoff = now - timedelta(days=days)
            col = getattr(model, col_name)

            # Fix FK violation: Delete dependent NewsClassificationOutcomes first
            if model == NewsItem:
                from sqlalchemy import select

                from monika.infrastructure.database.models import NewsClassificationOutcome

                await session.execute(
                    delete(NewsClassificationOutcome).where(
                        NewsClassificationOutcome.news_item_id.in_(
                            select(NewsItem.id).where(NewsItem.published_at < cutoff)
                        )
                    )
                )
            elif model == AssetAnalysis:
                from sqlalchemy import select, update

                from monika.infrastructure.database.models import (
                    DecisionReflection,
                    MT5Signal,
                    Order,
                    PaperTradeRecord,
                    Position,
                    TradeOutcome,
                    TradePlan,
                    TradeTrigger,
                )

                expired_analysis_ids = select(AssetAnalysis.id).where(AssetAnalysis.generated_at < cutoff)
                # Preserve long-term memory: nullify analysis_id instead of purging reflections
                await session.execute(
                    update(DecisionReflection)
                    .where(DecisionReflection.analysis_id.in_(expired_analysis_ids))
                    .values(analysis_id=None)
                )
                # Nullify FK references in Order and TradePlan to prevent FK constraint failures
                await session.execute(
                    update(Order).where(Order.analysis_id.in_(expired_analysis_ids)).values(analysis_id=None)
                )
                await session.execute(
                    update(TradePlan).where(TradePlan.analysis_id.in_(expired_analysis_ids)).values(analysis_id=None)
                )
                await session.execute(
                    delete(ConfluenceFactorOutcome).where(ConfluenceFactorOutcome.analysis_id.in_(expired_analysis_ids))
                )
                await session.execute(
                    delete(TradeTrigger).where(TradeTrigger.asset_analysis_id.in_(expired_analysis_ids))
                )
                await session.execute(delete(MT5Signal).where(MT5Signal.asset_analysis_id.in_(expired_analysis_ids)))
                await session.execute(
                    update(TradeOutcome)
                    .where(TradeOutcome.analysis_id.in_(expired_analysis_ids))
                    .values(analysis_id=None)
                )
                await session.execute(
                    update(PaperTradeRecord)
                    .where(PaperTradeRecord.analysis_id.in_(expired_analysis_ids))
                    .values(analysis_id=None)
                )
                await session.execute(
                    update(Position).where(Position.analysis_id.in_(expired_analysis_ids)).values(analysis_id=None)
                )
            elif model == FundamentalBrief:
                from sqlalchemy import select, update

                expired_brief_ids = select(FundamentalBrief.id).where(FundamentalBrief.generated_at < cutoff)
                await session.execute(
                    update(AssetAnalysis).where(AssetAnalysis.brief_id.in_(expired_brief_ids)).values(brief_id=None)
                )

            deleted = await _chunked_delete(session, model, col < cutoff)
            if deleted > 0:
                logger.info(f"Deleted {deleted} old records from {label} (kept >= {days} days)")
            total_deleted += deleted

        # ---- AgentSessionMessage, SessionToolRecord & AgentSession pruning ----
        from monika.infrastructure.database.models import AgentSession, AgentSessionMessage, SessionToolRecord

        chat_session_days = max(int(retention_cfg.get("agent_sessions", 90)), 7)
        chat_cutoff = now - timedelta(days=chat_session_days)
        chat_cutoff_epoch = chat_cutoff.timestamp()
        msg_deleted = await _chunked_delete(session, AgentSessionMessage, AgentSessionMessage.created_at < chat_cutoff)
        tool_deleted = await _chunked_delete(
            session, SessionToolRecord, SessionToolRecord.created_at < chat_cutoff_epoch
        )
        sess_res = await session.execute(delete(AgentSession).where(AgentSession.updated_at < chat_cutoff))
        sess_deleted = getattr(sess_res, "rowcount", 0) or 0
        if msg_deleted or tool_deleted or sess_deleted:
            logger.info(
                f"Deleted expired chat session ledger rows (messages={msg_deleted}, tool_records={tool_deleted}, sessions={sess_deleted})"
            )
            total_deleted += msg_deleted + tool_deleted + sess_deleted

        # ---- Inactive TradeTrigger pruning (fired, cancelled, expired, invalid) ----
        from monika.infrastructure.database.models import TradeTrigger

        trigger_cutoff = now - timedelta(days=14)
        result = await session.execute(
            delete(TradeTrigger).where(
                and_(
                    TradeTrigger.status.in_(["fired", "cancelled", "expired", "invalid"]),
                    TradeTrigger.created_at < trigger_cutoff,
                )
            )
        )
        trigger_deleted = getattr(result, "rowcount", 0) or 0
        if trigger_deleted > 0:
            logger.info(f"Deleted {trigger_deleted} old inactive TradeTrigger rows (kept >= 14 days)")
            total_deleted += trigger_deleted

        # ---- SystemConfig keys pruning ----
        from monika.infrastructure.database.models import SystemConfig

        STALE_SYSCONFIG_PREFIXES_MAX_AGE_DAYS = {
            "context_drift_": 3,
            "autopsy_": 30,
            "submit_attempt_": 7,
            "news_cls_dist_": 14,
            "prefilter_audit_sample_": 7,
            "adversarial_outcome_": 60,
        }
        sysconfig_deleted = 0
        for prefix, days in STALE_SYSCONFIG_PREFIXES_MAX_AGE_DAYS.items():
            cutoff = now - timedelta(days=days)
            result = await session.execute(
                delete(SystemConfig).where(and_(SystemConfig.key.like(f"{prefix}%"), SystemConfig.updated_at < cutoff))
            )
            sysconfig_deleted += getattr(result, "rowcount", 0) or 0
        if sysconfig_deleted > 0:
            logger.info(f"Deleted {sysconfig_deleted} old SystemConfig keys")
            total_deleted += sysconfig_deleted

        # ---- Drop Expired Declarative Partitions (PostgreSQL SOTA) ----
        try:
            dropped_parts = await drop_expired_partitions(session, older_than_days=ohlcv_d1_days)
            if dropped_parts > 0:
                logger.info(f"Dropped {dropped_parts} expired PostgreSQL OHLCV table partitions.")
        except Exception as part_err:
            logger.debug(f"Partition cleanup skip: {part_err}")

        # Macro Chronicle lifecycle maintenance now executes in application scheduler
        # right after cleanup_old_data() to preserve infrastructure -> application boundaries.

        # ---- LangGraph Checkpointer Disk Database Pruning ----
        try:
            from monika.core.paths import get_checkpoints_db_path
            from monika.infrastructure.database.db import is_running_under_test_suite
            from monika.infrastructure.graph.checkpointers.sqlite_checkpointer import SqliteCheckpointSaver

            cp_db_path = get_checkpoints_db_path()
            if not is_running_under_test_suite() and cp_db_path.exists():
                checkpointer = SqliteCheckpointSaver(db_path=str(cp_db_path))
                try:
                    await checkpointer.aprune_disk_checkpoints(max_threads=50, retention_days=3)
                finally:
                    checkpointer._engine.dispose()
        except Exception as cp_err:
            logger.debug(f"SqliteCheckpointSaver disk pruning skip: {cp_err}")

        await session.commit()
        if total_deleted > 0:
            logger.info(f"Database cleanup complete: {total_deleted} total records removed.")
        else:
            logger.debug("Database cleanup complete: no records needed removal.")

    except Exception as e:
        logger.error(f"Database cleanup failed: {e}")
        await session.rollback()


from monika.infrastructure.database._cleanup_maintenance import (
    drop_expired_partitions as drop_expired_partitions,
    reset_paper_trading_history as reset_paper_trading_history,
    run_post_cleanup_maintenance as run_post_cleanup_maintenance,
)
