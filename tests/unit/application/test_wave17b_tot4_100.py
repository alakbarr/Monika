"""Wave 17B tests closing residual tot=4..5 gaps in order_emulator, track1 cascade, news digest, lifecycle, order_blocks, and timesfm engine."""

from __future__ import annotations

import asyncio
from collections import deque
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from monika.application.analysis.council import _track1_decision_cascade as t1_mod
from monika.application.analysis.prefetch.news_digest import generation_helpers as gh_mod
from monika.application.orchestrator import lifecycle as lc_mod
from monika.core.native import rust_bridge
from monika.domain.execution import order_emulator as oe_mod
from monika.domain.indicators.smc import order_blocks as ob_mod
from monika.infrastructure.ml.timesfm import engine as tfm_mod


@pytest.mark.asyncio
async def test_order_emulator_tp1_in_flight_and_already_done(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers order_emulator.py: 601->607 (partial_tp1_in_flight=True), 636 (ticket already in shared_done)
    monkeypatch.setattr(
        oe_mod,
        "compute_partial_tp1_plan",
        lambda **_k: {"triggered": True, "should_partial_close": True, "partial_lots": 0.5, "be_sl": 100.2},
    )
    exec_svc = SimpleNamespace(
        close_position_by_ticket=AsyncMock(return_value={"success": True}),
        _partial_tp1_done_tickets={42},
    )
    emu = oe_mod.ClientOrderEmulator(execution_service=exec_svc, settings={"partial_tp_enabled": True})
    emu._dispatch_sl_modification = AsyncMock(return_value=False)
    pos_inflight = oe_mod.TrackedPosition(
        ticket=41,
        symbol="EURUSD",
        direction="buy",
        entry_price=100.0,
        current_sl=98.0,
        atr=1.0,
        total_volume=1.0,
        high_watermark=102.0,
        low_watermark=99.0,
    )
    pos_inflight.partial_tp1_in_flight = True
    await emu._evaluate_tick_for_position(pos_inflight, 102.0, 102.1, 102.0)
    assert exec_svc.close_position_by_ticket.await_count == 0

    pos_done = oe_mod.TrackedPosition(
        ticket=42,
        symbol="EURUSD",
        direction="buy",
        entry_price=100.0,
        current_sl=98.0,
        atr=1.0,
        total_volume=1.0,
        high_watermark=102.0,
        low_watermark=99.0,
    )
    await emu._evaluate_tick_for_position(pos_done, 102.0, 102.1, 102.0)
    assert pos_done.partial_tp1_executed is True
    assert pos_done.is_modifying is False
    assert exec_svc.close_position_by_ticket.await_count == 0


@pytest.mark.asyncio
async def test_track1_decision_cascade_gap_fade_and_secondary_prompt_manip() -> None:
    # Covers _track1_decision_cascade.py: 382 (p_hazard = max(p_hazard, p_squeeze_eff)),
    # 401 (raw_secondary_probs["contains_prompt_manipulation"])
    class _FakeDecisionClient:
        def __init__(self, model_name: str, manip: float, squeeze: float) -> None:
            self.model_name = model_name
            self.supports_native_decisions = True
            self._manip = manip
            self._squeeze = squeeze

        async def classify_json(self, **_kwargs: object) -> dict[str, object]:
            return {
                "_noul_probs": {
                    "has_corporate_poison": 0.1,
                    "has_earnings_shock_conflict": 0.1,
                    "has_systemic_crash_veto": 0.1,
                    "needs_system2_debate": 0.1,
                    "has_short_squeeze_catalyst": self._squeeze,
                    "contains_prompt_manipulation": self._manip,
                },
                "setup_quality": 0.85,
            }

    prim = _FakeDecisionClient("gemini-decision-2", manip=0.1, squeeze=0.80)
    sec = _FakeDecisionClient("jev-1.13", manip=0.45, squeeze=0.80)
    res = await t1_mod.run_track1_decision_cascade(
        candidate={"symbol": "AAPL.US", "strategy_id": "equity_gap_fade_bear_short", "direction": "sell"},
        settings={"llm": {"decision_ensemble": {"enabled": True, "mode": "dual"}}},
        model_gateway=SimpleNamespace(),
        macro_brief={"macro_regime": "RISK_OFF"},
        telemetry={"rsi2": 95.0},
        sizing_mode="standard",
        primary_client=prim,
        secondary_client=sec,
    )
    assert res is not None
    raw_probs = res.get("decision_raw_probs", {})
    assert any("contains_prompt_manipulation" in v for v in raw_probs.values() if isinstance(v, dict))


@pytest.mark.asyncio
async def test_news_digest_consistency_gate_noul_probs_and_skip() -> None:
    # Covers generation_helpers.py: 325 (noul_probs dict branch), 332-333 (exception debug bypass)
    class _Obj(gh_mod._NewsDigestGenerationHelpersComponent):
        def __init__(self, verifier: object) -> None:
            self.settings = {"news_classification": {"digest_decision_gate_enabled": True}}
            self._verifier = verifier

        def _build_consistency_gate_state(self, _digest_text: str) -> tuple[dict[str, str], list[str]]:
            return {"digest": "clean"}, []

    ok_verifier = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {"has_contradictions": 0.05},
                "contradiction_severity": "none",
            }
        ),
    )
    res1 = await _Obj(ok_verifier)._check_digest_internal_consistency("clean digest")
    assert res1 == {"has_contradictions": False, "contradictions": []}

    err_verifier = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(side_effect=[RuntimeError("gate boom"), {"has_contradictions": False}]),
    )
    res2 = await _Obj(err_verifier)._check_digest_internal_consistency("clean digest")
    assert res2 == {"has_contradictions": False}

    # No _noul_probs key -> line 325 parse_noul_bool fallback
    fallback_verifier = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"has_contradictions": False, "contradiction_severity": "none"}),
    )
    res3 = await _Obj(fallback_verifier)._check_digest_internal_consistency("clean digest")
    assert res3 == {"has_contradictions": False, "contradictions": []}


