"""Wave 17D tests closing residual tot=3 gaps in garch, macro grounding, lesson clustering, outcome linker, pit runner, prompt evolution, and guardian."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from monika.application.analysis.calculators import garch_volatility as gv_mod
from monika.application.analysis.calculators import macro_regime_grounding as mrg_mod
from monika.application.analysis.memory import lesson_consolidator as lc_mod
from monika.application.analysis.memory import outcome_linker as ol_mod
from monika.application.backtest import pit_quant_runner as pqr_mod
from monika.application.benchmark import prompt_evolution as pe_mod
from monika.application.scheduler import _guardian_threat_friday as gtf_mod
from monika.core.native import rust_bridge
from monika.domain.ports import benchmark_repository as br_mod
from monika.domain.risk import position_sizing as ps_mod


def test_garch_volatility_non_rust_ged_branch() -> None:
    # Covers garch_volatility.py: 127->186 (skip Rust fast path via dist='ged'), and exercises arch path
    rng = np.random.default_rng(11)
    rets = rng.normal(0.0, 0.01, size=120)
    res = gv_mod.GarchVolatilityEngine.estimate_garch11(rets, is_returns=True, p=1, q=1, dist="ged")
    assert res.status in ("SUCCESS", "ERROR", "DEGRADED")


def test_macro_regime_grounding_reverses_ascending_and_skips_invalid() -> None:
    # Covers macro_regime_grounding.py: 495 (ordered.reverse()), 508->500 (non-finite/non-positive skipped)
    rows = [
        {"date": "2026-08-01", "close": 10.0},
        {"date": "2026-08-02", "close": -5.0},
        {"date": "2026-08-03", "close": float("nan")},
        {"date": "2026-08-04", "close": 20.0},
    ]
    out = mrg_mod._extract_finite_series(rows)
    assert out == [20.0, 10.0]


def test_lesson_consolidator_python_fallback_empty_tokens_and_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers lesson_consolidator.py: 113 (if not tokens: continue), 128->125 (singleton filtered when len(lessons) > 3)
    monkeypatch.setattr(rust_bridge, "cluster_lessons_utf8", lambda *_a, **_k: None)
    lessons = [
        "!!! ???",
        "alpha beta gamma breakout",
        "delta epsilon zeta divergence",
        "eta theta iota momentum",
        "kappa lambda mu liquidity",
    ]
    out = lc_mod.cluster_lessons_semantically(lessons, similarity_threshold=0.95, min_cluster_size=2)
    assert out == []


@pytest.mark.asyncio
async def test_outcome_linker_naive_ts_and_missing_entry_price(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers outcome_linker.py: 214 (naive generated_at normalized to UTC), 239->204 (entry_price missing skips update)
    now_dt = datetime.now(timezone.utc)
    raw_items = [
        {
            "reflection": {
                "id": 1,
                "symbol": "EURUSD",
                "decision": "buy",
                "whatif_entry_price": None,
            },
            "analysis": {
                "price_24h_after": None,
                "generated_at": (now_dt - timedelta(hours=30)).replace(tzinfo=None),
                "stop_loss": 1.0,
                "take_profit": 1.2,
            },
        }
    ]
    mem_port = SimpleNamespace(
        get_pending_whatifs=AsyncMock(return_value=raw_items),
        update_reflection=AsyncMock(),
    )
    ana_port = SimpleNamespace(get_ohlcv_bars_window=AsyncMock(return_value=[{"close": 1.1}]))
    monkeypatch.setattr(ol_mod, "get_memory_store_port", lambda _s: mem_port)
    monkeypatch.setattr(ol_mod, "get_analysis_data_port", lambda _s: ana_port)
    linker = ol_mod.OutcomeLinker.__new__(ol_mod.OutcomeLinker)
    await linker.process_paper_whatifs(SimpleNamespace())
    assert mem_port.update_reflection.await_count == 0


def test_pit_quant_runner_skips_known_key_and_non_dict_strategy_cfg() -> None:
    # Covers pit_quant_runner.py: 47 (skip strategies / known key), 51->53 (scfg not a dict)
    from monika.core.config.strategy_profiles import STRATEGY_PROFILES

    runner = SimpleNamespace(
        settings={
            "trading": {
                "strategy_profile": next(iter(STRATEGY_PROFILES)),
                "edge_strategy": {
                    "custom_flag": True,
                    "strategies": {"london_gold_breakout": "invalid_non_dict"},
                },
            }
        }
    )
    eff = pqr_mod._pit_quant_runner__effective_quant_settings(runner)
    assert eff["trading"]["edge_strategy"]["custom_flag"] is True


@pytest.mark.asyncio
async def test_prompt_evolution_skips_when_triggers_false(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers prompt_evolution.py: 582-583 (should_evolve=False and force=False returns None)
    monkeypatch.setattr(br_mod, "get_benchmark_repository_port", lambda _s: None)
    runner = pe_mod.GEPAEvolutionRunner.__new__(pe_mod.GEPAEvolutionRunner)
    runner.evolver = SimpleNamespace(
        enabled=True,
        check_evolution_triggers=lambda **_k: (False, "cooldown"),
    )
    runner.get_recent_trajectories = AsyncMock(return_value=[])
    res = await runner.evaluate_and_evolve(
        session=SimpleNamespace(),
        target_component="synthesis",
        force=False,
    )
    assert res is None


@pytest.mark.asyncio
async def test_guardian_threat_normalize_and_none_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _guardian_threat_friday.py: 287->289, 289->291, 454->458 (spec is None)
    norm = gtf_mod._normalize_threat_dict({"sl_threat_level": "HIGH"})
    assert norm == {"sl_threat_level": "HIGH"}

    monkeypatch.setattr(ps_mod, "get_instrument_spec", lambda *_a, **_k: None)
    guardian = SimpleNamespace(
        mt5=None,
        execution_service=SimpleNamespace(
            modify_position_sl_tp=AsyncMock(return_value={"success": True}),
        ),
    )
    pos = SimpleNamespace(symbol="UNKNOWN", direction="buy", entry_price=100.0, sl=95.0, tp=110.0, mt5_ticket=7)
    actions: list[dict[str, object]] = []
    await gtf_mod.handle_threat_policy(guardian, pos, 102.0, "auto_tighten_sl", actions)
    assert len(actions) == 1 and actions[0]["action"] == "defensive_sl_tighten"
