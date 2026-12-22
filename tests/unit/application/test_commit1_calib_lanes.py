"""Commit 1 verification tests for w1-calib-lanes (calibration sign-inversion, N>=50, Track 1 cascade, isolated lanes, 4-bucket cost, profile applicator)."""

from __future__ import annotations

import asyncio
from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
import yaml

from monika.application.analysis.council import (
    _track1_decision_cascade as t1_mod,
    cognitive_strategy_auditor as csa_mod,
)
from monika.application.analysis.strategies import decay_monitor as dm_mod
from monika.application.analysis.validators import chart_visual_auditor as cva_mod
from monika.application.calibration.decision_calibrator import (
    DecisionCalibratorEntry,
    get_decision_calibrator,
    record_closed_trade_decision_outcomes,
    record_live_closed_position_learning,
    reset_decision_calibrator,
)
from monika.core.config.profile_applicator import (
    NATIVE_DECISION_MODEL_CHAIN,
    ProfileApplicator,
    _DECISION_MICRO_ROLES,
)
from monika.core.primitives.decision_ensemble import (
    FACTUAL_HAZARD_DECISION_KEYS,
    RollingBrierTracker,
    resolve_calibration_target,
)
from monika.infrastructure.database._cost_tracker_buckets import (
    COST_BUCKETS,
    build_bucket_sql_filter,
    get_general_budget_roles,
    get_quant_audit_budget_roles,
    resolve_bucket_for_usage,
    resolve_bucket_limits,
)
from monika.infrastructure.database.cost_tracker import CostTracker
from monika.infrastructure.database.models import SystemConfig, TokenUsageLog
from monika.infrastructure.providers.circuit_breaker import (
    QUANT_PRIORITY_ROLES,
    QUANT_TRACK1_DEADLINE_SECONDS,
    QUANT_TRACK2_DEADLINE_SECONDS,
    ProviderCircuitBreaker,
    get_quant_deadline_seconds,
    resolve_circuit_lane,
)
from monika.infrastructure.providers.failover.cooldown_state import (
    compute_per_model_timeout,
    is_quant_audit_role,
    resolve_budget_bucket,
)


def test_sign_inversion_factual_hazard_keys() -> None:
    """sl_wick_trap and severe_chop_whipsaw must be excluded from outcome calibration targets."""
    assert "sl_wick_trap" in FACTUAL_HAZARD_DECISION_KEYS
    assert "severe_chop_whipsaw" in FACTUAL_HAZARD_DECISION_KEYS
    assert resolve_calibration_target("sl_wick_trap", 1) is None
    assert resolve_calibration_target("sl_wick_trap", 0) is None
    assert resolve_calibration_target("severe_chop_whipsaw", 1) is None
    assert resolve_calibration_target("severe_chop_whipsaw", 0) is None

    reset_decision_calibrator()
    cal = get_decision_calibrator()
    brier = RollingBrierTracker()
    recorded = record_closed_trade_decision_outcomes(
        cal,
        brier,
        {
            "decision_model": "gemini-decision-2",
            "decision_task_role": "track2_zoma_visual",
            "decision_probs": {
                "sl_wick_trap": 0.12,
                "severe_chop_whipsaw": 0.08,
            },
        },
        y_win=1,
    )
    assert recorded is False
    assert brier.get_brier("gemini-decision-2", "track2_zoma_visual", min_samples=1) is None


