"""Reflection, what-if, FTS, and pgvector query helpers for SqlAlchemyMemoryStoreRepository."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import DecisionReflection, PlaybookRuleAttribution


async def record_playbook_rule_outcome_db(
    repo: Any,
    *,
    rule_hash: str,
    symbol: str,
    rule_text: str,
    was_profitable: bool,
    pnl: float,
    now: datetime,
    min_eval_deprecate: int,
    deprecation_win_rate: float,
    golden_win_rate: float,
) -> Dict[str, Any]:
    from monika.infrastructure.database.safe_ops import safe_commit

    stmt = select(PlaybookRuleAttribution).where(
        PlaybookRuleAttribution.rule_hash == rule_hash,
        PlaybookRuleAttribution.symbol == symbol,
    )
    attr = (await repo._session.execute(stmt)).scalars().first()
    if not attr:
        attr = PlaybookRuleAttribution(
            rule_hash=rule_hash,
            symbol=symbol,
            rule_text=rule_text,
            status="active",
            times_triggered=0,
            wins_count=0,
            losses_count=0,
            total_pnl=0.0,
            win_rate=0.0,
            promoted_at=now,
        )
        repo._session.add(attr)

    attr.times_triggered += 1
    if was_profitable:
        attr.wins_count += 1
    else:
        attr.losses_count += 1
    attr.total_pnl += float(pnl)
    attr.win_rate = float(attr.wins_count) / float(attr.times_triggered)
    attr.last_triggered_at = now

    if attr.times_triggered >= min_eval_deprecate:
        if attr.win_rate < deprecation_win_rate and attr.status != "deprecated":
            attr.status = "deprecated"
            attr.deprecated_at = now
            attr.deprecation_reason = f"low_win_rate_{attr.win_rate:.2f}_after_{attr.times_triggered}_trades"
        elif attr.win_rate >= golden_win_rate and attr.status == "active":
            attr.status = "golden"

    await safe_commit(repo._session, label="record_playbook_rule_outcome")
    return {
        "rule_hash": attr.rule_hash,
        "symbol": attr.symbol,
        "status": attr.status,
        "times_triggered": attr.times_triggered,
        "wins_count": attr.wins_count,
        "losses_count": attr.losses_count,
        "total_pnl": attr.total_pnl,
        "win_rate": attr.win_rate,
        "deprecated_at": getattr(attr, "deprecated_at", None),
        "deprecation_reason": getattr(attr, "deprecation_reason", None),
    }


async def get_reflection_by_id(repo: Any, reflection_id: int) -> Optional[Dict[str, Any]]:
    r = await repo._session.get(DecisionReflection, reflection_id)
    if r is None:
        return None
    return {
        "id": r.id,
        "analysis_id": getattr(r, "analysis_id", None),
        "position_id": getattr(r, "position_id", None),
        "symbol": r.symbol,
        "decision": r.decision,
        "status": r.status,
        "confidence": getattr(r, "confidence", None),
        "confluence_score": getattr(r, "confluence_score", None),
        "rationale_summary": getattr(r, "rationale_summary", None),
        "outcome_pnl_usd": r.outcome_pnl_usd,
        "pnl_r": getattr(r, "pnl_r", None),
        "pnl_pct": getattr(r, "pnl_pct", None),
        "was_profitable": r.was_profitable,
        "holding_hours": getattr(r, "holding_hours", None),
        "exit_reason": getattr(r, "exit_reason", None),
        "benchmark_name": getattr(r, "benchmark_name", None),
        "alpha_return": getattr(r, "alpha_return", None),
        "process_was_sound": getattr(r, "process_was_sound", None),
        "outcome_process_classification": getattr(r, "outcome_process_classification", None),
        "reflection_text": getattr(r, "reflection_text", None),
        "lesson_tags": getattr(r, "lesson_tags", None),
        "next_trade_adjustment": getattr(r, "next_trade_adjustment", None),
        "specific_lesson": getattr(r, "specific_lesson", None),
        "alpha_lesson": getattr(r, "alpha_lesson", None),
        "is_paper_whatif": getattr(r, "is_paper_whatif", False),
        "whatif_hypothetical_pnl_pips": getattr(r, "whatif_hypothetical_pnl_pips", None),
        "whatif_sl_would_hit": getattr(r, "whatif_sl_would_hit", None),
        "whatif_tp_would_hit": getattr(r, "whatif_tp_would_hit", None),
        "whatif_direction_correct": getattr(r, "whatif_direction_correct", None),
        "created_at": getattr(r, "created_at", None),
        "resolved_at": getattr(r, "resolved_at", None),
    }


async def update_reflection(
    repo: Any, reflection_id: int, updates: Dict[str, Any], label: str = "update_reflection"
) -> None:
    from monika.infrastructure.database.safe_ops import safe_commit

    r = await repo._session.get(DecisionReflection, reflection_id)
    if r is None:
        return
    for k, v in updates.items():
        if hasattr(r, k):
            setattr(r, k, v)
    await safe_commit(repo._session, label=label)


async def get_pending_reflection_by_analysis(repo: Any, analysis_id: int) -> Optional[Dict[str, Any]]:
    stmt = select(DecisionReflection).where(
        DecisionReflection.analysis_id == analysis_id,
        DecisionReflection.status == "pending",
        DecisionReflection.is_paper_whatif == False,
    )
    r = (await repo._session.execute(stmt)).scalar_one_or_none()
    if r is None:
        return None
    return await repo.get_reflection_by_id(r.id)


async def get_pending_whatifs(repo: Any, cutoff: datetime) -> List[Dict[str, Any]]:
    from monika.infrastructure.database.models import AssetAnalysis

    stmt = (
        select(DecisionReflection, AssetAnalysis)
        .join(AssetAnalysis, DecisionReflection.analysis_id == AssetAnalysis.id)
        .where(
            DecisionReflection.status == "pending_whatif",
            AssetAnalysis.generated_at <= cutoff,
        )
    )
    rows = (await repo._session.execute(stmt)).all()
    out: List[Dict[str, Any]] = []
    for r, a in rows:
        out.append(
            {
                "reflection": {
                    "id": r.id,
                    "analysis_id": getattr(r, "analysis_id", None),
                    "symbol": r.symbol,
                    "decision": r.decision,
                    "whatif_entry_price": getattr(r, "whatif_entry_price", None),
                    "status": r.status,
                },
                "analysis": {
                    "id": a.id,
                    "generated_at": getattr(a, "generated_at", None),
                    "price_24h_after": getattr(a, "price_24h_after", None),
                    "stop_loss": getattr(a, "stop_loss", None),
                    "take_profit": getattr(a, "take_profit", None),
                },
            }
        )
    return out


async def get_resolved_reflections_with_regime(
    repo: Any, symbol: Optional[str] = None, limit: int = 50
) -> List[Dict[str, Any]]:
    from monika.infrastructure.database.models import AssetAnalysis

    stmt = (
        select(DecisionReflection, AssetAnalysis.market_regime_at_analysis)
        .outerjoin(AssetAnalysis, DecisionReflection.analysis_id == AssetAnalysis.id)
        .where(DecisionReflection.status == "resolved")
        .where(DecisionReflection.outcome_pnl_usd.is_not(None))
        .order_by(desc(DecisionReflection.resolved_at))
        .limit(limit)
    )
    if symbol:
        stmt = stmt.where(DecisionReflection.symbol == symbol)
    rows = (await repo._session.execute(stmt)).all()
    out: List[Dict[str, Any]] = []
    for r, regime_raw in rows:
        d = repo._reflection_full_dict(r)
        d["market_regime_at_analysis"] = regime_raw
        out.append(d)
    return out


def _reflection_full_dict(r: Any) -> Dict[str, Any]:
    return {
        "id": getattr(r, "id", None),
        "analysis_id": getattr(r, "analysis_id", None),
        "position_id": getattr(r, "position_id", None),
        "symbol": getattr(r, "symbol", None),
        "decision": getattr(r, "decision", None),
        "status": getattr(r, "status", None),
        "confidence": getattr(r, "confidence", None),
        "confluence_score": getattr(r, "confluence_score", None),
        "rationale_summary": getattr(r, "rationale_summary", None),
        "outcome_pnl_usd": getattr(r, "outcome_pnl_usd", None),
        "pnl_r": getattr(r, "pnl_r", None),
        "pnl_pct": getattr(r, "pnl_pct", None),
        "was_profitable": getattr(r, "was_profitable", None),
        "holding_hours": getattr(r, "holding_hours", None),
        "exit_reason": getattr(r, "exit_reason", None),
        "benchmark_name": getattr(r, "benchmark_name", None),
        "alpha_return": getattr(r, "alpha_return", None),
        "process_was_sound": getattr(r, "process_was_sound", None),
        "outcome_process_classification": getattr(r, "outcome_process_classification", None),
        "reflection_text": getattr(r, "reflection_text", None),
        "lesson_tags": getattr(r, "lesson_tags", None),
        "next_trade_adjustment": getattr(r, "next_trade_adjustment", None),
        "specific_lesson": getattr(r, "specific_lesson", None),
        "alpha_lesson": getattr(r, "alpha_lesson", None),
        "is_paper_whatif": getattr(r, "is_paper_whatif", False),
        "whatif_hypothetical_pnl_pips": getattr(r, "whatif_hypothetical_pnl_pips", None),
        "whatif_sl_would_hit": getattr(r, "whatif_sl_would_hit", None),
        "whatif_tp_would_hit": getattr(r, "whatif_tp_would_hit", None),
        "whatif_direction_correct": getattr(r, "whatif_direction_correct", None),
        "created_at": getattr(r, "created_at", None),
        "resolved_at": getattr(r, "resolved_at", None),
        "embedding": getattr(r, "embedding", None),
        "market_regime": getattr(r, "market_regime", None),
        "whatif_reason": getattr(r, "whatif_reason", None),
        "whatif_direction_correct": getattr(r, "whatif_direction_correct", None),
        "whatif_hypothetical_pnl_pips": getattr(r, "whatif_hypothetical_pnl_pips", None),
    }


def is_postgres_session(repo: Any) -> bool:
    try:
        bind = repo._session.get_bind() if hasattr(repo._session, "get_bind") else getattr(repo._session, "bind", None)
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
        return bool(dialect_name and "postgres" in dialect_name)
    except Exception:
        return False


async def detect_pgvector(repo: Any) -> bool:
    if not isinstance(repo._session, AsyncSession):
        return False
    try:
        if not repo.is_postgres_session():
            return False
        from sqlalchemy import text
        from monika.infrastructure.database.safe_ops import isolated_savepoint

        async with isolated_savepoint(repo._session):
            res = await repo._session.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
            return res.scalar() is not None
    except Exception:
        return False


async def query_symbol_precedents(
    repo: Any,
    clean_sym: str,
    limit: int,
    regime: Optional[str] = None,
    as_of: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    import re

    from sqlalchemy import or_

    base_stmt = (
        select(DecisionReflection)
        .where(DecisionReflection.symbol == clean_sym)
        .where(DecisionReflection.decision.in_(["buy", "sell", "BUY", "SELL"]))
    )
    if as_of is not None:
        base_stmt = base_stmt.where(DecisionReflection.created_at <= as_of)

    rows: List[Any] = []
    if regime and str(regime).strip():
        raw_reg = str(regime).strip()
        if repo.is_postgres_session():
            from sqlalchemy import func

            clean_terms = " & ".join(re.findall(r"\w+", raw_reg))
            ts_filter = (
                func.to_tsquery("english", clean_terms) if clean_terms else func.plainto_tsquery("english", raw_reg)
            )
            reg_stmt = (
                base_stmt.where(
                    or_(
                        DecisionReflection.search_vector.op("@@")(ts_filter),
                        DecisionReflection.reflection_text.ilike(f"%{raw_reg.lower()}%"),
                    )
                )
                .order_by(desc(DecisionReflection.created_at))
                .limit(limit)
            )
            try:
                from monika.infrastructure.database.safe_ops import isolated_savepoint

                async with isolated_savepoint(repo._session):
                    rows.extend((await repo._session.execute(reg_stmt)).scalars().all())
            except Exception as exc:
                import logging as _logging

                _logging.getLogger(__name__).debug("Optional reflection union query skipped: %s", exc)
        if not rows:
            tokens = [
                t.strip().lower() for t in raw_reg.replace("|", ",").replace(";", ",").split(",") if len(t.strip()) >= 3
            ]
            conditions = [
                DecisionReflection.reflection_text.ilike(f"%{raw_reg.lower()}%"),
                DecisionReflection.rationale_summary.ilike(f"%{raw_reg.lower()}%"),
            ]
            for tok in tokens:
                conditions.append(DecisionReflection.reflection_text.ilike(f"%{tok}%"))
                conditions.append(DecisionReflection.rationale_summary.ilike(f"%{tok}%"))
            reg_stmt = base_stmt.where(or_(*conditions)).order_by(desc(DecisionReflection.created_at)).limit(limit)
            rows.extend((await repo._session.execute(reg_stmt)).scalars().all())

    if len(rows) < limit:
        seen_ids = {r.id for r in rows}
        general_stmt = base_stmt.order_by(desc(DecisionReflection.created_at)).limit(limit * 2)
        for gr in (await repo._session.execute(general_stmt)).scalars().all():
            if gr.id not in seen_ids:
                rows.append(gr)
                seen_ids.add(gr.id)
                if len(rows) >= limit:
                    break
    return [repo._reflection_full_dict(r) for r in rows]


async def query_search_sparse_and_dense(
    repo: Any,
    query: str,
    limit: int,
    query_vector: Optional[List[float]] = None,
    as_of: Optional[datetime] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    import math
    import re

    from sqlalchemy import bindparam, or_, text

    if repo.is_postgres_session():
        from sqlalchemy import func

        clean_terms = " & ".join(re.findall(r"\w+", query))
        ts_filter = func.to_tsquery("english", clean_terms) if clean_terms else func.plainto_tsquery("english", query)
        stmt = select(DecisionReflection).where(
            or_(
                DecisionReflection.search_vector.op("@@")(ts_filter),
                DecisionReflection.symbol == query.strip().upper(),
            )
        )
    else:
        search_pattern = f"%{query}%"
        stmt = select(DecisionReflection).where(
            or_(
                DecisionReflection.symbol.ilike(search_pattern),
                DecisionReflection.rationale_summary.ilike(search_pattern),
                DecisionReflection.reflection_text.ilike(search_pattern),
                DecisionReflection.alpha_lesson.ilike(search_pattern),
            )
        )
    if as_of is not None:
        stmt = stmt.where(DecisionReflection.created_at <= as_of)
    stmt = stmt.order_by(desc(DecisionReflection.created_at)).limit(limit * 2)
    sparse_rows = (await repo._session.execute(stmt)).scalars().all()

    dense_rows: List[Any] = []
    if query_vector:
        if await repo.detect_pgvector():
            try:
                if not all(math.isfinite(float(x)) for x in query_vector):
                    raise ValueError("Non-finite query_vector element")
                vec_literal = "[" + ",".join(str(float(x)) for x in query_vector) + "]"
                pgv_stmt = select(DecisionReflection).where(DecisionReflection.embedding.isnot(None))
                if as_of is not None:
                    pgv_stmt = pgv_stmt.where(DecisionReflection.created_at <= as_of)
                pgv_stmt = pgv_stmt.order_by(
                    text("cast(embedding as text)::vector <=> cast(:vec as vector)").bindparams(
                        bindparam("vec", value=vec_literal)
                    )
                ).limit(limit * 2)
                from monika.infrastructure.database.safe_ops import isolated_savepoint

                async with isolated_savepoint(repo._session):
                    dense_rows = list((await repo._session.execute(pgv_stmt)).scalars().all())
            except Exception:
                dense_rows = []
        if not dense_rows:
            dense_stmt = select(DecisionReflection).where(DecisionReflection.embedding.isnot(None))
            if as_of is not None:
                dense_stmt = dense_stmt.where(DecisionReflection.created_at <= as_of)
            dense_stmt = dense_stmt.order_by(DecisionReflection.created_at.desc()).limit(1000)
            dense_rows = list((await repo._session.execute(dense_stmt)).scalars().all())

    return {
        "sparse": [repo._reflection_full_dict(r) for r in sparse_rows],
        "dense": [repo._reflection_full_dict(r) for r in dense_rows],
    }


async def query_symbol_precedents_candidates(
    repo: Any,
    clean_sym: str,
    query_vector: Optional[List[float]] = None,
    as_of: Optional[datetime] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    import math

    from sqlalchemy import bindparam, text

    stmt = (
        select(DecisionReflection)
        .where(DecisionReflection.symbol == clean_sym)
        .where(DecisionReflection.decision.in_(["buy", "sell", "BUY", "SELL"]))
    )
    if as_of is not None:
        stmt = stmt.where(DecisionReflection.created_at <= as_of)
    stmt = stmt.order_by(desc(DecisionReflection.created_at)).limit(30)
    candidates = list((await repo._session.execute(stmt)).scalars().all())

    pgv_rows: List[Any] = []
    if query_vector and await repo.detect_pgvector():
        try:
            if not all(math.isfinite(float(x)) for x in query_vector):
                raise ValueError("Non-finite query_vector element")
            vec_str = "[" + ",".join(str(float(x)) for x in query_vector) + "]"
            pgv_cand_stmt = (
                select(DecisionReflection)
                .where(DecisionReflection.symbol == clean_sym)
                .where(DecisionReflection.embedding.isnot(None))
                .order_by(
                    text("cast(embedding as text)::vector <=> cast(:vec as vector)").bindparams(
                        bindparam("vec", value=vec_str)
                    )
                )
                .limit(30)
            )
            from monika.infrastructure.database.safe_ops import isolated_savepoint

            async with isolated_savepoint(repo._session):
                pgv_rows = list((await repo._session.execute(pgv_cand_stmt)).scalars().all())
        except Exception:
            pgv_rows = []

    return {
        "candidates": [repo._reflection_full_dict(r) for r in candidates],
        "pgv_dense": [repo._reflection_full_dict(r) for r in pgv_rows],
    }


async def index_reflection_fts(repo: Any, reflection_id: int, custom_text: Optional[str] = None) -> bool:
    from monika.infrastructure.database.safe_ops import safe_commit

    try:
        r = await repo._session.get(DecisionReflection, reflection_id)
        if not r:
            return False
        parts = [
            r.symbol or "",
            r.decision or "",
            r.rationale_summary or "",
            r.exit_reason or "",
            r.reflection_text or "",
            r.alpha_lesson or "",
            r.specific_lesson or "",
            custom_text or "",
        ]
        combined_text = " ".join(filter(None, parts)).strip()
        if repo.is_postgres_session():
            from sqlalchemy import func

            r.search_vector = func.to_tsvector("english", combined_text)
        else:
            r.search_vector = combined_text
        await safe_commit(repo._session, label="index_reflection")
        return True
    except Exception:
        await repo._session.rollback()
        return False


async def update_reflection_outcome_db(repo: Any, reflection_id: int, outcome_data: Dict[str, Any]) -> bool:
    from datetime import timezone

    from monika.infrastructure.database.safe_ops import safe_commit

    try:
        r = await repo._session.get(DecisionReflection, reflection_id)
        if not r:
            return False
        if "outcome_pnl_usd" in outcome_data:
            r.outcome_pnl_usd = float(outcome_data["outcome_pnl_usd"])
        if "exit_reason" in outcome_data:
            r.exit_reason = str(outcome_data["exit_reason"])
        if "was_profitable" in outcome_data:
            r.was_profitable = bool(outcome_data["was_profitable"])
        if "reflection_text" in outcome_data:
            r.reflection_text = str(outcome_data["reflection_text"])
        if "alpha_lesson" in outcome_data:
            r.alpha_lesson = str(outcome_data["alpha_lesson"])
        if "status" in outcome_data:
            r.status = str(outcome_data["status"])
        r.resolved_at = outcome_data.get("resolved_at") or datetime.now(timezone.utc)
        await safe_commit(repo._session, label="update_reflection_outcome")
        return await repo.index_reflection_fts(reflection_id)
    except Exception:
        await repo._session.rollback()
        return False


async def get_activity_logs_by_category(repo: Any, category: str, limit: int = 3) -> List[Dict[str, Any]]:
    from monika.infrastructure.database.models import ActivityLog

    rows = (
        (
            await repo._session.execute(
                select(ActivityLog)
                .where(ActivityLog.category == category)
                .order_by(desc(ActivityLog.timestamp))
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": getattr(r, "id", None),
            "category": getattr(r, "category", ""),
            "description": getattr(r, "description", ""),
            "timestamp": getattr(r, "timestamp", None),
        }
        for r in rows
    ]


async def list_settled_council_precedents(
    repo: Any,
    asset_class: str,
    archetype: str,
    closed_before_utc: datetime,
    limit: int = 60,
) -> List[Dict[str, Any]]:
    """Return strictly causal settled Macro-Regime Council trades closed before ``closed_before_utc``."""
    from monika.core.risk.quant_scorecard import (
        MACRO_COUNCIL_SLOT,
        extract_macro_council_scorecard,
    )
    from monika.infrastructure.database.models import AssetAnalysis, PaperTradeRecord

    ac_target = str(asset_class or "").strip().lower()
    arch_target = str(archetype or "").strip().upper()
    max_rows = max(1, int(limit))
    stmt = (
        select(PaperTradeRecord, AssetAnalysis)
        .outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
        .where(PaperTradeRecord.status == "closed")
        .where(PaperTradeRecord.source_strategy_id == MACRO_COUNCIL_SLOT)
        .where(PaperTradeRecord.closed_at.is_not(None))
        .where(PaperTradeRecord.closed_at < closed_before_utc)
        .order_by(desc(PaperTradeRecord.closed_at))
        .limit(max_rows * 4)
    )
    rows = (await repo._session.execute(stmt)).all()
    precedents: List[Dict[str, Any]] = []
    for trade, analysis in rows:
        sc = extract_macro_council_scorecard(analysis) if analysis is not None else None
        if not isinstance(sc, dict):
            continue
        sc_ac = str(sc.get("asset_class") or "").strip().lower()
        sc_arch = str(sc.get("archetype_id") or "").strip().upper()
        if ac_target and sc_ac != ac_target:
            continue
        if arch_target and sc_arch != arch_target:
            continue
        pnl = getattr(trade, "pnl_pct", None)
        precedents.append(
            {
                "trade_id": trade.id,
                "symbol": trade.symbol,
                "direction": trade.direction,
                "asset_class": sc.get("asset_class"),
                "archetype_id": sc.get("archetype_id"),
                "judge_tier": sc.get("judge_tier"),
                "pnl_pct": float(pnl) if pnl is not None else 0.0,
                "exit_reason": getattr(trade, "exit_reason", None),
                "was_profitable": bool(
                    getattr(trade, "exit_reason", None) == "tp_hit" or (pnl is not None and float(pnl) > 0.0)
                ),
                "closed_at": getattr(trade, "closed_at", None),
            }
        )
        if len(precedents) >= max_rows:
            break
    return precedents
