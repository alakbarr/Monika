# ==============================================================================
# File: infrastructure/database/repositories/service_operator_store_repository.py
# ==============================================================================

"""SQLAlchemy & infrastructure implementation of `ServiceOperatorStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import logging
import os
from typing import Any, AsyncContextManager, AsyncGenerator, AsyncIterator, Mapping, Optional

from sqlalchemy import delete, desc, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database import models as models_mod
from monika.infrastructure.database.models import (
    ActivityLog,
    PaperTradeRecord,
    TelegramConversation,
    TelegramTopicBinding,
    TradeTrigger,
    UserMarketIntel,
)
from monika.infrastructure.database.repositories import ActivityLogRepository, SystemConfigRepository
from monika.infrastructure.database.webhook_nonce_store import SqliteWebhookNonceStore

logger = logging.getLogger("Monika.Infrastructure.ServiceOperatorStoreRepository")


@asynccontextmanager
async def _open_tx(
    *,
    tx: Optional[object] = None,
    tx_opener: Optional[object] = None,
) -> AsyncIterator[Any]:
    if tx is not None:
        yield tx
        return
    if callable(tx_opener):
        opener: Any = tx_opener
        async with opener() as session:
            yield session
        return
    async with db_mod.AsyncSessionLocal() as session:
        yield session


class SqlAlchemyServiceOperatorStoreRepository:
    """Infrastructure adapter backing `ServiceOperatorStorePort`."""

    def open_tx(self, *, tx_opener: Optional[object] = None) -> AsyncContextManager[object]:
        if callable(tx_opener):
            opener: Any = tx_opener
            return opener()
        return db_mod.get_session()

    def open_write_tx(self) -> AsyncContextManager[object]:
        return db_mod.get_write_session()

    def get_tx_factory(self) -> object:
        return db_mod.AsyncSessionLocal

    async def stream_db_dependency(self) -> AsyncGenerator[object, None]:
        async for session in db_mod.get_db():
            yield session

    async def init_storage(self) -> None:
        await db_mod.init_db()

    async def close_storage(self) -> None:
        await db_mod.close_db()

    def get_storage_models(self) -> object:
        return models_mod

    def get_storage_backend(self) -> object:
        return db_mod

    def get_pty_manager(self) -> object:
        from monika.infrastructure.sandboxes.pty_bridge import get_pty_bridge_manager

        return get_pty_bridge_manager()

    def run_storage_repair_ledger(self) -> None:
        from monika.infrastructure.database.repair_ledger import RepairLedger
        from monika.infrastructure.database.session_db_wal import SessionDbWal

        wal = SessionDbWal()
        try:
            RepairLedger(wal).run_all_repairs()
        finally:
            wal.close()

    async def test_database_connectivity(self, db_url: str) -> Optional[str]:
        engine = create_async_engine(db_url, echo=False)
        try:
            async with asyncio.timeout(5.0):
                async with engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
            return None
        except Exception as err:
            return str(err)
        finally:
            await engine.dispose()

    def probe_broker_terminal_connection(
        self, account: str, password: str, server: str, path: str
    ) -> dict[str, object]:
        try:
            from monika.infrastructure.brokers.mt5_compat import ensure_mt5_module

            mt5: Any = ensure_mt5_module()
        except Exception as err:
            return {"ok": False, "stage": "import", "error": str(err)}

        init_kwargs: dict[str, Any] = {}
        if path and os.path.exists(path):
            init_kwargs["path"] = path

        if not mt5.initialize(**init_kwargs):
            return {"ok": False, "stage": "initialize", "error": str(mt5.last_error())}

        try:
            if account and password and server:
                try:
                    acc_num = int(account)
                except ValueError:
                    acc_num = 0
                if acc_num > 0:
                    authorized = mt5.login(login=acc_num, password=password, server=server)
                    if not authorized:
                        return {"ok": False, "stage": "login", "error": str(mt5.last_error())}

            acc_info = mt5.account_info()
            term_info = mt5.terminal_info()
            if acc_info is None:
                return {"ok": False, "stage": "account_info", "error": "terminal not logged in"}

            probe_sym = "EURUSD" if mt5.symbol_info("EURUSD") else ("XAUUSD" if mt5.symbol_info("XAUUSD") else None)
            spread_pts = None
            digits = None
            if probe_sym:
                s_info = mt5.symbol_info(probe_sym)
                if s_info:
                    spread_pts = getattr(s_info, "spread", None)
                    digits = getattr(s_info, "digits", None)

            return {
                "ok": True,
                "login": getattr(acc_info, "login", None),
                "server": getattr(acc_info, "server", None),
                "company": getattr(acc_info, "company", ""),
                "balance": getattr(acc_info, "balance", 0.0),
                "currency": getattr(acc_info, "currency", "USD"),
                "leverage": getattr(acc_info, "leverage", 100),
                "trade_allowed": bool(getattr(term_info, "trade_allowed", False)) if term_info else False,
                "probe_symbol": probe_sym,
                "probe_spread": spread_pts,
                "probe_digits": digits,
            }
        finally:
            mt5.shutdown()

    def detect_subscription_provider_flags(self, env: Optional[dict[str, str]] = None) -> dict[str, bool]:
        from monika.infrastructure.auth import detect_subscription_provider_flags

        return dict(detect_subscription_provider_flags(env))

    def configure_llm_rate_limiters(self, settings: Mapping[str, object]) -> None:
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import configure_from_settings

        configure_from_settings(dict(settings))

    async def ensure_runtime_sidecars(self, settings: Mapping[str, object]) -> None:
        settings_dict = dict(settings)
        try:
            from monika.infrastructure.auth.antigravity_bridge import (
                ensure_antigravity_bridge_running,
                is_antigravity_needed_in_settings,
            )

            if is_antigravity_needed_in_settings(settings_dict):
                logger.info("[Antigravity] Ensuring local Antigravity ACP Bridge is running...")
                await asyncio.to_thread(ensure_antigravity_bridge_running)
        except Exception as exc:
            logger.warning("[Antigravity] Notice while checking Antigravity Bridge: %s", exc)

        try:
            from monika.core.config.settings import get_timesfm_config
            from monika.infrastructure.ml.timesfm_engine import ensure_timesfm_sidecar_running

            tfm_cfg = get_timesfm_config(settings_dict)
            if tfm_cfg.get("enabled", True) and tfm_cfg.get("mode", "sidecar") == "sidecar":
                logger.info("[TimesFM] Ensuring TimesFM 3.0 Sidecar is running...")
                await asyncio.to_thread(
                    ensure_timesfm_sidecar_running,
                    sidecar_url=str(tfm_cfg.get("sidecar_url", "http://127.0.0.1:8002")),
                    device=str(tfm_cfg.get("device", "cpu")),
                    model_id=str(tfm_cfg.get("model_id", "google/timesfm-3.0-pytorch")),
                )
        except Exception as exc:
            logger.warning("[TimesFM] Notice while checking TimesFM Sidecar: %s", exc)

    async def run_mcp_stdio(self, settings: Mapping[str, object]) -> None:
        from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher

        dispatcher = MonikaMcpDispatcher(settings=dict(settings))
        await dispatcher.run_stdio()

    def get_mcp_dispatcher_factory(self) -> object:
        from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher

        return MonikaMcpDispatcher

    async def persist_kill_switch_activation(
        self,
        *,
        actor: str,
        reason: str,
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx_opener=tx_opener) as session:
            is_sqlite = False
            bind_fn = getattr(session, "get_bind", None)
            if callable(bind_fn):
                try:
                    bind = bind_fn()
                    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
                    is_sqlite = isinstance(dialect_name, str) and dialect_name == "sqlite"
                except AttributeError, RuntimeError, TypeError:
                    is_sqlite = False
            conn = None
            if is_sqlite:
                conn = await session.connection()
                await conn.exec_driver_sql("PRAGMA busy_timeout = 1")
                try:
                    await conn.exec_driver_sql("ROLLBACK")
                except Exception:
                    logger.debug("No active SQLite transaction to rollback before BEGIN IMMEDIATE")
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                cfg_repo = SystemConfigRepository(session)
                act_repo = ActivityLogRepository(session)
                await cfg_repo.set_kill_switch(True)
                await act_repo.log_activity(
                    category="system",
                    description=f"Emergency kill switch activated ({actor}): {reason}",
                    actor=actor,
                )
                await session.commit()
            except Exception:
                if hasattr(session, "rollback"):
                    try:
                        await session.rollback()
                    except Exception as rb_err:
                        logger.debug("Rollback after kill-switch persist error: %s", rb_err)
                raise
            finally:
                if is_sqlite and conn is not None:
                    try:
                        await conn.exec_driver_sql("PRAGMA busy_timeout = 60000")
                    except Exception as pragma_err:
                        logger.debug("Failed to restore SQLite busy_timeout after kill switch: %s", pragma_err)

    async def get_system_config_value(
        self,
        key: str,
        *,
        tx: object,
    ) -> Optional[str]:
        session: Any = tx
        cfg_repo = SystemConfigRepository(session)
        return await cfg_repo.get(key)

    async def set_system_config_value(
        self,
        key: str,
        value: str,
        *,
        description: str,
        tx: object,
    ) -> None:
        session: Any = tx
        cfg_repo = SystemConfigRepository(session)
        await cfg_repo.set(key, value, description=description)

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
        commit: bool = True,
    ) -> None:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as session:
            act_repo = ActivityLogRepository(session)
            await act_repo.log_activity(category=category, description=description, actor=actor)
            if commit:
                await session.commit()

    def invalidate_cost_tracker_cache(self) -> None:
        from monika.infrastructure.database.cost_tracker import CostTracker

        CostTracker.invalidate_cache()

    async def list_closed_paper_trade_pnl(
        self,
        *,
        tx: object,
    ) -> list[tuple[Optional[float], Optional[float]]]:
        sess: Any = tx
        res = await sess.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "closed"))
        rows = list(res.scalars().all())
        out: list[tuple[Optional[float], Optional[float]]] = []
        for r in rows:
            pnl_usd_raw = getattr(r, "pnl_usd", None)
            pnl_pct_raw = getattr(r, "pnl_pct", None)
            out.append(
                (
                    float(pnl_usd_raw) if pnl_usd_raw is not None else None,
                    float(pnl_pct_raw) if pnl_pct_raw is not None else None,
                )
            )
        return out

    async def record_config_update_audit(
        self,
        *,
        actor: str,
        reason: str,
        override_audit_note: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx_opener=tx_opener) as session:
            if override_audit_note:
                session.add(
                    ActivityLog(
                        category="SECURITY",
                        description=override_audit_note,
                        actor=actor,
                    )
                )
            session.add(
                ActivityLog(
                    category="system",
                    description=f"Configuration updated ({reason})",
                    actor=actor,
                )
            )
            await session.commit()

    def create_webhook_nonce_store(self, db_path: object) -> object:
        path_arg: Any = db_path
        return SqliteWebhookNonceStore(path_arg)

    async def record_webhook_intel(
        self,
        *,
        symbol: str,
        intel_text: str,
        created_at: datetime,
        expires_at: datetime,
        audit_description: str,
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx_opener=tx_opener) as session:
            session.add(
                UserMarketIntel(
                    telegram_user_id="webhook_ingress",
                    intel_type="webhook_signal",
                    title=f"Webhook Intel: {symbol}"[:300],
                    summary=intel_text,
                    affected_symbols=symbol,
                    is_active=True,
                    created_at=created_at,
                    expires_at=expires_at,
                )
            )
            session.add(
                ActivityLog(
                    category="webhook",
                    description=audit_description,
                    actor="webhook_ingress",
                )
            )
            await session.commit()

    async def create_webhook_trade_trigger(
        self,
        *,
        condition_json: str,
        created_at: datetime,
        direction: str,
        symbol: str,
        tx_opener: Optional[object] = None,
    ) -> Optional[int]:
        async with _open_tx(tx_opener=tx_opener) as session:
            trigger = TradeTrigger(
                asset_analysis_id=None,
                trigger_type="webhook_signal",
                condition_json=condition_json,
                status="pending",
                created_at=created_at,
            )
            session.add(trigger)
            await session.flush()
            trigger_id = getattr(trigger, "id", None)
            session.add(
                ActivityLog(
                    category="webhook",
                    description=f"Webhook TradeTrigger #{trigger_id} created ({direction} {symbol}, pending_approval)",
                    actor="webhook_ingress",
                )
            )
            await session.commit()
            return int(trigger_id) if trigger_id is not None else None

    async def list_conversation_sessions(
        self,
        *,
        source: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            ranked = select(
                TelegramConversation.telegram_user_id.label("uid"),
                TelegramConversation.message.label("latest_message"),
                TelegramConversation.role.label("latest_role"),
                TelegramConversation.timestamp.label("ts"),
                func.row_number()
                .over(
                    partition_by=TelegramConversation.telegram_user_id,
                    order_by=[TelegramConversation.timestamp.desc(), TelegramConversation.id.desc()],
                )
                .label("rn"),
                func.count(TelegramConversation.id)
                .over(partition_by=TelegramConversation.telegram_user_id)
                .label("message_count"),
                func.max(TelegramConversation.timestamp)
                .over(partition_by=TelegramConversation.telegram_user_id)
                .label("last_active"),
                func.min(TelegramConversation.timestamp)
                .over(partition_by=TelegramConversation.telegram_user_id)
                .label("first_active"),
            )
            if source == "dashboard":
                ranked = ranked.where(TelegramConversation.telegram_user_id.like("dash%"))
            elif source == "cli":
                ranked = ranked.where(TelegramConversation.telegram_user_id.like("cli%"))
            elif source == "telegram":
                ranked = ranked.where(
                    ~TelegramConversation.telegram_user_id.like("dash%"),
                    ~TelegramConversation.telegram_user_id.like("cli%"),
                )
            ranked_sub = ranked.subquery()
            stmt = (
                select(
                    ranked_sub.c.uid,
                    ranked_sub.c.latest_message,
                    ranked_sub.c.latest_role,
                    ranked_sub.c.message_count,
                    ranked_sub.c.last_active,
                    ranked_sub.c.first_active,
                )
                .where(ranked_sub.c.rn == 1)
                .order_by(desc(ranked_sub.c.last_active))
                .limit(limit)
            )
            rows = (await session.execute(stmt)).all()
            return [
                {
                    "uid": str(row.uid),
                    "message_count": int(row.message_count or 0),
                    "last_active": row.last_active.isoformat() if row.last_active else None,
                    "first_active": row.first_active.isoformat() if row.first_active else None,
                    "latest_message": str(row.latest_message or ""),
                    "latest_role": row.latest_role or "assistant",
                }
                for row in rows
            ]

    async def list_session_messages(
        self,
        *,
        session_id: str,
        limit: int = 100,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            stmt = (
                select(TelegramConversation)
                .where(TelegramConversation.telegram_user_id == session_id)
                .order_by(TelegramConversation.timestamp.asc())
                .limit(limit)
            )
            msgs = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "id": m.id,
                    "session_id": m.telegram_user_id,
                    "role": m.role,
                    "message": m.message,
                    "timestamp": m.timestamp.isoformat() if m.timestamp else None,
                }
                for m in msgs
            ]

    async def list_tui_active_sessions(
        self,
        *,
        limit: int = 5,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        opener: Any = tx_opener if callable(tx_opener) else db_mod.get_session
        async with opener() as session:
            stmt = (
                select(
                    TelegramConversation.telegram_user_id,
                    func.count(TelegramConversation.id).label("cnt"),
                )
                .group_by(TelegramConversation.telegram_user_id)
                .order_by(desc("cnt"))
                .limit(limit)
            )
            rows = (await session.execute(stmt)).all()
            return [{"telegram_user_id": r.telegram_user_id, "cnt": int(r.cnt or 0)} for r in rows]

    async def get_topic_binding_session_id(
        self,
        chat_id: int,
        topic_id: int,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[str]:
        async with _open_tx(tx_opener=tx_opener) as session:
            result = await session.execute(
                select(TelegramTopicBinding).where(
                    TelegramTopicBinding.chat_id == chat_id,
                    TelegramTopicBinding.topic_id == topic_id,
                )
            )
            binding = result.scalar_one_or_none()
            return binding.session_id if binding else None

    async def create_or_update_topic_binding(
        self,
        chat_id: int,
        topic_id: int,
        topic_name: str,
        default_session_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> str:
        async with _open_tx(tx_opener=tx_opener) as session:
            existing = (
                await session.execute(
                    select(TelegramTopicBinding).where(
                        TelegramTopicBinding.chat_id == chat_id,
                        TelegramTopicBinding.topic_id == topic_id,
                    )
                )
            ).scalar_one_or_none()
            if existing:
                if topic_name and existing.topic_name != topic_name:
                    existing.topic_name = topic_name
                    await session.commit()
                return existing.session_id

            try:
                binding = TelegramTopicBinding(
                    chat_id=chat_id,
                    topic_id=topic_id,
                    topic_name=topic_name or f"Topic-{topic_id}",
                    session_id=default_session_id,
                )
                session.add(binding)
                await session.commit()
                logger.info(
                    "[TopicManager] Created session %s for chat %s topic %s",
                    default_session_id,
                    chat_id,
                    topic_id,
                )
            except IntegrityError:
                await session.rollback()
                existing = (
                    await session.execute(
                        select(TelegramTopicBinding).where(
                            TelegramTopicBinding.chat_id == chat_id,
                            TelegramTopicBinding.topic_id == topic_id,
                        )
                    )
                ).scalar_one_or_none()
                if existing:
                    return existing.session_id
        return default_session_id

    async def delete_topic_binding(
        self,
        chat_id: int,
        topic_id: int,
        *,
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx_opener=tx_opener) as session:
            await session.execute(
                delete(TelegramTopicBinding).where(
                    TelegramTopicBinding.chat_id == chat_id,
                    TelegramTopicBinding.topic_id == topic_id,
                )
            )
            await session.commit()
            logger.info("[TopicManager] Cleaned up topic %s for chat %s", topic_id, chat_id)

    async def list_topic_bindings(
        self,
        chat_id: int,
        *,
        tx_opener: Optional[object] = None,
    ) -> list[object]:
        async with _open_tx(tx_opener=tx_opener) as session:
            result = await session.execute(
                select(TelegramTopicBinding)
                .where(TelegramTopicBinding.chat_id == chat_id)
                .order_by(TelegramTopicBinding.created_at.asc())
            )
            return list(result.scalars().all())


__all__ = ["SqlAlchemyServiceOperatorStoreRepository"]