@pytest.mark.asyncio
async def test_calibrator_min_samples_50_and_verified_close_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """refit_all_from_observations enforces N>=50; live close learning requires claimed_close and ok status."""
    reset_decision_calibrator()
    cal = get_decision_calibrator()
    for i in range(40):
        cal.record_observation(
            "gemini-decision-2", "track1_quant_audit", "needs_system2_debate", 0.2 + (i % 5) * 0.1, i % 2
        )
    assert cal.refit_all_from_observations(min_samples=20) == {}

    for i in range(15):
        cal.record_observation(
            "gemini-decision-2", "track1_quant_audit", "needs_system2_debate", 0.2 + (i % 5) * 0.1, i % 2
        )
    report = cal.refit_all_from_observations(min_samples=20)
    assert "gemini-decision-2|track1_quant_audit|needs_system2_debate" in report
    assert report["gemini-decision-2|track1_quant_audit|needs_system2_debate"]["samples"] == 55

    recorded_outcomes: list[tuple[str, bool]] = []
    fake_decay = SimpleNamespace(
        record_trade_outcome=lambda strategy_id, win: recorded_outcomes.append((strategy_id, win)),
        save_to_db=AsyncMock(),
    )
    monkeypatch.setattr(dm_mod, "get_strategy_decay_monitor", lambda: fake_decay)
    analysis = SimpleNamespace(
        source_strategy_id="connors_rsi2_equity",
        specialist_biases_json={
            "cognitive_audit": {
                "decision_model": "gemini-decision-2",
                "decision_task_role": "track1_quant_audit",
                "decision_probs": {"needs_system2_debate": 0.2},
            }
        },
    )

    # Unverified close (claimed_close=False) -> skipped
    await record_live_closed_position_learning(
        None, analysis, SimpleNamespace(pnl=10.0, accounting_status="ok"), claimed_close=False
    )
    # Non-ok accounting_status -> skipped
    await record_live_closed_position_learning(
        None, analysis, SimpleNamespace(pnl=10.0, accounting_status="partial"), claimed_close=True
    )
    assert recorded_outcomes == []

    # Verified close -> accepted
    await record_live_closed_position_learning(
        None, analysis, SimpleNamespace(pnl=10.0, accounting_status="ok"), claimed_close=True
    )
    assert recorded_outcomes == [("connors_rsi2_equity", True)]


