"""Unit tests for Wave 0 frozen contracts: mission_store_port, custom_strategy_profiles, and EdgeStrategyConfig."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from monika.core.config._schemas_trading import EdgeStrategyConfig, TradingConfig
from monika.core.config.custom_strategy_profiles import (
    BUILTIN_RESERVED_PROFILE_IDS,
    CustomStrategyProfileSpec,
    StatisticalCertification,
    compute_certification_hmac,
    delete_custom_profile,
    get_custom_profiles_path,
    load_custom_profiles,
    save_custom_profile,
    verify_profile_certification_signature,
)
from monika.domain.ports import (
    ACTIVE_MISSION_STATUSES,
    RECOVERABLE_MISSION_STATUSES,
    ExperimentTrialRecord,
    MissionAcceptanceCriteria,
    MissionApprovalRecord,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
    MissionSteeringEvent,
    MissionWaveRecord,
    compute_goal_hash,
)

_SECRET = b"monika-test-hmac-secret-32bytes!"
_PREV_SECRET = b"monika-prev-hmac-secret-32bytes!"
_CODE_HASH = hashlib.sha256(b"def evaluate(bars, indicators): return None\n").hexdigest()
_DATASET_HASH = hashlib.sha256(b"xauusd_eurusd_2y_ohlcv").hexdigest()


def _build_signed_profile(
    profile_id: str = "custom_gold_alpha_v1",
    *,
    secret: bytes = _SECRET,
    all_8_passed: bool = True,
    risk_overrides: dict | None = None,
    custom_strategy_ids: list[str] | None = None,
    strategies: dict | None = None,
    aliases: list[str] | None = None,
    asset_universe: list[str] | None = None,
) -> CustomStrategyProfileSpec:
    cids = ["strat_gold_m15"] if custom_strategy_ids is None else custom_strategy_ids
    cert_raw = {
        "verified_run_id": "run_42",
        "mission_id": "mis_01",
        "key_id": "k1",
        "certification_hmac": "0" * 64,
        "strategy_code_hashes": {cid.strip(): _CODE_HASH for cid in cids if cid.strip()},
        "dataset_hash": _DATASET_HASH,
        "data_source": "mt5_local_db",
        "n_trials_total": 40,
        "n_effective_trials": 14,
        "holdout_peeks": 1,
        "is_pf": 2.15,
        "oos_pf": 2.22,
        "oos_pf_lcb_95": 1.93,
        "dsr": 0.992,
        "fdr_q_value": 0.001,
        "cscv_pbo": 0.12,
        "jackknife_trimmed_pf": 2.01,
        "stressed_2x_pf": 1.97,
        "plateau_min_pf": 1.83,
        "oos_first_half_pf": 2.18,
        "oos_second_half_pf": 2.26,
        "max_single_symbol_share": 0.42,
        "mc_var95_dd": 9.86,
        "mc_var99_dd": 12.1,
        "risk_of_ruin_prob": 0.0,
        "oos_weeks": 26,
        "oos_trades": 474,
        "oos_trades_per_week": 18.2,
        "profitable_weeks_pct": 96.2,
        "worst_week_pnl_pct": -1.4,
        "max_consecutive_losing_weeks": 1,
        "all_8_gates_passed": all_8_passed,
        "scorecard_lines_id": ["PF OOS 2.22 >= 2.00"],
    }
    cert_raw["certification_hmac"] = compute_certification_hmac(profile_id, cert_raw, secret)
    risk = {
        "risk_percent_per_trade": 1.0,
        "max_daily_drawdown_percent": 4.0,
        "max_weekly_drawdown_percent": 8.0,
        "min_rr_ratio": 1.5,
    }
    if risk_overrides:
        risk.update(risk_overrides)
    return CustomStrategyProfileSpec(
        profile_id=profile_id,
        label="Custom Gold Alpha v1",
        short_name="Gold Alpha v1",
        description="Multi-symbol certified pullback continuation profile.",
        decision_mode="quant_profile",
        expected_trades_per_year="~940",
        expected_win_rate_pct="59%",
        expected_cagr_pct="145%",
        expected_max_dd_pct="9.9%",
        risk=risk,
        strategies=strategies or {},
        custom_strategy_ids=cids,
        asset_universe=asset_universe if asset_universe is not None else ["xauusd", "EURUSD", "XAUUSD"],
        aliases=aliases if aliases is not None else ["gold_v1", " ", "gold_v1"],
        statistical_certification=StatisticalCertification.model_validate(cert_raw),
    )


def test_mission_port_contracts_and_roundtrips() -> None:
    h1 = compute_goal_hash("  Riset   Strategi  PF > 2 ", MissionArchetype.STRATEGY_DISCOVERY)
    h2 = compute_goal_hash("riset strategi pf > 2", "strategy_discovery")
    assert h1 == h2 and len(h1) == 24
    assert MissionStatus.RUNNING in ACTIVE_MISSION_STATUSES
    assert MissionStatus.QUEUED in RECOVERABLE_MISSION_STATUSES

    budget = MissionBudgetPolicy.from_dict(None)
    assert budget.max_waves == 12
    assert budget.max_paid_cost_usd == 5.0
    assert MissionBudgetPolicy.from_dict(budget.to_dict()) == budget
    assert (
        MissionBudgetPolicy.from_dict(
            {
                "max_waves": True,
                "max_wall_clock_hours": "bad",
                "max_paid_cost_usd": float("nan"),
                "max_no_improvement_waves": "x",
            }
        ).max_waves
        == 12
    )

    for bad_kwargs in (
        {"max_waves": 0},
        {"max_wall_clock_hours": 0.01},
        {"max_paid_cost_usd": -1.0},
        {"max_no_improvement_waves": 0},
        {"max_holdout_audits": 0},
        {"wave_timeout_seconds": 5.0},
    ):
        with pytest.raises(ValueError):
            MissionBudgetPolicy(**bad_kwargs)

    crit = MissionAcceptanceCriteria.from_dict(
        {
            "min_oos_profit_factor": 2.2,
            "target_symbols": ["xauusd", " ", "eurusd"],
            "target_timeframes": ["m15", "h1"],
            "required_deliverable_extensions": [".DOCX"],
            "required_sections": ["Executive Summary"],
            "min_verified_sources": 5,
            "required_checks": ["unit_tests_passed"],
        }
    )
    assert crit.target_symbols == ("XAUUSD", "EURUSD")
    assert crit.target_timeframes == ("M15", "H1")
    assert crit.required_deliverable_extensions == (".docx",)
    assert MissionAcceptanceCriteria.from_dict(crit.to_dict()) == crit
    assert MissionAcceptanceCriteria.from_dict({}).target_timeframes == ("M15", "H1")

    rec = MissionRecord(
        mission_id="mis_01",
        goal="Find edge",
        goal_hash=h1,
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.QUEUED,
        origin_channel="telegram",
        origin_chat_id="12345",
        criteria=crit,
        budget=budget,
    )
    d = rec.to_dict()
    assert d["mission_id"] == "mis_01" and d["archetype"] == "strategy_discovery"
    wave = MissionWaveRecord(mission_id="mis_01", wave_number=1, status="COMPLETED", summary="ok")
    trial = ExperimentTrialRecord(
        mission_id="mis_01",
        wave_number=1,
        param_hash="abc",
        stage="explore",
        strategy_ids=["s1"],
        symbols=["XAUUSD"],
        timeframe="H1",
        score=1.5,
    )
    steer = MissionSteeringEvent(event_id=1, mission_id="mis_01", instruction="focus gold", actor="owner")
    appr = MissionApprovalRecord(
        approval_id="appr_1",
        mission_id="mis_01",
        action_type="activate_strategy_profile",
        profile_id="custom_gold_alpha_v1",
        target_mode="PAPER",
        status="PENDING",
    )
    assert wave.wave_number == 1 and trial.stage == "explore" and steer.event_id == 1 and appr.status == "PENDING"


def test_custom_strategy_profile_validation_hmac_and_persistence(tmp_path: Path) -> None:
    spec = _build_signed_profile(custom_strategy_ids=["strat_gold_m15", " ", "strat_gold_m15"])
    assert spec.custom_strategy_ids == ["strat_gold_m15"]
    assert spec.asset_universe == ["XAUUSD", "EURUSD"]
    assert spec.aliases == ["gold_v1"]

    # Valid signature + key rotation + live code hash check
    ok, reason = verify_profile_certification_signature(
        spec,
        active_secret=_SECRET,
        current_strategy_code_hashes={"strat_gold_m15": _CODE_HASH},
    )
    assert ok is True and reason == "OK"

    ok_rot, _ = verify_profile_certification_signature(
        spec, active_secret=b"brand-new-secret-key-000", previous_secret=_SECRET
    )
    assert ok_rot is True

    # Tampered metric fails closed
    tampered = spec.model_copy(
        update={"statistical_certification": spec.statistical_certification.model_copy(update={"oos_pf": 2.99})}
    )
    ok_t, msg_t = verify_profile_certification_signature(tampered, active_secret=_SECRET, previous_secret=_PREV_SECRET)
    assert ok_t is False and "mismatch" in msg_t

    # Empty previous secret branch still fails closed on wrong active secret
    ok_t2, _ = verify_profile_certification_signature(tampered, active_secret=_SECRET, previous_secret=b"")
    assert ok_t2 is False

    # Runtime code hash missing or edited fails closed
    ok_m, msg_m = verify_profile_certification_signature(spec, active_secret=_SECRET, current_strategy_code_hashes={})
    assert ok_m is False and "Missing runtime strategy code hash" in msg_m
    ok_e, msg_e = verify_profile_certification_signature(
        spec, active_secret=_SECRET, current_strategy_code_hashes={"strat_gold_m15": "f" * 64}
    )
    assert ok_e is False and "modified after certification" in msg_e

    # False gate flag on verification
    fake_cert = spec.statistical_certification.model_copy(update={"all_8_gates_passed": False})
    fake_spec = spec.model_construct(**{**spec.model_dump(), "statistical_certification": fake_cert})
    ok_g, msg_g = verify_profile_certification_signature(fake_spec, active_secret=_SECRET)
    assert ok_g is False and "all_8_gates_passed" in msg_g

    with pytest.raises(ValueError, match="non-empty bytes"):
        compute_certification_hmac("p1", spec.statistical_certification, b"")

    # Atomic save, load, delete
    store_file = tmp_path / "custom_profiles.json"
    assert load_custom_profiles(store_file) == {}
    saved_path = save_custom_profile(spec, path=store_file, active_secret=_SECRET)
    assert saved_path == store_file
    loaded = load_custom_profiles(store_file)
    assert list(loaded.keys()) == ["custom_gold_alpha_v1"]

    # Save without secret check also works, while invalid secret rejects save
    save_custom_profile(spec, path=store_file)
    with pytest.raises(ValueError, match="Cannot persist"):
        save_custom_profile(tampered, path=store_file, active_secret=_SECRET)

    # Corrupt file / non-dict / invalid entries handled gracefully
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    assert load_custom_profiles(bad_json) == {}
    list_json = tmp_path / "list.json"
    list_json.write_text("[]", encoding="utf-8")
    assert load_custom_profiles(list_json) == {}
    bad_profiles_node = tmp_path / "bad_node.json"
    bad_profiles_node.write_text(json.dumps({"profiles": []}), encoding="utf-8")
    assert load_custom_profiles(bad_profiles_node) == {}
    mixed_json = tmp_path / "mixed.json"
    mixed_json.write_text(
        json.dumps(
            {"profiles": {"skip_non_dict": "bad", "invalid_spec": {"profile_id": "x"}, "ok": spec.model_dump()}}
        ),
        encoding="utf-8",
    )
    assert list(load_custom_profiles(mixed_json).keys()) == ["custom_gold_alpha_v1"]

    # Delete behavior & built-in protection
    assert delete_custom_profile("penta_multi_asset", path=store_file) is False
    assert delete_custom_profile("nonexistent_profile", path=store_file) is False
    assert delete_custom_profile("custom_gold_alpha_v1", path=store_file) is True
    assert load_custom_profiles(store_file) == {}
    assert get_custom_profiles_path().name == "custom_profiles.json"


def test_custom_profile_rejects_unsafe_bounds_and_builtin_collisions() -> None:
    with pytest.raises(ValidationError):
        _build_signed_profile(profile_id="Bad-Id!")
    with pytest.raises(ValidationError):
        _build_signed_profile(profile_id=next(iter(BUILTIN_RESERVED_PROFILE_IDS)))
    with pytest.raises(ValidationError):
        _build_signed_profile(aliases=["penta_multi_asset"])
    with pytest.raises(ValidationError):
        _build_signed_profile(asset_universe=["  "])
    with pytest.raises(ValidationError):
        _build_signed_profile(custom_strategy_ids=[], strategies={})
    with pytest.raises(ValidationError):
        _build_signed_profile(risk_overrides={"risk_percent_per_trade": 5.0})
    with pytest.raises(ValidationError):
        _build_signed_profile(risk_overrides={"risk_percent_per_trade": float("nan")})
    with pytest.raises(ValidationError):
        _build_signed_profile(risk_overrides={"max_daily_drawdown_percent": 15.0})
    with pytest.raises(ValidationError):
        _build_signed_profile(risk_overrides={"max_weekly_drawdown_percent": 25.0})
    with pytest.raises(ValidationError):
        _build_signed_profile(risk_overrides={"min_rr_ratio": 0.9})
    with pytest.raises(ValidationError):
        _build_signed_profile(all_8_passed=False)

    # Missing code hash for a referenced custom_strategy_id fails closed
    valid_spec = _build_signed_profile(custom_strategy_ids=["s1", "s2"])
    dumped = valid_spec.model_dump()
    del dumped["statistical_certification"]["strategy_code_hashes"]["s2"]
    with pytest.raises(ValidationError, match="missing strategy_code_hashes"):
        CustomStrategyProfileSpec.model_validate(dumped)

    # Invalid HMAC hex (64 chars non-hex) / code hash / non-finite float in StatisticalCertification
    bad_cert = valid_spec.statistical_certification.model_dump()
    bad_cert["certification_hmac"] = "g" * 64
    with pytest.raises(ValidationError):
        StatisticalCertification.model_validate(bad_cert)

    bad_cert2 = valid_spec.statistical_certification.model_dump()
    bad_cert2["strategy_code_hashes"] = {"s1": "bad"}
    with pytest.raises(ValidationError):
        StatisticalCertification.model_validate(bad_cert2)

    bad_cert3 = valid_spec.statistical_certification.model_dump()
    bad_cert3["oos_pf"] = float("inf")
    with pytest.raises(ValidationError):
        StatisticalCertification.model_validate(bad_cert3)

    # EdgeStrategyConfig & TradingConfig strict extra="forbid" accepts new fields and still rejects typos
    ecfg = EdgeStrategyConfig.model_validate(
        {"custom_strategy_ids": ["strat_gold_m15"], "custom_profile_certification_hmac": "a" * 64}
    )
    assert ecfg.custom_strategy_ids == ["strat_gold_m15"]
    tcfg = TradingConfig.model_validate(
        {"strategy_profile": "custom_gold_alpha_v1", "previous_strategy_profile": "ai_only"}
    )
    assert tcfg.previous_strategy_profile == "ai_only"
    with pytest.raises(ValidationError):
        EdgeStrategyConfig.model_validate({"unknown_typo_field": 123})
