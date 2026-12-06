# ==============================================================================
# File: infrastructure/database/repositories/agent_chat_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for AgentChatStorePort (PR R3.5 Slice D3).

Implements persistence operations for `monika.application.agent.chat` using
dynamic module lookups (`db_mod`, `models_mod`, `session_db_wal_mod`,
`session_lifecycle_mod`) so test patch seams remain intact.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any, AsyncContextManager, AsyncIterator, Mapping, Optional

from sqlalchemy import BigInteger, Integer, String, delete, select, type_coerce
from sqlalchemy import inspect as sqla_inspect

from monika.domain.ports.agent_chat_store_port import (
    AgentChatStorePort,
    ChatClosedPaperTradeResult,
    ChatConversationMessage,
    ChatDbMutationOutcome,
    ChatModifiedPaperTradeResult,
    ChatOpenPaperTradeSnapshot,
    ChatOpenPositionSnapshot,
    ChatRiskStateSnapshot,
    ChatUserPreferenceSnapshot,
    SessionMessageRecord,
    SessionSearchHit,
    SessionToolDigest,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database import models as models_mod
from monika.infrastructure.database import session_db_wal as session_db_wal_mod
from monika.infrastructure.database import session_lifecycle as session_lifecycle_mod
from monika.infrastructure.database.repositories import _agent_chat_session_repo as _session_repo

logger = logging.getLogger("TradingAgent.AgentChatRepository")


def _coerce_pk_if_integer(model_cls: Any, target_id: object) -> object:
    """Coerce string primary-key input to int when the ORM primary key column is integer-typed."""
    pk_cols = list(sqla_inspect(model_cls).primary_key)
    if pk_cols and isinstance(pk_cols[0].type, (Integer, BigInteger)):
        try:
            return int(str(target_id))
        except ValueError, TypeError:
            logger.debug("Could not coerce target_id=%r to integer primary key", target_id)
    return target_id


def _optional_float(value: object) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except ValueError, TypeError:
        return None


def _optional_int(value: object) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(str(value))
    except ValueError, TypeError:
        return None


def _build_open_paper_query(trade_id: Optional[int], symbol: Optional[str]) -> Any:
    paper_cls = models_mod.PaperTradeRecord
    q = select(paper_cls).where(paper_cls.status == "open")
    if trade_id is not None:
        q = q.where(paper_cls.id == trade_id)
    elif symbol:
        q = q.where(paper_cls.symbol == symbol.upper().replace("/", ""))
    return q


def _serialize_deleted_row(orm_cls: Any, row: Any) -> dict[str, Any]:
    pre_state: dict[str, Any] = {}
    for col in sqla_inspect(orm_cls).columns:
        val = getattr(row, col.name, None)
        pre_state[col.name] = val.isoformat() if isinstance(val, (datetime, date)) else val
    return pre_state


class SqlAlchemyAgentChatRepository(AgentChatStorePort):
    """Concrete SQLAlchemy store backing `monika.application.agent.chat`."""

    def open_tx(self) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            async with db_mod.get_session() as session:
                yield session

        return _scope()

    async def commit_tx(self, *, tx: object) -> None:
        session: Any = tx
        if session is not None:
            await session.commit()

    async def rollback_tx(self, *, tx: object) -> None:
        session: Any = tx
        if session is not None:
            await session.rollback()

    async def save_conversation_message(self, *, tx: object, user_id: str, role: str, message: str) -> None:
        session: Any = tx
        session.add(models_mod.TelegramConversation(telegram_user_id=user_id, role=role, message=message[:16000]))
        await session.commit()

    async def list_recent_conversation_messages(
        self, *, tx: object, user_id: str, limit: int
    ) -> list[ChatConversationMessage]:
        session: Any = tx
        conv_cls = models_mod.TelegramConversation
        stmt = (
            select(conv_cls)
            .filter(conv_cls.telegram_user_id == type_coerce(user_id, String))
            .order_by(conv_cls.timestamp.desc())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [
            ChatConversationMessage(
                role=str(getattr(r, "role", "")),
                message=str(getattr(r, "message", "") or ""),
                timestamp=getattr(r, "timestamp", None),
            )
            for r in rows
        ]

    async def purge_conversation_messages(self, *, tx: object, user_id: str) -> int:
        session: Any = tx
        conv_cls = models_mod.TelegramConversation
        stmt = delete(conv_cls).where(conv_cls.telegram_user_id.in_(_session_repo.legacy_telegram_keys(user_id)))
        res = await session.execute(stmt)
        deleted_count = int(getattr(res, "rowcount", 0) or 0)
        try:
            from monika.infrastructure.database.safe_ops import isolated_savepoint

            async with isolated_savepoint(session):
                ledger_deleted = await _session_repo.purge_session_ledger_rows(session, session_id=user_id)
                deleted_count += ledger_deleted
        except Exception as ledger_err:
            logger.debug("Session ledger purge skipped for %s: %s", user_id, ledger_err)
        await session.commit()
        return deleted_count

    async def mark_session_wal_closed(self, *, user_id: str, reason: str = "user_reset") -> None:
        if session_db_wal_mod.DEFAULT_SESSION_DB_PATH.exists():

            def _close_wal() -> None:
                wal_db = session_db_wal_mod.get_session_db_wal()
                lifecycle = session_lifecycle_mod.SessionLifecycleManager(wal_db)
                lifecycle.mark_session_closed(user_id, reason=reason)

            await asyncio.to_thread(_close_wal)

    async def upsert_pending_action(self, *, tx: object, action_id: str, payload_json: str, description: str) -> None:
        session: Any = tx
        await models_mod.SystemConfig.upsert(
            session, key=f"pending_action:{action_id}", value=payload_json, description=description
        )
        await session.commit()

    async def delete_pending_action(self, *, tx: object, action_id: str) -> int:
        session: Any = tx
        cfg_cls = models_mod.SystemConfig
        res = await session.execute(delete(cfg_cls).where(cfg_cls.key == f"pending_action:{action_id}"))
        await session.commit()
        return int(getattr(res, "rowcount", 0) or 0)

    async def get_pending_action_payload(self, *, tx: object, action_id: str) -> Optional[str]:
        session: Any = tx
        cfg_cls = models_mod.SystemConfig
        stmt = select(cfg_cls).where(cfg_cls.key == f"pending_action:{action_id}")
        cfg = (await session.execute(stmt)).scalar_one_or_none()
        return str(cfg.value) if cfg is not None and getattr(cfg, "value", None) else None

    async def list_pending_action_payloads(self, *, tx: object) -> list[tuple[str, str]]:
        """List all persisted `(action_id, payload_json)` rows stored in SystemConfig."""
        session: Any = tx
        cfg_cls = models_mod.SystemConfig
        stmt = select(cfg_cls).where(cfg_cls.key.like("pending_action:%"))
        rows = (await session.execute(stmt)).scalars().all()
        return [
            (str(row.key).removeprefix("pending_action:"), str(row.value))
            for row in rows
            if getattr(row, "value", None)
        ]

    async def log_activity(
        self, *, tx: object, category: str, description: str, actor: str, commit: bool = True
    ) -> None:
        session: Any = tx
        session.add(models_mod.ActivityLog(category=category, description=description, actor=actor))
        if commit:
            await session.commit()

    async def create_manual_order_analysis(
        self,
        *,
        tx: object,
        symbol: str,
        direction: str,
        generated_at: datetime,
        confidence: float,
        entry_zone_json: str,
        stop_loss: Optional[float],
        take_profit: Optional[float],
        rationale: str,
        reevaluation_trigger_json: str,
    ) -> object:
        session: Any = tx
        brief_cls = models_mod.FundamentalBrief
        brief = (
            await session.execute(select(brief_cls).order_by(brief_cls.generated_at.desc()).limit(1))
        ).scalar_one_or_none()
        analysis = models_mod.AssetAnalysis(
            symbol=symbol,
            generated_at=generated_at,
            brief_id=brief.id if brief else None,
            decision=direction,
            confidence=confidence,
            entry_zone=entry_zone_json,
            stop_loss=stop_loss,
            take_profit=take_profit,
            rationale=rationale,
            reevaluation_trigger=reevaluation_trigger_json,
        )
        session.add(analysis)
        await session.flush()
        return analysis

    async def close_open_paper_trade(
        self,
        *,
        tx: object,
        trade_id: Optional[int],
        symbol: Optional[str],
        closed_at: datetime,
        exit_reason: str = "manual_chat_close",
    ) -> Optional[ChatClosedPaperTradeResult]:
        session: Any = tx
        trade = (await session.execute(_build_open_paper_query(trade_id, symbol))).scalars().first()
        if not trade:
            return None

        ohlcv_cls = models_mod.PriceOHLCV
        last_bar = (
            await session.execute(
                select(ohlcv_cls).where(ohlcv_cls.symbol == trade.symbol).order_by(ohlcv_cls.timestamp.desc()).limit(1)
            )
        ).scalar_one_or_none()
        exit_p = float(last_bar.close) if last_bar is not None else float(trade.entry_price)

        pnl_pct = 0.0
        if trade.entry_price and exit_p:
            if trade.direction == "buy":
                pnl_pct = ((exit_p - trade.entry_price) / trade.entry_price) * 100.0
            else:
                pnl_pct = ((trade.entry_price - exit_p) / trade.entry_price) * 100.0

        trade.status = "closed"
        trade.exit_price = exit_p
        trade.exit_reason = exit_reason
        trade.closed_at = closed_at
        trade.pnl_pct = round(pnl_pct, 4)
        trade.holding_hours = round((closed_at - trade.opened_at).total_seconds() / 3600.0, 2)

        raw_lots = getattr(trade, "lots", 0.01)
        lots = float(raw_lots) if isinstance(raw_lots, (int, float)) else 0.01
        return ChatClosedPaperTradeResult(
            trade_id=int(trade.id),
            symbol=str(trade.symbol),
            direction=str(trade.direction),
            entry_price=float(trade.entry_price),
            exit_price=exit_p,
            pnl_pct=pnl_pct,
            lots=lots,
            record=trade,
        )

    async def modify_open_paper_trade_sl_tp(
        self,
        *,
        tx: object,
        trade_id: Optional[int],
        symbol: Optional[str],
        stop_loss: Optional[float],
        take_profit: Optional[float],
    ) -> Optional[ChatModifiedPaperTradeResult]:
        session: Any = tx
        trade = (await session.execute(_build_open_paper_query(trade_id, symbol))).scalars().first()
        if not trade:
            return None
        if stop_loss is not None:
            trade.stop_loss = float(stop_loss)
        if take_profit is not None:
            trade.take_profit = float(take_profit)
        await session.commit()
        return ChatModifiedPaperTradeResult(
            trade_id=int(trade.id),
            symbol=str(trade.symbol),
            stop_loss=float(trade.stop_loss),
            take_profit=float(trade.take_profit),
        )

    async def cancel_trade_trigger(self, *, tx: object, trigger_id: int) -> Optional[int]:
        session: Any = tx
        trig_cls = models_mod.TradeTrigger
        trigger = (await session.execute(select(trig_cls).where(trig_cls.id == trigger_id))).scalar_one_or_none()
        if not trigger:
            return None
        trigger.status = "cancelled"
        await session.commit()
        return int(trigger.id)

    async def upsert_system_config_value(self, *, tx: object, key: str, value: str) -> None:
        session: Any = tx
        cfg_cls = models_mod.SystemConfig
        cfg = (await session.execute(select(cfg_cls).where(cfg_cls.key == key))).scalar_one_or_none()
        if cfg is not None:
            cfg.value = value
        else:
            session.add(cfg_cls(key=key, value=value))
        await session.commit()

    async def upsert_user_preference(
        self, *, tx: object, user_id: str, category: str, key: str, value_json: str
    ) -> None:
        session: Any = tx
        pref_cls = models_mod.UserPreference
        stmt = select(pref_cls).where(pref_cls.user_id == user_id, pref_cls.category == category, pref_cls.key == key)
        pref = (await session.execute(stmt)).scalars().first()
        if pref is not None:
            pref.value_json = value_json
            pref.is_active = True
        else:
            session.add(pref_cls(user_id=user_id, category=category, key=key, value_json=value_json, is_active=True))
        await session.commit()

    async def delete_user_preference(self, *, tx: object, user_id: str, category: str, key: str) -> bool:
        session: Any = tx
        pref_cls = models_mod.UserPreference
        stmt = delete(pref_cls).where(pref_cls.user_id == user_id, pref_cls.category == category, pref_cls.key == key)
        res = await session.execute(stmt)
        removed = int(getattr(res, "rowcount", 0) or 0) > 0
        await session.commit()
        return removed

    async def get_position_entry_price_by_ticket(self, *, tx: object, broker_ticket: int) -> Optional[float]:
        session: Any = tx
        pos_cls = models_mod.Position
        pos = (await session.execute(select(pos_cls).where(pos_cls.mt5_ticket == broker_ticket))).scalar_one_or_none()
        if pos is None:
            return None
        return _optional_float(getattr(pos, "entry_price", None) or getattr(pos, "price_open", None))

    async def execute_admin_table_mutation(
        self,
        *,
        tx: object,
        table_name: str,
        operation: str,
        target_id: object,
        data: Mapping[str, object],
        admin_user_id: str,
        model_cls: object,
    ) -> ChatDbMutationOutcome:
        session: Any = tx
        orm_cls: Any = model_cls
        try:
            if operation == "update":
                if not target_id:
                    return ChatDbMutationOutcome(
                        ok=False, message="[GAGAL] Target ID wajib diisi untuk operasi UPDATE."
                    )
                resolved_id = _coerce_pk_if_integer(orm_cls, target_id)
                row = await session.get(orm_cls, resolved_id)
                if not row:
                    return ChatDbMutationOutcome(
                        ok=False, message=f"[GAGAL] Rekaman ID #{resolved_id} tidak ditemukan di tabel '{table_name}'."
                    )
                pre_state: dict[str, Any] = {}
                updated_fields: dict[str, Any] = {}
                for k, v in data.items():
                    if hasattr(orm_cls, k):
                        pre_state[k] = getattr(row, k, None)
                        setattr(row, k, v)
                        updated_fields[k] = v
                await session.commit()
                await self.log_activity(
                    tx=session,
                    category="database",
                    description=f"Telegram Admin {admin_user_id} UPDATED {table_name} #{resolved_id}: {pre_state} -> {updated_fields}",
                    actor="telegram_admin",
                )
                return ChatDbMutationOutcome(
                    ok=True,
                    message=(
                        f"[OK] Berhasil mengupdate tabel *{table_name}* (ID: #{resolved_id})!\n"
                        f"• Perubahan: `{json.dumps(updated_fields)}`"
                    ),
                )

            if operation == "insert":
                if not data:
                    return ChatDbMutationOutcome(
                        ok=False, message="[GAGAL] Data dictionary wajib diisi untuk operasi INSERT."
                    )
                valid_fields = {k: v for k, v in data.items() if hasattr(orm_cls, k)}
                new_row = orm_cls(**valid_fields)
                session.add(new_row)
                await session.commit()
                await session.refresh(new_row)
                new_id = getattr(new_row, "id", None) or getattr(new_row, "key", "OK")
                await self.log_activity(
                    tx=session,
                    category="database",
                    description=f"Telegram Admin {admin_user_id} INSERTED into {table_name} (ID: #{new_id}): {valid_fields}",
                    actor="telegram_admin",
                )
                return ChatDbMutationOutcome(
                    ok=True,
                    message=(
                        f"[OK] Berhasil menambahkan rekaman baru ke tabel *{table_name}* (ID: #{new_id})!\n"
                        f"• Data: `{json.dumps(valid_fields)}`"
                    ),
                )

            if operation == "delete":
                if not target_id:
                    return ChatDbMutationOutcome(
                        ok=False, message="[GAGAL] Target ID wajib diisi untuk operasi DELETE."
                    )
                resolved_id = _coerce_pk_if_integer(orm_cls, target_id)
                row = await session.get(orm_cls, resolved_id)
                if not row:
                    return ChatDbMutationOutcome(
                        ok=False, message=f"[GAGAL] Rekaman ID #{resolved_id} tidak ditemukan di tabel '{table_name}'."
                    )
                pre_state = _serialize_deleted_row(orm_cls, row)
                await session.delete(row)
                await session.commit()
                await self.log_activity(
                    tx=session,
                    category="database",
                    description=f"Telegram Admin {admin_user_id} DELETED from {table_name} #{resolved_id}: {pre_state}",
                    actor="telegram_admin",
                )
                return ChatDbMutationOutcome(
                    ok=True, message=f" Berhasil menghapus rekaman #{resolved_id} dari tabel *{table_name}*."
                )

            return ChatDbMutationOutcome(
                ok=False,
                message=f"[GAGAL] Operasi database '{operation}' tidak didukung. Pilihan: insert, update, delete.",
            )
        except Exception as e:
            await session.rollback()
            logger.error("[ChatAgent] Database mutation failed: %s", e, exc_info=True)
            return ChatDbMutationOutcome(ok=False, message=f"[GAGAL] Gagal memodifikasi database: {e}")

    async def list_open_positions(self, *, tx: object) -> list[ChatOpenPositionSnapshot]:
        session: Any = tx
        pos_cls = models_mod.Position
        rows = (
            (await session.execute(select(pos_cls).where(pos_cls.status == "open", pos_cls.is_paper.is_(False))))
            .scalars()
            .all()
        )
        return [
            ChatOpenPositionSnapshot(
                symbol=str(p.symbol),
                direction=str(p.direction),
                volume=float(p.volume),
                entry_price=float(p.entry_price),
                sl=_optional_float(p.sl),
                tp=_optional_float(p.tp),
                broker_ticket=_optional_int(p.mt5_ticket),
            )
            for p in rows
        ]

    async def list_open_paper_trades(self, *, tx: object) -> list[ChatOpenPaperTradeSnapshot]:
        session: Any = tx
        paper_cls = models_mod.PaperTradeRecord
        rows = (await session.execute(select(paper_cls).where(paper_cls.status == "open"))).scalars().all()
        return [
            ChatOpenPaperTradeSnapshot(
                trade_id=int(op.id),
                symbol=str(op.symbol),
                direction=str(op.direction),
                entry_price=float(op.entry_price),
                stop_loss=float(op.stop_loss),
                take_profit=float(op.take_profit),
            )
            for op in rows
        ]

    async def count_pending_triggers(self, *, tx: object) -> int:
        session: Any = tx
        trig_cls = models_mod.TradeTrigger
        rows = (await session.execute(select(trig_cls).where(trig_cls.status == "pending"))).scalars().all()
        return len(rows)

    async def get_latest_risk_state_since(self, *, tx: object, since: datetime) -> Optional[ChatRiskStateSnapshot]:
        session: Any = tx
        risk_cls = models_mod.RiskState
        stmt = select(risk_cls).where(risk_cls.date >= since).order_by(risk_cls.date.desc()).limit(1)
        risk = (await session.execute(stmt)).scalar_one_or_none()
        if risk is None:
            return None
        return ChatRiskStateSnapshot(
            trading_paused=bool(risk.trading_paused),
            daily_pnl=float(risk.daily_pnl),
            current_drawdown=float(risk.current_drawdown),
        )

    async def list_active_user_preferences(
        self,
        *,
        tx: object,
        user_id: Optional[str] = None,
        categories: Optional[tuple[str, ...]] = None,
    ) -> list[ChatUserPreferenceSnapshot]:
        session: Any = tx
        pref_cls = models_mod.UserPreference
        stmt = select(pref_cls).where(pref_cls.is_active.is_(True), pref_cls.category != "chart_workspace")
        if user_id:
            stmt = stmt.where(pref_cls.user_id.in_([str(user_id), "__agent__"]))
        if categories:
            stmt = stmt.where(pref_cls.category.in_(list(categories)))
        rows = (await session.execute(stmt)).scalars().all()
        return [
            ChatUserPreferenceSnapshot(
                category=str(getattr(pr, "category", "general")),
                key=str(getattr(pr, "key", getattr(pr, "preference_key", "preference"))),
                value_json=str(getattr(pr, "value_json", "")),
                user_id=str(getattr(pr, "user_id", "")),
            )
            for pr in rows
        ]

    async def ensure_agent_session(
        self,
        *,
        tx: object,
        session_id: str,
        user_id: str,
        platform: str = "telegram",
        title: Optional[str] = None,
    ) -> None:
        await _session_repo.ensure_agent_session_row(
            tx, session_id=session_id, user_id=user_id, platform=platform, title=title
        )

    async def append_session_message(
        self,
        *,
        tx: object,
        session_id: str,
        user_id: str,
        role: str,
        content: str,
        platform: str = "telegram",
        tool_name: Optional[str] = None,
        metadata_json: Optional[str] = None,
    ) -> int:
        try:
            return await _session_repo.append_session_message_row(
                tx,
                session_id=session_id,
                user_id=user_id,
                role=role,
                content=content,
                platform=platform,
                tool_name=tool_name,
                metadata_json=metadata_json,
            )
        except Exception:
            rollback_fn = getattr(tx, "rollback", None)
            if callable(rollback_fn):
                rb_res = rollback_fn()
                if inspect.isawaitable(rb_res):
                    await rb_res
            raise

    async def record_session_tool_digest(
        self,
        *,
        tx: object,
        session_id: str,
        turn_ordinal: int,
        tool_name: str,
        arguments_json: Optional[str],
        output_text: str,
        is_error: bool = False,
        has_side_effects: bool = False,
    ) -> None:
        await _session_repo.record_session_tool_digest_row(
            tx,
            session_id=session_id,
            turn_ordinal=turn_ordinal,
            tool_name=tool_name,
            arguments_json=arguments_json,
            output_text=output_text,
            is_error=is_error,
            has_side_effects=has_side_effects,
        )

    async def list_session_messages(
        self,
        *,
        tx: object,
        session_id: str,
        limit: int,
        include_tool_digests: bool = True,
    ) -> list[SessionMessageRecord]:
        from monika.infrastructure.database.safe_ops import isolated_savepoint

        async with isolated_savepoint(tx):
            return await _session_repo.list_session_message_rows(
                tx, session_id=session_id, limit=limit, include_tool_digests=include_tool_digests
            )

    async def list_session_tool_digests(
        self,
        *,
        tx: object,
        session_id: str,
        limit: int = 8,
    ) -> list[SessionToolDigest]:
        return await _session_repo.list_session_tool_digest_rows(tx, session_id=session_id, limit=limit)

    async def search_sessions(
        self,
        *,
        tx: object,
        user_id: Optional[str] = None,
        query: Optional[str] = None,
        session_id: Optional[str] = None,
        around_message_id: Optional[int] = None,
        after: Optional[datetime] = None,
        before: Optional[datetime] = None,
        limit: int = 10,
    ) -> list[SessionSearchHit]:
        return await _session_repo.search_sessions_portable(
            tx,
            user_id=user_id,
            query=query,
            session_id=session_id,
            around_message_id=around_message_id,
            after=after,
            before=before,
            limit=limit,
        )

    async def save_deep_research_intel(
        self, *, tx: object, user_id: str, title: str, summary: str, full_content: str, expires_at: datetime
    ) -> Optional[int]:
        session: Any = tx
        intel_record = models_mod.UserMarketIntel(
            telegram_user_id=user_id,
            intel_type="deep_research",
            title=title,
            summary=summary,
            full_content=full_content,
            affected_symbols="ALL",
            directive="scenario_watch",
            target_cycle="next_cycle_only",
            expires_at=expires_at,
        )
        session.add(intel_record)
        await session.commit()
        return _optional_int(getattr(intel_record, "id", None))


__all__ = ["SqlAlchemyAgentChatRepository"]
