# ==============================================================================
# File: infrastructure/adapters/persistence_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #1 (Persistence & UnitOfWork)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from sqlalchemy import text

from monika.domain.ports.persistence_port import PersistencePort
from monika.domain.ports.unit_of_work import UnitOfWorkPort
from monika.infrastructure.database import backup, cleanup, fts5_cjk, telemetry_sinks
from monika.infrastructure.database.cost_tracker import CostTracker
from monika.infrastructure.database.db import (
    close_db,
    get_database_url,
    get_engine,
    get_read_session,
    get_session,
    get_write_session,
    init_db,
)
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.repair_ledger import RepairLedger
from monika.infrastructure.database.repositories.activity_log_repository import ActivityLogRepository
from monika.infrastructure.database.repositories.analysis_data_repository import SqlAlchemyAnalysisDataRepository
from monika.infrastructure.database.repositories.asset_analysis_repository import SqlAlchemyAssetAnalysisRepository
from monika.infrastructure.database.repositories.backtest_repository import SqlAlchemyBacktestDataRepository
from monika.infrastructure.database.repositories.benchmark_repository import SqlAlchemyBenchmarkRepository
from monika.infrastructure.database.repositories.delivery_ledger_repo import SqlAlchemyDeliveryLedgerRepository
from monika.infrastructure.database.repositories.harness_experience_repository import HarnessExperienceRepository
from monika.infrastructure.database.repositories.macro_data_repository import SqlAlchemyMacroDataRepository
from monika.infrastructure.database.repositories.market_data_repository import SqlAlchemyMarketDataRepository
from monika.infrastructure.database.repositories.memory_store_repository import SqlAlchemyMemoryStoreRepository
from monika.infrastructure.database.repositories.paper_trade_repository import SqlAlchemyPaperTradeRepository
from monika.infrastructure.database.repositories.pattern_similarity_repository import (
    SqlAlchemyPatternSimilarityRepository,
)
from monika.infrastructure.database.repositories.position_repository import PositionRepository
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.infrastructure.database.repositories.system_config_repository import SystemConfigRepository
from monika.infrastructure.database.repositories.trade_proposal_repository import TradeProposalRepository
from monika.infrastructure.database.repositories.unit_of_work import SqlAlchemyUnitOfWork
from monika.infrastructure.database.repositories.user_preference_repository import SqlAlchemyUserPreferenceRepository
from monika.infrastructure.database.safe_ops import safe_commit
from monika.infrastructure.database.session_db_wal import SessionDbWal
from monika.infrastructure.database.sqlite_wal import shrink_memory
from monika.infrastructure.database.webhook_nonce_store import SqliteWebhookNonceStore

_REPO_MAP: dict[str, Any] = {
    "activity_log": ActivityLogRepository,
    "analysis_data": SqlAlchemyAnalysisDataRepository,
    "asset_analysis": SqlAlchemyAssetAnalysisRepository,
    "backtest": SqlAlchemyBacktestDataRepository,
    "benchmark": SqlAlchemyBenchmarkRepository,
    "delivery_ledger": SqlAlchemyDeliveryLedgerRepository,
    "harness_experience": HarnessExperienceRepository,
    "macro_data": SqlAlchemyMacroDataRepository,
    "market_data": SqlAlchemyMarketDataRepository,
    "memory_store": SqlAlchemyMemoryStoreRepository,
    "paper_trade": SqlAlchemyPaperTradeRepository,
    "pattern_similarity": SqlAlchemyPatternSimilarityRepository,
    "position": PositionRepository,
    "risk": SqlAlchemyRiskRepository,
    "system_config": SystemConfigRepository,
    "trade_proposal": TradeProposalRepository,
    "user_preference": SqlAlchemyUserPreferenceRepository,
}


class SqlAlchemyPersistenceAdapter(PersistencePort):
    """Concrete PersistencePort binding SQLAlchemy UnitOfWork, repositories, and SQLite WAL helpers."""

    def unit_of_work(self, session: Any = None, *, read_only: bool = False) -> UnitOfWorkPort:
        return SqlAlchemyUnitOfWork(session=session, read_only=read_only)

    def session_scope(self, *, read_only: bool = False) -> Any:
        return get_read_session() if read_only else get_session()

    def write_session_scope(self) -> Any:
        return get_write_session()

    async def init_db(self) -> None:
        await init_db()

    async def close_db(self) -> None:
        await close_db()

    async def safe_commit(self, session: Any, **kwargs: Any) -> Any:
        return await safe_commit(session, **kwargs)

    async def check_connectivity(self) -> bool:
        try:
            async with get_engine().connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    def get_database_url(self) -> str:
        return get_database_url()

    def get_event_store(self) -> Any:
        return TradingEventStore

    def get_cost_tracker(self) -> Any:
        return CostTracker

    def get_session_db(self, *args: Any, **kwargs: Any) -> Any:
        return SessionDbWal(*args, **kwargs)

    def get_repair_ledger(self, *args: Any, **kwargs: Any) -> Any:
        return RepairLedger(*args, **kwargs)

    def get_webhook_nonce_store(self, *args: Any, **kwargs: Any) -> Any:
        return SqliteWebhookNonceStore(*args, **kwargs)

    def get_backup_service(self) -> Any:
        return backup

    def get_cleanup_service(self) -> Any:
        return cleanup

    def get_fts5_helper(self) -> Any:
        return fts5_cjk

    def get_telemetry_sinks(self) -> Any:
        return telemetry_sinks

    def get_repository(self, name: str, session: Any = None, **kwargs: Any) -> Any:
        repo_cls = _REPO_MAP.get(name)
        if repo_cls is None:
            raise KeyError(f"Unknown repository port name: '{name}'")
        if session is None:
            return repo_cls(**kwargs)
        return repo_cls(session, **kwargs)

    async def shrink_sqlite_memory(self, db_path: Optional[Path] = None) -> bool:
        return await shrink_memory(db_path=db_path)


__all__ = ["SqlAlchemyPersistenceAdapter"]
