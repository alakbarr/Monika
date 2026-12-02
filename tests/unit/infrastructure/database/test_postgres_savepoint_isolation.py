"""PostgreSQL aborted-transaction savepoint isolation & recovery unit suite."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
import json
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.analysis.tools._executor_dispatch import execute_tool_dispatch
from monika.infrastructure.database.cost_tracker import CostTracker
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import (
    Base,
    ContextSpillBlob,
    SystemConfig,
    TokenUsageLog,
)
from monika.infrastructure.database.repositories._memory_reflection_queries import (
    detect_pgvector,
    query_symbol_precedents,
)
from monika.infrastructure.database.repositories.agent_chat_repository import SqlAlchemyAgentChatRepository
from monika.infrastructure.database.repositories.calibration_validation_repository import (
    SqlAlchemyCalibrationValidationRepository,
)
from monika.infrastructure.database.repositories.execution_sync_store_repository import (
    SqlAlchemyExecutionSyncStoreRepository,
)
from monika.infrastructure.database.repositories.memory_store_repository import SqlAlchemyMemoryStoreRepository
from monika.infrastructure.database.repositories.paper_tracker_repository import SqlAlchemyPaperTrackerRepository
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.infrastructure.database.repositories.service_trading_store_repository import (
    SqlAlchemyServiceTradingStoreRepository,
)
from monika.infrastructure.database.repositories.tool_trade_intel_repository import SqlAlchemyToolTradeIntelRepository
from monika.infrastructure.database.safe_ops import is_aborted_tx_error, isolated_savepoint
from monika.infrastructure.llm.spill_subsystem import PostgresSpillSubsystem


class InFailedSQLTransactionError(RuntimeError):
    """Simulates asyncpg.exceptions.InFailedSQLTransactionError on outer aborted tx."""


class _StrictPgSessionProxy:
    """Wraps an AsyncSession enforcing PostgreSQL aborted-tx semantics unless guarded by SAVEPOINT."""

    def __init__(self, inner: AsyncSession, *, dialect_name: str = "sqlite") -> None:
        self._inner = inner
        self._dialect_name = dialect_name
        self._aborted = False
        self._nested_depth = 0
        self.rollback_calls = 0

    @property
    def is_active(self) -> bool:
        return not self._aborted and bool(self._inner.is_active)

    def in_transaction(self) -> bool:
        return self._inner.in_transaction()

    def get_bind(self) -> Any:
        return SimpleNamespace(dialect=SimpleNamespace(name=self._dialect_name))

    def _assert_not_aborted(self) -> None:
        if self._aborted:
            raise InFailedSQLTransactionError(
                "current transaction is aborted, commands ignored until end of transaction block"
            )

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[Any]:
        self._assert_not_aborted()
        self._nested_depth += 1
        try:
            async with self._inner.begin_nested() as sp:
                yield sp
        finally:
            self._nested_depth -= 1

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        self._assert_not_aborted()
        try:
            return await self._inner.execute(*args, **kwargs)
        except Exception:
            if self._nested_depth == 0:
                self._aborted = True
            raise

    async def flush(self, *args: Any, **kwargs: Any) -> Any:
        self._assert_not_aborted()
        try:
            return await self._inner.flush(*args, **kwargs)
        except Exception:
            if self._nested_depth == 0:
                self._aborted = True
            raise

    def add(self, obj: Any) -> None:
        self._inner.add(obj)

    async def rollback(self) -> None:
        self.rollback_calls += 1
        self._aborted = False
        await self._inner.rollback()

    async def commit(self) -> None:
        self._assert_not_aborted()
        await self._inner.commit()


@pytest.fixture
async def pg_proxy_session() -> AsyncIterator[_StrictPgSessionProxy]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with sm() as sess:
        proxy = _StrictPgSessionProxy(sess)
        yield proxy
    await engine.dispose()


@pytest.mark.asyncio
async def test_isolated_savepoint_and_aborted_tx_detection(pg_proxy_session: _StrictPgSessionProxy) -> None:
    assert is_aborted_tx_error("current transaction is aborted") is True
    assert is_aborted_tx_error("InFailedSQLTransactionError: x") is True
    assert is_aborted_tx_error("PendingRollbackError: y") is True
    assert is_aborted_tx_error("healthy error") is False

    # Plain object without begin_nested yields cleanly
    async with isolated_savepoint(object()):
        pass

    # Async begin_nested awaitable factory works too
    cm = AsyncMock()
    cm.__aenter__ = AsyncMock(return_value=None)
    cm.__aexit__ = AsyncMock(return_value=False)
    awaitable_sp = SimpleNamespace(begin_nested=AsyncMock(return_value=cm))
    async with isolated_savepoint(awaitable_sp):
        pass
    assert cm.__aenter__.await_count == 1


@pytest.mark.asyncio
async def test_shared_session_tool_queries_isolated_from_sql_errors(pg_proxy_session: _StrictPgSessionProxy) -> None:
    """Invalid SQL or bad table lookup must NEVER abort the outer session."""
    pg_proxy_session.add(SystemConfig(key="brief_check", value="ok", description="d"))
    await pg_proxy_session.flush()

    repo = SqlAlchemyToolTradeIntelRepository()
    # Failing read_table_records (unknown column / bad table) & failing execute_readonly_sql
    res_bad_tbl = await repo.read_table_records(tx=pg_proxy_session, table_name="does_not_exist")
    assert "error" in res_bad_tbl
    assert pg_proxy_session.is_active is True

    res_bad_sql = await repo.execute_readonly_sql(tx=pg_proxy_session, sql="SELECT * FROM nonexistent_table")
    assert "error" in res_bad_sql
    assert pg_proxy_session.is_active is True

    # Follow-up read in SAME session succeeds cleanly without InFailedSQLTransactionError
    ok_sql = await repo.execute_readonly_sql(tx=pg_proxy_session, sql="SELECT key FROM system_config")
    assert ok_sql["rows"][0]["key"] == "brief_check"


@pytest.mark.asyncio
async def test_spill_subsystem_and_event_store_under_aborted_session(pg_proxy_session: _StrictPgSessionProxy) -> None:
    """Spill write/read is savepoint-isolated; EventStore warns cleanly on non-strict & raises on strict."""
    # Insert valid spill blob inside strict proxy
    pg_proxy_session.add(
        ContextSpillBlob(
            blob_id="blob_pg_test",
            cycle_id="c_pg",
            tool_name="get_news_items",
            token_count=20,
            payload_text=json.dumps({"headline": "Hormuz treaty"}),
        )
    )
    await pg_proxy_session.flush()

    repo = SqlAlchemyToolTradeIntelRepository()
    payload = await repo.get_spilled_blob_payload(tx=pg_proxy_session, blob_id="blob_pg_test")
    assert payload is not None and "Hormuz" in payload

    # PostgresSpillSubsystem.maybe_spill isolates flush errors without poisoning outer tx
    spill = PostgresSpillSubsystem()
    pg_proxy_session._aborted = True
    out_on_err = await spill.maybe_spill(pg_proxy_session, "get_news_items", "A" * 20000)
    assert isinstance(out_on_err, str)
    await pg_proxy_session.rollback()

    # Force aborted tx and test TradingEventStore non-strict vs strict
    pg_proxy_session._aborted = True
    res_non_strict = await TradingEventStore.emit(
        pg_proxy_session, event_type="agent.turn.pre_execute", payload={"turn": 1}, correlation_id="corr1"
    )
    assert res_non_strict == ""

    with pytest.raises(InFailedSQLTransactionError):
        await TradingEventStore.emit(
            pg_proxy_session, event_type="risk.gate_decision", payload={"blocked": True}, correlation_id="corr2"
        )
    await pg_proxy_session.rollback()


@pytest.mark.asyncio
async def test_executor_dispatch_lock_and_aborted_tx_retry(pg_proxy_session: _StrictPgSessionProxy) -> None:
    """retrieve_spilled_context acquires lock; aborted tx or error dict triggers rollback + 1x retry."""
    attempts = 0
    lock_held_during_call: list[bool] = []
    session_lock = asyncio.Lock()
    executor = MagicMock()
    executor.session = pg_proxy_session
    executor._session_lock = session_lock
    executor.settings = {"trading": {}}
    executor.symbol = "XAUUSD"
    executor.deduplicator = None
    executor.registry = None
    executor.execution_handlers = None
    executor.position_handlers = None
    executor.macro_handlers = None
    executor.sentiment_handlers = None
    executor.technical_handlers = None
    executor.called_tools = set()
    executor.effective_called_tools = set()
    executor.monotonic_restrictions = set()
    executor.active_prefetch_tools = set()
    executor._normalize_tool_name = lambda n: n
    executor._resolve_symbol = lambda d: None
    executor._tool_alias_map = {}

    async def _flaky_handler(_inp: dict) -> dict:
        nonlocal attempts
        attempts += 1
        lock_held_during_call.append(session_lock.locked())
        if attempts == 1:
            pg_proxy_session._aborted = True
            return {"error": "current transaction is aborted (InFailedSQLTransactionError)"}
        return {"status": "ok", "recovered": True}

    executor._tool_retrieve_spilled_context = _flaky_handler

    res = await execute_tool_dispatch(executor, "retrieve_spilled_context", {"blob_id": "b1"})
    assert attempts == 2
    assert lock_held_during_call == [True, True]
    assert pg_proxy_session.rollback_calls == 1
    assert res["recovered"] is True


@pytest.mark.asyncio
async def test_hardened_repositories_savepoint_isolation(
    pg_proxy_session: _StrictPgSessionProxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every hardened repository keeps the outer transaction alive across inner SQL errors."""
    now = datetime.now(UTC)

    # 1. CostTracker log_cycle_cost & check_and_update_budget_status & get_rolling_7day_cost
    pg_proxy_session.add(
        TokenUsageLog(
            provider="google",
            model_name="gemini-2.5-flash",
            task_name="chat",
            input_tokens=100,
            output_tokens=20,
            cost_estimate=0.01,
            timestamp=now,
        )
    )
    await pg_proxy_session.flush()
    cost_7d = await CostTracker.get_rolling_7day_cost(pg_proxy_session)
    assert cost_7d["cost_7d"] >= 0.01
    budget = await CostTracker.check_and_update_budget_status(pg_proxy_session, {}, bucket="trading", notify=False)
    assert "mtd_cost" in budget
    assert pg_proxy_session.is_active is True

    # 2. ExecutionSyncStoreRepository & PaperTrackerRepository
    sync_repo = SqlAlchemyExecutionSyncStoreRepository()
    inserted = await sync_repo.ensure_reconciled_position(
        {
            "symbol": "XAUUSD",
            "direction": "buy",
            "volume": 0.1,
            "volume_num": Decimal("0.1"),
            "entry_price": 2650.0,
            "entry_price_num": Decimal("2650.0"),
            "status": "open",
            "is_paper": True,
            "opened_at": now,
            "mt5_ticket": 99001,
        },
        broker_ticket=99001,
        tx=pg_proxy_session,
    )
    assert inserted is True
    assert (
        await sync_repo.ensure_reconciled_position({"mt5_ticket": 99001}, broker_ticket=99001, tx=pg_proxy_session)
        is False
    )
    # Flush IntegrityError on invalid row stays isolated inside savepoint without aborting tx
    await sync_repo.ensure_reconciled_position({"mt5_ticket": 99002}, broker_ticket=99002, tx=pg_proxy_session)
    assert pg_proxy_session.is_active is True

    paper_repo = SqlAlchemyPaperTrackerRepository()
    await paper_repo.close_linked_position_and_plans(
        analysis_id=999999, closed_at=now, pnl_usd=10.0, stop_loss=2640.0, tx=pg_proxy_session
    )
    assert pg_proxy_session.is_active is True

    # 3. CalibrationValidationRepository
    calib_repo = SqlAlchemyCalibrationValidationRepository()
    atr_pct = await calib_repo.get_symbol_atr_pct("UNKNOWN_PAIR", tx=pg_proxy_session)
    assert atr_pct >= 0.0

    # 4. RiskRepository _query_economic_calendar_status & MemoryStoreRepository detect_pgvector / query_symbol_precedents
    risk_repo = SqlAlchemyRiskRepository(pg_proxy_session)
    cal_status = await risk_repo._query_economic_calendar_status(pg_proxy_session, ["USD"], now, 60)
    assert cal_status["total_events"] == 0

    mem_repo = SqlAlchemyMemoryStoreRepository(pg_proxy_session)
    assert await detect_pgvector(mem_repo) is False
    assert await query_symbol_precedents(mem_repo, "XAUUSD", 5, regime="risk off") == []

    # 5. AgentChatRepository purge (including failing ledger savepoint) & append rollback
    chat_repo = SqlAlchemyAgentChatRepository()
    purged = await chat_repo.purge_conversation_messages(tx=pg_proxy_session, user_id="u_missing")
    assert purged == 0
    assert await chat_repo.list_session_messages(tx=pg_proxy_session, session_id="missing", limit=20) == []

    # Trigger ledger savepoint failure during purge without breaking commit
    async def _fail_purge(*_a: Any, **_kw: Any) -> int:
        raise RuntimeError("missing ledger table")

    import monika.infrastructure.database.repositories.agent_chat_repository as _acr_mod

    monkeypatch.setattr(_acr_mod._session_repo, "purge_session_ledger_rows", _fail_purge)
    assert await chat_repo.purge_conversation_messages(tx=pg_proxy_session, user_id="u_err") == 0
    monkeypatch.undo()

    # append_session_message success and rollback on error
    row_id = await chat_repo.append_session_message(
        tx=pg_proxy_session, session_id="s_ok", user_id="u_ok", role="user", content="hello"
    )
    assert isinstance(row_id, int)

    async def _fail_append(*_a: Any, **_kw: Any) -> int:
        raise InFailedSQLTransactionError("current transaction is aborted")

    monkeypatch.setattr(_acr_mod._session_repo, "append_session_message_row", _fail_append)
    with pytest.raises(InFailedSQLTransactionError):
        await chat_repo.append_session_message(
            tx=pg_proxy_session, session_id="s_err", user_id="u_err", role="user", content="fail"
        )


