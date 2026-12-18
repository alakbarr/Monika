from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
import json
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.risk.quant_scorecard import build_quant_scorecard
from monika.domain.indicators.regime_detector import RegimeState
from monika.domain.risk.approval_hub import ApprovalHub
from monika.domain.risk.evaluators.base import RiskEvaluatorBase
from monika.domain.risk.evaluators.execution_checks import RiskExecutionChecks
from monika.domain.risk.evaluators.intelligence_checks import RiskIntelligenceChecks
from monika.domain.risk.evaluators.market_checks import RiskMarketChecks
from monika.domain.risk.evaluators.portfolio_checks import RiskPortfolioChecks
from monika.domain.risk.evaluators.portfolio_sizing_helpers import (
    compute_open_position_heat_usd,
    compute_risk_unit_for_position,
    compute_risk_unit_from_open_position,
    resolve_effective_equity,
)
from monika.domain.risk.instruments.instruments import InstrumentSpec
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate


def _sizing(symbol: str = "EURUSD", direction: str = "BUY", lots: float = 0.1) -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction=direction,
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=lots,
        recommended_lots=lots,
        rr_ratio=2.0,
        is_valid=True,
    )


@pytest.mark.asyncio
async def test_evaluators_base_and_sizing_helpers_100() -> None:
    ev = RiskEvaluatorBase(
        settings={"trading": {"allow_hedging": True, "paper_trading": {"initial_balance": "bad"}}},
        mt5_client=SimpleNamespace(),
        data_provider=SimpleNamespace(),
    )
    assert ev._resolve_paper_initial_balance() == 10000.0
    assert ev._is_hedging_allowed() is True

    ev_bare = RiskEvaluatorBase()
    ev_bare.bind_context(SimpleNamespace(settings="bad", dry_run=False))
    assert ev_bare._resolve_is_paper(None) is False
    assert ev_bare._resolve_paper_initial_balance() == 10000.0
    assert RiskEvaluatorBase(settings={"allow_hedging": False})._is_hedging_allowed() is False

    # portfolio_sizing_helpers.py branches (61-65 included)
    assert resolve_effective_equity("bad", True, "also_bad") == 0.0
    assert resolve_effective_equity(None, True, False) == 0.0
    assert resolve_effective_equity(None, True, 0.0) == 0.0
    assert resolve_effective_equity(None, True, 5000.0) == 5000.0

    assert compute_risk_unit_for_position("EURUSD", 0.2, base_risk_pct=-1.0, max_lot=1.0, eff_eq=10000.0) == 0.2
    assert compute_risk_unit_for_position("EURUSD", "bad", base_risk_pct=-1.0, max_lot=1.0, eff_eq=10000.0) == 1.0
    assert compute_risk_unit_for_position("#NVDA", 5.0, base_risk_pct=-1.0, max_lot=1.0, eff_eq=10000.0) == 0.2

    sz_usd = SimpleNamespace(risk_percent=None, risk_amount_usd=100.0)
    assert (
        compute_risk_unit_for_position("EURUSD", 0.1, base_risk_pct=1.0, max_lot=1.0, eff_eq=10000.0, sz=sz_usd) == 1.0
    )
    sz_empty = SimpleNamespace(risk_percent=None, risk_amount_usd=None)
    assert (
        compute_risk_unit_for_position("EURUSD", 0.5, base_risk_pct=1.0, max_lot=1.0, eff_eq=10000.0, sz=sz_empty)
        == 0.5
    )

    assert (
        compute_risk_unit_for_position(
            "EURUSD", 0.1, base_risk_pct=1.0, max_lot=1.0, eff_eq=10000.0, raw_pos={"initial_risk_pct": 2.0}
        )
        == 2.0
    )
    assert (
        compute_risk_unit_for_position(
            "EURUSD", 0.1, base_risk_pct=1.0, max_lot=1.0, eff_eq=10000.0, raw_pos={"risk_amount_usd": 150.0}
        )
        == 1.5
    )

    assert (
        compute_risk_unit_from_open_position(
            "EURUSD", {"risk_amount_usd": 100.0}, base_risk_pct=1.0, max_lot=1.0, eff_eq=10000.0
        )
        == 1.0
    )
    assert (
        compute_risk_unit_from_open_position(
            "EURUSD", {"symbol": "EURUSD"}, base_risk_pct=1.0, max_lot=1.0, eff_eq=10000.0
        )
        is None
    )

    async def _eur_spec(_s: str) -> InstrumentSpec:
        return InstrumentSpec("EURUSD", 0.0001, 10.0, 100_000.0)

    assert (
        await compute_open_position_heat_usd(
            {"symbol": True}, eff_equity=10000.0, default_risk_pct=1.0, spec_resolver=_eur_spec
        )
    )[0] is False
    assert (
        await compute_open_position_heat_usd(
            SimpleNamespace(symbol="EURUSD", entry_price=1.1),
            eff_equity=10000.0,
            default_risk_pct=1.0,
            spec_resolver=_eur_spec,
        )
    )[0] is False
    assert (
        await compute_open_position_heat_usd(
            {"symbol": "EURUSD", "entry_price": 1.1, "volume": 0.1},
            eff_equity=10000.0,
            default_risk_pct=1.0,
            spec_resolver=_eur_spec,
        )
    )[0] is False

    with patch(
        "monika.domain.risk.evaluators.portfolio_sizing_helpers.abs",
        side_effect=InvalidOperation("overflow"),
    ):
        ok_ovf, _, msg_ovf = await compute_open_position_heat_usd(
            {"symbol": "EURUSD", "direction": "buy", "entry_price": 1.1000, "sl": 1.0950, "volume": 0.1},
            eff_equity=10000.0,
            default_risk_pct=1.0,
            spec_resolver=_eur_spec,
        )
        assert ok_ovf is False and "arithmetic error" in msg_ovf