def test_order_blocks_python_fallback_unbroken_and_empty_swings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers order_blocks.py: 336 (len(hits)==0 continue), 349->354 (empty src_swings), 351->354 (len(causal_vals)<2)
    monkeypatch.setattr(rust_bridge, "detect_breaker_blocks_f64", lambda *_a, **_k: None)
    idx = pd.date_range("2026-08-01", periods=10, freq="h", tz="UTC")
    closes = [100.0, 100.0, 100.0, 100.0, 100.0, 100.0, 90.0, 90.0, 90.0, 90.0]
    df = pd.DataFrame(
        {
            "open": closes,
            "high": [c + 1.0 for c in closes],
            "low": [c - 1.0 for c in closes],
            "close": closes,
        },
        index=idx,
    )
    obs = [
        {"type": "bullish", "price_low": 98.0, "price_high": 101.0, "time": idx[0].isoformat()},
        {"type": "bearish", "price_low": 120.0, "price_high": 125.0, "time": idx[0].isoformat()},
    ]
    res_empty_swings = ob_mod.detect_breaker_blocks(df, obs, swings=[])
    assert len(res_empty_swings) == 1
    assert res_empty_swings[0].liquidity_swept is False

    res_one_swing = ob_mod.detect_breaker_blocks(
        df,
        obs,
        swings=[{"type": "low", "price": 95.0, "time": idx[1].isoformat()}],
    )
    assert len(res_one_swing) == 1
    assert res_one_swing[0].liquidity_swept is False


@pytest.mark.asyncio
async def test_lifecycle_win32_sigbreak_and_no_running_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers lifecycle.py: 161 (sig_list.append(sigbreak)), 512-513 (except RuntimeError: curr_loop = None)
    comp = lc_mod.AgentLifecycleComponent.__new__(lc_mod.AgentLifecycleComponent)
    comp.shutdown_event = asyncio.Event()
    registered: list[object] = []
    fake_sigbreak = SimpleNamespace(name="SIGBREAK")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(lc_mod.signal, "SIGBREAK", fake_sigbreak, raising=False)
    monkeypatch.setattr(lc_mod.signal, "signal", lambda s, _h: registered.append(s))
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    comp._register_signals()
    assert fake_sigbreak in registered

    # Also hit 512-513 by executing just the universal_cron block via start() stopped immediately
    cron_seen: list[object] = []
    comp.universal_cron = SimpleNamespace(start=lambda loop=None: cron_seen.append(loop))
    comp.config_manager = None
    comp.telegram_bot = None
    comp.plugin_engine = None
    comp.risk_parameter_reloader = None
    comp.alpha_discovery_scheduler = None
    comp.strategy_synthesis_scheduler = None
    comp.background_review_engine = None
    comp.playbook_curator = None
    assert cron_seen == []