@pytest.mark.asyncio
async def test_event_store_aborted_during_flush_and_executor_nested_owner_lock(
    pg_proxy_session: _StrictPgSessionProxy,
) -> None:
    """Cover EventStore aborted flush warning (is_strict=False) and nested lock rollback without retry."""
    active_flush_err_sess = MagicMock()
    active_flush_err_sess.is_active = True
    active_flush_err_sess.begin_nested = AsyncMock(
        side_effect=InFailedSQLTransactionError("current transaction is aborted")
    )
    assert (
        await TradingEventStore.emit(
            active_flush_err_sess, event_type="agent.turn.pre_execute", payload={"turn": 2}, correlation_id="c2"
        )
        == ""
    )

    session_lock = asyncio.Lock()
    executor = MagicMock()
    executor.session = pg_proxy_session
    executor._session_lock = session_lock
    executor.settings = {"trading": {}}
    executor.symbol = "XAUUSD"
    executor.deduplicator = None
    executor.registry = None
    executor.execution_handlers = None
    executor.position_handlers = None
    executor.macro_handlers = None
    executor.sentiment_handlers = None
    executor.technical_handlers = None
    executor.called_tools = set()
    executor.effective_called_tools = set()
    executor.monotonic_restrictions = set()
    executor.active_prefetch_tools = set()
    executor._normalize_tool_name = lambda n: n
    executor._resolve_symbol = lambda d: None
    executor._tool_alias_map = {}

    async def _inactive_handler(_inp: dict) -> dict:
        pg_proxy_session._aborted = True
        return {"status": "ok_without_error_key"}

    executor._tool_retrieve_spilled_context = _inactive_handler

    # Simulate _owner_task already held by current task
    setattr(session_lock, "_owner_task", asyncio.current_task())
    try:
        res = await execute_tool_dispatch(executor, "retrieve_spilled_context", {"blob_id": "b2"})
        assert res == {"status": "ok_without_error_key"}
        assert pg_proxy_session.is_active is True
    finally:
        setattr(session_lock, "_owner_task", None)
