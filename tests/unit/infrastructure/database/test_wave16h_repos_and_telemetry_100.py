"""Wave 16H tests closing exact residual gaps in _risk_market_context_mixin, tool_trade_intel_repository_query, and provider telemetry."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from monika.infrastructure.database.repositories import _risk_market_context_mixin as rmc_mod
from monika.infrastructure.database.repositories import tool_trade_intel_repository_query as ttq_mod
from monika.infrastructure.providers.base import telemetry as tel_mod


def _res(*, scalar: object = None, scalars_all: list[object] | None = None) -> object:
    return SimpleNamespace(
        scalar_one_or_none=lambda: scalar,
        scalars=lambda: SimpleNamespace(all=lambda: scalars_all if scalars_all is not None else []),
    )


@pytest.mark.asyncio
async def test_risk_market_context_vix_term_structure_and_non_dict_quantiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _risk_market_context_mixin.py: 58-60 (delegates to query_vix_term_structure),
    # 196 (non-dict quantiles_json list)
    from monika.infrastructure.database.repositories import _vix_term_structure_query as vtq_mod

    async def _fake_vts(_s: object, *, as_of: object = None) -> tuple[float, float, int]:
        return (18.0, 20.0, 1)

    monkeypatch.setattr(vtq_mod, "query_vix_term_structure", _fake_vts)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    rec = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        timeframe="H1",
        generated_at=now,
        horizon_steps=24,
        quantiles_json="[[1.0, 1.1]]",
        expected_range=0.01,
        quantile_skew=0.0,
        volatility_expansion_ratio=1.0,
        reachability_envelope="[]",
        model_backend="local",
        is_fallback=False,
    )

    class _Sess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return _res(scalar=rec)

    async def _run_read(_sess: object, fn: object) -> object:
        return await fn(_Sess())

    comp = rmc_mod._RiskMarketContextComponent.__new__(rmc_mod._RiskMarketContextComponent)
    comp._run_read = _run_read
    vts = await comp.get_recent_vix_term_structure(session=_Sess(), as_of=now)
    assert vts == (18.0, 20.0, 1)

    fc = await comp.get_latest_timesfm_forecast("EURUSD", timeframe="H1", session=_Sess(), as_of=now)
    assert fc is not None and fc["quantiles"] == [[1.0, 1.1]]


@pytest.mark.asyncio
async def test_tool_trade_intel_query_optional_filters() -> None:
    # Covers tool_trade_intel_repository_query.py: 100->103 (symbol=None),
    # 248 (is_paper=False), 358->360 (is_paper=None)
    class _Sess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return _res(scalar=None, scalars_all=[])

    q = ttq_mod._ToolTradeIntelQueryComponent.__new__(ttq_mod._ToolTradeIntelQueryComponent)
    assert await q.list_pending_paper_orders(tx=_Sess(), symbol=None) == []
    assert await q.get_position_by_id_or_ticket(tx=_Sess(), trade_id=1, is_paper=False) is None
    assert (
        await q.list_closed_positions_since(
            tx=_Sess(),
            cutoff=datetime(2026, 8, 1, tzinfo=timezone.utc),
            symbol=None,
            is_paper=None,
        )
        == []
    )


def test_provider_telemetry_emit_role_observed_empty_and_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers providers/base/telemetry.py: 183 (empty task_role returns early), 202-203 (caught publish error)
    from monika.core.primitives import event_bus as eb_mod

    tel_mod._emit_role_execution_observed(
        task_role=None,
        subsystem="s",
        model_name="m",
        status="success",
        execution_time_ms=10,
        symbol=None,
        cycle_id=None,
    )
    calls = {"n": 0}

    def _boom() -> object:
        calls["n"] += 1
        raise RuntimeError("bus down")

    monkeypatch.setattr(eb_mod, "get_event_bus", _boom)
    tel_mod._emit_role_execution_observed(
        task_role="chat_fast",
        subsystem="s",
        model_name="m",
        status="success",
        execution_time_ms=10,
        symbol=None,
        cycle_id=None,
    )
    assert calls["n"] == 1
