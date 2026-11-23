"""Unit tests for canonical Application MemoryCompressor (relocated & hardened in Wave 5)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.memory.memory_compressor import _chunk_descriptions, compress_agent_memory
from monika.infrastructure.database.models import ActivityLog


def test_chunk_descriptions_splits_oversized_history():
    logs = [f"Event row {i}: " + ("x" * 200) for i in range(10)]
    chunks = _chunk_descriptions(logs, max_chars=700)
    assert len(chunks) >= 3
    assert all(len(c) <= 700 for c in chunks)


@pytest.mark.asyncio
async def test_compress_agent_memory_archives_only_succeeded_categories():
    old_ts = datetime.now(timezone.utc) - timedelta(days=10)
    log_ok = ActivityLog(id=1, category="execution", description="Executed BUY EURUSD", timestamp=old_ts)
    log_fail = ActivityLog(id=2, category="risk", description="Risk gate alert", timestamp=old_ts)

    exec_result = MagicMock()
    exec_result.scalars.return_value.all.return_value = [log_ok, log_fail]

    executed_stmts = []

    async def _execute(stmt, *args, **kwargs):
        executed_stmts.append(stmt)
        return exec_result

    mock_session = MagicMock()
    mock_session.execute = AsyncMock(side_effect=_execute)
    mock_session.add = MagicMock()
    mock_session.commit = AsyncMock()
    mock_session.rollback = AsyncMock()

    async def _gen_content(*, system_prompt, user_message, temperature=0.1):
        if "Category: risk" in user_message:
            return ""
        return "Summary of execution logs"

    mock_client = MagicMock()
    mock_client.generate_content = AsyncMock(side_effect=_gen_content)

    with patch(
        "monika.application.analysis.memory.memory_compressor.get_client_for_task",
        return_value=mock_client,
    ):
        await compress_agent_memory(mock_session, settings={"memory": {"delete_raw_logs": False}})

    mock_session.commit.assert_awaited_once()
    added_objs = [c.args[0] for c in mock_session.add.call_args_list]
    assert len(added_objs) == 1
    assert "execution" in added_objs[0].description

    # Ensure UPDATE archive statement targets only id 1 (succeeded category), never id 2 (failed category)
    assert len(executed_stmts) == 2
    update_params = executed_stmts[1].compile().params
    bound_values = list(update_params.values())
    flattened = []
    for v in bound_values:
        if isinstance(v, (list, tuple)):
            flattened.extend(v)
        else:
            flattened.append(v)
    assert 1 in flattened
    assert 2 not in flattened
