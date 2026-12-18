# ==============================================================================
# File: infrastructure/database/repositories/service_dashboard_query_repository.py
# ==============================================================================

"""SQLAlchemy implementation of `ServiceDashboardQueryStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from monika.infrastructure.database.repositories._common import (
    open_repository_tx,
    parse_iso_datetime as _parse_iso_datetime,
)
from datetime import datetime, timezone
import json
import logging
from typing import Any, AsyncContextManager, Optional

from sqlalchemy import desc, func, or_, select, text

from monika.core.serialization import fast_json

from monika.infrastructure.database import db as _db
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    CandidateLesson,
    DecisionReflection,
    PaperTradeRecord,
    PlaybookRuleAttribution,
    RiskState,
    SystemConfig,
    TokenUsageLog,
    VIXData,
)
from monika.infrastructure.database.repositories import (
    ActivityLogRepository,
    PositionRepository,
    SystemConfigRepository,
)
from monika.infrastructure.database.repositories.delivery_ledger_repo import SqlAlchemyDeliveryLedgerRepository
from monika.infrastructure.database.repositories._dashboard_brief_queries import (
    fetch_brief_history,
    fetch_latest_brief,
)

logger = logging.getLogger("Monika.Infrastructure.ServiceDashboardQueryRepository")


def _open_tx(*, tx_opener: Optional[object] = None) -> AsyncContextManager[Any]:
    return open_repository_tx(tx_opener=tx_opener, default_opener=lambda: _db.AsyncSessionLocal())


class SqlAlchemyServiceDashboardQueryRepository:
    """SQLAlchemy adapter backing `ServiceDashboardQueryStorePort`."""

    async def record_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx_opener=tx_opener) as session:
            session.add(
                ActivityLog(
                    category=category,
                    description=description,
                    actor=actor,
                    related_id=related_id,
                )
            )
            await session.commit()

    async def probe_engine_health(self) -> bool:
        engine = _db.get_engine()
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception as exc:
            logger.warning("DB health check failed: %s", exc)
            return False

    async def fetch_health_diagnostics_bundle(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

        engine = _db.get_engine()
        db_ok = await self.probe_engine_health()

        last_scraper = None
        last_cycle = None
        try:
            async with engine.connect() as conn:
                scraper_res = await conn.execute(
                    text("SELECT MAX(timestamp) FROM activity_log WHERE category = 'scraping'")
                )
                last_scraper = _parse_iso_datetime(scraper_res.scalar_one_or_none())
                cycle_res = await conn.execute(
                    text("SELECT MAX(timestamp) FROM activity_log WHERE category = 'analysis'")
                )
                last_cycle = _parse_iso_datetime(cycle_res.scalar_one_or_none())
        except Exception as exc:
            logger.warning("ActivityLog query failed: %s", exc)

        api_cost = 0.0
        try:
            year_start = datetime(datetime.now(timezone.utc).year, 1, 1, tzinfo=timezone.utc)
            async with engine.connect() as conn:
                tok_cost = 0.0
                try:
                    tok_res = await conn.execute(
                        select(func.coalesce(func.sum(TokenUsageLog.cost_estimate), 0.0)).where(
                            TokenUsageLog.timestamp >= year_start
                        )
                    )
                    tok_cost = float(tok_res.one()[0] or 0.0)
                except Exception as exc:
                    logger.debug("Token cost query skipped in dashboard budget summary: %s", exc)
                if tok_cost > 0.0:
                    api_cost = tok_cost
                else:
                    cost_res = await conn.execute(text("SELECT value FROM system_config WHERE key = 'api_costs'"))
                    cost_val = cost_res.scalar_one_or_none()
                    if cost_val:
                        api_cost = float(fast_json.loads(cost_val).get("total_usd_ytd", 0.0))
        except Exception as exc:
            logger.debug("YTD cost summary fallback triggered: %s", exc)

        data_freshness: dict[str, object] = {}
        try:
            async with engine.connect() as conn:
                now_dt = datetime.now(timezone.utc)
                now_ts = now_dt.timestamp()

                res = await conn.execute(text("SELECT MAX(fetched_at) FROM news_items"))
                n_dt = _parse_iso_datetime(res.scalar_one_or_none())
                data_freshness["news_hours_old"] = round((now_ts - n_dt.timestamp()) / 3600, 1) if n_dt else None

                res = await conn.execute(text("SELECT MAX(fetched_at) FROM economic_calendar"))
                c_dt = _parse_iso_datetime(res.scalar_one_or_none())
                data_freshness["calendar_hours_old"] = round((now_ts - c_dt.timestamp()) / 3600, 1) if c_dt else None

                res = await conn.execute(text("SELECT MAX(date) FROM vix_data"))
                v_dt = _parse_iso_datetime(res.scalar_one_or_none())
                data_freshness["vix_days_old"] = (now_dt.date() - v_dt.date()).days if v_dt else None

                res = await conn.execute(text("SELECT MAX(report_date) FROM cot_report"))
                cot_dt = _parse_iso_datetime(res.scalar_one_or_none())
                data_freshness["cot_days_old"] = (now_dt.date() - cot_dt.date()).days if cot_dt else None
        except Exception as exc:
            logger.warning("Data freshness check failed: %s", exc)

        llm_quota: dict[str, object] = {}
        try:
            async with _open_tx(tx_opener=tx_opener) as session:
                limiter = GeminiRateLimiter(session)
                flash_usage = dict(await limiter.get_usage("flash"))
                lite_usage = dict(await limiter.get_usage("flash_lite"))
                all_usage = await limiter.get_all_models_usage()
                llm_quota["slots"] = {
                    "gemini:flash": {"provider": "gemini", "tier": "flash", **flash_usage},
                    "gemini:flash_lite": {"provider": "gemini", "tier": "flash_lite", **lite_usage},
                }
                llm_quota["models"] = {
                    str(k): {"provider": "gemini", "tier": str(k), **dict(v)}
                    for k, v in (all_usage.get("models") or {}).items()
                }
                llm_quota["pool"] = {"provider": "gemini", **dict(all_usage.get("pool") or {})}
        except Exception as exc:
            logger.debug("Gemini pool usage summary unavailable: %s", exc)

        dead_letter_count = 0
        try:
            dead_letter_count = int(await SqlAlchemyDeliveryLedgerRepository().count_dead_letters())
        except Exception:
            dead_letter_count = 0

        return {
            "db_ok": db_ok,
            "last_scraper": last_scraper.isoformat() if last_scraper else None,
            "last_cycle": last_cycle.isoformat() if last_cycle else None,
            "api_cost": api_cost,
            "data_freshness": data_freshness,
            "llm_quota": llm_quota,
            "dead_letter_count": dead_letter_count,
        }

    async def get_llm_quota_usage(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

        async with _open_tx(tx_opener=tx_opener) as session:
            limiter = GeminiRateLimiter(session)
            flash_usage = dict(await limiter.get_usage("flash"))
            lite_usage = dict(await limiter.get_usage("flash_lite"))
            all_usage = await limiter.get_all_models_usage()
            pool_raw = {"provider": "gemini", **dict(all_usage.get("pool") or {})}
            return {
                "slots": {
                    "gemini:flash": {"provider": "gemini", "tier": "flash", **flash_usage},
                    "gemini:flash_lite": {"provider": "gemini", "tier": "flash_lite", **lite_usage},
                },
                "models": {
                    str(k): {"provider": "gemini", "tier": str(k), **dict(v)}
                    for k, v in (all_usage.get("models") or {}).items()
                },
                "pool": pool_raw,
            }

    async def list_vix_history(
        self,
        *,
        limit: int = 30,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            rows = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(limit))).scalars().all()
            return [
                {
                    "date": (
                        r.date.date() if hasattr(r.date, "date") and callable(getattr(r.date, "date")) else r.date
                    ).isoformat()
                    if r.date
                    else None,
                    "close": round(r.close, 2) if r.close else None,
                }
                for r in reversed(rows)
            ]

    async def get_latest_brief(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            return await fetch_latest_brief(session)

    async def list_briefs(
        self,
        *,
        limit: int = 20,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            return await fetch_brief_history(session, limit=limit)

    async def get_overview_db_snapshot(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener=tx_opener) as session:
            pos_repo = PositionRepository(session)
            cfg_repo = SystemConfigRepository(session)
            pos_count = await pos_repo.count_open_positions()
            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            risk = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()
            balance_cfg = await cfg_repo.get("account_balance") or await cfg_repo.get("initial_balance")
            vix = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
            last_analysis = (
                await session.execute(select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(1))
            ).scalar_one_or_none()
            ks_raw = await cfg_repo.get("kill_switch")
            sys_paused_raw = await cfg_repo.get("system_paused")
            cb_raw = await cfg_repo.get("circuit_breaker_paused")
            cb_paused_cfg = False
            if isinstance(cb_raw, str) and cb_raw.strip() and cb_raw.strip().lower() not in ("false", "0", "{}"):
                now_utc = datetime.now(timezone.utc)
                try:
                    parsed_cb = json.loads(cb_raw)
                except ValueError:
                    cb_paused_cfg = True
                else:
                    comps = parsed_cb.get("components") if isinstance(parsed_cb, dict) else None
                    if isinstance(comps, dict):
                        for entry in comps.values():
                            if not isinstance(entry, dict) or not entry.get("expires_at"):
                                cb_paused_cfg = True
                                break
                            exp_dt = _parse_iso_datetime(str(entry["expires_at"]))
                            if exp_dt is None or now_utc < exp_dt:
                                cb_paused_cfg = True
                                break
                    else:
                        cb_paused_cfg = True
            return {
                "pos_count": pos_count,
                "balance_cfg": balance_cfg,
                "risk": {
                    "starting_balance": getattr(risk, "starting_balance", None),
                    "daily_pnl": risk.daily_pnl,
                    "current_drawdown": risk.current_drawdown,
                    "trading_paused": bool(risk.trading_paused),
                    "reason": risk.reason,
                }
                if risk
                else None,
                "vix_close": round(vix.close, 2) if vix else None,
                "vix_date": vix.date.isoformat() if vix else None,
                "last_analysis_at": last_analysis.generated_at.isoformat() if last_analysis else None,
                "ks_cfg": str(ks_raw or "").strip().lower() == "true",
                "sys_paused_cfg": str(sys_paused_raw or "").strip().lower() == "true",
                "cb_paused_cfg": cb_paused_cfg,
            }

    async def list_recent_activity(
        self,
        *,
        limit: int = 50,
        category: Optional[str] = None,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            logs = await ActivityLogRepository(session).get_recent(limit=limit, offset=offset, category=category)
            return [
                {
                    "id": log.id,
                    "timestamp": log.timestamp.isoformat() if log.timestamp else None,
                    "category": log.category,
                    "description": log.description,
                    "related_id": log.related_id,
                    "actor": log.actor,
                }
                for log in logs
            ]

    async def list_edge_metrics_records(
        self,
        *,
        since: datetime,
        tx: object,
    ) -> list[dict[str, object]]:
        session: Any = tx
        records = (
            (
                await session.execute(
                    select(
                        PaperTradeRecord.exit_reason,
                        PaperTradeRecord.entry_price,
                        PaperTradeRecord.stop_loss,
                        PaperTradeRecord.exit_price,
                        PaperTradeRecord.direction,
                        PaperTradeRecord.holding_hours,
                    )
                    .where(PaperTradeRecord.closed_at >= since)
                    .where(PaperTradeRecord.status == "closed")
                    .where(PaperTradeRecord.exit_reason.in_(["sl_hit", "tp_hit"]))
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in records]

    async def fetch_analysis_quality_raw(
        self,
        *,
        since: datetime,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener=tx_opener) as session:
            recent_analyses = (
                (
                    await session.execute(
                        select(AssetAnalysis.confluence_score, AssetAnalysis.priced_in_score)
                        .where(AssetAnalysis.generated_at >= since)
                        .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                        .where(
                            or_(
                                AssetAnalysis.decision_source.is_(None),
                                AssetAnalysis.decision_source != "edge_registry",
                            )
                        )
                    )
                )
                .mappings()
                .all()
            )
            closed_exit_reasons = list(
                (
                    await session.execute(
                        select(PaperTradeRecord.exit_reason)
                        .where(PaperTradeRecord.closed_at >= since)
                        .where(PaperTradeRecord.status == "closed")
                    )
                )
                .scalars()
                .all()
            )
            return {
                "analyses": [dict(a) for a in recent_analyses],
                "closed_exit_reasons": closed_exit_reasons,
            }

    async def fetch_ssvp_health_configs(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> tuple[Optional[str], Optional[str]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            cfg_calib = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "cds_threshold_calibration"))
            ).scalar_one_or_none()
            cfg_infl = (
                (
                    await session.execute(
                        select(SystemConfig).where(
                            SystemConfig.key.in_(["score_inflation_correction_threshold", "score_inflation_report"])
                        )
                    )
                )
                .scalars()
                .first()
            )
            return (
                cfg_calib.value if cfg_calib and cfg_calib.value else None,
                cfg_infl.value if cfg_infl and cfg_infl.value else None,
            )

    async def list_memory_reflections(
        self,
        *,
        symbol: Optional[str] = None,
        limit: int = 50,
        profitable_only: Optional[bool] = None,
        whatif_only: Optional[bool] = None,
        search: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            stmt = select(
                DecisionReflection.id,
                DecisionReflection.symbol,
                DecisionReflection.decision,
                DecisionReflection.confidence,
                DecisionReflection.confluence_score,
                DecisionReflection.rationale_summary,
                DecisionReflection.outcome_pnl_usd,
                DecisionReflection.holding_hours,
                DecisionReflection.exit_reason,
                DecisionReflection.was_profitable,
                DecisionReflection.reflection_text,
                DecisionReflection.next_trade_adjustment,
                DecisionReflection.specific_lesson,
                DecisionReflection.lesson_tags,
                DecisionReflection.alpha_return,
                DecisionReflection.process_was_sound,
                DecisionReflection.outcome_process_classification,
                DecisionReflection.macro_thesis_correct,
                DecisionReflection.debate_verdict,
                DecisionReflection.debate_summary,
                DecisionReflection.is_paper_whatif,
                DecisionReflection.whatif_reason,
            ).order_by(desc(DecisionReflection.id))
            if symbol:
                stmt = stmt.where(DecisionReflection.symbol.ilike(f"%{symbol.strip()}%"))
            if profitable_only is True:
                stmt = stmt.where(DecisionReflection.was_profitable.is_(True))
            elif profitable_only is False:
                stmt = stmt.where(DecisionReflection.was_profitable.is_(False))
            if whatif_only is True:
                stmt = stmt.where(DecisionReflection.is_paper_whatif.is_(True))
            elif whatif_only is False:
                stmt = stmt.where(DecisionReflection.is_paper_whatif.is_(False))
            if search and search.strip():
                term = f"%{search.strip()}%"
                stmt = stmt.where(
                    or_(
                        DecisionReflection.reflection_text.ilike(term),
                        DecisionReflection.specific_lesson.ilike(term),
                        DecisionReflection.rationale_summary.ilike(term),
                        DecisionReflection.next_trade_adjustment.ilike(term),
                    )
                )
            reflections = (await session.execute(stmt.limit(limit))).mappings().all()
            return [dict(r) for r in reflections]

    async def list_memory_lessons(
        self,
        *,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            stmt = select(
                CandidateLesson.id,
                CandidateLesson.symbol,
                CandidateLesson.lesson_text,
                CandidateLesson.status,
                CandidateLesson.proposed_at,
                CandidateLesson.evaluated_trades_count,
                CandidateLesson.win_rate_delta,
                CandidateLesson.sharpe_delta,
                CandidateLesson.promoted_at,
                CandidateLesson.rejection_reason,
                CandidateLesson.condition_tags,
            ).order_by(desc(CandidateLesson.id))
            if symbol:
                stmt = stmt.where(CandidateLesson.symbol.ilike(f"%{symbol.strip()}%"))
            if status:
                stmt = stmt.where(CandidateLesson.status == status.strip().lower())
            lessons = (await session.execute(stmt.limit(limit))).mappings().all()
            return [
                {
                    "id": item["id"],
                    "symbol": item["symbol"],
                    "lesson_text": item["lesson_text"],
                    "status": item["status"],
                    "proposed_at": item["proposed_at"].isoformat() if item["proposed_at"] else None,
                    "evaluated_trades_count": item["evaluated_trades_count"],
                    "win_rate_delta": item["win_rate_delta"],
                    "sharpe_delta": item["sharpe_delta"],
                    "promoted_at": item["promoted_at"].isoformat() if item["promoted_at"] else None,
                    "rejection_reason": item["rejection_reason"],
                    "condition_tags": item["condition_tags"],
                }
                for item in lessons
            ]

    async def list_memory_playbooks(
        self,
        *,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            stmt = (
                select(
                    PlaybookRuleAttribution.id,
                    PlaybookRuleAttribution.rule_hash,
                    PlaybookRuleAttribution.symbol,
                    PlaybookRuleAttribution.rule_text,
                    PlaybookRuleAttribution.status,
                    PlaybookRuleAttribution.times_triggered,
                    PlaybookRuleAttribution.wins_count,
                    PlaybookRuleAttribution.losses_count,
                    PlaybookRuleAttribution.total_pnl,
                    PlaybookRuleAttribution.win_rate,
                    PlaybookRuleAttribution.last_triggered_at,
                    PlaybookRuleAttribution.promoted_at,
                    PlaybookRuleAttribution.deprecated_at,
                    PlaybookRuleAttribution.deprecation_reason,
                )
                .order_by(desc(PlaybookRuleAttribution.id))
                .limit(limit)
            )
            records = (await session.execute(stmt)).mappings().all()
            return [
                {
                    "id": p["id"],
                    "rule_hash": p["rule_hash"],
                    "symbol": p["symbol"],
                    "rule_text": p["rule_text"],
                    "status": p["status"],
                    "times_triggered": p["times_triggered"],
                    "wins_count": p["wins_count"],
                    "losses_count": p["losses_count"],
                    "total_pnl": p["total_pnl"],
                    "win_rate": p["win_rate"],
                    "last_triggered_at": p["last_triggered_at"].isoformat() if p["last_triggered_at"] else None,
                    "promoted_at": p["promoted_at"].isoformat() if p["promoted_at"] else None,
                    "deprecated_at": p["deprecated_at"].isoformat() if p["deprecated_at"] else None,
                    "deprecation_reason": p["deprecation_reason"],
                }
                for p in records
            ]

    async def search_memory_db_records(
        self,
        *,
        term: str,
        limit: int = 50,
        symbol: Optional[str] = None,
        include_reflections: bool = True,
        tx: object,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        session: Any = tx
        reflections_out: list[dict[str, object]] = []
        lessons_out: list[dict[str, object]] = []

        if include_reflections:
            r_stmt = (
                select(
                    DecisionReflection.id,
                    DecisionReflection.symbol,
                    DecisionReflection.decision,
                    DecisionReflection.outcome_pnl_usd,
                    DecisionReflection.reflection_text,
                    DecisionReflection.specific_lesson,
                    DecisionReflection.next_trade_adjustment,
                    DecisionReflection.was_profitable,
                )
                .where(
                    or_(
                        DecisionReflection.reflection_text.ilike(term),
                        DecisionReflection.specific_lesson.ilike(term),
                        DecisionReflection.rationale_summary.ilike(term),
                        DecisionReflection.next_trade_adjustment.ilike(term),
                    )
                )
                .order_by(desc(DecisionReflection.id))
                .limit(limit)
            )
            if symbol:
                r_stmt = r_stmt.where(DecisionReflection.symbol.ilike(f"%{symbol.strip()}%"))
            reflections_out = [dict(r) for r in (await session.execute(r_stmt)).mappings().all()]

        l_stmt = (
            select(
                CandidateLesson.id,
                CandidateLesson.symbol,
                CandidateLesson.lesson_text,
                CandidateLesson.status,
                CandidateLesson.win_rate_delta,
            )
            .where(
                or_(
                    CandidateLesson.lesson_text.ilike(term),
                    CandidateLesson.condition_tags.ilike(term),
                )
            )
            .order_by(desc(CandidateLesson.id))
            .limit(limit)
        )
        if symbol:
            l_stmt = l_stmt.where(CandidateLesson.symbol.ilike(f"%{symbol.strip()}%"))
        lessons_out = [dict(lesson) for lesson in (await session.execute(l_stmt)).mappings().all()]
        return reflections_out, lessons_out

    def get_context_tracker_summary(self) -> dict[str, object]:
        from monika.infrastructure.llm.context_tracker import get_context_tracker

        return dict(get_context_tracker().get_summary())

    async def list_playbook_tree_rows(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            rows = (
                (
                    await session.execute(
                        select(
                            PlaybookRuleAttribution.id,
                            PlaybookRuleAttribution.symbol,
                            PlaybookRuleAttribution.rule_hash,
                            PlaybookRuleAttribution.status,
                            PlaybookRuleAttribution.rule_text,
                            PlaybookRuleAttribution.times_triggered,
                            PlaybookRuleAttribution.wins_count,
                            PlaybookRuleAttribution.losses_count,
                            PlaybookRuleAttribution.win_rate,
                            PlaybookRuleAttribution.total_pnl,
                            PlaybookRuleAttribution.promoted_at,
                        ).order_by(PlaybookRuleAttribution.symbol, PlaybookRuleAttribution.promoted_at.desc())
                    )
                )
                .mappings()
                .all()
            )
            return [
                {
                    "id": r["id"],
                    "symbol": r["symbol"] or "GLOBAL",
                    "rule_hash": r["rule_hash"],
                    "status": r["status"],
                    "rule_text": r["rule_text"],
                    "times_triggered": r["times_triggered"],
                    "wins_count": r["wins_count"],
                    "losses_count": r["losses_count"],
                    "win_rate": r["win_rate"],
                    "total_pnl": r["total_pnl"],
                    "promoted_at": r["promoted_at"].isoformat() if r["promoted_at"] else None,
                }
                for r in rows
            ]

    async def list_prompt_cache_token_rows(
        self,
        *,
        limit: int = 200,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            rows = (
                (
                    await session.execute(
                        select(
                            TokenUsageLog.cycle_id,
                            TokenUsageLog.timestamp,
                            TokenUsageLog.cached_tokens,
                            TokenUsageLog.input_tokens,
                            TokenUsageLog.cache_creation_tokens,
                            TokenUsageLog.output_tokens,
                        )
                        .order_by(desc(TokenUsageLog.timestamp))
                        .limit(limit)
                    )
                )
                .mappings()
                .all()
            )
            return [
                {
                    "cycle_id": r["cycle_id"],
                    "timestamp_iso": r["timestamp"].isoformat() if r["timestamp"] else None,
                    "timestamp_bucket": r["timestamp"].strftime("%Y-%m-%d %H:%M") if r["timestamp"] else "default",
                    "cached_tokens": r["cached_tokens"] or 0,
                    "input_tokens": r["input_tokens"] or 0,
                    "cache_creation_tokens": r["cache_creation_tokens"] or 0,
                    "output_tokens": r["output_tokens"] or 0,
                }
                for r in rows
            ]

    async def list_closed_paper_trade_models(
        self,
        *,
        symbol: Optional[str] = None,
        limit: int = 200,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        pt_stmt = (
            select(PaperTradeRecord)
            .where(PaperTradeRecord.status == "closed")
            .order_by(PaperTradeRecord.closed_at.desc())
            .limit(limit)
        )
        if symbol:
            pt_stmt = pt_stmt.where(PaperTradeRecord.symbol == symbol.upper())
        return list((await session.execute(pt_stmt)).scalars().all())


__all__ = ["SqlAlchemyServiceDashboardQueryRepository"]
