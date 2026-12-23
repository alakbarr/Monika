# ==============================================================================
# File: infrastructure/database/repositories/service_operator_store_repository.py
# ==============================================================================

"""SQLAlchemy & infrastructure implementation of `ServiceOperatorStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import os
from pathlib import Path
from typing import Any, AsyncContextManager, AsyncGenerator, Mapping, Optional, Sequence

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
from monika.infrastructure.database.repositories._common import open_repository_tx
from monika.infrastructure.database.repositories._paper_graduation_predicates import (
    paper_scope_predicates,
    verified_closed_predicates,
)
from monika.infrastructure.database.repositories._session_history_queries import (
    delete_conversation_session_in_tx,
    list_conversation_sessions_in_tx,
    list_session_messages_in_tx,
    rename_conversation_session_in_tx,
)
from monika.infrastructure.database.webhook_nonce_store import SqliteWebhookNonceStore

logger = logging.getLogger("Monika.Infrastructure.ServiceOperatorStoreRepository")


def _open_tx(
    *,
    tx: Optional[object] = None,
    tx_opener: Optional[object] = None,
) -> AsyncContextManager[Any]:
    return open_repository_tx(tx=tx, tx_opener=tx_opener, default_opener=lambda: db_mod.AsyncSessionLocal())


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
        from monika.infrastructure.database.repair_ledger import RepairLedgerRunner
        from monika.infrastructure.database.session_db_wal import SessionDbWal

        wal = SessionDbWal()
        try:
            RepairLedgerRunner(wal).run_all_repairs()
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

    async def run_alembic_upgrade(
        self,
        target_url: Optional[str] = None,
        revision: str = "head",
    ) -> tuple[bool, str]:
        return await asyncio.to_thread(self.run_alembic_upgrade_sync, target_url=target_url, revision=revision)

    def run_alembic_upgrade_sync(
        self,
        target_url: Optional[str] = None,
        revision: str = "head",
    ) -> tuple[bool, str]:
        from monika.infrastructure.database.alembic_runner import run_alembic_upgrade_sync as _run_upgrade_sync

        eff_url = target_url or db_mod.resolve_effective_database_url()
        return _run_upgrade_sync(target_url=eff_url, revision=revision)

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
            from monika.infrastructure.auth.antigravity_bridge_launcher import (
                ensure_antigravity_bridge_running,
            )
            from monika.infrastructure.auth.antigravity_bridge import (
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

        try:
            exec_cfg = settings_dict.get("execution")
            if not isinstance(exec_cfg, dict):
                exec_cfg = {}
            if bool(exec_cfg.get("auto_sync_ea", True)):
                from monika.core.config.settings import resolve_mt5_config
                from monika.infrastructure.brokers.ea_bridge.ea_installer import EaInstallerAdapter

                mt5_cfg = resolve_mt5_config(settings_dict)
                mt5_path = str(mt5_cfg.get("path", "") or "").strip()
                common_raw = str(exec_cfg.get("mt5_common_dir", "") or "").strip()
                auto_restart = bool(exec_cfg.get("auto_restart_mt5_on_ea_update", True))
                sync_res = await asyncio.to_thread(
                    EaInstallerAdapter().sync_and_deploy_ea,
                    auto_restart=auto_restart,
                    terminal_path=mt5_path or None,
                    common_files_dir=Path(common_raw) if common_raw else None,
                )
                if sync_res.any_updated or sync_res.any_restarted:
                    logger.info("[EA-Sync] %s (restarted=%s)", sync_res.message, sync_res.any_restarted)
        except Exception as exc:
            logger.warning("[EA-Sync] Notice while syncing AIAgent_EA: %s", exc)

    async def shutdown_runtime_sidecars(self) -> None:
        try:
            from monika.infrastructure.auth.antigravity_bridge_launcher import stop_antigravity_bridge

            async with asyncio.timeout(5.0):
                await asyncio.to_thread(stop_antigravity_bridge)
        except Exception as exc:
            logger.warning("[Antigravity] Notice while stopping Antigravity Bridge: %s", exc)

        try:
            from monika.infrastructure.ml.timesfm_engine import stop_timesfm_sidecar

            async with asyncio.timeout(5.0):
                await asyncio.to_thread(stop_timesfm_sidecar)
        except Exception as exc:
            logger.warning("[TimesFM] Notice while stopping TimesFM Sidecar: %s", exc)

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
        track: Optional[str] = None,
        strategy_ids: Optional[Sequence[str]] = None,
    ) -> list[tuple[Optional[float], Optional[float]]]:
        sess: Any = tx
        stmt = select(PaperTradeRecord).where(
            *verified_closed_predicates(PaperTradeRecord),
            *paper_scope_predicates(PaperTradeRecord, strategy_ids=strategy_ids, track=track),
        )
        res = await sess.execute(stmt)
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
        search: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            return await list_conversation_sessions_in_tx(session, source=source, search=search, limit=limit)

    async def list_session_messages(
        self,
        *,
        session_id: str,
        limit: int = 100,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            return await list_session_messages_in_tx(session, session_id=session_id, limit=limit)

    async def rename_conversation_session(
        self,
        *,
        session_id: str,
        title: str,
        tx_opener: Optional[object] = None,
    ) -> bool:
        async with _open_tx(tx_opener=tx_opener) as session:
            return await rename_conversation_session_in_tx(session, session_id=session_id, title=title)

    async def delete_conversation_session(
        self,
        *,
        session_id: str,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener=tx_opener) as session:
            return await delete_conversation_session_in_tx(session, session_id=session_id)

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