@pytest.mark.asyncio
async def test_track1_pre_fusion_calibration_fail_closed_and_bounds() -> None:
    """Track 1 calibrates BEFORE fusion, fails closed when manipulation prob is None, bounds concurrency <=3, enforces 09:37:30 ET."""
    reset_decision_calibrator()
    cal = get_decision_calibrator()
    # Install PAV mapping sending primary 0.85 -> 0.10 so calibrated primary agrees with secondary 0.10
    cal.load_snapshot(
        {
            "p_cal": DecisionCalibratorEntry.from_dict(
                {
                    "model_name": "gemini-decision-2",
                    "task_role": "track1_quant_audit",
                    "question_key": "has_corporate_poison",
                    "active_method": "isotonic_pav",
                    "pav_bins": [{"min_x": 0.0, "max_x": 1.0, "calibrated_prob": 0.10}],
                }
            ).to_dict()
        }
    )
    prim_pre = SimpleNamespace(
        model="gemini-decision-2",
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": 0.85,
                "has_earnings_shock_conflict": 0.05,
                "has_systemic_crash_veto": 0.05,
                "needs_system2_debate": 0.05,
                "contains_prompt_manipulation": 0.05,
                "setup_quality": 2.8,
                "_score_spread_confidences": {"setup_quality": 0.90},
            }
        ),
    )
    sec_pre = SimpleNamespace(
        model="opencode/jev-1.13-free",
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": 0.10,
                "has_earnings_shock_conflict": 0.05,
                "has_systemic_crash_veto": 0.05,
                "needs_system2_debate": 0.05,
            }
        ),
    )
    settings_always = {"llm": {"decision_ensemble": {"enabled": True, "mode": "always_on"}}}
    res_cal = await t1_mod.run_track1_decision_cascade(
        candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        settings=settings_always,
        model_gateway=SimpleNamespace(),
        macro_brief={},
        telemetry={},
        sizing_mode="shadow_telemetry",
        primary_client=prim_pre,
        secondary_client=sec_pre,
    )
    assert res_cal is not None
    assert res_cal["status"] == "system1_fast_approve"
    # Pre-fusion PAV mapped primary 0.85 -> 0.10 before temperature-smoothed fusion with secondary 0.10
    assert res_cal["decision_probs"]["has_corporate_poison"] == pytest.approx(0.105, abs=1e-2)
    assert res_cal["ensemble_telemetry"]["jsd_escalated"] is False

    # Missing contains_prompt_manipulation -> fail closed (escalate -> None)
    prim_no_manip = SimpleNamespace(
        model="gemini-decision-2",
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": 0.05,
                "has_earnings_shock_conflict": 0.05,
                "has_systemic_crash_veto": 0.05,
                "needs_system2_debate": 0.05,
                "setup_quality": 2.9,
                "_score_spread_confidences": {"setup_quality": 0.95},
            }
        ),
    )
    res_missing_manip = await t1_mod.run_track1_decision_cascade(
        candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        settings={"llm": {"decision_ensemble": {"enabled": False}}},
        model_gateway=SimpleNamespace(),
        macro_brief={},
        telemetry={},
        sizing_mode="shadow_telemetry",
        primary_client=prim_no_manip,
    )
    assert res_missing_manip is None

    # Hard NYSE deadline 09:37:30 ET
    late_et = datetime(2026, 8, 10, 13, 37, 31, tzinfo=UTC)  # 09:37:31 EDT
    res_late = await t1_mod.run_track1_decision_cascade(
        candidate={"symbol": "AAPL", "strategy_id": "equity_gap_fade_bear_short", "direction": "SELL"},
        settings={"llm": {"decision_ensemble": {"enabled": False}}},
        model_gateway=SimpleNamespace(),
        macro_brief={},
        telemetry={},
        sizing_mode="shadow_telemetry",
        primary_client=prim_pre,
        as_of=late_et,
        enforce_nyse_deadline=True,
    )
    assert res_late is None

    # Bounded concurrency <= 3
    active = 0
    max_active = 0

    async def _tracked_classify(**_kw: object) -> dict[str, object]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.02)
        active -= 1
        return {
            "has_corporate_poison": 0.05,
            "has_earnings_shock_conflict": 0.05,
            "has_systemic_crash_veto": 0.05,
            "needs_system2_debate": 0.05,
            "contains_prompt_manipulation": 0.05,
            "setup_quality": 2.9,
            "_score_spread_confidences": {"setup_quality": 0.95},
        }

    prim_conc = SimpleNamespace(model="gemini-decision-2", classify_json=_tracked_classify)
    results = await asyncio.gather(
        *[
            t1_mod.run_track1_decision_cascade(
                candidate={"symbol": f"SYM{i}", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
                settings={"llm": {"decision_ensemble": {"enabled": False}}},
                model_gateway=SimpleNamespace(),
                macro_brief={},
                telemetry={},
                sizing_mode="shadow_telemetry",
                primary_client=prim_conc,
            )
            for i in range(6)
        ]
    )
    assert all(r is not None for r in results)
    assert max_active <= 3


@pytest.mark.asyncio
async def test_cognitive_auditor_deterministic_as_of_clock_and_visual_shadow_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cognitive_strategy_auditor uses as_of + elapsed_mono; chart_visual_auditor enforces shadow gate."""
    as_of_edge = datetime(2026, 8, 10, 13, 37, 29, tzinfo=UTC)  # 09:37:29 EDT
    mono_vals = iter([100.0, 102.5])
    monkeypatch.setattr(csa_mod, "time", SimpleNamespace(monotonic=lambda: next(mono_vals)))
    gw = SimpleNamespace(
        resolve_client_with_fallback=lambda *_a, **_k: SimpleNamespace(
            resolved_model="gemini-decision-2",
            classify_json=AsyncMock(return_value={"contains_prompt_manipulation": 0.05}),
        )
    )
    veto = await csa_mod.audit_edge_candidate(
        {"strategy_id": "equity_gap_fade_bear_short", "symbol": "#AAPL"},
        settings={},
        model_gateway=gw,
        as_of=as_of_edge,
    )
    assert veto["verdict"] == "VETO"
    assert "cutoff_exceeded_post_audit" in veto["poison_or_defect_flags"]

    # visual_conviction_sizing_mode cannot promote to soft_sizing without approval flag
    cfg_blocked = cva_mod._resolve_zoma_config(
        {"analysis": {"zoma_visual_auditor": {"visual_conviction_sizing_mode": "soft_sizing"}}}
    )
    assert cfg_blocked["visual_conviction_sizing_mode"] == "shadow_telemetry"
    cfg_allowed = cva_mod._resolve_zoma_config(
        {
            "analysis": {
                "zoma_visual_auditor": {
                    "visual_conviction_sizing_mode": "soft_sizing",
                    "visual_conviction_auto_promote_approved": True,
                }
            }
        }
    )
    assert cfg_allowed["visual_conviction_sizing_mode"] == "soft_sizing"

    # Safe failure handling on None response
    no_resp = cva_mod._score_chart_answers(
        None,
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.5,
        telemetry={},
    )
    assert no_resp["audit_degraded"] is True
    assert no_resp["route"] == "ESCALATE_SYSTEM2"


def test_quant_priority_circuit_breaker_lane_isolation() -> None:
    """AI LLM overload and PositionGuardian trips NEVER trip Quant Cognitive Audit lane."""
    ProviderCircuitBreaker.reset()
    assert "track1_quant_audit" in QUANT_PRIORITY_ROLES
    assert "track2_zoma_visual" in QUANT_PRIORITY_ROLES
    assert resolve_circuit_lane("track1_quant_audit") == "quant_priority"
    assert resolve_circuit_lane("position_guardian") == "position_guardian"
    assert resolve_circuit_lane("debate_judge") == "default"
    assert get_quant_deadline_seconds("track1_quant_audit") == QUANT_TRACK1_DEADLINE_SECONDS <= 12.0
    assert get_quant_deadline_seconds("track2_zoma_visual") == QUANT_TRACK2_DEADLINE_SECONDS <= 25.0
    assert get_quant_deadline_seconds("debate_judge") is None

    for _ in range(3):
        ProviderCircuitBreaker.record_provider_failure(
            "gemini", model="gemini-3.5-flash-lite", task_role="debate_judge"
        )
    ProviderCircuitBreaker.blacklist_model("gemini", "gemini-decision-2", reason="test", task_role="debate_judge")
    assert (
        ProviderCircuitBreaker.is_provider_available("gemini", model="gemini-3.5-flash-lite", task_role="debate_judge")
        is False
    )
    assert (
        ProviderCircuitBreaker.is_provider_available(
            "gemini", model="gemini-3.5-flash-lite", task_role="track1_quant_audit"
        )
        is True
    )
    assert (
        ProviderCircuitBreaker.is_provider_available(
            "gemini", model="gemini-3.5-flash-lite", task_role="position_guardian"
        )
        is True
    )
    assert (
        ProviderCircuitBreaker.is_model_blacklisted("gemini", "gemini-decision-2", task_role="track1_quant_audit")
        is False
    )

    for _ in range(3):
        ProviderCircuitBreaker.record_provider_failure("gemini", task_role="position_guardian")
    assert ProviderCircuitBreaker.is_provider_available("gemini", task_role="position_guardian") is False
    assert ProviderCircuitBreaker.is_provider_available("gemini", task_role="track1_quant_audit") is True

    # Cooldown helpers recognize quant_audit roles and tight deadlines
    assert is_quant_audit_role("track1_quant_audit") is True
    assert is_quant_audit_role("debate_judge") is False
    assert resolve_budget_bucket("track1_quant_audit") == "quant_audit"
    assert compute_per_model_timeout("track1_quant_audit", {}, "classify_json", None) == 12.0
    assert compute_per_model_timeout("track2_zoma_visual", {}, "classify_json", None) == 25.0
    ProviderCircuitBreaker.reset()


@pytest.mark.asyncio
async def test_four_bucket_disjoint_sql_and_quant_audit_budget(db_session) -> None:
    """4-bucket SQL filters partition TokenUsageLog disjointly and honor quant_audit_daily_budget_usd."""
    CostTracker.invalidate_cache()
    assert set(get_quant_audit_budget_roles()).isdisjoint(set(get_general_budget_roles()))
    assert resolve_bucket_for_usage("track1_quant_audit", "general") == "quant_audit"
    assert resolve_bucket_for_usage("track1_quant_audit", "autonomous_orchestrator") == "autonomous"
    assert resolve_bucket_for_usage("stage1_fundamental", "stage1") == "trading"
    assert resolve_bucket_for_usage("coding_agent", "system") == "general"

    # Default quant_audit daily budget = $0.60, override honored
    _, d_def, w_def, m_def = resolve_bucket_limits({"enforce": True}, "quant_audit")
    assert (d_def, w_def, m_def) == (0.60, 4.20, 18.00)
    _, d_ovr, _, _ = resolve_bucket_limits({"enforce": True, "quant_audit_daily_budget_usd": 0.90}, "quant_audit")
    assert d_ovr == 0.90

    now = datetime.now(UTC)
    db_session.add_all(
        [
            TokenUsageLog(
                provider="p",
                model_name="m",
                task_name="a",
                task_role="debate_judge",
                subsystem="stage2",
                input_tokens=1,
                output_tokens=1,
                total_tokens=2,
                cost_estimate=10.00,
                is_paid=True,
                timestamp=now,
            ),
            TokenUsageLog(
                provider="p",
                model_name="m",
                task_name="b",
                task_role="track1_quant_audit",
                subsystem="quant_audit",
                input_tokens=1,
                output_tokens=1,
                total_tokens=2,
                cost_estimate=0.25,
                is_paid=True,
                timestamp=now,
            ),
            TokenUsageLog(
                provider="p",
                model_name="m",
                task_name="c",
                task_role="coding_agent",
                subsystem="chat",
                input_tokens=1,
                output_tokens=1,
                total_tokens=2,
                cost_estimate=1.50,
                is_paid=True,
                timestamp=now,
            ),
            TokenUsageLog(
                provider="p",
                model_name="m",
                task_name="d",
                task_role="stage2_prescreen",
                subsystem="autonomous_orchestrator",
                input_tokens=1,
                output_tokens=1,
                total_tokens=2,
                cost_estimate=3.00,
                is_paid=True,
                timestamp=now,
            ),
            TokenUsageLog(
                provider="p",
                model_name="m",
                task_name="e",
                task_role=None,
                subsystem=None,
                input_tokens=1,
                output_tokens=1,
                total_tokens=2,
                cost_estimate=0.50,
                is_paid=True,
                timestamp=now,
            ),
        ]
    )
    await db_session.commit()

    bucket_sums: dict[str, float] = {}
    for b in COST_BUCKETS:
        filt = build_bucket_sql_filter(TokenUsageLog, b)
        val = (
            await db_session.execute(
                sa.select(sa.func.coalesce(sa.func.sum(TokenUsageLog.cost_estimate), 0.0)).where(filt)
            )
        ).scalar_one()
        bucket_sums[b] = float(val)
    assert bucket_sums == pytest.approx({"trading": 10.50, "quant_audit": 0.25, "general": 1.50, "autonomous": 3.00})
    assert sum(bucket_sums.values()) == pytest.approx(15.25)

    settings = {
        "cost_tracking": {
            "enforce": True,
            "trading": {
                "enforce": True,
                "daily_budget_usd": 2.0,
                "weekly_budget_usd": 10.0,
                "monthly_budget_usd": 20.0,
            },
            "quant_audit_daily_budget_usd": 0.60,
            "general": {
                "enforce": True,
                "daily_budget_usd": 5.0,
                "weekly_budget_usd": 20.0,
                "monthly_budget_usd": 50.0,
            },
            "autonomous": {"enforce": False},
        }
    }
    hydrated = await CostTracker.hydrate_pause_cache(db_session, settings)
    assert hydrated == {"trading": True, "quant_audit": False, "general": False, "autonomous": False}
    db_session.add(SystemConfig(key="budget_pause_quant_audit", value="true"))
    await db_session.commit()
    await CostTracker.clear_budget_pause(db_session, bucket="quant_audit")
    qa_cfg = (
        await db_session.execute(sa.select(SystemConfig).where(SystemConfig.key == "budget_pause_quant_audit"))
    ).scalar_one_or_none()
    assert qa_cfg is not None and qa_cfg.value == "false"


def test_profile_applicator_preserves_native_decision_chain(tmp_path) -> None:
    """ProfileApplicator keeps native Decision Model chain across all profiles and existing settings."""
    expected_chain = ("gemini-decision-2", "gemini-decision-1", "opencode/jev-1.13-free")
    assert NATIVE_DECISION_MODEL_CHAIN == expected_chain

    for prof in ("high_analysis_high_freq", "low_latency_smart", "low_latency_cheap"):
        built = ProfileApplicator.build_task_roles_config(prof, {"gemini": True, "opencode": True})
        for role in _DECISION_MICRO_ROLES:
            assert built[role]["primary"] == "gemini-decision-2"
            assert built[role]["fallback_1"] == "gemini-decision-1"
            assert built[role]["fallback_2"] == "opencode/jev-1.13-free"
    # Single-provider isolation: when only opencode is enabled, never target gemini; when only groq, never target gemini/opencode
    oc_only = ProfileApplicator.build_task_roles_config("low_latency_cheap", {"opencode": True})
    assert oc_only["decision_news_realtime"]["primary"] == "opencode/jev-1.13-free"
    groq_only = ProfileApplicator.build_task_roles_config("low_latency_cheap", {"groq": True})
    assert not groq_only["decision_news_realtime"]["primary"].startswith("gemini-")

    target = tmp_path / "settings.yaml"
    custom_entry = {
        "primary": "gemini-decision-1",
        "fallback_1": "opencode/jev-1.13-free",
        "max_tokens": 512,
        "temperature": 0.0,
    }
    target.write_text(
        yaml.safe_dump(
            {
                "llm": {
                    "task_roles": {
                        "decision_news_realtime": custom_entry,
                        "decision_position_guard": {"primary": "gpt-4o-mini", "fallback_1": "gemini-3.1-flash-lite"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    assert (
        ProfileApplicator.apply_profile_to_settings(
            str(target), "low_latency_cheap", {"gemini": True, "opencode": True}
        )
        is True
    )
    loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
    roles = loaded["llm"]["task_roles"]
    assert roles["decision_news_realtime"] == custom_entry
    assert roles["decision_position_guard"]["primary"] == "gemini-decision-2"
    assert roles["decision_position_guard"]["fallback_1"] == "gemini-decision-1"
    assert roles["decision_position_guard"]["fallback_2"] == "opencode/jev-1.13-free"


def test_failover_slot_selector_isolates_quant_priority_and_preserves_stage2_prescreen() -> None:
    """Track A stage2_prescreen stays in default/trading while track1_quant_audit uses isolated lane."""
    from monika.infrastructure.providers.failover.slot_selector import (
        record_slot_success,
        resolve_slot_provider_if_usable,
    )

    ProviderCircuitBreaker.reset()
    assert resolve_circuit_lane("stage2_prescreen") == "default"
    assert resolve_bucket_for_usage("stage2_prescreen") == "trading"
    assert resolve_circuit_lane("track1_quant_audit") == "quant_priority"
    assert resolve_bucket_for_usage("track1_quant_audit") == "quant_audit"

    for _ in range(5):
        ProviderCircuitBreaker.record_provider_failure("gemini", model="gemini-decision-2", task_role="debate_judge")

    wrapper = SimpleNamespace(
        task_role="stage2_prescreen",
        role_config={},
        _slot_cooldowns={},
        _slot_cooldown_models={},
        _slot_backoff_count={},
        _slot_cooldown_reasons={},
        _primary_cooldown_until=None,
        primary="gemini-decision-2",
        model="gemini-decision-2",
        thinking_level=None,
        max_cost_per_call=None,
        _candidate_skipper=SimpleNamespace(
            record_success=lambda _id: None,
            should_skip=lambda _id: (False, None),
        ),
        _identity_for_slot=lambda p, m, _c=None: f"{p}:{m}",
        factory=SimpleNamespace(
            is_model_paid=lambda *_a, **_k: False,
            _resolve_provider=lambda *_a, **_k: "gemini",
        ),
    )
    # Default lane (stage2_prescreen) sees OPEN circuit tripped by debate_judge
    prov_def, _ = resolve_slot_provider_if_usable(
        wrapper, "primary", "gemini-decision-2", "classify_json", (), {"schema": {"type": "object"}}, False
    )
    assert prov_def is None
    # Quant priority override via task_role kwarg stays healthy on isolated lane
    prov_q, _ = resolve_slot_provider_if_usable(
        wrapper,
        "primary",
        "gemini-decision-2",
        "classify_json",
        (),
        {"task_role": "track1_quant_audit", "schema": {"type": "object"}},
        False,
    )
    assert prov_q == "gemini"
    record_slot_success(
        wrapper,
        SimpleNamespace(thinking_level=None),
        "primary",
        "gemini-decision-2",
        "gemini",
        "classify_json",
        None,
        task_role="track1_quant_audit",
    )
    assert (
        ProviderCircuitBreaker.is_provider_available("gemini", model="gemini-decision-2", task_role="debate_judge")
        is False
    )
    assert (
        ProviderCircuitBreaker.is_provider_available(
            "gemini", model="gemini-decision-2", task_role="track1_quant_audit"
        )
        is True
    )
    ProviderCircuitBreaker.reset()
