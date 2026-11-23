import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from sqlalchemy.ext.asyncio import AsyncSession
from monika.application.analysis.tools.executor import ToolExecutor
from monika.infrastructure.providers.base_provider import BaseLLMClient
from monika.infrastructure.providers.anthropic_provider import AnthropicProvider


@pytest.mark.asyncio
async def test_tool_executor_shares_session_lock():
    """Verify that multiple ToolExecutor instances bound to the same session share the same asyncio.Lock."""
    mock_session = MagicMock(spec=AsyncSession)

    ex1 = ToolExecutor(session=mock_session, settings={})
    assert hasattr(mock_session, "_session_lock")
    assert ex1._session_lock is mock_session._session_lock

    ex2 = ToolExecutor(session=mock_session, settings={})
    assert ex2._session_lock is mock_session._session_lock
    assert ex1._session_lock is ex2._session_lock


@pytest.mark.asyncio
async def test_concurrent_tool_execution_serialized_by_session_lock():
    """Verify that concurrent tool executions on the same session are serialized by session_lock."""
    mock_session = MagicMock(spec=AsyncSession)
    mock_session._session_lock = asyncio.Lock()

    executor = ToolExecutor(session=mock_session, settings={})
    execution_order = []

    async def slow_handler_1(inp):
        execution_order.append("start_1")
        await asyncio.sleep(0.05)
        execution_order.append("end_1")
        return {"status": "ok1"}

    async def slow_handler_2(inp):
        execution_order.append("start_2")
        await asyncio.sleep(0.01)
        execution_order.append("end_2")
        return {"status": "ok2"}

    executor._tool_tool1 = slow_handler_1
    executor._tool_tool2 = slow_handler_2

    res1, res2 = await asyncio.gather(executor.execute("tool1", {}), executor.execute("tool2", {}))

    assert res1.get("status") == "ok1"
    assert res2.get("status") == "ok2"

    # Since both acquired the shared session_lock, tool1 should fully finish before tool2 starts
    assert execution_order == ["start_1", "end_1", "start_2", "end_2"]


@pytest.mark.asyncio
async def test_transient_concurrency_error_retry_and_rollback():
    """Verify that InterfaceError ('another operation is in progress') triggers rollback and retries."""
    mock_session = MagicMock(spec=AsyncSession)
    mock_session.rollback = AsyncMock()

    executor = ToolExecutor(session=mock_session, settings={})
    call_count = 0

    async def flaky_handler(inp):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise Exception("cannot perform operation: another operation is in progress")
        return {"status": "recovered"}

    executor._tool_flaky = flaky_handler

    res = await executor.execute("flaky", {})
    assert res.get("status") == "recovered"
    assert call_count == 2
    assert mock_session.rollback.await_count >= 1


@pytest.mark.asyncio
async def test_base_provider_log_tool_call_uses_isolated_session():
    """Verify log_tool_call persists ActivityLog on an isolated session, never caller's session."""

    class _DummyClient(BaseLLMClient):
        async def generate(self, prompt: str, system: str | None = None, **kwargs):
            return ""

        async def generate_content(self, *args, **kwargs):
            return ""

        async def classify_json(self, *args, **kwargs):
            return None

        async def run_agent(self, *args, **kwargs):
            return {}

        async def run_tool_agent(self, *args, **kwargs):
            return {}

    class _RecordingSession:
        def __init__(self) -> None:
            self.added: list[object] = []
            self.commits = 0

        def add(self, obj) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            self.commits += 1

    caller_session = _RecordingSession()
    isolated_session = _RecordingSession()

    class AsyncContextManagerMock:
        async def __aenter__(self):
            return isolated_session

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            return None

    with patch("monika.infrastructure.database.db.get_session", return_value=AsyncContextManagerMock()):
        provider = _DummyClient(model="test_model", settings={})
        await provider._log_tool_call(caller_session, "fundamental", "get_dxy", {}, {"result": 1})

    # Caller session should NOT be touched or committed
    assert caller_session.commits == 0
    assert caller_session.added == []

    # Isolated session should have added and committed the ActivityLog entry
    assert len(isolated_session.added) == 1
    assert isolated_session.commits == 1


@pytest.mark.asyncio
async def test_anthropic_provider_log_tool_call_uses_isolated_session():
    """Verify AnthropicProvider uses isolated session for tool call logging."""

    class _RecordingSession:
        def __init__(self) -> None:
            self.added: list[object] = []
            self.commits = 0

        def add(self, obj) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            self.commits += 1

    caller_session = _RecordingSession()
    isolated_session = _RecordingSession()

    class AsyncContextManagerMock:
        async def __aenter__(self):
            return isolated_session

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            return None

    with patch("monika.infrastructure.database.db.get_session", return_value=AsyncContextManagerMock()):
        provider = AnthropicProvider(model="claude-sonnet-4-6", api_key="test-key", settings={})
        await provider._log_tool_call(caller_session, "fundamental", "get_treasury_yields", {}, {"status": "ok"})

    assert caller_session.commits == 0
    assert caller_session.added == []
    assert len(isolated_session.added) == 1
    assert isolated_session.commits == 1


@pytest.mark.asyncio
async def test_concurrent_get_tools_raise_invalid_request_when_unlocked():
    """Reproduce: when multiple get_* tools touch the same session concurrently without session_lock,
    SQLAlchemy's state tracker raises InvalidRequestError (provisioning a new connection; concurrent operations).
    """
    from sqlalchemy.exc import InvalidRequestError

    class ConcurrencyEnforcingSession:
        def __init__(self):
            self._busy = False
            self._session_lock = asyncio.Lock()
            self.rollback_count = 0

        async def execute(self, stmt, *args, **kwargs):
            if self._busy:
                raise InvalidRequestError(
                    "This session is provisioning a new connection; concurrent operations are not permitted "
                    "(Background on this error at: https://sqlalche.me/e/20/isce)"
                )
            self._busy = True
            try:
                await asyncio.sleep(0.02)
                mock_res = MagicMock()
                mock_res.scalars.return_value.all.return_value = []
                mock_res.scalar_one_or_none.return_value = None
                return mock_res
            finally:
                self._busy = False

        async def rollback(self):
            self.rollback_count += 1

    session = ConcurrencyEnforcingSession()
    executor = ToolExecutor(session=session, settings={})

    # In current main, get_cot_report and get_forex_sentiment are treated as concurrency_safe=True
    # and bypass session_lock, causing InvalidRequestError!
    res1, res2, res3 = await asyncio.gather(
        executor.execute("get_cot_report", {}),
        executor.execute("get_forex_sentiment", {}),
        executor.execute("get_funding_rate", {}),
    )

    # In a properly synchronized executor, all three tools serialize under session_lock and never hit InvalidRequestError!
    assert res1.get("error_type") != "InvalidRequestError", f"get_cot_report raised InvalidRequestError: {res1}"
    assert res2.get("error_type") != "InvalidRequestError", f"get_forex_sentiment raised InvalidRequestError: {res2}"
    assert res3.get("error_type") != "InvalidRequestError", f"get_funding_rate raised InvalidRequestError: {res3}"
