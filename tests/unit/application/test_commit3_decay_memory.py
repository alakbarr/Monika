"""Unit tests for Commit 3 Batch 3B-2: decay partitioning, visual graduation, overlay, memory loops."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.memory import negative_constraint_generator as ncg_mod
from monika.application.analysis.memory import progressive_loader as pl_mod
from monika.application.analysis.memory import reflector as ref_mod
from monika.application.analysis.memory.visual_graduation_evaluator import (
    ACTIVE_MODE,
    SHADOW_MODE,
    evaluate_visual_graduation,
)
from monika.application.analysis.strategies.decay_monitor import (
    QUARANTINED_STRATEGY_IDS,
    DecayState,
    StrategyDecayMonitor,
)
from monika.application.scheduler import position_exit_reviewer as per_mod


def test_decay_monitor_strict_paper_live_partition_and_dedupe() -> None:
    mon = StrategyDecayMonitor()
    mon.seed_custom_strategy("Alpha_Edge", is_paper=False, live_certified=True)
    mon.seed_custom_strategy("alpha_edge", is_paper=True, live_certified=False)

    # Paper losses MUST NOT bleed into live state
    for idx in range(25):
        mon.record_trade_outcome(
            "ALPHA_EDGE ",
            win=False,
            is_paper=True,
            profit=-10.0,
            trade_key=f"p-{idx}",
        )
    assert mon.get_state("alpha_edge", is_paper=True) in (DecayState.DECAYED, DecayState.DISABLED)
    assert mon.get_state("alpha_edge", is_paper=False) == DecayState.ACTIVE
    assert mon.is_tradeable("alpha_edge", is_paper=False) is True
    assert mon.is_live_ready("alpha_edge", is_paper=False) is True
    assert mon.get_risk_multiplier("alpha_edge", is_paper=False) == pytest.approx(1.0)
    assert mon.get_risk_multiplier("alpha_edge", is_paper=True) <= 0.5

    # Duplicate trade_key MUST NOT double-count
    before = mon.get_health("dedupe_strat", is_paper=True)
    assert before.paper_trades_count == 0
    mon.record_trade_outcome("dedupe_strat", win=True, is_paper=True, profit=2.0, trade_key="dup-1")
    mon.record_trade_outcome("dedupe_strat", win=True, is_paper=True, profit=2.0, trade_key="dup-1")
    assert mon.get_health("dedupe_strat", is_paper=True).paper_trades_count == 1
    assert mon.is_monitored("dedupe_strat", is_paper=False) is False

    # Live losses MUST NOT bleed into paper state
    for idx in range(20):
        mon.record_trade_outcome("dedupe_strat", win=False, is_paper=False, profit=-5.0, trade_key=f"l-{idx}")
    assert mon.get_state("dedupe_strat", is_paper=False) in (DecayState.DECAYED, DecayState.DISABLED)
    assert mon.get_state("dedupe_strat", is_paper=True) == DecayState.ACTIVE

    # Round-trip serialization preserves both partitions + handles legacy key
    payload = mon.to_dict()
    payload["legacy_strat"] = {"strategy_id": "legacy_strat", "state": "monitoring", "is_paper": True}
    restored = StrategyDecayMonitor()
    restored.from_dict(payload)
    assert restored.get_state("alpha_edge", is_paper=False) == DecayState.ACTIVE
    assert restored.get_state("alpha_edge", is_paper=True) in (DecayState.DECAYED, DecayState.DISABLED)
    assert restored.get_state("legacy_strat", is_paper=True) == DecayState.MONITORING
    assert "alpha_edge" in restored.strategies

    # Quarantine always wins across both partitions
    q_id = next(iter(QUARANTINED_STRATEGY_IDS)) if QUARANTINED_STRATEGY_IDS else None
    if q_id:
        assert mon.get_state(q_id, is_paper=False) == DecayState.DISABLED
        assert mon.get_risk_multiplier(q_id, is_paper=True) == 0.0


def test_visual_graduation_evaluator_full_branch_matrix() -> None:
    good = {
        "track_n": 100,
        "sleeve_n": 25,
        "ece": 0.06,
        "bss_lower_ci": 0.01,
        "rank_ic_60d": 0.02,
    }

    # Owner approval gate (shadow & active revert)
    r_no_flag = evaluate_visual_graduation(good, visual_conviction_auto_promote_approved=False)
    assert r_no_flag.mode == SHADOW_MODE and not r_no_flag.promoted and not r_no_flag.reverted
    assert r_no_flag.reasons == ("owner_approval_required",)

    r_flag_rev = evaluate_visual_graduation(
        good, current_mode=ACTIVE_MODE, visual_conviction_auto_promote_approved=False
    )
    assert r_flag_rev.mode == SHADOW_MODE and r_flag_rev.reverted is True

    # Missing/non-mapping metrics
    r_none = evaluate_visual_graduation(None, visual_conviction_auto_promote_approved=True)
    assert r_none.mode == SHADOW_MODE and r_none.reasons == ("metrics_missing",)

    # Invalid / NaN / Inf / bool / fractional / negative metrics
    bad_cases = [
        {**good, "track_n": True},
        {**good, "track_n": 100.5},
        {**good, "track_n": -1},
        {**good, "sleeve_n": math.nan},
        {**good, "ece": -0.01},
        {**good, "ece": math.inf},
        {**good, "bss_lower_ci": math.nan},
        {**good, "rank_ic_60d": "0.1"},
    ]
    for case in bad_cases:
        res = evaluate_visual_graduation(case, visual_conviction_auto_promote_approved=True)
        assert res.mode == SHADOW_MODE and not res.promoted

    # Insufficient sample sizes
    r_small = evaluate_visual_graduation(
        {**good, "track_n": 99, "sleeve_n": 24},
        current_mode=ACTIVE_MODE,
        visual_conviction_auto_promote_approved=True,
    )
    assert r_small.mode == SHADOW_MODE and r_small.reverted is True
    assert set(r_small.reasons) == {"insufficient_track_n", "insufficient_sleeve_n"}

    # Shadow promotion failures
    r_fail = evaluate_visual_graduation(
        {**good, "ece": 0.061, "bss_lower_ci": 0.0, "rank_ic_60d": 0.0},
        visual_conviction_auto_promote_approved=True,
    )
    assert r_fail.mode == SHADOW_MODE and not r_fail.promoted and not r_fail.reverted
    assert set(r_fail.reasons) == {
        "ece_above_threshold",
        "bss_lower_ci_non_positive",
        "rank_ic_60d_non_positive",
    }

    # Exact promotion pass
    r_pass = evaluate_visual_graduation(good, visual_conviction_auto_promote_approved=True)
    assert r_pass.mode == ACTIVE_MODE and r_pass.promoted is True and r_pass.reverted is False
    assert r_pass.reasons == ("oos_graduation_passed",)

    # Active hysteresis hold inside band
    r_hold = evaluate_visual_graduation(
        {**good, "ece": 0.075, "bss_lower_ci": -0.005, "rank_ic_60d": -0.005},
        current_mode=ACTIVE_MODE,
        visual_conviction_auto_promote_approved=True,
    )
    assert r_hold.mode == ACTIVE_MODE and r_hold.promoted is True and r_hold.reverted is False
    assert r_hold.reasons == ("hysteresis_hold",)

    # Active hysteresis revert past bounds
    r_rev = evaluate_visual_graduation(
        {**good, "ece": 0.081, "bss_lower_ci": -0.01, "rank_ic_60d": -0.01},
        current_mode=ACTIVE_MODE,
        visual_conviction_auto_promote_approved=True,
    )
    assert r_rev.mode == SHADOW_MODE and r_rev.promoted is False and r_rev.reverted is True
    assert set(r_rev.reasons) == {
        "ece_hysteresis_breach",
        "bss_lower_ci_hysteresis_breach",
        "rank_ic_60d_hysteresis_breach",
    }


def test_progressive_playbook_loader_runtime_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    static_skills = tmp_path / "skills"
    runtime_skills = tmp_path / "runtime_skills"
    (static_skills / "trading" / "playbooks").mkdir(parents=True)
    (static_skills / "crystallized").mkdir(parents=True)
    (runtime_skills / "crystallized").mkdir(parents=True)

    (static_skills / "crystallized" / "xauusd.md").write_text(
        "---\nname: XAUUSD Static\ndescription: static desc\nstatus: active\n---\nSTATIC_BODY",
        encoding="utf-8",
    )
    (runtime_skills / "crystallized" / "xauusd.md").write_text(
        "---\nname: XAUUSD Runtime\ndescription: runtime desc\nstatus: active\n---\nRUNTIME_BODY",
        encoding="utf-8",
    )
    (static_skills / "crystallized" / "eurusd.md").write_text(
        "---\nname: EURUSD Static\ndescription: fallback\nstatus: active\n---\nEUR_STATIC",
        encoding="utf-8",
    )

    monkeypatch.setattr(pl_mod, "get_skills_dir", lambda: static_skills)
    monkeypatch.setattr(pl_mod, "get_runtime_skills_dir", lambda: runtime_skills)

    loader = pl_mod.ProgressiveMemoryLoader()
    assert loader.get_level1_playbook("XAUUSD") == (
        "---\nname: XAUUSD Runtime\ndescription: runtime desc\nstatus: active\n---\nRUNTIME_BODY"
    )
    assert "EUR_STATIC" in (loader.get_level1_playbook("EURUSD") or "")

    idx = loader.get_level0_index()
    assert "XAUUSD Runtime" in idx
    assert "XAUUSD Static" not in idx
    assert "EURUSD Static" in idx

    # Explicit base_dir keeps backward compatibility without reading runtime overlay
    custom_loader = pl_mod.ProgressivePlaybookLoader(base_dir=str(static_skills / "trading"))
    assert "STATIC_BODY" in (custom_loader.get_level1_playbook("XAUUSD") or "")


@pytest.mark.asyncio
async def test_negative_constraint_generator_includes_live_paper_and_factor_stats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_mem = SimpleNamespace(get_recent_reflections=AsyncMock(return_value=[]))
    factor_stats = {
        "XAUUSD_fvg_chase": {"failures": 4, "total": 5},
        "XAUUSD_noise_low_n": {"failures": 2, "total": 2},
        "EURUSD_other_sym": {"failures": 5, "total": 5},
    }
    fake_ana = SimpleNamespace(
        get_paper_trades=AsyncMock(return_value=[]),
        get_closed_positions=AsyncMock(
            return_value=[{"pnl": -50.0, "holding_hours": 0.25, "exit_reason": "stop_loss"}]
        ),
        get_system_config=AsyncMock(return_value=json.dumps(factor_stats)),
    )
    monkeypatch.setattr(ncg_mod, "get_memory_store_port", lambda _s: fake_mem)
    monkeypatch.setattr(ncg_mod, "get_analysis_data_port", lambda _s: fake_ana)

    constraints = await ncg_mod.NegativeConstraintGenerator.generate_negative_constraints_from_losses(
        session=object(),
        symbol="XAUUSD",
        max_constraints=3,
    )
    assert any("[SL_TOO_TIGHT]" in c for c in constraints)
    assert any("[FACTOR_FAILURE]" in c and "fvg_chase" in c for c in constraints)
    assert not any("noise_low_n" in c or "other_sym" in c for c in constraints)


@pytest.mark.asyncio
async def test_reflector_persists_scorecard_and_visual_graduation_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kv: dict[str, str] = {
        "visual_graduation_metrics": json.dumps(
            {
                "track_n": 120,
                "sleeve_n": 30,
                "ece": 0.04,
                "bss_lower_ci": 0.02,
                "rank_ic_60d": 0.03,
            }
        )
    }

    async def _get_cfg(key: str) -> str | None:
        return kv.get(key)

    async def _set_cfg(key: str, val: str) -> None:
        kv[key] = val

    fake_ana = SimpleNamespace(get_system_config=_get_cfg, set_system_config=_set_cfg)
    monkeypatch.setattr(ncg_mod, "get_analysis_data_port", lambda _s: fake_ana)

    settings = {
        "trading": {"paper_trading": {"enabled": True}},
        "analysis": {"zoma_visual_auditor": {"visual_conviction_auto_promote_approved": False}},
    }
    reflector = ref_mod.TradeReflector(settings=settings)
    refl = SimpleNamespace(market_regime="strong_trend", was_profitable=True)
    await reflector._persist_post_reflection_telemetry(session=object(), reflection_id=1, reflection=refl)

    card = json.loads(kv["regime_performance_scorecard"])
    assert card["strong_trend"]["paper"]["wins"] == 1
    assert card["strong_trend"]["paper"]["win_rate"] == 1.0

    # Without owner flag, status MUST remain shadow_telemetry even when metrics pass
    grad_status = json.loads(kv["visual_graduation_status"])
    assert grad_status["mode"] == SHADOW_MODE
    assert "owner_approval_required" in grad_status["reasons"]


@pytest.mark.asyncio
async def test_position_exit_reviewer_staleness_guard_and_readonly_advisory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 23, 6, 0, 0, tzinfo=timezone.utc)
    stale_bar_ts = now - timedelta(minutes=20)
    monkeypatch.setattr(per_mod.clock, "now", lambda: now)

    sent_warnings: list[str] = []
    close_mock = AsyncMock()
    decision_client = SimpleNamespace(classify_json=AsyncMock(return_value={"exit_urgency": "low"}))

    class _FakeTx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_args: Any) -> bool:
            return False

    fake_store = SimpleNamespace(get_latest_price_bar=AsyncMock(return_value=(2650.0, stale_bar_ts)))
    fake_provider = SimpleNamespace(resolve_client_for_role=lambda *_a, **_kw: decision_client)
    fake_notifier = SimpleNamespace(send_warning=AsyncMock(side_effect=lambda msg: sent_warnings.append(msg)))

    def _resolve_port(name: str, *_args: Any) -> Any:
        return fake_provider if name == "model_provider_port" else fake_notifier

    monkeypatch.setattr(per_mod, "_risk_store", lambda: fake_store)
    monkeypatch.setattr(per_mod, "get_session", lambda **_kw: _FakeTx())
    monkeypatch.setattr("monika.core.container.resolve_port", _resolve_port)

    per_asset = SimpleNamespace(run_one=AsyncMock(return_value={"decision": "avoid", "rationale": "Black-swan event"}))
    exec_svc = SimpleNamespace(
        close_position_by_ticket=close_mock,
        mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[])),
    )
    reviewer = per_mod.PositionExitReviewer(
        settings={
            "trading": {"paper_trading": {"enabled": False}, "position_review": {"auto_close_on_invalidation": True}}
        },
        per_asset_stage=per_asset,
        execution_service=exec_svc,
    )
    pos = SimpleNamespace(
        id=9,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2600.0,
        current_price=None,
        sl=2580.0,
        tp=2700.0,
        opened_at=now - timedelta(hours=6),
        mt5_ticket=123456,
        is_paper=False,
        trailing_override_json=None,
        source_strategy_id=None,
    )

    out = await reviewer._review_single_position(pos)
    # 20-minute stale bar MUST reject prescreen skip and run Stage 2
    decision_client.classify_json.assert_not_called()
    per_asset.run_one.assert_awaited_once()
    # Read-only Black-Swan advisory MUST NEVER auto-close live order
    close_mock.assert_not_called()
    assert out["action"] == "advisory_only"
    assert out["auto_closed"] is False
    assert out["is_paper"] is False
    assert len(sent_warnings) == 1
    assert "read-only advisory" in sent_warnings[0]
