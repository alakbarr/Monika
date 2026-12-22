"""Unit tests for _risk_trade_queries double-consume fix, operations tick quotes, and reporting guards."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.tools.handlers.trade_intel import operations as ops
from monika.application.analysis.tools.handlers.trade_intel import reporting as rep
from monika.infrastructure.database.repositories import _risk_trade_queries as rtq


@pytest.mark.asyncio
async def test_consume_risk_override_returns_none_on_zero_rowcount_and_handles_pg_bind() -> None:
    cfg = SimpleNamespace(value='{"max_risk_pct": 0.5}')
    sess_race = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(
            side_effect=[
                SimpleNamespace(scalar_one_or_none=lambda: cfg),
                SimpleNamespace(rowcount=0),
            ]
        ),
        flush=AsyncMock(),
    )
    assert await rtq._write_consume_risk_override(None, sess_race) is None

    sess_ok = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
        execute=AsyncMock(
            side_effect=[
                SimpleNamespace(scalar_one_or_none=lambda: cfg),
                SimpleNamespace(rowcount=1),
            ]
        ),
        flush=AsyncMock(),
    )
    assert await rtq._write_consume_risk_override(None, sess_ok) == {"max_risk_pct": 0.5}


@pytest.mark.asyncio
async def test_operations_invalid_quotes_and_reporting_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    for tick in (
        SimpleNamespace(bid="bad", ask=1.2),
        SimpleNamespace(bid=float("nan"), ask=1.2),
        SimpleNamespace(bid=1.5, ask=1.2),
        SimpleNamespace(bid=0.0, ask=1.2),
    ):
        client = SimpleNamespace(
            copy_ticks_range=AsyncMock(return_value=[]),
            get_latest_tick=AsyncMock(return_value=tick),
        )
        monkeypatch.setattr(ops, "_runtime", lambda c=client: SimpleNamespace(get_broker_client=lambda *_a: c))
        res = await ops.handle_get_recent_tick_flow({"symbol": "XAUUSD"})
        assert res["error"] == "invalid_quote" and res["ticks_count"] == 0

    with pytest.raises(ValueError):
        rep._resolve_safe_report_path("../escape.docx", default_filename="a.docx", allowed_exts=(".docx",))
    with pytest.raises(ValueError):
        rep._resolve_safe_report_path("report.txt", default_filename="a.docx", allowed_exts=(".docx",))