@pytest.mark.asyncio
async def test_execution_checks_remaining_100() -> None:
    gate = RiskGate(settings={"trading": {"paper_trading": {"enabled": False}, "risk": {"min_rr_ratio": 1.5}}})
    ec: RiskExecutionChecks = gate.execution_checks

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await ec.check_consecutive_losses(None, "EURUSD"))[0] is False
        assert (await ec.check_not_paused(None))[0] is False
        assert (await ec.check_daily_trade_count(None))[0] is False
        assert (await ec.check_max_positions(None))[0] is False
        assert (await ec.check_no_duplicate(None, "EURUSD"))[0] is False
        assert (await ec.check_post_loss_cooldown(None, "EURUSD"))[0] is False

    repo_streak = SimpleNamespace(count_recent_closed_losses=AsyncMock(return_value=3))
    g_strict = RiskGate(
        settings={"trading": {"paper_trading": {"enabled": True, "streak_loss_policy": "strict"}}},
        data_provider=repo_streak,
    )
    assert (await g_strict.execution_checks.check_consecutive_losses(None, "EURUSD", is_paper=True))[0] is False

    repo_zero_streak = SimpleNamespace(count_recent_closed_losses=AsyncMock(return_value=0))
    g_strict_pass = RiskGate(
        settings={
            "trading": {
                "auto_execute": False,
                "paper_trading": {"enabled": True, "streak_loss_policy": "strict"},
                "risk": {"max_consecutive_losses_per_symbol": 3},
            }
        },
        data_provider=repo_zero_streak,
    )
    with patch(
        "monika.domain.ports.get_default_suspended_symbols_provider",
        return_value=lambda _s: SimpleNamespace(get_suspended_symbols=AsyncMock(return_value=set())),
    ):
        assert (await g_strict_pass.execution_checks.check_consecutive_losses(None, "EURUSD", is_paper=True))[0] is True

    future_iso = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    past_iso = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    repo_pause_future = SimpleNamespace(
        get_pause_and_kill_status=AsyncMock(
            return_value={
                "pause_configs": [{"key": "manual_trading_paused", "value": f"true:wait|unpause_at:{future_iso}"}],
                "risk_state": None,
            }
        )
    )
    assert (await RiskGate(settings={}, data_provider=repo_pause_future)._check_not_paused(None))[0] is False

    repo_pause_exp = SimpleNamespace(
        get_pause_and_kill_status=AsyncMock(
            return_value={
                "pause_configs": [{"key": "manual_trading_paused", "value": f"true:done|unpause_at:{past_iso}"}],
                "risk_state": None,
            }
        )
    )
    g_unp = RiskGate(settings={}, data_provider=repo_pause_exp)
    assert (await g_unp._check_not_paused(None))[0] is True
    assert g_unp._pending_auto_unpause is not None

    # circuit_breaker_paused JSON states: inactive, invalid JSON, malformed dict, active naive/aware, expired, bad expiry, unbounded
    import json as _json
    import monika.core.primitives.clock as _clk

    orig_now = _clk.now
    try:
        _clk.now = lambda: datetime(2026, 8, 19, 12, 0, tzinfo=None)
        for raw_val, expected_ok in [
            ("{}", True),
            ("not-json", False),
            (_json.dumps({"components": []}), False),
            (_json.dumps({"components": {"EA": "bad-entry"}}), False),
            (_json.dumps({"components": {"EA": {"expires_at": "bad-dt"}}}), False),
            (_json.dumps({"components": {"EA": {"expires_at": "2026-08-19T12:10:00", "reason": "stale"}}}), False),
            (_json.dumps({"components": {"EA": {"expires_at": "2026-08-19T11:50:00+00:00", "reason": "old"}}}), True),
        ]:
            cb_repo = SimpleNamespace(
                get_pause_and_kill_status=AsyncMock(
                    return_value={
                        "pause_configs": [{"key": "circuit_breaker_paused", "value": raw_val}],
                        "risk_state": None,
                    }
                )
            )
            assert (await RiskGate(settings={}, data_provider=cb_repo)._check_not_paused(None))[0] is expected_ok
    finally:
        _clk.now = orig_now

    assert (await ec.check_sizing_valid(SizingResult(**{**_sizing().__dict__, "direction": "FLAT"})))[0] is True
    assert (
        await ec.check_sizing_valid(
            SizingResult(
                **{
                    **_sizing().__dict__,
                    "direction": "SELL",
                    "entry_price": 1.10,
                    "stop_loss": 1.11,
                    "take_profit": None,
                }
            )
        )
    )[0] is True

    assert (await ec.check_lot_size(_sizing(symbol="#NVDA", lots=50.0)))[0] is True
    with patch("monika.domain.risk.instruments.instruments.get_instrument_spec", return_value=None):
        assert (await ec.check_lot_size(_sizing(symbol="#NVDA", lots=1.0)))[0] is False
    with patch("monika.domain.market.instrument_identity.is_equity_cfd_symbol", side_effect=RuntimeError("boom")):
        assert (await ec.check_lot_size(_sizing(symbol="#NVDA", lots=1.0)))[0] is False

    tick_c = SimpleNamespace(
        is_connected=AsyncMock(return_value=True), get_tick=AsyncMock(return_value={"bid": 1.1, "ask": 1.1005})
    )
    ec_tick = RiskGate(settings={"paper_trading": {"enabled": False}}, mt5_client=tick_c).execution_checks
    with patch("monika.domain.risk.instruments.instruments.get_instrument_spec", return_value=None):
        assert (await ec_tick.check_max_spread(None, "EURUSD", is_paper=False))[0] is False
    with patch(
        "monika.domain.risk.instruments.instruments.get_instrument_spec",
        return_value=InstrumentSpec("EURUSD", 1e-320, 10.0, 100_000.0),
    ):
        assert (await ec_tick.check_max_spread(None, "EURUSD", is_paper=False))[0] is False

    tick_none = SimpleNamespace(is_connected=AsyncMock(return_value=True), get_tick=AsyncMock(return_value=None))
    assert (
        await RiskGate(
            settings={"paper_trading": {"enabled": False}}, mt5_client=tick_none
        ).execution_checks.check_max_spread(None, "EURUSD", is_paper=False)
    )[0] is False

    bare_c = SimpleNamespace(is_connected=AsyncMock(return_value=True))
    assert (
        await RiskGate(
            settings={"paper_trading": {"enabled": False}}, mt5_client=bare_c
        ).execution_checks.check_max_spread(None, "EURUSD", is_paper=False)
    )[0] is False

    for sp_payload in (
        {"spread_points": 5.0, "bid": True, "ask": 1.1},
        {"spread_points": 5.0, "bid": "bad", "ask": 1.1},
        {"spread_points": 5.0, "bid": 1.1, "ask": True},
        {"spread_points": 5.0, "bid": 1.1, "ask": "bad"},
        {"spread_points": 5.0, "bid": 1.1, "ask": -1.0},
    ):
        sp_c = SimpleNamespace(is_connected=AsyncMock(return_value=True), get_spread=AsyncMock(return_value=sp_payload))
        assert (await RiskGate(settings={}, mt5_client=sp_c)._check_max_spread(None, "EURUSD", is_paper=False))[
            0
        ] is False

    ok_sp_c = SimpleNamespace(
        is_connected=AsyncMock(return_value=True), get_spread=AsyncMock(return_value={"spread_points": 5.0})
    )
    for bad_max in (True, -10.0):
        assert (
            await RiskGate(
                settings={"trading": {"risk": {"max_spread_points": {"EURUSD": bad_max}}}},
                mt5_client=ok_sp_c,
            )._check_max_spread(None, "EURUSD", is_paper=False)
        )[0] is False

    sim_pos = [SimpleNamespace(symbol="EURUSD", direction="sell", source_strategy_id="strat_b")]
    assert (
        await RiskGate(settings={"trading": {"allow_hedging": False}}).execution_checks.check_no_duplicate(
            None, "EURUSD", simulated_positions=sim_pos, direction="buy", source_strategy_id="strat_a"
        )
    )[0] is False
    assert (
        await RiskGate(settings={"trading": {"allow_hedging": True}}).execution_checks.check_no_duplicate(
            None, "EURUSD", simulated_positions=sim_pos, direction="buy", source_strategy_id="strat_a"
        )
    )[0] is True

    for snap_data, expected_ok in (
        (
            {
                "pending_rows": [(11, None, "buy", None)],
                "paper_rows": [],
                "outside_pair_conflict_id": None,
                "pair_group_count": 0,
                "existing_rows": [],
            },
            False,
        ),
        (
            {
                "pending_rows": [],
                "paper_rows": [(22, None, "buy", None)],
                "outside_pair_conflict_id": None,
                "pair_group_count": 0,
                "existing_rows": [],
            },
            False,
        ),
        (
            {
                "pending_rows": [],
                "paper_rows": [],
                "outside_pair_conflict_id": None,
                "pair_group_count": 0,
                "existing_rows": [],
            },
            True,
        ),
    ):
        repo_pg = SimpleNamespace(get_active_exposure_snapshot=AsyncMock(return_value=snap_data))
        res_pg = await RiskGate(settings={}, data_provider=repo_pg).execution_checks.check_no_duplicate(
            None, "EURUSD", pair_group_id="pg_1", is_paper=True
        )
        assert res_pg[0] is expected_ok

    repo_cd = SimpleNamespace(get_latest_stop_loss_hit=AsyncMock(return_value=None))
    assert (
        await RiskGate(settings={}, data_provider=repo_cd).execution_checks.check_post_loss_cooldown(
            None, "EURUSD", as_of=datetime(2026, 5, 1, 12, 0)
        )
    )[0] is True


