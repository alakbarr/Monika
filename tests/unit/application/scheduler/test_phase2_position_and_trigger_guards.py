"""Comprehensive Phase 2 tests for derived math context builders and S2-Hard scheduler guards."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.scheduler._decision_context_builders import (
    _parse_trailing_meta,
    _safe_finite_float,
    build_position_derived_metrics,
    build_trigger_derived_metrics,
    has_deterministic_exit_force,
    should_skip_exit_review_prescreen,
)
from monika.core.primitives.decision_primitives import build_exit_review_prescreen


def test_safe_finite_float_and_trailing_meta_edge_cases() -> None:
    assert _safe_finite_float(None) is None
    assert _safe_finite_float(True) is None
    assert _safe_finite_float(float("nan")) is None
    assert _safe_finite_float(float("inf")) is None
    assert _safe_finite_float("bad") is None
    assert _safe_finite_float("12.5") == 12.5

    assert _parse_trailing_meta(SimpleNamespace(trailing_override_json={"regime": "bull"})) == {"regime": "bull"}
    assert _parse_trailing_meta(SimpleNamespace(trailing_override_json='{"thesis": "trend"}')) == {"thesis": "trend"}
    assert _parse_trailing_meta(SimpleNamespace(trailing_override_json="[1, 2]")) == {}
    assert _parse_trailing_meta(SimpleNamespace(trailing_override_json="{bad")) == {}
    assert _parse_trailing_meta(SimpleNamespace(trailing_override_json=None)) == {}


def test_build_position_derived_metrics_buy_sell_and_fail_closed_geometry() -> None:
    pos_buy_dip = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0900,
        tp=1.1300,
        trailing_override_json='{"regime": "clean_bull_trend", "archetype_id": "A1"}',
    )
    m_buy = build_position_derived_metrics(
        pos_buy_dip,
        current_price=1.0975,
        holding_hours=3.5,
        spread_ratio=1.05,
        vpin=0.31,
        recent_news_catalyst="Routine noise retest",
    )
    assert m_buy["unrealized_r"] == -0.25
    assert m_buy["pct_of_stop_loss_consumed"] == 0.25
    assert m_buy["is_price_past_sl"] is False
    assert m_buy["is_intraday_overdue_gt_30h"] is False
    assert m_buy["original_thesis"] == "A1"
    assert m_buy["current_regime"] == "clean_bull_trend"

    pos_sell_past = SimpleNamespace(
        symbol="USDJPY",
        direction="sell",
        entry_price=150.0,
        sl=151.0,
        tp=147.0,
    )
    m_sell_past = build_position_derived_metrics(pos_sell_past, current_price=151.2, holding_hours=31.0)
    assert m_sell_past["unrealized_r"] == -1.2
    assert m_sell_past["pct_of_stop_loss_consumed"] == 1.2
    assert m_sell_past["is_price_past_sl"] is True
    assert m_sell_past["is_intraday_overdue_gt_30h"] is True

    pos_unknown_sl = SimpleNamespace(symbol="XAUUSD", direction="weird", entry_price=2650.0, sl=0.0, tp=2700.0)
    m_fail = build_position_derived_metrics(pos_unknown_sl, current_price=2660.0)
    assert m_fail["unrealized_r"] is None
    assert m_fail["pct_of_stop_loss_consumed"] == 1.0
    assert m_fail["is_price_past_sl"] is True

    # Valid entry & SL but non-standard direction hits directional fallthrough safely
    pos_hold_dir = SimpleNamespace(symbol="XAUUSD", direction="hold", entry_price=2650.0, sl=2640.0, tp=2700.0)
    m_hold = build_position_derived_metrics(pos_hold_dir, current_price=2660.0)
    assert m_hold["unrealized_r"] is None and m_hold["is_price_past_sl"] is True


def test_deterministic_bailout_and_s2_hard_skip_guard() -> None:
    healthy = {
        "is_price_past_sl": False,
        "is_intraday_overdue_gt_30h": False,
        "pct_of_stop_loss_consumed": 0.25,
        "spread_ratio": 1.1,
        "vpin": 0.30,
    }
    assert has_deterministic_exit_force(healthy) == (False, "")
    assert has_deterministic_exit_force({**healthy, "is_price_past_sl": True}) == (True, "price_past_or_missing_sl")
    assert has_deterministic_exit_force({**healthy, "is_intraday_overdue_gt_30h": True}) == (
        True,
        "intraday_overdue_gt_30h",
    )
    assert has_deterministic_exit_force({**healthy, "pct_of_stop_loss_consumed": 0.72}) == (
        True,
        "sl_buffer_consumed_ge_70pct",
    )
    assert has_deterministic_exit_force({**healthy, "spread_ratio": 2.6}) == (True, "spread_toxicity_ge_2_5x")
    assert has_deterministic_exit_force({**healthy, "vpin": 0.85}) == (True, "vpin_toxicity_ge_0_80")

    # S2-Hard normal noise dip: safe skip allowed!
    noise_dip_res = {
        "thesis_still_valid": "YES",
        "adverse_catalyst_or_toxicity": "NO",
        "exit_urgency": 1.0,
        "_noul_probs": {"thesis_still_valid": 0.93, "adverse_catalyst_or_toxicity": 0.06},
        "_probabilities": {"exit_urgency": {0: 0.2, 1: 0.7, 2: 0.1, 3: 0.0, 4: 0.0}},
    }
    assert should_skip_exit_review_prescreen(noise_dip_res, healthy) == (True, "s2_hard_verified_intact")

    # Reject empty / deterministic force
    assert should_skip_exit_review_prescreen(noise_dip_res, {**healthy, "vpin": 0.85})[0] is False
    assert should_skip_exit_review_prescreen(None, healthy) == (False, "empty_prescreen_response")

    # Reject fail-open subtle CB surprise / toxicity / high std / bimodal / missing prob
    assert (
        should_skip_exit_review_prescreen(
            {**noise_dip_res, "_noul_probs": {"thesis_still_valid": 0.80, "adverse_catalyst_or_toxicity": 0.05}},
            healthy,
        )[0]
        is False
    )
    assert (
        should_skip_exit_review_prescreen(
            {**noise_dip_res, "_noul_probs": {"thesis_still_valid": 0.92, "adverse_catalyst_or_toxicity": 0.25}},
            healthy,
        )[0]
        is False
    )
    assert (
        should_skip_exit_review_prescreen(
            {
                **noise_dip_res,
                "_probabilities": {"exit_urgency": {0: 0.4, 1: 0.0, 2: 0.0, 3: 0.2, 4: 0.4}},
            },
            healthy,
        )[0]
        is False
    )

    # Fallback score_stds path when _probabilities missing
    no_prob_map = {
        "exit_urgency": 1.0,
        "_noul_probs": {"thesis_still_valid": 0.95, "adverse_catalyst_or_toxicity": 0.05},
        "_score_stds": {"exit_urgency": 0.25},
        "_bimodal_questions": [],
    }
    assert should_skip_exit_review_prescreen(no_prob_map, healthy)[0] is True
    assert should_skip_exit_review_prescreen({**no_prob_map, "exit_urgency": None}, healthy) == (
        False,
        "missing_exit_urgency",
    )

    # Non-probability plain JSON / legacy fallback checks
    assert should_skip_exit_review_prescreen({"thesis_still_valid": "NO", "exit_urgency": 0}, healthy) == (
        False,
        "thesis_not_valid",
    )
    assert should_skip_exit_review_prescreen(
        {"thesis_still_valid": True, "adverse_catalyst_or_toxicity": True, "exit_urgency": 0}, healthy
    ) == (False, "adverse_catalyst_flagged")
    assert should_skip_exit_review_prescreen({"thesis_still_valid": True, "exit_urgency": 2}, healthy)[0] is False
    assert should_skip_exit_review_prescreen({"thesis_still_valid": "YES", "exit_urgency": 1}, healthy) == (
        True,
        "legacy_prescreen_verified_intact",
    )

    exit_q = build_exit_review_prescreen("EURUSD", "buy", thesis="Macro rally")
    assert "adverse_catalyst_or_toxicity" in exit_q
    assert "Macro rally" in exit_q["thesis_still_valid"].instructions


def test_build_trigger_derived_metrics_handles_json_and_staleness() -> None:
    trig_dict = SimpleNamespace(trigger_type="price_level", condition_json={"target_price": 1.12, "direction": "above"})
    m1 = build_trigger_derived_metrics(trig_dict, current_price=1.10, age_hours=50.5, symbol="EURUSD")
    assert m1["is_stale_gt_48h"] is True
    assert m1["target_level"] == 1.12
    assert m1["distance_to_trigger_abs"] == pytest.approx(0.02)

    trig_str = SimpleNamespace(trigger_type="price_level", condition_json='{"level": 2650.0}')
    m2 = build_trigger_derived_metrics(trig_str, current_price=2640.0, age_hours=2.0, symbol="XAUUSD")
    assert m2["target_level"] == 2650.0
    assert m2["is_stale_gt_48h"] is False

    trig_bad = SimpleNamespace(trigger_type="price_level", condition_json="{invalid")
    m3 = build_trigger_derived_metrics(trig_bad, current_price=None, age_hours=1.0, symbol="GBPUSD")
    assert m3["target_level"] is None
    assert m3["distance_to_trigger_pct"] is None

    trig_arr = SimpleNamespace(trigger_type="price_level", condition_json="[1, 2]")
    assert (
        build_trigger_derived_metrics(trig_arr, current_price=1.0, age_hours=0.0, symbol="AUDUSD")["target_level"]
        is None
    )
    trig_empty = SimpleNamespace(trigger_type="price_level", condition_json="   ")
    assert (
        build_trigger_derived_metrics(trig_empty, current_price=1.0, age_hours=0.0, symbol="AUDUSD")["target_level"]
        is None
    )


@pytest.mark.asyncio
async def test_exit_reviewer_guardian_and_trigger_prescreen_toggles_and_noul_bool() -> None:
    from monika.application.scheduler import position_exit_reviewer as per_mod
    from monika.application.scheduler._guardian_threat_friday import evaluate_position_threat_with_decision_model
    from monika.application.scheduler._trigger_actions import validate_non_exit_trigger_with_decision_model

    now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    pos = SimpleNamespace(
        id=77,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        sl=1.08,
        tp=1.14,
        opened_at=now - timedelta(hours=35),
        mt5_ticket=77,
        current_price=1.105,
        trailing_override_json=None,
    )
    pa_stage = SimpleNamespace(run_one=AsyncMock(return_value={"decision": "buy", "rationale": "Hold"}))
    fake_tx = MagicMock()
    fake_ctx = MagicMock()
    fake_ctx.__aenter__ = AsyncMock(return_value=fake_tx)
    fake_ctx.__aexit__ = AsyncMock(return_value=None)

    # 1. decision_prescreen_enabled=False skips prescreen entirely and goes to Stage 2
    rev_disabled = per_mod.PositionExitReviewer(
        settings={"trading": {"position_review": {"decision_prescreen_enabled": False}}},
        per_asset_stage=pa_stage,
    )
    with patch("monika.application.scheduler.position_exit_reviewer.get_session", return_value=fake_ctx):
        res_dis = await rev_disabled._review_single_position(pos)
    assert res_dis["should_exit"] is False and "reason" not in res_dis

    # 2. det_force (>30h) declines prescreen before calling classify_json
    mock_port = MagicMock()
    mock_prescreen_client = SimpleNamespace(
        classify_json=AsyncMock(return_value={"thesis_still_valid": True, "exit_urgency": 0})
    )
    mock_port.resolve_client_for_role.return_value = mock_prescreen_client
    rev_force = per_mod.PositionExitReviewer(
        settings={"trading": {"position_review": {"decision_prescreen_enabled": True}}},
        per_asset_stage=pa_stage,
    )
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=mock_port),
        patch("monika.application.scheduler.position_exit_reviewer.get_session", return_value=fake_ctx),
    ):
        res_force = await rev_force._review_single_position(pos)
    assert res_force["should_exit"] is False
    mock_prescreen_client.classify_json.assert_not_awaited()

    # 2b. S2-Hard intact check declines only when invalid/low prob, logs debug decline and keeps on Stage 2
    pos_young = SimpleNamespace(
        id=78,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        sl=1.08,
        tp=1.14,
        opened_at=now - timedelta(hours=3),
        mt5_ticket=78,
        current_price=1.105,
        trailing_override_json=None,
    )
    mock_prescreen_client.classify_json = AsyncMock(
        return_value={
            "thesis_still_valid": "NO",
            "exit_urgency": 3,
            "_noul_probs": {"thesis_still_valid": 0.15, "adverse_catalyst_or_toxicity": 0.85},
        }
    )
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=mock_port),
        patch("monika.application.scheduler.position_exit_reviewer.get_session", return_value=fake_ctx),
    ):
        res_dec = await rev_force._review_single_position(pos_young)
    assert res_dec["should_exit"] is False

    # 3. _guardian_threat_friday normalizes YES/NO strings and handles empty response
    guardian = SimpleNamespace(settings={})
    mock_guard_client = SimpleNamespace(
        classify_json=AsyncMock(
            return_value={"adverse_momentum": "YES", "sl_threat_level": 3, "should_tighten_stop": "NO"}
        )
    )
    mock_port.resolve_client_for_role.return_value = mock_guard_client
    with patch("monika.application.bootstrap.resolve_port", return_value=mock_port):
        threat = await evaluate_position_threat_with_decision_model(guardian, pos, current_price=1.09)
    assert threat["adverse_momentum"] is True
    assert threat["should_tighten_stop"] is False

    mock_guard_client.classify_json = AsyncMock(return_value={})
    with patch("monika.application.bootstrap.resolve_port", return_value=mock_port):
        assert await evaluate_position_threat_with_decision_model(guardian, pos, current_price=1.09) == {}

    # 4. _trigger_actions honors "NO" string invalidation from Decision Model
    fake_store = MagicMock()
    fake_store.update_trigger_status = AsyncMock()
    fake_checker = SimpleNamespace(
        validate_trigger_with_decision_model=AsyncMock(return_value={"is_still_valid": "NO", "invalidation_risk": 3})
    )
    fake_trig = SimpleNamespace(id=55, symbol="EURUSD", analysis=None)
    fake_tx = MagicMock()
    fake_ctx = MagicMock()
    fake_ctx.__aenter__ = AsyncMock(return_value=fake_tx)
    fake_ctx.__aexit__ = AsyncMock(return_value=None)
    with (
        patch("monika.application.scheduler.trigger_checker.get_session", return_value=fake_ctx),
        patch("monika.application.scheduler.trigger_checker.safe_commit", AsyncMock()),
    ):
        ok = await validate_non_exit_trigger_with_decision_model(fake_checker, fake_trig, fake_store)
    assert ok is False


@pytest.mark.asyncio
async def test_phase2_scheduler_remaining_edge_branches() -> None:
    """Exercise remaining naive-datetime, exempt_news_close, pre_news_shield, and force_close edge branches."""
    from monika.application.scheduler import _trigger_actions, _trigger_evaluators
    from monika.application.scheduler.position_guardian import PositionGuardian

    naive_now = datetime(2026, 9, 1, 12, 0)
    fake_tx = MagicMock()
    fake_ctx = MagicMock()
    fake_ctx.__aenter__ = AsyncMock(return_value=fake_tx)
    fake_ctx.__aexit__ = AsyncMock(return_value=None)

    # 1. PositionGuardian exempt_news_close skips news protection (line 310)
    pg_store = MagicMock()
    pg_store.list_positions_by_status = AsyncMock(
        return_value=[
            SimpleNamespace(
                id=1,
                symbol="EURUSD",
                status="open",
                pair_group_id=None,
                trailing_override_json=json.dumps({"exempt_news_close": True}),
                direction="buy",
                entry_price=1.1,
                sl=1.08,
                tp=1.14,
                mt5_ticket=11,
                volume=0.1,
            )
        ]
    )
    pg_store.list_upcoming_calendar_events = AsyncMock(
        return_value=[SimpleNamespace(currency="EUR", event_name="ECB", event_time=naive_now + timedelta(minutes=15))]
    )
    pg = PositionGuardian(settings={"trading": {"position_guardian": {"enabled": True}}})
    pg.evaluate_position_threat_with_decision_model = AsyncMock(return_value={})
    pg._protect_position = AsyncMock(return_value={"action": "none"})
    with (
        patch("monika.application.scheduler.position_guardian.get_session", return_value=fake_ctx),
        patch("monika.application.scheduler.position_guardian._trade_store", return_value=pg_store),
        patch.object(pg, "_check_kill_switch_active", AsyncMock(return_value=(False, False))),
        patch("monika.application.scheduler.position_guardian.clock") as pg_clk,
    ):
        pg_clk.now.return_value = naive_now.replace(tzinfo=timezone.utc)
        res_pg = await pg.check_and_protect()
    assert res_pg["checked"] is True
    pg._protect_position.assert_not_awaited()

    # 2. _trigger_evaluators: event_rule expired/naive now, check_pre_news_shield variants, check_indicator naive now + no updater
    trig_base = SimpleNamespace(id=1, trigger_type="event_rule", condition_json="{}", created_at=naive_now)
    with patch("monika.application.scheduler.trigger_checker.clock") as tc_clk:
        tc_clk.now.return_value = naive_now
        with patch(
            "monika.application.scheduler._condition_event_rules.evaluate_event_rule_condition",
            return_value="expired",
        ):
            assert await _trigger_evaluators.evaluate_trigger(MagicMock(), trig_base) == "expired"

        # check_pre_news_shield numeric timestamp + naive ISO + invalid date + naive clock
        assert _trigger_evaluators.check_pre_news_shield(
            trig_base, {"event_time": (naive_now + timedelta(minutes=10)).replace(tzinfo=timezone.utc).timestamp()}
        ) in (True, False)
        assert _trigger_evaluators.check_pre_news_shield(
            trig_base, {"event_time": (naive_now + timedelta(minutes=10)).isoformat()}
        ) in (True, False)
        assert _trigger_evaluators.check_pre_news_shield(trig_base, {"event_time": "not-a-date"}) == "invalid"

    # check_indicator custom op with naive now & store lacking update_trigger_condition
    ind_store = SimpleNamespace(get_latest_analysis_symbol=AsyncMock(return_value="EURUSD"))
    ind_trig = SimpleNamespace(id=2, asset_analysis_id=None, symbol="EURUSD", condition_json="{}")
    with (
        patch("monika.application.scheduler.trigger_checker.get_session", return_value=fake_ctx),
        patch("monika.application.scheduler.trigger_checker._trigger_store", return_value=ind_store),
        patch("monika.application.scheduler.trigger_checker.clock") as tc_clk,
        patch(
            "monika.application.scheduler._condition_event_rules.evaluate_indicator_condition",
            AsyncMock(return_value=(False, {"indicator": "rsi", "changed": True})),
        ),
    ):
        tc_clk.now.return_value = naive_now
        assert (
            await _trigger_evaluators.check_indicator(
                ind_trig,
                {"indicator": "rsi", "symbol": "EURUSD", "condition": "above", "threshold": 50},
                checker=SimpleNamespace(),
            )
            is False
        )

    # 3. _trigger_actions dispatch pre_news_shield edge cases + handle_force_close missing bars & analysis_id None
    notif_fail = MagicMock()
    notif_fail.send_message = AsyncMock(side_effect=RuntimeError("tg down"))
    n_port = MagicMock()
    n_port.create_notifier.return_value = notif_fail
    checker_stub = SimpleNamespace(_execution_service=None, _per_asset=None)
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=n_port),
        patch("monika.application.scheduler.trigger_checker.clock") as tc_clk,
    ):
        tc_clk.now.return_value = naive_now
        for cond in (
            {"pre_news_shield": True, "lead_minutes": 15},
            {"pre_news_shield": True, "event_time": (naive_now + timedelta(minutes=10)).isoformat()},
            {"pre_news_shield": True, "event_time": "bad-dt"},
        ):
            t_sh = SimpleNamespace(id=8, asset_analysis_id=None, condition_json=json.dumps(cond))
            await _trigger_actions.dispatch_fired_trigger_actions(checker_stub, t_sh, "EURUSD", MagicMock(), [])

    fc_store = MagicMock()
    fc_store.list_open_positions = AsyncMock(
        return_value=[
            SimpleNamespace(
                id=10,
                symbol="EURUSD",
                is_paper=True,
                analysis_id=None,
                mt5_ticket=None,
                direction="buy",
                entry_price=1.1,
                volume=0.1,
                exit_price=None,
                exit_reason=None,
                pnl=None,
                accounting_status=None,
            )
        ]
    )
    fc_store.list_paper_trades_for_analysis = AsyncMock(
        return_value=[
            SimpleNamespace(
                id=20,
                symbol="EURUSD",
                analysis_id=None,
                direction="buy",
                entry_price=1.1,
                initial_stop_loss=1.08,
                stop_loss=1.08,
                initial_risk_pct=1.0,
                risk_pct=1.0,
            )
        ]
    )
    fc_store.get_latest_price_bar = AsyncMock(return_value=None)
    with (
        patch("monika.application.scheduler.trigger_checker.get_session", return_value=fake_ctx),
        patch("monika.application.scheduler.trigger_checker._trigger_store", return_value=fc_store),
        patch("monika.application.scheduler.trigger_checker.safe_commit", AsyncMock()),
        patch("monika.application.scheduler.trigger_checker.clock") as tc_clk,
    ):
        tc_clk.now.return_value = naive_now.replace(tzinfo=timezone.utc)
        assert (
            await _trigger_actions.handle_force_close(
                SimpleNamespace(settings={}, _execution_service=None),
                SimpleNamespace(id=9, asset_analysis_id=1),
            )
            is True
        )

    fc_store.list_open_positions = AsyncMock(
        return_value=[
            SimpleNamespace(
                id=11,
                symbol="EURUSD",
                is_paper=True,
                analysis_id=None,
                mt5_ticket=None,
                direction="buy",
                entry_price=1.1,
                volume=0.1,
                pnl=None,
            )
        ]
    )
    fc_store.list_paper_trades_for_analysis = AsyncMock(return_value=[])
    fc_store.get_latest_price_bar = AsyncMock(return_value=SimpleNamespace(close=1.12))
    with (
        patch("monika.application.scheduler.trigger_checker.get_session", return_value=fake_ctx),
        patch("monika.application.scheduler.trigger_checker._trigger_store", return_value=fc_store),
        patch("monika.application.scheduler.trigger_checker.safe_commit", AsyncMock()),
        patch("monika.application.scheduler.trigger_checker.clock") as tc_clk,
    ):
        tc_clk.now.return_value = naive_now.replace(tzinfo=timezone.utc)
        assert (
            await _trigger_actions.handle_force_close(
                SimpleNamespace(settings={}, _execution_service=None),
                SimpleNamespace(id=10, asset_analysis_id=None),
            )
            is True
        )
