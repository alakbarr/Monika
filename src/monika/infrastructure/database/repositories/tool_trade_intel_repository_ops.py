# ==============================================================================
# File: infrastructure/database/repositories/tool_trade_intel_repository_ops.py
# ==============================================================================

"""Write/transaction and DB admin mixin for `SqlAlchemyToolTradeIntelRepository` (PR R3.4 Slice C)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any, AsyncContextManager, AsyncIterator, Mapping, Optional, Sequence

from sqlalchemy import inspect, or_, select, text
from sqlalchemy.orm import Mapper

from monika.domain.entities.order_status import OrderStatus
from monika.infrastructure.database import backup as backup_mod
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database import safe_ops as safe_ops_mod
from monika.infrastructure.database.models import (
    ActivityLog,
    Base,
    MarketChronicle,
    Order,
    PaperTradeRecord,
    Position,
    TradeTrigger,
    UserJournalEntry,
    UserMarketIntel,
    UserPreference,
)

logger = logging.getLogger(__name__)


class _ToolTradeIntelOpsComponent:
    """Write operations, transaction lifecycle, and DB inspection backing `ToolTradeIntelStorePort`."""

    def open_tx(self) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            async with db_mod.get_session() as session:
                yield session

        return _scope()

    async def commit_tx(self, *, tx: object) -> None:
        session: Any = tx
        await session.commit()

    async def create_behavioral_quarantine_preference(
        self,
        *,
        tx: object,
        user_id: str,
        category: str,
        key: str,
        value_json: str,
        created_at: datetime,
    ) -> None:
        session: Any = tx
        pref = UserPreference(
            user_id=user_id,
            category=category,
            key=key,
            value_json=value_json,
            is_active=True,
            created_at=created_at,
        )
        session.add(pref)
        await safe_ops_mod.safe_commit(session)

    async def log_activity(
        self,
        *,
        tx: object,
        category: str,
        description: str,
        actor: str,
        timestamp: datetime,
        commit: bool = True,
    ) -> None:
        session: Any = tx
        session.add(
            ActivityLog(
                category=category,
                description=description,
                actor=actor,
                timestamp=timestamp,
            )
        )
        if commit:
            await session.commit()

    async def create_market_intelligence(
        self,
        *,
        tx: object,
        telegram_user_id: str,
        intel_type: str,
        title: str,
        summary: str,
        full_content: Optional[str],
        affected_symbols: str,
        directive: str,
        target_cycle: str,
        created_at: datetime,
        expires_at: datetime,
        metadata_json: Optional[str],
        chronicle_entry: Optional[Mapping[str, object]],
        activity_description: str,
    ) -> object:
        session: Any = tx
        record = UserMarketIntel(
            telegram_user_id=telegram_user_id,
            intel_type=intel_type,
            title=title,
            summary=summary,
            full_content=full_content,
            affected_symbols=affected_symbols,
            directive=directive,
            target_cycle=target_cycle,
            is_active=True,
            created_at=created_at,
            expires_at=expires_at,
            metadata_json=metadata_json,
        )
        session.add(record)
        await session.flush()

        if chronicle_entry is not None:
            chronicle = MarketChronicle(
                event_date=chronicle_entry.get("event_date"),
                category=str(chronicle_entry.get("category") or "data_shock"),
                headline=str(chronicle_entry.get("headline") or ""),
                narrative=str(chronicle_entry.get("narrative") or ""),
                currencies_affected=str(chronicle_entry.get("currencies_affected") or ""),
                severity=str(chronicle_entry.get("severity") or "medium"),
                is_ongoing=bool(chronicle_entry.get("is_ongoing", True)),
                created_at=chronicle_entry.get("created_at"),
            )
            session.add(chronicle)

        session.add(
            ActivityLog(
                category="trading",
                description=activity_description,
                actor="tool_executor",
                timestamp=created_at,
            )
        )
        await session.commit()
        return record

    async def archive_market_intelligence(
        self,
        *,
        tx: object,
        intel_id: int,
        archived_at: datetime,
        activity_description: str,
    ) -> Optional[object]:
        session: Any = tx
        stmt = select(UserMarketIntel).where(UserMarketIntel.id == intel_id)
        record = (await session.execute(stmt)).scalar_one_or_none()
        if not record:
            return None
        record.is_active = False
        record.consumed_at = archived_at
        session.add(
            ActivityLog(
                category="trading",
                description=activity_description,
                actor="tool_executor",
                timestamp=archived_at,
            )
        )
        await session.commit()
        return record

    async def create_price_alert_trigger(
        self,
        *,
        tx: object,
        condition_json: str,
        created_at: datetime,
        trigger_type: str = "price_level",
        asset_analysis_id: Optional[int] = None,
    ) -> object:
        session: Any = tx
        trigger = TradeTrigger(
            asset_analysis_id=asset_analysis_id,
            trigger_type=str(trigger_type or "price_level"),
            condition_json=condition_json,
            status="pending",
            created_at=created_at,
        )
        session.add(trigger)
        await session.commit()
        return trigger

    async def cancel_stale_paper_orders(
        self,
        *,
        tx: object,
        cutoff: datetime,
    ) -> list[object]:
        session: Any = tx
        stmt = select(Order).where(
            Order.status.in_([OrderStatus.PENDING_SUBMIT, OrderStatus.SUBMITTED]),
            Order.created_at <= cutoff,
            or_(Order.is_paper.is_(True), Order.is_paper.is_(None)),
        )
        pending_orders = (await session.execute(stmt)).scalars().all()
        canceled_ids: list[object] = []
        for order in pending_orders:
            order.status = OrderStatus.CANCELLED
            canceled_ids.append(order.id)
        await session.commit()
        return canceled_ids

    async def close_open_positions_batch(
        self,
        *,
        tx: object,
        filter_type: str,
        closed_at: datetime,
        is_paper: Optional[bool] = None,
        exit_reason: str = "batch_close",
    ) -> int:
        session: Any = tx
        stmt = select(Position).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        positions = (await session.execute(stmt)).scalars().all()
        closed_count = 0
        closed_analysis_ids: list[int] = []
        for pos in positions:
            pnl = pos.pnl or 0.0
            should_close = False
            if filter_type == "profit" and pnl > 0:
                should_close = True
            elif filter_type == "loss" and pnl < 0:
                should_close = True
            elif filter_type in ("all", "any"):
                should_close = True
            if should_close:
                pos.status = "closed"
                pos.closed_at = closed_at
                if hasattr(pos, "exit_reason"):
                    pos.exit_reason = exit_reason[:50]
                if hasattr(pos, "accounting_status"):
                    pos.accounting_status = "ok" if pos.pnl is not None else "unreconciled_missing_deal"
                if getattr(pos, "analysis_id", None) is not None:
                    closed_analysis_ids.append(int(pos.analysis_id))
                closed_count += 1
        if closed_analysis_ids:
            pt_rows = (
                (
                    await session.execute(
                        select(PaperTradeRecord).where(
                            PaperTradeRecord.analysis_id.in_(closed_analysis_ids),
                            PaperTradeRecord.status == "open",
                        )
                    )
                )
                .scalars()
                .all()
            )
            for pt in pt_rows:
                pt.status = "closed"
                pt.closed_at = closed_at
                pt.exit_reason = exit_reason[:100]
                if pt.pnl_pct is None:
                    pt.accounting_status = "unreconciled_batch_close"
        await session.commit()
        return closed_count

    async def create_journal_entry(
        self,
        *,
        tx: object,
        user_id: str,
        content: str,
        symbol: Optional[str],
        sentiment_tag: str,
        broker_ticket_ref: Optional[int],
    ) -> object:
        session: Any = tx
        entry = UserJournalEntry(
            user_id=user_id,
            content=content,
            symbol=symbol,
            sentiment_tag=sentiment_tag,
            ticket_ref=broker_ticket_ref,
        )
        session.add(entry)
        await session.commit()
        return entry

    def get_table_model_map(self) -> dict[str, type]:
        table_map: dict[str, type] = {}
        for mapper in Base.registry.mappers:
            cls = mapper.class_
            table_map[str(cls.__tablename__)] = cls
        return table_map

    def serialize_table_row(
        self,
        *,
        row: object,
        columns: Optional[Sequence[str]] = None,
    ) -> dict[str, object]:
        result: dict[str, object] = {}
        mapper = inspect(row.__class__, raiseerr=False)
        if not isinstance(mapper, Mapper):
            return result
        for col in mapper.columns:
            col_name = col.name
            if columns and col_name not in columns:
                continue
            val = getattr(row, col_name, None)
            if isinstance(val, (datetime, date)):
                val = val.isoformat()
            lower_col = col_name.lower()
            if any(secret_kw in lower_col for secret_kw in ("password", "secret", "private_key")):
                val = "********"
            result[col_name] = val
        return result

    def inspect_database_schema(
        self,
        *,
        table_filter: Optional[str] = None,
    ) -> dict[str, object]:
        table_map = self.get_table_model_map()
        if table_filter:
            if table_filter not in table_map:
                return {
                    "status": "error",
                    "error": f"Tabel '{table_filter}' tidak ditemukan dalam database schema.",
                    "available_tables": sorted(list(table_map.keys())),
                }
            model_cls = table_map[table_filter]
            mapper = inspect(model_cls)
            cols_info: list[dict[str, object]] = []
            for col in mapper.columns:
                cols_info.append(
                    {
                        "name": col.name,
                        "type": str(col.type),
                        "primary_key": col.primary_key,
                        "nullable": col.nullable,
                        "default": str(col.default.arg) if col.default is not None else None,
                    }
                )
            return {
                "status": "success",
                "table": table_filter,
                "column_count": len(cols_info),
                "columns": cols_info,
            }

        summary: list[dict[str, object]] = []
        for tablename in sorted(table_map.keys()):
            model_cls = table_map[tablename]
            mapper = inspect(model_cls)
            pks = [c.name for c in mapper.primary_key]
            col_names = [c.name for c in mapper.columns]
            summary.append(
                {
                    "table": tablename,
                    "primary_key": pks,
                    "column_count": len(col_names),
                    "columns_preview": col_names[:6] + (["..."] if len(col_names) > 6 else []),
                }
            )
        return {
            "status": "success",
            "total_tables": len(summary),
            "tables": summary,
        }

    async def _try_recover_aborted_tx(self, session: Any, attempt: int, err: Exception) -> bool:
        """Roll back once on an aborted PostgreSQL transaction so caller can retry cleanly."""
        if attempt != 0 or not safe_ops_mod.is_aborted_tx_error(err):
            return False
        try:
            await session.rollback()
        except Exception as rb_err:
            logger.debug("Ignoring rollback error after aborted TX retry failure: %s", rb_err)
            return False
        return True

    async def read_table_records(
        self,
        *,
        tx: object,
        table_name: str,
        filters: Optional[Mapping[str, object]] = None,
        order_by: Optional[str] = None,
        limit: int = 10,
        offset: int = 0,
        columns: Optional[Sequence[str]] = None,
    ) -> dict[str, object]:
        session: Any = tx
        table_map = self.get_table_model_map()
        if not table_name or table_name not in table_map:
            return {
                "status": "error",
                "error": f"Tabel '{table_name}' tidak valid. Gunakan 'inspect_database_schema' untuk melihat tabel yang tersedia.",
                "available_tables": sorted(list(table_map.keys())),
            }

        model_cls: Any = table_map[table_name]
        mapper = inspect(model_cls)
        mapped_cols = set(mapper.column_attrs.keys())
        query = select(model_cls)

        if isinstance(filters, Mapping):
            for col_name, raw_val in filters.items():
                val: Any = raw_val
                if col_name == "pnl_usd" and col_name not in mapped_cols:
                    if "pnl_pct" in mapped_cols:
                        col_name = "pnl_pct"
                        if isinstance(val, dict) and "gt" in val and float(val["gt"]) > 0:
                            val = {"gt": 0.0}
                    elif "outcome_pnl_usd" in mapped_cols:
                        col_name = "outcome_pnl_usd"
                elif col_name == "profit" and "pnl_pct" in mapped_cols:
                    col_name = "pnl_pct"

                if col_name in mapped_cols:
                    col_attr = getattr(model_cls, col_name)
                    if val is None:
                        query = query.where(col_attr.is_(None))
                    elif isinstance(val, dict):
                        if "is_null" in val:
                            query = query.where(col_attr.is_(None) if val["is_null"] else col_attr.isnot(None))
                        if "search_text" in val or "ilike" in val:
                            txt = str(val.get("search_text") or val.get("ilike"))
                            query = query.where(col_attr.ilike(f"%{txt}%"))
                        if "like" in val:
                            query = query.where(col_attr.like(str(val["like"])))
                        if "gt" in val:
                            query = query.where(col_attr > val["gt"])
                        if "gte" in val:
                            query = query.where(col_attr >= val["gte"])
                        if "lt" in val:
                            query = query.where(col_attr < val["lt"])
                        if "lte" in val:
                            query = query.where(col_attr <= val["lte"])
                        if "neq" in val:
                            query = query.where(col_attr != val["neq"])
                        if "in" in val and isinstance(val["in"], (list, tuple)):
                            query = query.where(col_attr.in_(val["in"]))
                    elif isinstance(val, (list, tuple)):
                        query = query.where(col_attr.in_(val))
                    else:
                        query = query.where(col_attr == val)

        if order_by and isinstance(order_by, str):
            parts = order_by.strip().split()
            sort_col = parts[0]
            direction = parts[1].lower() if len(parts) > 1 else "asc"
            if sort_col in mapped_cols:
                col_attr = getattr(model_cls, sort_col)
                query = query.order_by(col_attr.desc() if direction == "desc" else col_attr.asc())
        else:
            pk_col = mapper.primary_key[0]
            query = query.order_by(pk_col.desc())

        query = query.limit(limit).offset(offset)
        attempt = 0
        while True:
            try:
                async with safe_ops_mod.isolated_savepoint(session):
                    rows = (await session.execute(query)).scalars().all()
                serialized = [self.serialize_table_row(row=r, columns=columns) for r in rows]
                return {
                    "status": "success",
                    "table": table_name,
                    "count": len(serialized),
                    "limit": limit,
                    "offset": offset,
                    "records": serialized,
                }
            except Exception as err:
                if await self._try_recover_aborted_tx(session, attempt, err):
                    attempt += 1
                    continue
                return {
                    "status": "error",
                    "error": f"Gagal membaca data dari tabel '{table_name}': {str(err)}",
                }

    async def execute_readonly_sql(
        self,
        *,
        tx: object,
        sql: str,
    ) -> dict[str, object]:
        session: Any = tx
        attempt = 0
        while True:
            try:
                async with safe_ops_mod.isolated_savepoint(session):
                    res = await session.execute(text(sql))
                    columns = list(res.keys())
                    raw_rows = res.fetchall()

                rows: list[dict[str, object]] = []
                for row in raw_rows:
                    row_dict: dict[str, object] = {}
                    for col_idx, col_name in enumerate(columns):
                        val = row[col_idx]
                        if isinstance(val, (datetime, date)):
                            val = val.isoformat()
                        elif hasattr(val, "__str__") and not isinstance(val, (int, float, bool, type(None))):
                            val = str(val)
                        lower_col = col_name.lower()
                        if any(secret_kw in lower_col for secret_kw in ("password", "secret", "private_key", "token")):
                            val = "********"
                        row_dict[col_name] = val
                    rows.append(row_dict)

                return {
                    "status": "success",
                    "sql_executed": sql,
                    "row_count": len(rows),
                    "columns": columns,
                    "rows": rows,
                }
            except Exception as err:
                if await self._try_recover_aborted_tx(session, attempt, err):
                    attempt += 1
                    continue
                return {
                    "status": "error",
                    "error": f"SQL execution error: {str(err)}",
                    "sql": sql,
                }

    async def create_database_backup(
        self,
        *,
        settings: Mapping[str, object],
        force: bool = True,
    ) -> dict[str, object]:
        cfg: dict[str, Any] = settings if isinstance(settings, dict) else dict(settings)
        res = await backup_mod.create_backup(settings=cfg, force=force)
        return dict(res)


_ToolTradeIntelOpsMixin = _ToolTradeIntelOpsComponent