@pytest.mark.asyncio
async def test_intelligence_and_market_checks_100(db_session) -> None:
    gate = RiskGate(settings={"trading": {"paper_trading": {"enabled": True}}})
    ic: RiskIntelligenceChecks = gate.intelligence_checks
    mc: RiskMarketChecks = gate.market_checks

    assert (
        await ic.check_timesfm_expectancy(
            None, "EURUSD", "BUY", _sizing(), proposal=SimpleNamespace(source_strategy_id="connors_rsi2_equity")
        )
    )[0] is True

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await ic.check_timesfm_expectancy(None, "EURUSD", "BUY", _sizing(), is_backtest=False))[0] is True

    ana_fc = SimpleNamespace(
        metadata={
            "timesfm_forecast": {"is_fallback": False, "quantiles": {"q90": [1.12]}},
            "holding_period": "other_hp",
        },
        _trade_meta={},
        holding_period=None,
        reevaluation_trigger='{"other": 1}',
        adr_tp_pct_used=None,
    )
    assert await ic.check_timesfm_expectancy(None, "EURUSD", "BUY", _sizing(), proposal=ana_fc) == (
        True,
        "TimesFM expectancy passed (target within Q10-Q90 cone)",
    )

    ana_q2 = SimpleNamespace(
        metadata={"timesfm_quantiles": {"q90": [float("nan")]}}, _trade_meta={}, holding_period=None
    )
    assert (await ic.check_timesfm_expectancy(None, "EURUSD", "BUY", _sizing(), proposal=ana_q2))[0] is False

    for direction, q_dict, expected in (
        ("BUY", {"q10": []}, True),
        ("BUY", {"q10": [float("nan")], "q30": [1.094]}, False),
        ("SELL", {"q10": [float("nan")]}, False),
        ("SELL", {"q70": []}, True),
        ("SELL", {"q70": [1.106], "q90": [float("nan")]}, False),
        ("SELL", {"q10": [1.080], "q70": [1.106], "q90": [1.115]}, True),
        ("FLAT", {"q10": [1.08]}, True),
    ):
        sz = _sizing(direction=direction)
        if direction == "SELL":
            sz = SizingResult(**{**sz.__dict__, "entry_price": 1.1000, "stop_loss": 1.1050, "take_profit": 1.0900})
        ana_d = SimpleNamespace(metadata={"timesfm_quantiles": q_dict}, _trade_meta={})
        res_d = await ic.check_timesfm_expectancy(None, "EURUSD", direction, sz, proposal=ana_d)
        assert res_d[0] is expected

    assert (
        await ic.check_timesfm_expectancy(
            db_session,
            "EURUSD",
            "BUY",
            _sizing(),
            proposal=SimpleNamespace(
                metadata="not_dict", _trade_meta={"timesfm_quantiles": {"q90": [1.12]}}, holding_period=None
            ),
        )
    )[0] is True
    ic_db_fc = RiskGate(
        settings={"trading": {"paper_trading": {"enabled": True}}},
        data_provider=SimpleNamespace(
            get_latest_timesfm_forecast=AsyncMock(return_value={"is_fallback": False, "quantiles": {"q90": [1.12]}})
        ),
    ).intelligence_checks
    assert (
        await ic_db_fc.check_timesfm_expectancy(
            object(),
            "EURUSD",
            "BUY",
            _sizing(),
            proposal=SimpleNamespace(metadata=None, holding_period="scalp"),
        )
    )[0] is True
    assert (
        await ic.check_timesfm_expectancy(
            db_session,
            "EURUSD",
            "BUY",
            _sizing(),
            proposal=SimpleNamespace(metadata={"other_key": 1}, _trade_meta={}, holding_period=None),
        )
    )[0] is True
    assert (
        await ic.check_timesfm_expectancy(
            None,
            "EURUSD",
            "BUY",
            _sizing(),
            proposal=SimpleNamespace(
                metadata={"timesfm_quantiles": {"q30": {"not": "list"}, "q10": [1.08]}},
                _trade_meta={},
                holding_period=None,
            ),
        )
    )[0] is False

    async def _plain_unified(_s, _sym, _cfg):
        return 4, "plain"

    q_sc = build_quant_scorecard(
        strategy_id="s1", direction="buy", confidence=0.8, entry_price=1.10, stop_loss=1.09, take_profit=1.12
    )
    ana_q_good = SimpleNamespace(
        symbol="EURUSD",
        decision_source="edge_registry",
        decision="BUY",
        confidence=0.8,
        confluence_score=8,
        priced_in_score=2,
        confluence_factors_json=json.dumps({"quant_scorecard": q_sc}),
    )
    with patch("monika.domain.ports.get_default_unified_threshold_calculator", return_value=_plain_unified):
        assert (await ic.check_analysis_quality_scores(ana_q_good, session=object()))[0] is True

    ana_q_mismatch = SimpleNamespace(**{**ana_q_good.__dict__, "decision": "SELL"})
    with patch("monika.domain.ports.get_default_unified_threshold_calculator", return_value=None):

        class _PolAsOf:
            async def get_effective_threshold(self, _s, _sym, as_of=None):
                return 4, f"pol:{as_of}"

        class _PolNoAsOf:
            async def get_effective_threshold(self, _s, _sym):
                return 4, "pol_plain"

        with patch("monika.domain.ports.get_default_adaptive_risk_policy", return_value=_PolAsOf()):
            assert (await ic.check_analysis_quality_scores(ana_q_mismatch, session=object(), as_of=datetime.now(UTC)))[
                0
            ] is False

        with patch("monika.domain.ports.get_default_adaptive_risk_policy", return_value=_PolNoAsOf()):
            assert (await ic.check_analysis_quality_scores(ana_q_good, session=object()))[0] is True

        class _PolCrash:
            async def get_effective_threshold(self, _s, _sym):
                raise RuntimeError("pol crash")

        with patch("monika.domain.ports.get_default_adaptive_risk_policy", return_value=_PolCrash()):
            assert (await ic.check_analysis_quality_scores(ana_q_good, session=object()))[0] is True

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await ic.check_edge_status_not_paused(object(), is_backtest=False))[0] is False

    ev_legacy = SimpleNamespace(validate_strategy_for_trade=lambda strat, reg: (True, f"{strat}:{reg}"))
    ana_custom = SimpleNamespace(decision_source="llm", source_strategy_id="my_custom_strategy")
    ana_quant_ev = SimpleNamespace(decision_source="edge_registry", source_strategy_id="quant_strat")
    with patch("monika.domain.ports.get_default_evidence_store", return_value=ev_legacy):
        assert (await ic.check_evidence_gate(None, "EURUSD", analysis=ana_custom))[0] is True
        assert (await ic.check_evidence_gate(None, "EURUSD", analysis=ana_quant_ev))[0] is True

    hub = ApprovalHub.get_instance()
    orig_mandates = dict(hub._mandates)
    orig_active = hub._active_mandate_id
    try:
        hub.issue_mandate(operator="op", max_risk_pct=2.0)
        assert (await ic.check_bounded_mandate(None, "EURUSD", _sizing(), simulated_positions=None))[0] is True
        assert (await ic.check_bounded_mandate(object(), "EURUSD", _sizing(), simulated_positions=[]))[0] is True

        with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
            assert (await ic.check_bounded_mandate(object(), "EURUSD", _sizing()))[0] is False

        repo_no_dd = SimpleNamespace(count_open_positions=AsyncMock(return_value=0))
        with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=repo_no_dd):
            assert (await ic.check_bounded_mandate(object(), "EURUSD", _sizing()))[0] is True

        repo_neg_dd = SimpleNamespace(
            count_open_positions=AsyncMock(return_value=0),
            get_recent_drawdown=AsyncMock(return_value=-1.0),
        )
        with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=repo_neg_dd):
            assert (await ic.check_bounded_mandate(object(), "EURUSD", _sizing()))[0] is True
            assert (await ic.check_bounded_mandate(None, "EURUSD", SimpleNamespace(risk_percent="bad", leverage="x")))[
                0
            ] is False
            assert (
                await ic.check_bounded_mandate(None, "EURUSD", SimpleNamespace(risk_percent=1.0, leverage=float("nan")))
            )[0] is False
    finally:
        hub._mandates = orig_mandates
        hub._active_mandate_id = orig_active

    # market_checks.py remaining paths
    assert (await mc.check_flash_crash_cooldown("EURUSD", is_backtest=False))[0] is True
    g_fc_ok = RiskGate(settings={}, flash_crash_detector=SimpleNamespace(is_symbol_blocked=lambda _s: False))
    assert (await g_fc_ok.market_checks.check_flash_crash_cooldown("EURUSD"))[0] is True

    for vix_cfg in (
        {"pause": True, "defensive": 25},
        {"pause": "bad", "defensive": 25},
        {"pause": -1.0, "defensive": 25},
    ):
        g_vbad = RiskGate(settings={"trading": {"risk": {"vix_thresholds": vix_cfg}}})
        assert (await g_vbad.market_checks.check_vix_threshold(None))[0] is False

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await mc.check_vix_threshold(None))[0] is False
    g_vclose_bad = RiskGate(
        settings={},
        data_provider=SimpleNamespace(
            get_latest_vix_record=AsyncMock(return_value={"close": "bad", "date": datetime.now(UTC)})
        ),
    )
    assert (await g_vclose_bad.market_checks.check_vix_threshold(None))[0] is False

    with patch("zoneinfo.ZoneInfo", side_effect=RuntimeError("no tz")):
        assert (await mc.check_rollover_window("EURUSD", as_of=datetime(2026, 5, 6, 12, 0, tzinfo=UTC)))[0] is True

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await mc.check_news_window(None, "EURUSD"))[0] is False

    now_utc = datetime(2026, 5, 6, 12, 0, tzinfo=UTC)
    repo_news_bad_dt = SimpleNamespace(
        get_economic_calendar_status=AsyncMock(
            return_value={"latest_calendar_fetch": "bad", "total_events": 1, "has_future_coverage": True}
        )
    )
    assert (
        await RiskGate(settings={}, data_provider=repo_news_bad_dt)._check_news_window(None, "EURUSD", as_of=now_utc)
    )[0] is False

    repo_news_none_dt = SimpleNamespace(
        get_economic_calendar_status=AsyncMock(
            return_value={
                "latest_calendar_fetch": None,
                "total_events": 1,
                "has_future_coverage": False,
                "blacklisted_terms": ["FOMC"],
                "blacklist_events": [{"event_time": None}, {"event_time": now_utc, "event_name": "Retail Sales"}],
                "upcoming_high_impact": None,
            }
        )
    )
    assert (
        await RiskGate(
            settings={"paper_trading": {"enabled": True}}, data_provider=repo_news_none_dt
        )._check_news_window(None, "EURUSD", as_of=now_utc, is_paper=True)
    )[0] is False

    repo_news_ok = SimpleNamespace(
        get_economic_calendar_status=AsyncMock(
            return_value={
                "latest_calendar_fetch": now_utc - timedelta(minutes=10),
                "total_events": 5,
                "has_future_coverage": True,
                "blacklisted_terms": ["FOMC"],
                "blacklist_events": [{"event_time": None}, {"event_time": now_utc, "event_name": "Retail Sales"}],
                "upcoming_high_impact": None,
            }
        )
    )
    assert (
        await RiskGate(settings={}, data_provider=repo_news_ok)._check_news_window(
            None, "EURUSD", as_of=now_utc, is_paper=True
        )
    )[0] is True

    g_eq_slot = RiskGate(settings={"trading": {"risk": {"slot_decay_weights": [1.0, 0.5]}}})
    assert (await g_eq_slot.market_checks.check_schmitt_regime(None, "#NVDA"))[0] is True

    with patch(
        "monika.domain.indicators.regime_detector.get_schmitt_regime_detector",
        return_value=SimpleNamespace(state=RegimeState.FUSED, last_density=0.5),
    ):
        with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
            assert (await mc.check_schmitt_regime(None, "EURUSD"))[0] is False
        repo_cnt1 = SimpleNamespace(count_open_positions=AsyncMock(return_value=1))
        assert (
            await RiskGate(settings={}, data_provider=repo_cnt1).market_checks.check_schmitt_regime(
                None, "EURUSD", simulated_positions=None
            )
        )[0] is True

    assert (
        await mc.check_macro_regime(None, "EURUSD", "BUY", proposal=SimpleNamespace(source_strategy_id="gap_fade"))
    )[0] is True
    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await mc.check_macro_regime(None, "EURUSD", "BUY"))[0] is False

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await mc.check_vpin_toxicity(None, "BTCUSD", as_of=now_utc))[0] is False
    g_vpin_nan = RiskGate(
        settings={}, data_provider=SimpleNamespace(get_latest_vpin=AsyncMock(return_value=float("nan")))
    )
    assert (await g_vpin_nan.market_checks.check_vpin_toxicity(None, "BTCUSD", as_of=now_utc))[0] is False

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        rollover_t = datetime(2026, 5, 6, 22, 0, tzinfo=UTC)
        assert (await mc.check_adv_liquidity(None, "EURUSD", _sizing(lots=0.1), as_of=rollover_t, is_backtest=False))[
            0
        ] is False
        assert (await mc.check_adv_liquidity(None, "EURUSD", _sizing(lots=0.1), as_of=rollover_t, is_backtest=True))[
            0
        ] is True

    repo_few_valid = SimpleNamespace(get_daily_ohlcv_volumes=AsyncMock(return_value=[None, None, None, None, 100.0]))
    assert (
        await RiskGate(settings={}, data_provider=repo_few_valid).market_checks.check_adv_liquidity(
            None, "EURUSD", _sizing(), as_of=now_utc
        )
    )[0] is False

    repo_zero_adv = SimpleNamespace(get_daily_ohlcv_volumes=AsyncMock(return_value=[0.0, 0.0, 0.0, 0.0, 0.0]))
    g_cfd_tight = RiskGate(
        settings={},
        data_provider=repo_zero_adv,
        mt5_client=SimpleNamespace(get_spread=AsyncMock(return_value={"bid": 100.0, "ask": 100.05})),
    )
    assert (await g_cfd_tight.market_checks.check_adv_liquidity(None, "#NVDA", _sizing(symbol="#NVDA"), as_of=now_utc))[
        0
    ] is True
    g_cfd_wide = RiskGate(
        settings={},
        data_provider=repo_zero_adv,
        mt5_client=SimpleNamespace(get_spread=AsyncMock(return_value={"bid": 100.0, "ask": 101.0})),
    )
    assert (await g_cfd_wide.market_checks.check_adv_liquidity(None, "#NVDA", _sizing(symbol="#NVDA"), as_of=now_utc))[
        0
    ] is False
    g_cfd_no_sp = RiskGate(
        settings={}, data_provider=repo_zero_adv, mt5_client=SimpleNamespace(get_spread=AsyncMock(return_value=None))
    )
    assert (await g_cfd_no_sp.market_checks.check_adv_liquidity(None, "#NVDA", _sizing(symbol="#NVDA"), as_of=now_utc))[
        0
    ] is True
    g_cfd_no_mt5 = RiskGate(settings={}, data_provider=repo_zero_adv, mt5_client=None)
    assert (
        await g_cfd_no_mt5.market_checks.check_adv_liquidity(None, "#NVDA", _sizing(symbol="#NVDA"), as_of=now_utc)
    )[0] is True
    g_cfd_zero_mid = RiskGate(
        settings={},
        data_provider=repo_zero_adv,
        mt5_client=SimpleNamespace(get_spread=AsyncMock(return_value={"bid": 0.0, "ask": 0.0})),
    )
    assert (
        await g_cfd_zero_mid.market_checks.check_adv_liquidity(None, "#NVDA", _sizing(symbol="#NVDA"), as_of=now_utc)
    )[0] is True

    repo_adv_small = SimpleNamespace(get_daily_ohlcv_volumes=AsyncMock(return_value=[1000.0] * 5))
    g_adv_eq = RiskGate(settings={}, data_provider=repo_adv_small)
    assert (
        await g_adv_eq.market_checks.check_adv_liquidity(
            None, "#NVDA", _sizing(symbol="#NVDA", lots=1.0), as_of=now_utc
        )
    )[0] is False
    assert (await g_adv_eq.market_checks.check_adv_liquidity(None, "EURUSD", _sizing(lots=-0.1), as_of=now_utc))[
        0
    ] is False