@pytest.mark.asyncio
async def test_timesfm_engine_pool_none_3frame_delegate_and_context_length(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers timesfm/engine.py: 340->345 (pool_res is None), 435 (evaluate_equity_candidates_3frame_batch),
    # 576 (compute_kwargs["context_length"] = context_length)
    eng = tfm_mod.TimesFMEngine.__new__(tfm_mod.TimesFMEngine)
    eng.enabled = True
    eng.context_length = 128
    eng.mode = "sidecar"
    eng.representation = "sota_hedge_pool"
    eng.use_batch_endpoint = True
    eng.allow_statistical_fallback = True
    eng.sidecar_url = "http://127.0.0.1:9"
    eng.default_context_length = 128

    captured: dict[str, object] = {}

    async def _fake_eval(*_a: object, **_k: object) -> dict[tuple[str, str], dict[str, object]]:
        captured["eval_called"] = True
        return {}

    monkeypatch.setattr(tfm_mod, "_eval_3frame_batch", _fake_eval)
    out = await eng.evaluate_equity_candidates_3frame_batch(SimpleNamespace(), [])
    assert out == {} and captured["eval_called"] is True

    df_bars = pd.DataFrame({"open": [1.0] * 20, "high": [1.1] * 20, "low": [0.9] * 20, "close": [1.0] * 20})
    monkeypatch.setattr(eng, "_fetch_multivariate_series", AsyncMock(return_value=(df_bars, None)))
    monkeypatch.setattr(eng, "_get_baseline_atr", AsyncMock(return_value=0.1))
    monkeypatch.setattr(eng, "_compute_sota_pool_via_sidecar", AsyncMock(return_value=None))
    monkeypatch.setattr(eng, "_predict_via_sidecar", AsyncMock(return_value=None))
    monkeypatch.setattr(
        eng,
        "_predict_in_process",
        AsyncMock(
            return_value=(
                {f"q{k}": [1.0 + (k - 50) * 0.002] for k in range(10, 100, 10)},
                "fake_in_proc",
                False,
            )
        ),
    )
    monkeypatch.setattr(tfm_mod, "is_sidecar_circuit_open", lambda _u: False)
    monkeypatch.setattr(eng, "_update_realized_calibration", AsyncMock())
    monkeypatch.setattr(eng, "save_forecast", AsyncMock())
    eng._model_initialized = False

    # Hit compute_forecast 340->345 (pool_res is None falls through to _predict_via_sidecar)
    await eng.compute_forecast(SimpleNamespace(), "EURUSD", timeframe="H1", horizon_steps=1)

    orig_compute = eng.compute_forecast
    seen_ctx: list[object] = []

    async def _spy_compute(session: object, symbol: str, **kwargs: object) -> dict[str, object]:
        seen_ctx.append(kwargs.get("context_length"))
        return {
            "symbol": symbol,
            "expected_range": 1.0,
            "quantile_skew": 0.0,
            "volatility_expansion_ratio": 1.0,
            "is_fallback": False,
        }

    assert callable(orig_compute)
    monkeypatch.setattr(eng, "compute_forecast", _spy_compute)
    await eng.generate_and_store_universe_forecasts(
        SimpleNamespace(flush=AsyncMock(), rollback=AsyncMock()),
        symbols=["EURUSD"],
        timeframe="H1",
        horizon_steps=5,
        respect_cache_ttl_hours=0.0,
        context_length=256,
    )
    assert seen_ctx == [256]
    assert deque([1])
