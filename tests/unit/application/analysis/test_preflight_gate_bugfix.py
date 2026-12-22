"""Regression test ensuring PreFlightGate fails closed on invalid tick timestamps."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.stages import preflight_gate as pg_mod


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_time", ["unparseable", float("nan"), float("inf"), True, -5.0, 0.0])
async def test_preflight_gate_rejects_invalid_live_tick_time(monkeypatch: pytest.MonkeyPatch, bad_time: object) -> None:
    # Tuesday 12:00 UTC (active session, outside rollover)
    active_utc = datetime(2026, 8, 11, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pg_mod.clock, "now", lambda: active_utc)
    monkeypatch.setattr(pg_mod, "get_macro_data_port", lambda _s: None)

    fake_tick = SimpleNamespace(time=bad_time, spread=10.0, bid=1.1, ask=1.1001)
    fake_mt5 = SimpleNamespace(
        get_latest_tick=AsyncMock(return_value=fake_tick),
        get_broker_utc_offset_seconds=AsyncMock(return_value=0),
    )
    ok, reason = await pg_mod.PreFlightTurnGate.evaluate_preconditions(
        session=None,
        symbol="EURUSD",
        settings={"trading": {"auto_execute": True, "dry_run": False}},
        mt5_client=fake_mt5,
    )
    assert ok is False
    assert "quote timestamp" in reason.lower()


@pytest.mark.asyncio
async def test_preflight_gate_skips_bad_tick_time_in_replay_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    active_utc = datetime(2026, 8, 11, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pg_mod.clock, "now", lambda: active_utc)
    monkeypatch.setattr(pg_mod, "get_macro_data_port", lambda _s: None)

    fake_tick = SimpleNamespace(time="unparseable", spread=10.0, bid=1.1, ask=1.1001)
    fake_mt5 = SimpleNamespace(
        get_latest_tick=AsyncMock(return_value=fake_tick),
        get_broker_utc_offset_seconds=AsyncMock(return_value=0),
    )
    ok, _reason = await pg_mod.PreFlightTurnGate.evaluate_preconditions(
        session=None,
        symbol="EURUSD",
        settings={"replay_mode": True, "trading": {"auto_execute": False, "dry_run": True}},
        mt5_client=fake_mt5,
        override_time=active_utc,
    )
    assert ok is True


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_skew", [float("nan"), float("inf"), float("-inf"), True])
async def test_specialist_synthesis_rejects_nonfinite_quantile_skew(
    monkeypatch: pytest.MonkeyPatch, bad_skew: object
) -> None:
    from monika.application.analysis import scenario_tree as st_mod
    from monika.application.analysis.stages.per_asset import specialist_synthesis as ss_mod

    seen: list[object] = []

    class _FakeTreeEngine:
        def __init__(self, _settings) -> None:
            pass

        def create_deterministic_tree(self, **kw):
            seen.append(kw.get("timesfm_skew"))
            return SimpleNamespace(expected_value=0.0, final_decision="WAIT", branches={})

    monkeypatch.setattr(st_mod, "ScenarioTreeEngine", _FakeTreeEngine)
    pipe = SimpleNamespace(
        settings={"scenario_tree": {"enabled": True}},
        _get_specialist_reliability_cached=AsyncMock(return_value={}),
    )
    await ss_mod.synthesize_specialist_reports(
        pipe,
        session=None,
        symbol="EURUSD",
        raw_bundle_data={
            "get_price_history": [{"close": 1.1}],
            "atr": 0.005,
            "timesfm_forecast": {"is_fallback": False, "quantile_skew": bad_skew},
        },
        tech_res={},
        sent_res={},
        macro_res={},
        specialist_biases={},
        specialist_trust={},
        consensus_summary={"formatted_summary": ""},
        extra_context_str="",
    )
    assert seen == [None]