@pytest.mark.asyncio
async def test_portfolio_checks_remaining_100() -> None:
    gate = RiskGate(settings={"trading": {"risk": {"max_daily_drawdown_percent": 3.0, "max_portfolio_heat_pct": 4.0}}})
    pc: RiskPortfolioChecks = gate.portfolio_checks

    assert (await pc.check_strategy_factor_exposure(None, analysis=None))[0] is True
    g_scalar_ff = RiskGate(
        settings={"trading": {"risk": {"max_positions_per_factor_family": 5, "metals_breakout_max_concurrent": 2}}},
        data_provider=SimpleNamespace(get_analysis_factor_slot=AsyncMock(return_value=(None, None))),
    )
    assert (
        await g_scalar_ff.portfolio_checks.check_strategy_factor_exposure(
            None,
            analysis={"source_strategy_id": "asia_brk_metals"},
            simulated_positions=[
                SimpleNamespace(analysis_id=None, source_strategy_id=None, decision_source=None),
                SimpleNamespace(analysis_id=42, source_strategy_id=None, decision_source=None),
            ],
        )
    )[0] is True
    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (
            await pc.check_strategy_factor_exposure(
                None, analysis={"source_strategy_id": "asia_brk_metals"}, simulated_positions=None
            )
        )[0] is False

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await pc.check_weekly_drawdown(None, equity=10000.0))[0] is False
    g_nan_weekly = RiskGate(
        settings={"trading": {"paper_trading": {"enabled": False}}},
        data_provider=SimpleNamespace(
            get_live_drawdown_snapshot=AsyncMock(return_value={"weekly_live_pnl_usd": [float("nan")]})
        ),
    )
    assert (await g_nan_weekly.portfolio_checks.check_weekly_drawdown(None, equity=10000.0, is_paper=False))[0] is False

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await pc.check_daily_drawdown(None, equity=10000.0))[0] is False

    paper_row_ok = {
        "id": 1,
        "symbol": "EURUSD",
        "direction": "buy",
        "entry_price": 1.1000,
        "initial_stop_loss": 1.0950,
        "initial_risk_pct": 1.0,
        "last_db_price": None,
    }
    repo_paper_live_px = SimpleNamespace(
        get_paper_drawdown_snapshot=AsyncMock(return_value={"today_closed": [], "open_papers": [paper_row_ok]})
    )
    mt5_quote = SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 1.1010}))
    assert (
        await RiskGate(
            settings={}, data_provider=repo_paper_live_px, mt5_client=mt5_quote
        ).portfolio_checks.check_daily_drawdown(None, equity=10000.0, is_paper=True)
    )[0] is True

    for q_ret in ("not_dict", {"bid": 0.0}):
        assert (
            await RiskGate(
                settings={},
                data_provider=repo_paper_live_px,
                mt5_client=SimpleNamespace(get_current_price=AsyncMock(return_value=q_ret)),
            ).portfolio_checks.check_daily_drawdown(None, equity=10000.0, is_paper=True)
        )[0] is False

    mt5_quote_err = SimpleNamespace(get_current_price=AsyncMock(side_effect=RuntimeError("q err")))
    assert (
        await RiskGate(
            settings={}, data_provider=repo_paper_live_px, mt5_client=mt5_quote_err
        ).portfolio_checks.check_daily_drawdown(None, equity=10000.0, is_paper=True)
    )[0] is False

    paper_row_bad_anchor = {
        "id": 2,
        "symbol": "EURUSD",
        "direction": "buy",
        "entry_price": 1.1000,
        "initial_stop_loss": 1.1100,
        "initial_risk_pct": 1.0,
        "last_db_price": 1.1005,
    }
    repo_bad_anchor = SimpleNamespace(
        get_paper_drawdown_snapshot=AsyncMock(return_value={"today_closed": [], "open_papers": [paper_row_bad_anchor]})
    )
    assert (
        await RiskGate(settings={}, data_provider=repo_bad_anchor).portfolio_checks.check_daily_drawdown(
            None, equity=10000.0, is_paper=True
        )
    )[0] is False

    paper_row_no_rp = {
        "id": 3,
        "symbol": "EURUSD",
        "direction": "buy",
        "entry_price": 1.1000,
        "initial_stop_loss": 1.0950,
        "initial_risk_pct": None,
        "risk_pct": None,
        "last_db_price": 1.1005,
    }
    repo_no_rp = SimpleNamespace(
        get_paper_drawdown_snapshot=AsyncMock(return_value={"today_closed": [], "open_papers": [paper_row_no_rp]})
    )
    assert (
        await RiskGate(settings={}, data_provider=repo_no_rp).portfolio_checks.check_daily_drawdown(
            None, equity=10000.0, is_paper=True
        )
    )[0] is False

    repo_live_ok = SimpleNamespace(get_live_drawdown_snapshot=AsyncMock(return_value={"today_realized_pnl": 0.0}))
    assert (
        await RiskGate(
            settings={},
            data_provider=repo_live_ok,
            mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=None)),
        ).portfolio_checks.check_daily_drawdown(None, equity=10000.0, is_paper=False)
    )[0] is False
    assert (
        await RiskGate(
            settings={},
            data_provider=repo_live_ok,
            mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[{"profit": float("nan")}])),
        ).portfolio_checks.check_daily_drawdown(None, equity=10000.0, is_paper=False)
    )[0] is False

    repo_live_nan = SimpleNamespace(
        get_live_drawdown_snapshot=AsyncMock(return_value={"today_realized_pnl": float("nan")})
    )
    assert (
        await RiskGate(
            settings={},
            data_provider=repo_live_nan,
            mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[])),
        ).portfolio_checks.check_daily_drawdown(None, equity=10000.0, is_paper=False)
    )[0] is False

    assert (
        await RiskGate(
            settings={},
            data_provider=repo_live_ok,
            mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[{"profit": -1e307}])),
        ).portfolio_checks.check_daily_drawdown(None, equity=1e-10, is_paper=False)
    )[0] is False

    repo_live_loss = SimpleNamespace(get_live_drawdown_snapshot=AsyncMock(return_value={"today_realized_pnl": -100.0}))
    assert (
        await RiskGate(
            settings={"trading": {"risk": {"max_daily_drawdown_percent": 3.0}}},
            data_provider=repo_live_loss,
            mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[{"profit": -250.0}])),
        ).portfolio_checks.check_daily_drawdown(None, equity=10000.0, is_paper=False)
    )[0] is False

    g_neg_lim = RiskGate(settings={"trading": {"risk": {"correlation_limit": -1}}})
    assert (await g_neg_lim.portfolio_checks.check_correlation_exposure(None, "EURUSD", "buy", simulated_positions=[]))[
        0
    ] is False

    assert (
        await pc.check_correlation_exposure(
            None, "EURUSD", "buy", simulated_positions=[{"symbol": "GBPUSD", "direction": "buy"}]
        )
    )[0] is False

    assert (
        await pc.check_correlation_exposure(
            None,
            "EURUSD",
            "buy",
            simulated_positions=[{"symbol": "GBPUSD", "direction": "buy", "volume": 0.1}],
            volume=float("nan"),
        )
    )[0] is False
    assert (
        await pc.check_correlation_exposure(
            None,
            "EURUSD",
            "buy",
            simulated_positions=[{"symbol": "GBPUSD", "direction": "buy", "volume": 0.1}],
            sizing=_sizing(lots=float("nan")),
        )
    )[0] is False
    with patch("monika.domain.market.dynamic_correlation.get_rolling_correlation", AsyncMock(return_value=(0.1, "db"))):
        assert (
            await pc.check_correlation_exposure(
                None,
                "EURUSD",
                "buy",
                simulated_positions=[{"symbol": "GBPUSD", "direction": "buy", "volume": 0.1}],
                sizing=_sizing(lots=0.1),
            )
        )[0] is True

    pc_direct = RiskPortfolioChecks(settings={})
    with patch("monika.domain.market.dynamic_correlation.get_rolling_correlation", AsyncMock(return_value=(0.1, "db"))):
        assert (
            await pc_direct.check_correlation_exposure(
                None, "EURUSD", "buy", simulated_positions=[{"symbol": "GBPUSD", "direction": "buy", "volume": 0.1}]
            )
        )[0] is True

    g_empty_mat = RiskGate(
        settings=gate.settings, data_provider=SimpleNamespace(get_symbol_closes=AsyncMock(return_value={}))
    )
    with (
        patch.object(g_empty_mat.dynamic_correlation_matrix, "get_matrix", AsyncMock(return_value={})),
        patch("monika.domain.market.dynamic_correlation.get_rolling_correlation", AsyncMock(return_value=(0.1, "db"))),
    ):
        assert (
            await g_empty_mat.portfolio_checks.check_correlation_exposure(
                None, "EURUSD", "buy", simulated_positions=[{"symbol": "GBPUSD", "direction": "buy", "volume": 0.1}]
            )
        )[0] is True

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await pc.check_total_portfolio_heat(None, _sizing(), equity=10000.0))[0] is False

    sz_nan_risk = SizingResult(**{**_sizing().__dict__, "risk_amount_usd": float("nan")})
    assert (await pc.check_total_portfolio_heat(None, sz_nan_risk, equity=10000.0, simulated_positions=[]))[0] is False
    sz_inf_pct = SizingResult(**{**_sizing().__dict__, "risk_amount_usd": 1e308})
    assert (await pc.check_total_portfolio_heat(None, sz_inf_pct, equity=1e-10, simulated_positions=[]))[0] is False

    g_spec_fb = RiskGate(settings=gate.settings)

    class _DynErrSizer:
        async def _get_instrument_spec_dynamic(self, _sess, _sym):
            raise RuntimeError("dyn err")

        def _get_instrument_spec(self, _sym):
            return InstrumentSpec("EURUSD", 0.0001, 10.0, 100_000.0)

    g_spec_fb._sizer = _DynErrSizer()
    assert (
        await g_spec_fb.portfolio_checks.check_total_portfolio_heat(
            None,
            _sizing(),
            equity=10000.0,
            simulated_positions=[
                {"symbol": "EURUSD", "direction": "buy", "entry_price": 1.1, "sl": 1.095, "volume": 0.1}
            ],
        )
    )[0] is True

    with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=None):
        assert (await pc.check_copula_tail_risk(None, "EURUSD", simulated_positions=None))[0] is False
        with patch(
            "monika.domain.ports.get_default_copula_tail_risk_fitter",
            return_value=lambda _a, _b: {"lower_tail_dependence": 0.0},
        ):
            assert (await pc.check_copula_tail_risk(None, "EURUSD", simulated_positions=[{"symbol": "GBPUSD"}]))[
                0
            ] is True


