"""Unit tests for Commit 6: System One/batch pacing, zero_based_score, and 4 wired dead signals."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.routing.decision_tool_router import _read_noul_probability, extract_pack_probabilities
from monika.application.analysis.scanner.decision_opportunity_triage import triage_scanner_candidates
from monika.application.graph.nodes.risk.portfolio_synthesis import (
    pretriage_portfolio_crowding_with_decision_model,
)
from monika.application.scheduler._guardian_threat_friday import evaluate_and_handle_threats, handle_threat_policy
from monika.application.scheduler._trigger_actions import (
    dispatch_fired_trigger_actions,
    validate_non_exit_trigger_with_decision_model,
)
from monika.core.primitives._decision_batch import _BATCH_LAST_TS, run_batched_decision_items
from monika.core.primitives._decision_parsing import is_score_uncertain
from monika.infrastructure.providers.opencode import alt_transports
from monika.infrastructure.providers.opencode.client import OpenCodeProvider


def test_is_score_uncertain_missing_flag() -> None:
    assert is_score_uncertain({"score": 4}, "score") is True
    assert is_score_uncertain({"score": 4}, "score", missing_is_uncertain=False) is False
    assert (
        is_score_uncertain({"score": 4, "_bimodal_questions": ["score"]}, "score", missing_is_uncertain=False) is True
    )
    assert (
        is_score_uncertain(
            {"score": 4, "_score_spread_confidences": {"score": 0.40}}, "score", min_spread_confidence=0.55
        )
        is True
    )
    assert (
        is_score_uncertain(
            {"score": 4, "_score_spread_confidences": {"score": 0.70}}, "score", min_spread_confidence=0.55
        )
        is False
    )


def test_read_noul_probability_flat_noul_map() -> None:
    assert _read_noul_probability(None, None, 0.82) == pytest.approx(0.82)
    assert _read_noul_probability(None, None, True) == 0.0
    assert _read_noul_probability(None, None, float("nan")) == 0.0
    assert _read_noul_probability(None, {"true": 0.91}, 0.12) == pytest.approx(0.91)
    packs = extract_pack_probabilities({"_noul_probs": {"pack_news_intel": 0.78}})
    assert packs.get("news_intel") == pytest.approx(0.78)


@pytest.mark.asyncio
async def test_batch_decision_pacing_and_opencode_pacing_attr() -> None:
    launch_times: list[float] = []

    class _FakeClient:
        async def classify_json(self, **_kwargs: Any) -> dict[str, Any]:
            launch_times.append(time.monotonic())
            return {"i1__ok": True, "i2__ok": True}

    _BATCH_LAST_TS[0] = 0.0
    res = await run_batched_decision_items(
        items=[{"id": 1}, {"id": 2}],
        client=_FakeClient(),
        build_item_questions=lambda _i, _x: {"ok": {"type": "noul", "instructions": "ok?"}},
        build_batch_state=lambda xs: list(xs),
        task_role="test_pace",
        chunk_size=1,
        max_concurrency=2,
        pacing_seconds=0.05,
    )
    assert len(res.items) == 2 and not res.errors
    assert len(launch_times) == 2 and (launch_times[1] - launch_times[0]) >= 0.035

    prov = OpenCodeProvider(
        model="jev-1.13-free",
        settings={"llm": {"decision_ensemble": {"multi_key_payload_qps_pacing_seconds": 0.12}}},
    )
    assert prov.pacing_seconds == pytest.approx(0.12)


@pytest.mark.asyncio
async def test_dispatch_systemone_sanitizes_remaps_and_paces() -> None:
    captured_payloads: list[dict[str, Any]] = []

    class _FakeResp:
        status = 200
        headers: dict[str, str] = {}

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        async def json(self) -> dict[str, Any]:
            q_keys = list(captured_payloads[-1]["questions"].keys())
            return {
                "model": "jev-1.13-free",
                "answers": {k: {"type": "noul", "probability": 0.85} for k in q_keys},
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }

    class _FakeSession:
        def post(self, _url: str, headers: dict[str, str], json: dict[str, Any]) -> _FakeResp:
            _ = headers
            captured_payloads.append(json)
            return _FakeResp()

    fake_http = MagicMock()
    fake_http.get_session = AsyncMock(return_value=_FakeSession())
    prov = SimpleNamespace(
        base_root="https://opencode.ai",
        model="jev-1.13-free",
        model_spec=SimpleNamespace(is_free=True),
        api_key=None,
        pacing_seconds=0.03,
        _default_headers=lambda: {},
        _touch_watchdog=lambda: None,
    )
    alt_transports._SYSTEMONE_LAST_TS[0] = 0.0
    with patch.object(alt_transports.HttpClientFactory, "get_instance", return_value=fake_http):
        with patch.object(alt_transports, "record_and_finalize_response", AsyncMock()):
            t0 = time.monotonic()
            out1, out2 = await asyncio.gather(
                alt_transports.dispatch_systemone(
                    prov,
                    state="s1",
                    questions={"tool_0__mt5.get_price": {"type": "noul", "instructions": "q?"}},
                ),
                alt_transports.dispatch_systemone(
                    prov,
                    state="s2",
                    questions={"tool_0__mt5.get_price": {"type": "noul", "instructions": "q?"}},
                ),
            )
            elapsed = time.monotonic() - t0
    assert elapsed >= 0.02
    assert "." not in next(iter(captured_payloads[0]["questions"].keys()))
    assert "tool_0__mt5.get_price" in out1.answers
    assert "tool_0__mt5.get_price" in out2.answers


@pytest.mark.asyncio
async def test_guardian_should_tighten_stop_and_stops_level_guard() -> None:
    pos = SimpleNamespace(
        symbol="EURUSD",
        mt5_ticket=101,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1200,
        direction="buy",
    )
    actions: list[Any] = []
    guardian = SimpleNamespace(
        settings={"scheduler": {"position_guardian_threat_policy": "auto_tighten_sl"}},
        execution_service=SimpleNamespace(modify_position_sl_tp=AsyncMock(return_value={"success": True})),
        mt5=None,
        evaluate_position_threat_with_decision_model=AsyncMock(
            return_value={"sl_threat_level": 1.0, "_noul_probs": {"should_tighten_stop": 0.80}}
        ),
    )

    async def _handle(p: Any, px: float, pol: str, act: list[Any]) -> None:
        await handle_threat_policy(guardian, p, px, pol, act)

    guardian._handle_threat_policy = _handle
    tight_spec = SimpleNamespace(stops_level_pips=5.0, pip_size=0.0001)
    with patch("monika.domain.risk.position_sizing.get_instrument_spec", return_value=tight_spec):
        await evaluate_and_handle_threats(guardian, [(pos, 1.1002)], actions)
        assert actions == []
        await evaluate_and_handle_threats(guardian, [(pos, 1.1020)], actions)
        assert len(actions) == 1 and actions[0]["action"] == "defensive_sl_tighten"


@pytest.mark.asyncio
async def test_trigger_uncertain_suppresses_preplanned_order_and_clears_stale_mark() -> None:
    spawned: list[str] = []
    checker = SimpleNamespace(
        _per_asset=True,
        _execution_service=SimpleNamespace(execute_preplanned_order=AsyncMock()),
        _spawn_background_reanalysis=lambda sym: spawned.append(sym),
        validate_trigger_with_decision_model=AsyncMock(return_value={"invalidation_risk_uncertain": True}),
    )
    trig = SimpleNamespace(
        id=0,
        symbol="EURUSD",
        analysis=SimpleNamespace(symbol="EURUSD", rationale="macro"),
        condition_json={"preplanned_order": {"side": "buy"}},
    )
    assert await validate_non_exit_trigger_with_decision_model(checker, trig, SimpleNamespace()) is True
    assert 0 in checker._uncertain_trigger_ids
    reanalyzed: list[str] = []
    await dispatch_fired_trigger_actions(checker, trig, "EURUSD", SimpleNamespace(), reanalyzed)
    checker._execution_service.execute_preplanned_order.assert_not_awaited()
    assert reanalyzed == ["EURUSD"] and spawned == ["EURUSD"]
    assert 0 not in checker._uncertain_trigger_ids

    checker.validate_trigger_with_decision_model = AsyncMock(return_value={"invalidation_risk_uncertain": True})
    await validate_non_exit_trigger_with_decision_model(checker, trig, SimpleNamespace())
    assert 0 in checker._uncertain_trigger_ids
    checker.validate_trigger_with_decision_model = AsyncMock(return_value={"invalidation_risk_uncertain": False})
    await validate_non_exit_trigger_with_decision_model(checker, trig, SimpleNamespace())
    assert 0 not in checker._uncertain_trigger_ids


@pytest.mark.asyncio
async def test_triage_and_portfolio_synthesis_uncertainty_guards() -> None:
    class _TriageClient:
        async def classify_json(self, **_kw: Any) -> dict[str, Any]:
            return {
                "c1_action": "PROMOTE_TIER2",
                "c1_priority": 95,
                "_score_spread_confidences": {"c1_priority": 0.30},
                "_confidences": {"c1_action": 0.90},
            }

    out = await triage_scanner_candidates(
        [{"symbol": "EURUSD", "edge_score": 55.0}],
        client=_TriageClient(),
    )
    promoted = out["promoted"]
    assert len(promoted) == 1
    assert promoted[0]["triage_priority"] == 55.0
    assert promoted[0]["triage_priority_uncertain"] is True

    class _CrowdClient:
        async def classify_json(self, **_kw: Any) -> dict[str, Any]:
            return {
                "has_hidden_thematic_crowding": False,
                "_noul_probs": {"has_hidden_thematic_crowding": 0.20},
                "crowding_scale_tier": 0,
                "_score_spread_confidences": {"crowding_scale_tier": 0.30},
            }

    crowd = await pretriage_portfolio_crowding_with_decision_model(
        [{"symbol": "EURUSD"}, {"symbol": "GBPUSD"}],
        corr_context=["EURUSD-GBPUSD: 0.85"],
        market_regime="NORMAL",
        settings={},
        client=_CrowdClient(),
    )
    assert crowd is not None and crowd["recommended_scale_cap"] == 0.75

    class _CrowdNoSpreadClient:
        async def classify_json(self, **_kw: Any) -> dict[str, Any]:
            return {
                "has_hidden_thematic_crowding": False,
                "_noul_probs": {"has_hidden_thematic_crowding": 0.20},
                "crowding_scale_tier": 0,
            }

    crowd_ok = await pretriage_portfolio_crowding_with_decision_model(
        [{"symbol": "EURUSD"}, {"symbol": "GBPUSD"}],
        corr_context=["EURUSD-GBPUSD: 0.85"],
        market_regime="NORMAL",
        settings={},
        client=_CrowdNoSpreadClient(),
    )
    assert crowd_ok is not None and crowd_ok["recommended_scale_cap"] == 1.0
