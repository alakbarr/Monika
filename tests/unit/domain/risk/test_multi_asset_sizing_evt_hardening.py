"""Comprehensive regression & branch-coverage tests for WS-1..WS-6 multi-asset sizing, EVT, spec fail-closed, quant SSOT, notifications, MacroCouncil sub-cluster filtering, and TimesFM calibration."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from monika.application.analysis.calculators.evt_tail_calculator import fit_evt_peaks_over_threshold
from monika.application.analysis.council.macro_council_runner import MacroCouncilRunner
from monika.application.execution.service.executors._analysis_order_builder import (
    build_final_execution_result_and_notify,
    record_post_execution_plan_and_trajectory,
)
from monika.application.execution.service.executors._analysis_preflight_sizing import (
    run_preflight_entry_and_sizing,
)
from monika.application.graph.nodes import execution_node as exec_node_mod
from monika.application.graph.nodes.risk.proposal_notifier import (
    _calculate_pip_factor,
    _format_execution_card,
)
from monika.core.config.strategy_profiles import (
    DETERMINISTIC_QUANT_PROFILE_STRATEGIES,
    MACRO_COUNCIL_35_UNIVERSE,
)
from monika.core.risk.quant_scorecard import MACRO_COUNCIL_SLOT
from monika.domain.risk._sizing_core import _EVT_H1_LOOKBACK_BARS
from monika.domain.risk._sizing_spec_resolver import resolve_instrument_spec_dynamic
from monika.domain.risk.instruments.instruments import parse_broker_symbol_info
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.infrastructure.ml.timesfm.quantiles import compute_metrics_from_quantiles


def _make_normal_h1_bars(n: int = 1000, base_price: float = 48000.0, seed: int = 42) -> list[dict[str, float]]:
    rng = np.random.default_rng(seed)
    rets = rng.normal(0.0, 0.0025, size=n)
    prices = base_price * np.cumprod(1.0 + rets)
    return [{"close": float(p)} for p in prices]


def _make_fat_tail_h1_bars(n: int = 1000, base_price: float = 48000.0, seed: int = 7) -> list[dict[str, float]]:
    rng = np.random.default_rng(seed)
    # Mix calm negative returns with genuine power-law Pareto crash exceedances (xi ~ 1.0, t_stat >= 2.0)
    rets = rng.normal(0.0, 0.0005, size=n)
    pareto_tail = -0.004 * (rng.pareto(a=1.1, size=30) + 1.0)
    rets[-30:] = np.clip(pareto_tail, -0.45, -0.004)
    prices = [base_price]
    for r in rets:
        prices.append(max(1.0, prices[-1] * (1.0 + float(r))))
    return [{"close": float(p)} for p in prices[:n]]


# ---------------------------------------------------------------------------
# WS-1: EVT Tail-Risk Lookback & Multi-Asset Sizing Restoration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ws1_evt_lookback_600_restores_us30_and_all_7_blocked_assets() -> None:
    assert _EVT_H1_LOOKBACK_BARS == 1000
    normal_bars = _make_normal_h1_bars(1000)
    requested_limits: list[int] = []

    async def _get_bars(**kwargs: Any) -> list[dict[str, float]]:
        requested_limits.append(int(kwargs.get("limit", 0)))
        return normal_bars

    fake_repo = SimpleNamespace(
        get_latest_timesfm_forecast=AsyncMock(return_value=None),
        get_recent_price_bars=AsyncMock(side_effect=_get_bars),
        get_loss_streak=AsyncMock(return_value=0),
        get_daily_trades_count=AsyncMock(return_value=0),
    )

    fbs_specs: dict[str, dict[str, Any]] = {
        "US30": {"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 0.10, "contract_size": 10.0},
        "US100": {"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 0.10, "contract_size": 10.0},
        "XAUUSD": {"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 1.00, "contract_size": 100.0},
        "XAUEUR": {"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 1.08, "contract_size": 100.0},
        "XAUGBP": {"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 1.30, "contract_size": 100.0},
        "XAGUSD": {"digits": 3, "point": 0.001, "tick_size": 0.001, "tick_value": 5.00, "contract_size": 5000.0},
        "XAGEUR": {"digits": 3, "point": 0.001, "tick_size": 0.001, "tick_value": 5.40, "contract_size": 5000.0},
    }
    cases = [
        ("US30", 48000.0, 47142.10, 49287.0),  # SL=857.90 pts -> 1.50 R:R
        ("US100", 21000.0, 20127.00, 22310.0),  # SL=873.00 pts -> 1.50 R:R
        ("XAUUSD", 4200.0, 4088.00, 4368.0),  # SL=$112 -> 1.50 R:R
        ("XAUEUR", 3800.0, 3698.60, 3953.0),  # SL=EUR 101.4 -> 1.50 R:R
        ("XAUGBP", 3200.0, 3115.80, 3327.0),  # SL=GBP 84.2 -> 1.50 R:R
        ("XAGUSD", 50.0, 47.56, 53.66),  # SL=$2.44 -> 1.50 R:R
        ("XAGEUR", 46.0, 43.84, 49.24),  # SL=EUR 2.16 -> 1.50 R:R
    ]
    fake_mt5 = SimpleNamespace(get_symbol_info=AsyncMock(side_effect=lambda sym: fbs_specs[sym]))
    settings = {
        "trading": {
            "paper_trading": {"enabled": True},
            "risk": {
                "ai_council_risk_percent_per_trade": 0.40,
                "ai_council_use_judge_tier_sizing": True,
                "vix_risk_adjustment": True,
                "vix_thresholds": {"normal": 20, "caution": 25, "defensive": 30, "pause": 40},
                "min_rr_ratio": 1.50,
                "max_risk_amount_usd": None,
                "dynamic_risk_scaling": False,
            },
        }
    }
    sizer = PositionSizer(settings=settings, mt5_client=fake_mt5)

    with (
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=fake_repo),
        patch("monika.domain.ports.get_default_evt_tail_calculator", return_value=fit_evt_peaks_over_threshold),
        patch("monika.domain.ports.get_default_regime_classifier", return_value=None),
    ):
        for sym, entry, sl, tp in cases:
            res = await sizer.calculate_with_session(
                session=None,
                symbol=sym,
                direction="BUY",
                entry_price=entry,
                stop_loss=sl,
                take_profit=tp,
                account_equity=76816.79,
                vix_level=22.10,
                source_strategy_id=MACRO_COUNCIL_SLOT,
                decision_source=MACRO_COUNCIL_SLOT,
                judge_tier_multiplier=0.65,
            )
            assert res.is_valid is True, f"{sym} unexpectedly rejected: {res.rejection_reasons}"
            assert res.recommended_lots >= 0.01
            assert pytest.approx(res.risk_percent, rel=1e-4) == 0.221
            assert pytest.approx(res.risk_amount_usd, abs=0.05) == 169.77
            if sym == "US30":
                assert res.sl_distance_pips == pytest.approx(857.9, abs=0.01)
                assert res.pip_value_per_lot == pytest.approx(10.0, abs=1e-6)

    assert requested_limits == [1000] * len(cases)


@pytest.mark.asyncio
async def test_ws1_evt_preserves_fail_closed_on_sparse_history_and_real_fat_tail(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sparse_bars = _make_normal_h1_bars(40)
    fat_bars = _make_fat_tail_h1_bars(1000)

    settings = {
        "trading": {
            "paper_trading": {"enabled": True},
            "risk": {
                "risk_percent_per_trade": 1.0,
                "vix_risk_adjustment": False,
                "min_rr_ratio": 1.5,
                "max_risk_amount_usd": None,
            },
        }
    }
    sizer = PositionSizer(settings=settings)

    for label, bars in (("sparse", sparse_bars), ("fat", fat_bars)):
        repo = SimpleNamespace(
            get_latest_timesfm_forecast=AsyncMock(return_value=None),
            get_recent_price_bars=AsyncMock(return_value=bars),
            get_loss_streak=AsyncMock(return_value=0),
            get_daily_trades_count=AsyncMock(return_value=0),
        )
        with (
            caplog.at_level("INFO"),
            patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo),
            patch("monika.domain.ports.get_default_evt_tail_calculator", return_value=fit_evt_peaks_over_threshold),
            patch("monika.domain.ports.get_default_regime_classifier", return_value=None),
        ):
            res = await sizer.calculate_with_session(
                session=None,
                symbol="EURUSD",
                direction="BUY",
                entry_price=1.1000,
                stop_loss=1.0950,
                take_profit=1.1100,
                account_equity=50000.0,
            )
            assert res.is_valid is True
            assert res.risk_percent < 1.0, f"Expected EVT haircut for {label} series"
            assert f"bars={len(bars)}" in caplog.text


# ---------------------------------------------------------------------------
# WS-2: Fail-Closed Instrument Spec & Broker Index Pip Normalization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ws2_spec_resolver_and_parser_fail_closed_and_index_pip_parity() -> None:
    # 1. Explicit tick_value <= 0 on non-equity MUST fail closed (never fabricate 1.0)
    mt5_zero_tv = SimpleNamespace(
        get_symbol_info=AsyncMock(
            return_value={"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 0.0, "contract_size": 10.0}
        )
    )
    assert await resolve_instrument_spec_dynamic(mt5_zero_tv, None, "US30") is None
    assert await resolve_instrument_spec_dynamic(mt5_zero_tv, None, "JP225") is None

    # 2. Live mode missing tick_value (non-equity) or None symbol info MUST fail closed
    mt5_no_tv = SimpleNamespace(get_symbol_info=AsyncMock(return_value={"digits": 5, "point": 0.00001}))
    assert await resolve_instrument_spec_dynamic(mt5_no_tv, None, "EURUSD", require_live_spec=True) is None
    mt5_none = SimpleNamespace(get_symbol_info=AsyncMock(return_value=None))
    assert await resolve_instrument_spec_dynamic(mt5_none, None, "US30", require_live_spec=True) is None

    # 3. Non-positive point / contract_size in broker info fails closed
    mt5_bad_point = SimpleNamespace(
        get_symbol_info=AsyncMock(
            return_value={"digits": 2, "point": 0.0, "tick_size": 0.01, "tick_value": 0.10, "contract_size": 10.0}
        )
    )
    assert await resolve_instrument_spec_dynamic(mt5_bad_point, None, "US30") is None

    # 4. Broker exception (e.g. MT5 IPC TimeoutError) fails closed even in paper mode
    mt5_timeout = SimpleNamespace(get_symbol_info=AsyncMock(side_effect=TimeoutError("IPC stalled")))
    assert await resolve_instrument_spec_dynamic(mt5_timeout, None, "EU50", require_live_spec=False) is None

    # 5. FBS live US30 & US500 specs resolve canonical index pip_size with identical dollar risk
    mt5_us30 = SimpleNamespace(
        get_symbol_info=AsyncMock(
            return_value={"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 0.10, "contract_size": 10.0}
        )
    )
    spec_us30 = await resolve_instrument_spec_dynamic(mt5_us30, None, "US30", require_live_spec=True)
    assert spec_us30 is not None
    assert spec_us30.pip_size == 1.0
    assert spec_us30.pip_value_usd == pytest.approx(10.0)
    spec_us500 = await resolve_instrument_spec_dynamic(mt5_us30, None, "US500", require_live_spec=True)
    assert spec_us500 is not None
    assert spec_us500.pip_size == 0.1
    assert spec_us500.pip_value_usd == pytest.approx(1.0)

    # 6. parse_broker_symbol_info (sync path) mirrors fail-closed & equity CFD zero/omitted tick_value
    assert parse_broker_symbol_info("US30", {"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 0.0}) is None
    eq_dict = parse_broker_symbol_info(
        "#NVDA", {"digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 0.0, "contract_size": 100.0}
    )
    assert eq_dict is not None and eq_dict.pip_value_usd == pytest.approx(1.0)
    eq_omitted = parse_broker_symbol_info(
        "#NVDA", {"digits": 2, "point": 0.01, "tick_size": 0.01, "contract_size": 100.0}
    )
    assert eq_omitted is not None and eq_omitted.pip_value_usd == pytest.approx(1.0)
    obj_us30 = SimpleNamespace(
        digits=2,
        point=0.01,
        trade_stops_level=0,
        trade_tick_size=0.01,
        trade_tick_value=0.10,
        trade_contract_size=10.0,
        volume_min=0.01,
        volume_max=50.0,
        volume_step=0.01,
    )
    parsed_obj = parse_broker_symbol_info("US30", obj_us30)
    assert parsed_obj is not None and parsed_obj.pip_size == 1.0 and parsed_obj.pip_value_usd == pytest.approx(10.0)
    obj_zero_tv = SimpleNamespace(
        digits=2,
        point=0.01,
        trade_stops_level=0,
        trade_tick_size=0.01,
        trade_tick_value=0.0,
        trade_contract_size=10.0,
        volume_min=0.01,
        volume_max=50.0,
        volume_step=0.01,
    )
    assert parse_broker_symbol_info("US30", obj_zero_tv) is None

    # 7. PositionSizer in live mode fails closed when broker returns None symbol_info
    live_sizer = PositionSizer(
        settings={"trading": {"paper_trading": {"enabled": False}, "risk": {"risk_percent_per_trade": 1.0}}},
        mt5_client=mt5_none,
    )
    res_live = await live_sizer.calculate_with_session(
        session=None,
        symbol="US30",
        direction="BUY",
        entry_price=48000.0,
        stop_loss=47500.0,
        take_profit=49000.0,
        account_equity=50000.0,
    )
    assert res_live.is_valid is False
    assert any("Instrument specifications unavailable" in r for r in res_live.rejection_reasons)


# ---------------------------------------------------------------------------
# WS-3: Deterministic Quant Profile Strategy SSOT (`index_ibs_pullback` / `cta_d1_trend`)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ws3_index_ibs_pullback_deterministic_quant_and_no_metals_mult() -> None:
    assert "index_ibs_pullback" in DETERMINISTIC_QUANT_PROFILE_STRATEGIES
    assert "cta_d1_trend" in DETERMINISTIC_QUANT_PROFILE_STRATEGIES
    assert exec_node_mod._QUANT_PROFILE_STRATS == DETERMINISTIC_QUANT_PROFILE_STRATEGIES

    captured_kwargs: dict[str, Any] = {}

    async def _fake_calc(**kw: Any) -> SizingResult:
        captured_kwargs.update(kw)
        return SizingResult(
            symbol="US30",
            direction="buy",
            entry_price=48000.0,
            stop_loss=47200.0,
            take_profit=51200.0,
            account_equity=76816.79,
            risk_percent=1.5,
            risk_amount_usd=1152.25,
            sl_distance_price=800.0,
            sl_distance_pips=800.0,
            pip_value_per_lot=10.0,
            raw_lots=0.144,
            recommended_lots=0.14,
            rr_ratio=4.0,
            is_valid=True,
        )

    fake_self = SimpleNamespace(
        settings={
            "trading": {
                "paper_trading": {"enabled": True, "initial_balance": 10000.0},
                "risk": {
                    "risk_percent_per_trade": 1.5,
                    "metals_risk_multiplier": 0.50,
                    "min_rr_ratio": 1.5,
                },
            }
        },
        dry_run=True,
        sizer=SimpleNamespace(calculate_with_session=AsyncMock(side_effect=_fake_calc)),
        gate=SimpleNamespace(
            check=AsyncMock(
                return_value=SimpleNamespace(
                    approved=True, checks_passed=["sizing_valid"], checks_failed=[], rejection_reasons=[]
                )
            )
        ),
        _get_current_price=AsyncMock(return_value=(48000.0, False, 0.0)),
        _get_equity=AsyncMock(return_value=76816.79),
        _get_dynamic_risk_percent=AsyncMock(return_value=0.5),
        _log_result=AsyncMock(),
    )
    fake_analysis = SimpleNamespace(
        id=99,
        symbol="US30",
        decision="buy",
        entry_zone='{"type": "market", "price": 48000.0}',
        price_at_analysis=48000.0,
        stop_loss=47200.0,
        take_profit=51200.0,
        confidence=0.80,
        source_strategy_id="index_ibs_pullback",
        decision_source="edge_registry",
        risk_multiplier=None,
        confluence_factors_json=None,
        _trade_meta={},
    )
    fake_store = SimpleNamespace(get_latest_vix_close=AsyncMock(return_value=22.1))

    @asynccontextmanager
    async def _lock_ok(_s: Any, lock_key: str):
        yield True

    with (
        patch(
            "monika.application.execution.service.executors.analysis_preflight.evaluate_analysis_scorecard",
            return_value=(True, "ok"),
        ),
        patch(
            "monika.application.execution.service.order_executor.transactional_advisory_lock",
            _lock_ok,
        ),
    ):
        err_res, ctx = await run_preflight_entry_and_sizing(
            fake_self,
            session=None,
            analysis=fake_analysis,
            symbol="US30",
            decision="buy",
            start=datetime.now(UTC),
            account_equity=76816.79,
            order_store=fake_store,
        )

    assert err_res is None and ctx is not None
    assert captured_kwargs["deterministic_quant"] is True
    assert captured_kwargs["risk_percent_override"] == 1.5
    assert "slot_decay_multiplier" not in captured_kwargs
    fake_self._get_dynamic_risk_percent.assert_not_called()


# ---------------------------------------------------------------------------
# WS-4: Telegram Pip Factor (All 35 Assets), Risk %, & Paper Dry-Run Guard
# ---------------------------------------------------------------------------


def test_ws4_pip_factor_all_35_assets_and_execution_card_formatting() -> None:
    expected_factors = {
        "US500": 1.0,
        "US100": 1.0,
        "US30": 1.0,
        "JP225": 1.0,
        "DE30": 1.0,
        "UK100": 1.0,
        "EU50": 1.0,
        "FR40": 1.0,
        "AU200": 1.0,
        "HK50": 1.0,
        "XAUUSD": 10.0,
        "XAUEUR": 10.0,
        "XAUGBP": 10.0,
        "XAGUSD": 100.0,
        "XAGEUR": 100.0,
        "XTIUSD": 100.0,
        "XBRUSD": 100.0,
        "BTCUSD": 1.0,
        "ETHUSD": 1.0,
        "AUDJPY": 100.0,
        "CADJPY": 100.0,
        "CHFJPY": 100.0,
        "EURJPY": 100.0,
        "GBPJPY": 100.0,
        "NZDJPY": 100.0,
        "AUDCAD": 10000.0,
        "AUDCHF": 10000.0,
        "AUDNZD": 10000.0,
        "EURAUD": 10000.0,
        "EURCAD": 10000.0,
        "EURNZD": 10000.0,
        "GBPAUD": 10000.0,
        "GBPCAD": 10000.0,
        "GBPCHF": 10000.0,
        "GBPNZD": 10000.0,
    }
    assert set(expected_factors.keys()) == set(MACRO_COUNCIL_35_UNIVERSE)
    for sym, expected in expected_factors.items():
        assert _calculate_pip_factor(sym) == expected, f"Mismatch for {sym}"
    assert _calculate_pip_factor("BNBUSD") == 1.0

    # Real SizingResult with risk_percent=0.221 on US500 in paper mode
    real_sizing = SizingResult(
        symbol="US500",
        direction="buy",
        entry_price=7367.31,
        stop_loss=7203.13,
        take_profit=7403.22,
        account_equity=76816.79,
        risk_percent=0.221,
        risk_amount_usd=169.77,
        sl_distance_price=164.18,
        sl_distance_pips=1641.8,
        pip_value_per_lot=1.0,
        raw_lots=0.103,
        recommended_lots=0.10,
        rr_ratio=0.22,
        is_valid=True,
    )
    ana = SimpleNamespace(
        symbol="US500",
        decision="buy",
        confidence=0.82,
        price_at_analysis=7367.31,
        stop_loss=7203.13,
        take_profit=7403.22,
        rationale="APPROVE at CAUTIOUS tier",
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confluence_factors_json=None,
        invalidation=None,
    )
    exec_res = SimpleNamespace(
        mt5_ticket=5230376,
        executed_lots=0.10,
        executed_price=7367.31,
        sizing=real_sizing,
        risk_checks_passed=["sizing_valid", "copula_tail_risk"],
    )

    paper_card = _format_execution_card("US500", ana, None, exec_res, is_paper=True)
    assert "Simulated Paper Fill (Mock Ticket: <code>5230376</code>)" in paper_card
    assert "Filled on MT5" not in paper_card
    assert "0.10 lots (Risk: 0.22% equity)" in paper_card
    assert "(164.2 pips)" in paper_card
    assert "(35.9 pips)" in paper_card

    live_card = _format_execution_card("US500", ana, None, exec_res, is_paper=False)
    assert "Filled on MT5 (Ticket: <code>5230376</code>)" in live_card

    # Bool or missing sizing risk_percent omitted safely
    exec_res_no_rp = SimpleNamespace(
        mt5_ticket=123,
        executed_lots=0.05,
        executed_price=7367.31,
        sizing=SimpleNamespace(risk_percent=True, risk_pct=False),
        risk_checks_passed=[],
    )
    no_rp_card = _format_execution_card("US500", ana, None, exec_res_no_rp, is_paper=True)
    assert "0.05 lots\n" in no_rp_card


@pytest.mark.asyncio
async def test_ws4_order_builder_skips_reconciliation_on_dry_run_and_labels_paper_fallback() -> None:
    reconcile_mock = AsyncMock(return_value={"verified": False, "issues": ["should not run"]})
    fake_self = SimpleNamespace(
        dry_run=True,
        broker_adapter=object(),
        mt5=object(),
        settings={"trading": {"paper_trading": {"enabled": True}}},
        evidence_verifier=SimpleNamespace(post_execution_reconciliation=reconcile_mock),
        trajectory_logger=SimpleNamespace(log_trajectory=MagicMock()),
        _log_result=AsyncMock(),
    )
    ctx = SimpleNamespace(
        start=datetime.now(UTC),
        symbol="US500",
        decision="buy",
        entry_price=7367.31,
        sl_price=7203.13,
        tp_price=7403.22,
        sizing=SimpleNamespace(recommended_lots=0.10, risk_percent=0.221),
        verdict=SimpleNamespace(checks_passed=["sizing_valid"], checks_failed=[]),
    )
    ana = SimpleNamespace(id=1, symbol="US500", decision="buy", confidence=0.82, confluence_score=15, rationale="ok")
    store = SimpleNamespace(
        upsert_config_value=AsyncMock(),
        commit_tx=AsyncMock(),
    )
    broker_gw = SimpleNamespace(is_live_terminal_broker=lambda _a: True)

    await record_post_execution_plan_and_trajectory(
        fake_self,
        session=None,
        analysis=ana,
        ctx=ctx,
        mt5_result={"success": True, "ticket": 5230376, "price": 7367.31, "dry_run": True},
        position_id=10,
        is_pending=False,
        skip_trade_plan=True,
        ana_strat_id=MACRO_COUNCIL_SLOT,
        order_store=store,
        broker_gateway=broker_gw,
    )
    reconcile_mock.assert_not_called()

    # Fallback Telegram notification uses paper label when send_execution_notification raises
    sent_msgs: list[str] = []

    class _FakeNotifier:
        async def send_info(self, msg: str) -> None:
            sent_msgs.append(msg)

    with (
        patch(
            "monika.application.graph.nodes.risk.proposal_notifier.send_execution_notification",
            AsyncMock(side_effect=RuntimeError("card fail")),
        ),
        patch("monika.application.execution.service.order_executor.AgentNotifier", _FakeNotifier),
    ):
        await build_final_execution_result_and_notify(
            fake_self,
            session=None,
            analysis=ana,
            ctx=ctx,
            mt5_result={"success": True, "ticket": 5230376, "price": 7367.31, "dry_run": True},
            position_id=10,
            elapsed=12.0,
        )
    assert len(sent_msgs) == 1
    assert "Simulated Paper Fill" in sent_msgs[0]

    # Live mode (dry_run=False): Zero-Trust reconciliation MUST still execute and alert on flagged issues
    live_reconcile = AsyncMock(return_value={"verified": False, "issues": ["ticket missing on broker"]})
    live_self = SimpleNamespace(
        dry_run=False,
        broker_adapter=object(),
        mt5=object(),
        settings={"trading": {"paper_trading": {"enabled": False}}},
        evidence_verifier=SimpleNamespace(post_execution_reconciliation=live_reconcile),
        trajectory_logger=SimpleNamespace(log_trajectory=MagicMock()),
        _log_result=AsyncMock(),
    )
    warn_msgs: list[str] = []

    class _WarnNotifier:
        async def send_warning(self, msg: str) -> None:
            warn_msgs.append(msg)

    with patch("monika.application.execution.service.order_executor.AgentNotifier", _WarnNotifier):
        await record_post_execution_plan_and_trajectory(
            live_self,
            session=None,
            analysis=ana,
            ctx=ctx,
            mt5_result={"success": True, "ticket": 990011, "price": 7367.31},
            position_id=11,
            is_pending=False,
            skip_trade_plan=True,
            ana_strat_id=MACRO_COUNCIL_SLOT,
            order_store=store,
            broker_gateway=broker_gw,
        )
    live_reconcile.assert_awaited_once()
    assert len(warn_msgs) == 1 and "ticket missing on broker" in warn_msgs[0]

    class _BrokenWarnNotifier:
        async def send_warning(self, _msg: str) -> None:
            raise RuntimeError("telegram offline")

    with patch("monika.application.execution.service.order_executor.AgentNotifier", _BrokenWarnNotifier):
        await record_post_execution_plan_and_trajectory(
            live_self,
            session=None,
            analysis=ana,
            ctx=ctx,
            mt5_result={"success": True, "ticket": 990012, "price": 7367.31},
            position_id=12,
            is_pending=False,
            skip_trade_plan=True,
            ana_strat_id=MACRO_COUNCIL_SLOT,
            order_store=store,
            broker_gateway=broker_gw,
        )


# ---------------------------------------------------------------------------
# WS-5: MacroCouncilRunner Smart Sub-Cluster Filtering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ws5_macro_council_runner_sub_cluster_filtering_and_rejection_fallback() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    runner = MacroCouncilRunner(
        settings={"trading": {"risk": {"ai_council_max_concurrent": 8}}},
        model_gateway=MagicMock(),
        analysis_data=MagicMock(),
        macro_data=MagicMock(),
    )

    def _pkt(sym: str, tw: int, rk: int) -> dict[str, Any]:
        return {
            "symbol": sym,
            "asset_class": "Indices" if sym.startswith(("US", "DE")) else "Metals",
            "archetype_id": "A5_SESS_DRIFT_BUY",
            "direction": "BUY",
            "entry_price": 100.0,
            "stop_loss": 90.0,
            "take_profit": 102.2,
            "p_cal": 0.82,
            "macro_tailwind_score": tw,
            "macro_risk_score": rk,
        }

    pkts = {
        "US500": _pkt("US500", 5, 1),
        "US30": _pkt("US30", 4, 1),
        "US100": _pkt("US100", 3, 1),
        "XAUUSD": _pkt("XAUUSD", 2, 1),
        "DE30": _pkt("DE30", 2, 2),
        "XTIUSD": _pkt("XTIUSD", 1, 1),
        "BTCUSD": _pkt("BTCUSD", 1, 2),
        "EURJPY": _pkt("EURJPY", 0, 1),
    }

    async def _fake_grounding(**kw: Any) -> dict[str, Any] | None:
        return pkts.get(kw["symbol"])

    # Case A: US500 already open -> US30 & US100 skipped; XAUUSD deliberated
    delib_a: list[str] = []

    async def _eval_approve(pkt: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        delib_a.append(pkt["symbol"])
        return {"symbol": pkt["symbol"], "approved": True}

    with (
        patch("monika.application.analysis.council.macro_council_runner.build_grounding_packet", _fake_grounding),
        patch.object(runner, "evaluate_candidate", side_effect=_eval_approve),
    ):
        res_a = await runner.run_cycle(
            symbols=["US30", "US100", "XAUUSD", "DE30", "XTIUSD", "BTCUSD", "EURJPY"],
            decision_time_utc=now,
            open_council_positions=1,
            open_symbols=["US500", "UNKNOWN_SYM"],
        )
    assert "US30" not in delib_a and "US100" not in delib_a
    assert delib_a == ["XAUUSD", "XTIUSD", "DE30", "EURJPY"]  # stops at top_k=4 in exact rank order
    assert res_a["candidates_deliberated"] == 4 and len(res_a["approved"]) == 4

    # Case B: No open US_EQ; US500 APPROVED -> US30 skipped
    delib_b: list[str] = []

    async def _eval_b(pkt: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        delib_b.append(pkt["symbol"])
        return {"symbol": pkt["symbol"], "approved": True}

    with (
        patch("monika.application.analysis.council.macro_council_runner.build_grounding_packet", _fake_grounding),
        patch.object(runner, "evaluate_candidate", side_effect=_eval_b),
    ):
        res_b = await runner.run_cycle(
            symbols=["US500", "US30", "XAUUSD"],
            decision_time_utc=now,
            open_council_positions=0,
            open_symbols=[],
        )
    assert delib_b == ["US500", "XAUUSD"]
    assert res_b["candidates_deliberated"] == 2

    # Case C: US500 REJECTED by Judge -> US30 STILL gets deliberated in same cycle
    delib_c: list[str] = []

    async def _eval_c(pkt: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        delib_c.append(pkt["symbol"])
        return {"symbol": pkt["symbol"], "approved": pkt["symbol"] != "US500"}

    with (
        patch("monika.application.analysis.council.macro_council_runner.build_grounding_packet", _fake_grounding),
        patch.object(runner, "evaluate_candidate", side_effect=_eval_c),
    ):
        res_c = await runner.run_cycle(
            symbols=["US500", "US30"],
            decision_time_utc=now,
            open_council_positions=0,
        )
    assert delib_c == ["US500", "US30"]
    assert len(res_c["approved"]) == 1 and res_c["approved"][0]["symbol"] == "US30"

    # Case D: Unmapped symbol (no sub_cluster) approved without cluster tracking error
    pkts["CUSTOM_UNMAPPED"] = _pkt("CUSTOM_UNMAPPED", 5, 0)
    with (
        patch("monika.application.analysis.council.macro_council_runner.build_grounding_packet", _fake_grounding),
        patch.object(
            runner, "evaluate_candidate", AsyncMock(return_value={"symbol": "CUSTOM_UNMAPPED", "approved": True})
        ),
    ):
        res_d = await runner.run_cycle(symbols=["CUSTOM_UNMAPPED"], decision_time_utc=now)
    assert len(res_d["approved"]) == 1


# ---------------------------------------------------------------------------
# WS-6: TimesFM Horizon-Calibrated Volatility Expansion Ratio & Commit
# ---------------------------------------------------------------------------


def test_ws6_timesfm_horizon_vol_expansion_calibration() -> None:
    # Live US30 observation: range=1330.09 over 24 H1 steps, baseline_atr=127.01 -> ~1.04x (calm, < 1.40)
    q_us30 = {
        "q10": [48000.0 - 665.045] * 24,
        "q30": [48000.0 - 300.0] * 24,
        "q50": [48000.0] * 24,
        "q70": [48000.0 + 300.0] * 24,
        "q90": [48000.0 + 665.045] * 24,
    }
    m_us30 = compute_metrics_from_quantiles(q_us30, baseline_atr=127.01, current_price=48000.0)
    assert 0.95 <= m_us30["volatility_expansion_ratio"] <= 1.15

    # Live HK50 stressed dispersion: range=1228.63 over 24 H1 steps, baseline_atr=59.54 -> ~2.05x (>= 1.40)
    q_hk50 = {
        "q10": [20000.0 - 614.315] * 24,
        "q30": [20000.0 - 250.0] * 24,
        "q50": [20000.0] * 24,
        "q70": [20000.0 + 250.0] * 24,
        "q90": [20000.0 + 614.315] * 24,
    }
    m_hk50 = compute_metrics_from_quantiles(q_hk50, baseline_atr=59.54, current_price=20000.0)
    assert m_hk50["volatility_expansion_ratio"] >= 1.90


@pytest.mark.asyncio
async def test_ws3_ws6_cycle_scheduler_paper_gate_grad_ids_and_timesfm_commit() -> None:
    from monika.application.scheduler import cycle_scheduler as cs_mod

    settings = {
        "trading": {
            "auto_execute": True,
            "decision_mode": "hybrid",
            "strategy_profile": "penta_multi_asset",
            "ai_engine": "macro_regime_council",
            "asset_universe": ["US30"],
            "paper_trading": {"enabled": True, "min_trades_for_live": 50, "min_win_rate_for_live": 0.55},
        }
    }
    sched = cs_mod.CycleScheduler(
        settings=settings,
        mt5_client=SimpleNamespace(is_demo_account=True),
        fundamental_stage=MagicMock(),
        per_asset_stage=MagicMock(),
    )
    captured_strategy_ids: list[Any] = []

    class _FakeTracker:
        def __init__(self, _cfg: Any) -> None:
            pass

        async def get_statistics(self, _sess: Any, strategy_ids: Any = None) -> dict[str, Any]:
            captured_strategy_ids.append(strategy_ids)
            return {"total_trades": 12, "win_rate_pct": 80.0}

    fake_store = SimpleNamespace(
        is_budget_paused=AsyncMock(return_value=False),
        get_system_config_row=AsyncMock(return_value=None),
        commit_tx=AsyncMock(),
        upsert_system_config=AsyncMock(),
    )
    fake_llm = SimpleNamespace(run_timesfm_universe_forecasts=AsyncMock())

    @asynccontextmanager
    async def _fake_sess(*_a: Any, **_k: Any):
        yield object()

    def _resolve_cs_port(name: str, _cls: Any = None) -> Any:
        if name == "scheduler_cycle_store":
            return fake_store
        if name == "llm_runtime_port":
            return fake_llm
        return MagicMock()

    with (
        patch.object(cs_mod, "get_session", _fake_sess),
        patch.object(cs_mod, "resolve_port", side_effect=_resolve_cs_port),
        patch("monika.application.analytics.paper_tracker.PaperTracker", _FakeTracker),
    ):
        res = await sched._pre_cycle_setup(forced=True)

    assert res["should_skip"] is False
    assert captured_strategy_ids == [
        (
            "connors_rsi2_equity",
            "index_ibs_pullback",
            "metals_donchian_trend",
            "crypto_donchian_h4",
            "equity_intraday_gap_fade",
        )
    ]
    fake_llm.run_timesfm_universe_forecasts.assert_awaited_once()
    fake_store.commit_tx.assert_awaited_once()


@pytest.mark.asyncio
async def test_ws3_risk_gate_node_macro_council_presizing_uses_ai_council_risk() -> None:
    from monika.application.graph.nodes import risk_gate_node as rgn_mod

    captured_calc: dict[str, Any] = {}

    async def _fake_calc(**kw: Any) -> SizingResult:
        captured_calc.update(kw)
        return SizingResult(
            symbol="US30",
            direction="buy",
            entry_price=48000.0,
            stop_loss=47142.1,
            take_profit=48188.0,
            account_equity=76816.79,
            risk_percent=0.40,
            risk_amount_usd=307.27,
            sl_distance_price=857.9,
            sl_distance_pips=857.9,
            pip_value_per_lot=10.0,
            raw_lots=0.035,
            recommended_lots=0.03,
            rr_ratio=0.22,
            is_valid=True,
        )

    fake_sizer = SimpleNamespace(calculate_with_session=AsyncMock(side_effect=_fake_calc))
    fake_gate = SimpleNamespace(
        evaluate_proposal=AsyncMock(
            return_value=SimpleNamespace(
                approved=True,
                proposed_lots=0.03,
                risk_amount_usd=307.27,
                checks_passed=["ok"],
                checks_failed=[],
                rejection_reasons=[],
                warnings=[],
            )
        ),
        check=AsyncMock(
            return_value=SimpleNamespace(approved=True, checks_passed=["ok"], checks_failed=[], rejection_reasons=[])
        ),
    )
    fake_sched = SimpleNamespace(
        settings={
            "trading": {
                "paper_trading": {"enabled": True, "initial_balance": 76816.79},
                "risk": {"risk_percent_per_trade": 1.5, "ai_council_risk_percent_per_trade": 0.40},
            }
        },
        _mt5=None,
        position_sizer=fake_sizer,
        risk_gate=fake_gate,
    )
    fake_ana = SimpleNamespace(
        id=55,
        symbol="US30",
        decision="buy",
        entry_zone='{"price": 48000.0}',
        price_at_analysis=48000.0,
        stop_loss=47142.1,
        take_profit=48188.0,
        confidence=0.82,
        confluence_score=14,
        risk_multiplier=0.65,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
    )

    @asynccontextmanager
    async def _fake_sess():
        yield object()

    state: dict[str, Any] = {
        "summary": {},
        "actionable_trades": [
            (
                "US30",
                {
                    "decision": "buy",
                    "entry_price": 48000.0,
                    "stop_loss": 47142.1,
                    "take_profit": 48188.0,
                    "analysis_id": 55,
                    "source_strategy_id": MACRO_COUNCIL_SLOT,
                    "decision_source": MACRO_COUNCIL_SLOT,
                    "risk_multiplier": 0.65,
                },
            )
        ],
        "asset_analyses": {"US30": fake_ana},
    }
    fake_graph_store = SimpleNamespace(get_asset_analysis=AsyncMock(return_value=fake_ana))
    with (
        patch.object(rgn_mod, "run_quant_arbitration", AsyncMock(return_value=(state["actionable_trades"], []))),
        patch(
            "monika.domain.risk.portfolio_correlation_gate.filter_correlated_proposals",
            AsyncMock(return_value=(state["actionable_trades"], [])),
        ),
        patch.object(
            rgn_mod, "apply_portfolio_synthesis_reduction", AsyncMock(return_value=(state["actionable_trades"], []))
        ),
        patch.object(rgn_mod, "get_session", _fake_sess),
        patch("monika.application.bootstrap.resolve_port", return_value=fake_graph_store),
        patch.object(
            rgn_mod,
            "resolve_and_repair_levels",
            AsyncMock(return_value=(48000.0, 47142.1, 48188.0)),
        ),
        patch(
            "monika.application.analysis.validators.precommit_gate.TradePreCommitGate.verify_precommit",
            AsyncMock(return_value=(True, [])),
        ),
        patch("monika.application.bootstrap.resolve_shared_risk_gate", return_value=fake_gate),
    ):
        out = await rgn_mod.risk_gate_node(state, config={"configurable": {"scheduler": fake_sched}})

    assert len(out["approved_trades"]) == 1
    assert captured_calc["risk_percent_override"] == 0.40
    assert captured_calc["deterministic_quant"] is False