@pytest.mark.asyncio
async def test_position_sizing_and_core_remaining_100() -> None:
    import monika.domain.risk._sizing_core as sc
    from monika.domain.risk.position_sizing import PositionSizer, calculate_lot_size

    calculate_core_sizing = sc.calculate_core_sizing

    assert sc._parse_finite_float(Decimal("1e999999999")) is None
    assert sc._parse_finite_float(10**400) is None
    assert sc._clean_finite_or_zero("non_num") == 0.0
    assert sc._clean_finite_or_zero(float("inf")) == 0.0
    assert sc._clean_finite_or_zero(10**400) == 0.0

    sizer_no_dyn = PositionSizer(
        {
            "trading": {
                "decision_mode": "hybrid",
                "risk": {"risk_percent_per_trade": 1.0, "dynamic_risk_scaling": False, "ai_risk_multiplier": "bad"},
            }
        }
    )
    pct, _ = sc.resolve_bounded_risk_percent(
        sizer_no_dyn,
        2.0,
        {"risk_percent_per_trade": 1.0, "dynamic_risk_scaling": False, "dynamic_risk_max_pct": 3.0},
        "EURUSD",
        enforce_ceiling=True,
    )
    assert pct == 1.0
    pct_dyn, _ = sc.resolve_bounded_risk_percent(
        sizer_no_dyn,
        2.0,
        {"risk_percent_per_trade": 1.0, "dynamic_risk_scaling": True, "dynamic_risk_max_pct": 3.0},
        "EURUSD",
        enforce_ceiling=True,
    )
    assert pct_dyn == 2.0
    assert (
        sc.resolve_ai_risk_multiplier(
            sizer_no_dyn.settings, risk_cfg={"ai_risk_multiplier": None}, is_ai_discretionary=True
        )
        == 1.0
    )
    assert (
        sc.resolve_ai_risk_multiplier(
            sizer_no_dyn.settings, risk_cfg={"ai_risk_multiplier": "bad"}, is_ai_discretionary=True
        )
        == 1.0
    )
    assert (
        sc.resolve_ai_risk_multiplier(
            sizer_no_dyn.settings, risk_cfg={"ai_risk_multiplier": float("nan")}, is_ai_discretionary=True
        )
        == 1.0
    )
    assert sc.apply_vix_multiplier(1.0, {}, "bad", default_defensive=False) == pytest.approx(0.25)
    assert sc.apply_vix_multiplier(1.0, {"vix_thresholds": None}, 12.0, default_defensive=False) == pytest.approx(1.0)

    with patch("monika.domain.ports.get_default_regime_classifier", return_value=lambda *_a, **_k: "not_dict"):
        assert await sc.get_regime_size_multiplier(None, "EURUSD", {}) == 1.0

    tfm_calc = SimpleNamespace(
        calculate_skew_from_quantiles=lambda _q, current_price: {"bias": "bull", "skew_ratio": 0.2},
        get_sizing_multiplier=lambda _s, direction: 1.4,
    )
    bars_30 = [{"close": 1.1 + 0.001 * i} for i in range(30)]
    repo_dyn = SimpleNamespace(
        get_latest_timesfm_forecast=AsyncMock(
            return_value={"is_fallback": False, "volatility_expansion_ratio": 1.1, "quantiles": {"q50": [1.1]}}
        ),
        get_recent_price_bars=AsyncMock(return_value=bars_30),
        get_loss_streak=AsyncMock(side_effect=RuntimeError("streak err")),
        get_daily_trades_count=AsyncMock(return_value=0),
    )
    with (
        patch(
            "monika.domain.ports.get_default_regime_classifier", return_value=lambda *_a, **_k: {"size_multiplier": 1.0}
        ),
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_dyn),
        patch("monika.domain.ports.get_default_timesfm_alpha_calculator", return_value=tfm_calc),
        patch(
            "monika.domain.ports.get_default_evt_tail_calculator",
            return_value=lambda _r: {"risk_sizing_multiplier": 1.2, "tail_risk_regime": "normal", "shape_xi": 0.1},
        ),
    ):
        rp_out, _, _ = await sc.apply_dynamic_session_risk_multipliers(
            sizer_no_dyn,
            session=None,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            risk_pct=1.0,
            base_risk_pct=1.0,
            risk_ceiling=0.95,
            risk_cfg={"dynamic_risk_scaling": False, "min_risk_multiplier_floor": 0.2},
            settings_dict={"paper_trading": "invalid"},
            vix_level=12.0,
            as_of=None,
            is_paper=True,
            enforce_ceiling=True,
        )
        assert rp_out == 0.95

    with (
        patch(
            "monika.domain.ports.get_default_regime_classifier", return_value=lambda *_a, **_k: {"size_multiplier": 1.0}
        ),
        patch(
            "monika.domain.ports.get_default_risk_data_provider",
            side_effect=[repo_dyn, repo_dyn, RuntimeError("streak err"), None],
        ),
        patch("monika.domain.ports.get_default_timesfm_alpha_calculator", return_value=None),
        patch("monika.domain.ports.get_default_evt_tail_calculator", return_value=None),
    ):
        rp_no_tfm, _, _ = await sc.apply_dynamic_session_risk_multipliers(
            sizer_no_dyn,
            session=None,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            risk_pct=1.0,
            base_risk_pct=1.0,
            risk_ceiling=None,
            risk_cfg={"dynamic_risk_scaling": True},
            settings_dict={"paper_trading": {"streak_loss_policy": "disabled"}},
            vix_level=12.0,
            as_of=None,
            is_paper=True,
            enforce_ceiling=False,
        )
        assert rp_no_tfm == 1.0

    with (
        patch("monika.domain.ports.get_default_regime_classifier", return_value=None),
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=None),
        patch("monika.domain.ports.get_default_timesfm_alpha_calculator", return_value=None),
        patch("monika.domain.ports.get_default_evt_tail_calculator", return_value=None),
    ):
        rp_none_repo, _, _ = await sc.apply_dynamic_session_risk_multipliers(
            sizer_no_dyn,
            session=None,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            risk_pct=1.0,
            base_risk_pct=1.0,
            risk_ceiling=None,
            risk_cfg={"dynamic_risk_scaling": True},
            settings_dict={"paper_trading": {"streak_loss_policy": "warn_and_scale"}},
            vix_level=12.0,
            as_of=None,
            is_paper=True,
            enforce_ceiling=False,
        )
        assert rp_none_repo == 1.0

    spec_eu = InstrumentSpec("EURUSD", 0.0001, 10.0, 100_000.0, 0.01, 100.0, 0.01, 5, 0.0)
    assert (
        calculate_core_sizing(
            sizer_no_dyn,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=spec_eu,
            mt5_margin_usd=100.0,
            emit_log=False,
        ).is_valid
        is True
    )
    assert (
        calculate_core_sizing(
            sizer_no_dyn,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=None,
            emit_log=False,
        ).is_valid
        is False
    )
    assert (
        calculate_core_sizing(
            sizer_no_dyn,
            SizingResult,
            symbol="EURUSD",
            direction="hold",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=spec_eu,
            emit_log=False,
        ).is_valid
        is False
    )
    assert (
        calculate_core_sizing(
            sizer_no_dyn,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=spec_eu,
            avg_atr=-1.0,
            emit_log=False,
        ).is_valid
        is False
    )

    assert (
        calculate_core_sizing(
            sizer_no_dyn,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            account_equity=1e308,
            risk_pct=500.0,
            spec=spec_eu,
            emit_log=False,
        ).is_valid
        is False
    )
    assert (
        calculate_core_sizing(
            sizer_no_dyn,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10001,
            stop_loss=1.10000,
            take_profit=1.12,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=InstrumentSpec("EURUSD", 0.0001, 10.0, 100_000.0, digits=2),
            emit_log=False,
        ).is_valid
        is False
    )

    # Emax=4 overflows at 1e+5 (100_000): min_lot overflow (549-551) & d_actual_risk overflow (630-631)
    with localcontext() as ctx:
        ctx.Emax = 4
        assert (
            calculate_core_sizing(
                sizer_no_dyn,
                SizingResult,
                symbol="EURUSD",
                direction="buy",
                entry_price=21.0,
                stop_loss=1.0,
                take_profit=None,
                account_equity=10.0,
                risk_pct=1.0,
                spec=InstrumentSpec(
                    "EURUSD", 0.01, 1.0, 100_000.0, min_lot=100.0, lot_step=100.0, max_lot=100.0, digits=2
                ),
                emit_log=False,
            ).is_valid
            is False
        )
        assert (
            calculate_core_sizing(
                sizer_no_dyn,
                SizingResult,
                symbol="EURUSD",
                direction="buy",
                entry_price=51.0,
                stop_loss=1.0,
                take_profit=None,
                account_equity=2000.0,
                risk_pct=100.0,
                spec=InstrumentSpec("EURUSD", 0.01, 0.01, 0.0, min_lot=0.01, lot_step=0.01, max_lot=100.0, digits=2),
                emit_log=False,
            ).is_valid
            is False
        )

    # volatility-parity non-finite/non-positive (594-595, 599-600) & min_lot checks
    sizer_vp = PositionSizer(
        {"trading": {"risk": {"volatility_parity": {"enabled": True}, "max_lot_per_symbol": 0.005}}}
    )
    assert (
        calculate_core_sizing(
            sizer_vp,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.0,
            take_profit=None,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=InstrumentSpec("EURUSD", 1e-200, 1e200, 0.0, digits=5),
            emit_log=False,
        ).is_valid
        is False
    )
    assert (
        calculate_core_sizing(
            sizer_vp,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=10.0,
            stop_loss=5.0,
            take_profit=None,
            account_equity=1e-200,
            risk_pct=1e-120,
            spec=InstrumentSpec("EURUSD", 1e-100, 1e100, 0.0, digits=2),
            emit_log=False,
        ).is_valid
        is False
    )
    assert (
        calculate_core_sizing(
            sizer_vp,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.05,
            take_profit=None,
            account_equity=10.0,
            risk_pct=1.0,
            spec=spec_eu,
            emit_log=False,
        ).is_valid
        is False
    )
    assert (
        calculate_core_sizing(
            sizer_vp,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=spec_eu,
            emit_log=False,
        ).is_valid
        is False
    )

    # Notional float-imprecision (0.01 * 30000.0 = 300.0 > 299.999999999999) & non-finite max_notional (660-661, 675-676)
    assert (
        calculate_core_sizing(
            sizer_no_dyn,
            SizingResult,
            symbol="XAUUSD",
            direction="buy",
            entry_price=0.3,
            stop_loss=0.25,
            take_profit=None,
            account_equity=14.999999999999948,
            risk_pct=4.0,
            spec=InstrumentSpec("XAUUSD", 0.001, 1.0, 100_000.0, 0.01, 100.0, 0.01, digits=3),
            emit_log=False,
        ).is_valid
        is False
    )
    assert (
        calculate_core_sizing(
            PositionSizer({"trading": {"risk": {"max_risk_amount_usd": None}}}),
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            account_equity=1e308,
            risk_pct=1.0,
            spec=spec_eu,
            emit_log=False,
        ).is_valid
        is False
    )

    # min_margin_level_pct=None (680), est_pos_margin=0.0 (695->721), max_total_margin=inf (699-700)
    sizer_margin_null = PositionSizer({"trading": {"risk": {"min_margin_level_pct": None, "min_rr_ratio": 0.0}}})
    assert (
        calculate_core_sizing(
            sizer_margin_null,
            SizingResult,
            symbol="CADJPY",
            direction="buy",
            entry_price=110.0,
            stop_loss=109.5,
            take_profit=111.0,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=InstrumentSpec("CADJPY", 0.01, 6.67, 100_000.0, digits=3),
            emit_log=False,
        ).is_valid
        is True
    )
    assert (
        calculate_core_sizing(
            sizer_margin_null,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=1.2,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=spec_eu,
            mt5_margin_usd=0.0,
            emit_log=False,
        ).is_valid
        is True
    )
    sizer_tiny_margin_pct = PositionSizer(
        {"trading": {"risk": {"min_margin_level_pct": 0.001, "max_risk_amount_usd": None}}}
    )
    assert (
        calculate_core_sizing(
            sizer_tiny_margin_pct,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            account_equity=1e306,
            risk_pct=0.01,
            spec=InstrumentSpec("EURUSD", 0.0001, 10.0, 1.0, digits=5),
            mt5_margin_usd=100.0,
            emit_log=False,
        ).is_valid
        is False
    )

    assert (
        calculate_core_sizing(
            sizer_margin_null,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=1.2,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=spec_eu,
            live_used_margin=4999.0,
            mt5_margin_usd=20.0,
            emit_log=False,
        ).is_valid
        is False
    )
    assert (
        calculate_core_sizing(
            sizer_margin_null,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=1.2,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=spec_eu,
            live_used_margin=4900.0,
            mt5_margin_usd=200.0,
            emit_log=False,
        ).is_valid
        is True
    )
    assert (
        calculate_core_sizing(
            sizer_margin_null,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=1e308,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=InstrumentSpec("EURUSD", 1e-305, 10.0, 0.0, digits=5),
            emit_log=False,
        ).is_valid
        is False
    )

    # PositionSizer remaining branches
    sizer_rcfg = PositionSizer(risk_cfg={"risk_percent_per_trade": 1.2, "min_rr_ratio": 1.5})
    assert sizer_rcfg._risk_cfg()["risk_percent_per_trade"] == 1.2
    assert math.isnan(PositionSizer._resolve_max_risk_cap({"max_risk_amount_usd": "bad"}))
    sizer_rcfg.update_settings("invalid")
    sizer_rcfg.update_settings({"trading": {"risk": {"min_rr_ratio": 2.0}}})
    sizer_rcfg.update_settings({"trading": {"risk": {"risk_percent_per_trade": 1.5}}})

    assert (
        await sizer_rcfg.calculate_with_session(None, "EURUSD", "HOLD", 1.1, 1.09, account_equity="bad")
    ).is_valid is False
    assert (
        await sizer_rcfg.calculate_with_session(
            None, "EURUSD", "BUY", 1.1, 1.095, 1.11, account_equity=10000.0, account_info="not_dict"
        )
    ).is_valid is True
    assert (
        await sizer_rcfg.calculate_with_session(
            None, "EURUSD", "BUY", 1.1, 1.095, 1.11, account_equity=10000.0, account_info={"margin": 10.0}
        )
    ).is_valid is True

    res_acc_info = await sizer_rcfg.calculate_with_session(
        None, "EURUSD", "BUY", 1.1, 1.095, 1.11, account_equity=None, account_info={"equity": 10000.0, "margin": 10.0}
    )
    assert res_acc_info.is_valid is True

    mt5_s = SimpleNamespace(
        get_account_info=AsyncMock(return_value=None),
        calc_margin=AsyncMock(return_value={"required_margin_usd": 50.0}),
        get_symbol_info=AsyncMock(return_value=None),
    )
    sizer_mt5 = PositionSizer(
        {
            "trading": {"decision_mode": "hybrid", "paper_trading": {"enabled": True, "initial_balance": 5000.0}},
            "risk": {"ai_risk_multiplier": 0.5},
        },
        mt5_client=mt5_s,
    )
    res_s2 = await sizer_mt5.calculate_with_session(
        None,
        "EURUSD",
        "BUY",
        1.1,
        1.095,
        1.11,
        account_equity=None,
        is_ai_discretionary=True,
        enforce_risk_ceiling=True,
    )
    assert res_s2.is_valid is True
    assert (
        await sizer_mt5.calculate_with_session(None, "EURUSD", "BUY", 1.1, 1.2, 1.3, account_equity=10000.0)
    ).is_valid is False
    assert (
        await sizer_mt5.calculate_with_session(None, "UNKNOWNXYZ", "BUY", 1.1, 1.095, 1.11, account_equity=10000.0)
    ).is_valid is False
    mt5_bad_margin = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 10000.0}),
        calc_margin=AsyncMock(side_effect=RuntimeError("margin err")),
        get_symbol_info=AsyncMock(return_value=None),
    )
    sizer_mt5_bm = PositionSizer({"trading": {"paper_trading": {"enabled": True}}}, mt5_client=mt5_bad_margin)
    assert (
        await sizer_mt5_bm.calculate_with_session(None, "EURUSD", "BUY", 1.1, 1.095, 1.11, account_equity=None)
    ).is_valid is True

    for calc_ret in (None, {"required_margin_usd": -1.0}):
        mt5_var_margin = SimpleNamespace(
            calc_margin=AsyncMock(return_value=calc_ret),
            get_symbol_info=AsyncMock(return_value=None),
        )
        sizer_var_m = PositionSizer({"trading": {"paper_trading": {"enabled": True}}}, mt5_client=mt5_var_margin)
        assert (
            await sizer_var_m.calculate_with_session(None, "EURUSD", "BUY", 1.1, 1.095, 1.11, account_equity=10000.0)
        ).is_valid is True

    sizer_str_cfg = PositionSizer({})
    sizer_str_cfg.settings = "bad"
    assert sizer_str_cfg._risk_cfg() == {}

    sizer_ai_down = PositionSizer(
        {
            "trading": {
                "decision_mode": "hybrid",
                "risk": {
                    "ai_risk_multiplier": 0.5,
                    "risk_percent_per_trade": 1.0,
                    "dynamic_risk_max_pct": 1.0,
                },
            }
        }
    )
    assert (
        await sizer_ai_down.calculate_with_session(
            None,
            "EURUSD",
            "BUY",
            1.1,
            1.095,
            1.11,
            account_equity=10000.0,
            is_ai_discretionary=True,
            enforce_risk_ceiling=False,
        )
    ).is_valid is True
    assert (
        sizer_ai_down.calculate(
            "EURUSD",
            "BUY",
            1.1,
            1.095,
            1.11,
            10000.0,
            is_ai_discretionary=True,
            enforce_risk_ceiling=True,
        ).is_valid
        is True
    )

    sizer_sync = PositionSizer(
        {
            "trading": {
                "decision_mode": "hybrid",
                "risk": {
                    "ai_risk_multiplier": 1.5,
                    "risk_percent_per_trade": 1.0,
                    "dynamic_risk_max_pct": 1.0,
                    "max_lot_size": 0.05,
                },
            }
        }
    )
    assert sizer_sync.calculate("EURUSD", "BUY", 1.1, 1.095, 1.11, "bad").is_valid is False
    assert (
        sizer_sync.calculate(
            "EURUSD",
            "BUY",
            1.1,
            1.095,
            1.11,
            10000.0,
            is_ai_discretionary=True,
            enforce_risk_ceiling=True,
            vix_level=12.0,
        ).is_valid
        is True
    )
    assert sizer_sync.calculate("UNKNOWNXYZ", "BUY", 1.1, 1.095, 1.11, 10000.0).is_valid is False
    assert sizer_sync.calculate_by_atr("EURUSD", "bad", 0.001) == 0.0
    assert sizer_sync.calculate_by_atr("EURUSD", 10000.0, 0.001) > 0.0
    assert sizer_sync.calculate_by_atr("EURUSD", 10000.0, 1e308, atr_multiplier=10.0) == 0.0

    sizer_atr_cfg = PositionSizer(
        {"trading": {"risk": {"max_lot_per_symbol": 0.5}}},
        mt5_client=SimpleNamespace(
            get_instrument_spec=lambda s: InstrumentSpec(s, 0.0001, 10.0, 100_000.0, max_lot=0.0)
        ),
    )
    assert sizer_atr_cfg.calculate_by_atr("EURUSD", 10000.0, 0.001) >= 0.0
    sizer_atr_zero_pip = PositionSizer(
        {}, mt5_client=SimpleNamespace(get_instrument_spec=lambda s: InstrumentSpec(s, 0.0, 0.0, 100_000.0))
    )
    assert sizer_atr_zero_pip.calculate_by_atr("EURUSD", 10000.0, 0.001) == 0.0

    bad_atr_res = await calculate_lot_size("EURUSD", 1.1, 1.09, avg_atr="bad", direction="BUY")
    assert bad_atr_res["is_valid"] is False
    bad_dir_res = await calculate_lot_size("EURUSD", float("nan"), 1.09, direction="HOLD")
    assert bad_dir_res["is_valid"] is False
    ok_lot_res = await calculate_lot_size(
        "EURUSD", 1.1, 1.09, settings={"trading": {"paper_trading": {"enabled": True}}}, account_equity=10000.0
    )
    assert ok_lot_res["is_valid"] is True
    ok_lot_dir_res = await calculate_lot_size(
        "EURUSD",
        1.1,
        1.09,
        direction="BUY",
        settings={"trading": {"paper_trading": {"enabled": True}}},
        account_equity=10000.0,
    )
    assert ok_lot_dir_res["is_valid"] is True

    # _sizing_spec_resolver.py remaining branches (34->59, 48, 71->80, 85, 99->101, 102->107)
    mt5_info = SimpleNamespace(
        get_symbol_info=AsyncMock(return_value={"digits": 5, "point": 0.00001, "stops_level": 10})
    )
    assert (await sc.resolve_instrument_spec_dynamic(mt5_info, None, "EURUSD"))._source == "mt5_live"
    mt5_eq_zero_tv = SimpleNamespace(
        get_symbol_info=AsyncMock(return_value={"digits": 2, "point": 0.01, "tick_value": 0.0, "tick_size": 0.01})
    )
    assert (await sc.resolve_instrument_spec_dynamic(mt5_eq_zero_tv, None, "#NVDA"))._source == "mt5_live"
    mt5_none_fb = SimpleNamespace(
        get_symbol_info=AsyncMock(return_value=None),
        get_instrument_spec=lambda s: InstrumentSpec(s, 0.0001, 10.0, 100_000.0) if s == "CUSTOM_FB" else None,
    )
    assert (await sc.resolve_instrument_spec_dynamic(mt5_none_fb, None, "CUSTOM_FB")).symbol == "CUSTOM_FB"
    assert (await sc.resolve_instrument_spec_dynamic(None, None, "UNKNOWNXYZ")) is None
    with patch(
        "monika.domain.ports.get_default_risk_data_provider",
        return_value=SimpleNamespace(get_recent_price_bars=AsyncMock(return_value=[{"close": 150.0}])),
    ):
        jpy_spec = await sc.resolve_instrument_spec_dynamic(None, object(), "USDJPY")
        assert jpy_spec is not None and jpy_spec.pip_value_usd > 0
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=None):
        assert (await sc.resolve_instrument_spec_dynamic(None, object(), "USDJPY")) is not None

    mt5_sync = SimpleNamespace(get_instrument_spec=lambda s: InstrumentSpec(s, 0.0001, 10.0, 100_000.0))
    assert sc.resolve_instrument_spec_sync(mt5_sync, "EURUSD") is not None
    assert sc.resolve_instrument_spec_sync(object(), "EURUSD") is not None  # 99->101
    mt5_sync_none = SimpleNamespace(get_instrument_spec=lambda _s: None)
    assert sc.resolve_instrument_spec_sync(mt5_sync_none, "EURUSD") is not None  # 102->107
    mt5_sync_err = SimpleNamespace(symbol_info=MagicMock(side_effect=RuntimeError("boom")))
    assert sc.resolve_instrument_spec_sync(mt5_sync_err, "UNKNOWNXYZ") is None
