from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import math
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.contracts.plugin import PluginMetadata
from monika.domain.market.instrument_identity import InstrumentIdentity
from monika.domain.risk.correlation_matrix import DynamicCorrelationMatrix
from monika.domain.risk.execution_simulator import ExecutionSimulator
from monika.domain.risk.instruments.instruments import (
    G10_USD_RATES,
    InstrumentSpec,
    get_instrument_spec,
    parse_broker_symbol_info,
)
from monika.domain.risk.invariants.position_count_invariant import assert_position_count_invariant
from monika.domain.risk.invariants.registry import InvariantRegistry
from monika.domain.risk.invariants.risk_gate_invariant import (
    assert_risk_gate_invariants,
    check_risk_gate_invariant,
)
from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled
from monika.domain.risk.portfolio_correlation_gate import (
    check_single_proposal_concentration,
    filter_correlated_proposals,
    resolve_group_position_limits,
)
from monika.domain.risk.position_math import (
    compute_proposal_risk_metrics,
    compute_risk_anchored_pnl_pct,
    quantize_price,
    quantize_volume_down,
    round_lots_down,
)
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.proposal_evaluator import evaluate_trade_proposal
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.risk_rule_plugin import (
    IDynamicSizingPlugin,
    IPostTradeInspectionPlugin,
    IRiskRulePlugin,
    ModularRiskRegistry,
    RiskRuleVerdict,
)
from monika.domain.risk.trade_proposal import FortressAdmissionValidator, TradeProposal


def _make_sizing(symbol: str = "EURUSD", direction: str = "BUY", lots: float = 0.1) -> SizingResult:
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


def test_invariants_and_mode_resolver_100() -> None:
    # position_count_invariant: count <= max_concurrent_positions returns cleanly
    assert_position_count_invariant([1, 2], max_concurrent_positions=5)

    # registry: duplicate provider ignored; import error raises RuntimeError
    orig_providers = list(InvariantRegistry._default_registrations)
    sentinel = lambda _reg: None
    try:
        InvariantRegistry.register_default_provider(sentinel)
        InvariantRegistry.register_default_provider(sentinel)
        assert InvariantRegistry._default_registrations.count(sentinel) == 1
    finally:
        InvariantRegistry._default_registrations[:] = orig_providers

    fresh_reg = InvariantRegistry()
    with patch.dict("sys.modules", {"monika.domain.risk.invariants.risk_gate_invariant": None}):
        with pytest.raises(RuntimeError, match="Critical failure importing default invariants"):
            fresh_reg.register_defaults()

    # risk_gate_invariant: missing sl/tp, unparseable drawdown/limit
    assert_risk_gate_invariants(proposal={"action": "buy", "entry_price": 1.1}, current_drawdown_pct=1.0)
    assert_risk_gate_invariants(
        proposal={"action": "buy", "entry_price": 1.1, "stop_loss": 1.09},
        current_drawdown_pct=1.0,
    )
    res_bad_dd = check_risk_gate_invariant({"proposal": {"action": "wait"}, "current_drawdown_pct": "bad"})
    assert res_bad_dd.failed is True
    res_bad_lim = check_risk_gate_invariant(
        {"proposal": {"action": "wait"}, "current_drawdown_pct": 1.0, "max_drawdown_limit": "bad"}
    )
    assert res_bad_lim.failed is True

    # mode_resolver branches
    assert resolve_paper_trading_enabled(None) is True
    assert resolve_paper_trading_enabled({"trading": {"paper_trading": False}}) is False
    assert resolve_paper_trading_enabled({"trading": {"paper_trading": {}}}) is True
    assert resolve_paper_trading_enabled({"trading": {"paper_trading": {"enabled": "no"}}}) is True
    assert resolve_paper_trading_enabled({"trading": {"paper_trading": "invalid"}}) is True
    assert resolve_paper_trading_enabled("invalid_settings") is True
    assert resolve_paper_trading_enabled({"trading": {"paper_trading": None}, "paper_trading": False}) is False
    assert resolve_paper_trading_enabled({"paper_trading": None}) is True


def test_position_math_and_correlation_matrix_100() -> None:
    # round_lots_down pure-Python fallback
    with patch("monika.core.native.rust_bridge.risk_round_lot_down_f64", side_effect=RuntimeError("no native")):
        assert round_lots_down(0.005, 0.01) == 0.0
        assert round_lots_down(0.123, 0.01) == 0.12
        assert round_lots_down(2.7, 1.0) == 2.0
    assert round_lots_down(1e26, 0.01) > 0.0

    # compute_proposal_risk_metrics invalid numerics & zero quantized stop distance fallback
    assert (
        compute_proposal_risk_metrics(
            direction="BUY",
            entry_price=1.1000,
            stop_loss=1.0950,
            lot_size=float("nan"),
            account_equity=10000.0,
            pip_size=0.0001,
            pip_value_per_lot=10.0,
        )
        is None
    )
    metrics_small = compute_proposal_risk_metrics(
        direction="BUY",
        entry_price=1.1001,
        stop_loss=1.1000,
        lot_size=0.1,
        account_equity=10000.0,
        pip_size=0.0001,
        pip_value_per_lot=10.0,
        digits=0,
    )
    assert metrics_small is not None and metrics_small[0] > 0.0

    # quantize_volume_down error & clamping paths
    with pytest.raises(ValueError, match="Non-finite volume parameter"):
        quantize_volume_down(float("nan"))
    with pytest.raises(ValueError, match="Invalid broker volume bounds"):
        quantize_volume_down(0.1, step=0.0)
    with pytest.raises(ValueError, match="Order volume must be positive"):
        quantize_volume_down(-0.1)
    assert quantize_volume_down(200.0, step=0.01, min_vol=0.01, max_vol=50.0) == 50.0
    with pytest.raises(ValueError, match="below minimum volume"):
        quantize_volume_down(0.005, step=0.01, min_vol=0.01, max_vol=50.0)

    # quantize_price
    with pytest.raises(ValueError, match="Price must be finite"):
        quantize_price(float("nan"))
    with pytest.raises(ValueError, match="tick_size must be finite"):
        quantize_price(1.1000, tick_size=-0.1)
    assert quantize_price(1.10023, tick_size=0.0005, digits=5) == 1.1000
    assert quantize_price(1.100234, tick_size=0.0, digits=5) == 1.10023

    # compute_risk_anchored_pnl_pct
    assert compute_risk_anchored_pnl_pct("BUY", 1.1000, None, 1.0950, 1.0) is None
    assert compute_risk_anchored_pnl_pct("BUY", 1.1000, "bad", 1.0950, 1.0) is None
    assert compute_risk_anchored_pnl_pct("BUY", 1.1000, float("nan"), 1.0950, 1.0) is None
    assert compute_risk_anchored_pnl_pct("BUY", 1.1000, 1.1100, 1.0950, 1.0) == 2.0
    assert compute_risk_anchored_pnl_pct("SELL", 1.1000, 1.0900, 1.1050, 1.0) == 2.0
    with patch("monika.domain.risk.position_math.validated_stop_distance", return_value=0.005):
        assert compute_risk_anchored_pnl_pct("FLAT", 1.1000, 1.1100, 1.0950, 1.0) is None

    # DynamicCorrelationMatrix hysteresis middle zone (0.18 < 0.20 < 0.32 -> 109->114)
    mat = DynamicCorrelationMatrix(correlation_threshold=0.65)
    mat._is_fused = True
    positions = [
        {"symbol": "EURUSD", "direction": "BUY", "volume": 0.1},
        {"symbol": "GBPUSD", "direction": "BUY", "volume": 0.1},
        {"symbol": "AUDUSD", "direction": "BUY", "volume": 0.1},
        {"symbol": "USDCAD", "direction": "BUY", "volume": 0.1},
        {"symbol": "XAUUSD", "direction": "BUY", "volume": 0.1},
    ]
    corr_matrix = {
        "EURUSD": {"GBPUSD": 0.80, "AUDUSD": 0.80},
        "GBPUSD": {"EURUSD": 0.80},
        "AUDUSD": {"EURUSD": 0.80},
    }
    heat = mat.calculate_portfolio_heat(positions, corr_matrix)
    assert heat["is_fused"] is True and heat["edge_density"] == 0.2


def test_instruments_and_trade_proposal_100() -> None:
    # parse_broker_symbol_info malformed & negative
    assert parse_broker_symbol_info("EURUSD", {"digits": "bad"}) is None
    assert parse_broker_symbol_info("EURUSD", {"point": -1.0}) is None

    # get_instrument_spec resolution paths
    assert get_instrument_spec("   ") is None
    sync_client = MagicMock(spec=["get_symbol_info_sync"])
    sync_client.get_symbol_info_sync.return_value = {"digits": 5, "point": 0.00001}
    assert get_instrument_spec("EURUSD", mt5_client=sync_client) is not None

    spec_client = MagicMock(spec=["get_instrument_spec"])
    custom_spec = InstrumentSpec(symbol="CUSTOM", pip_size=0.01, pip_value_usd=5.0, contract_size=100)
    spec_client.get_instrument_spec.return_value = custom_spec
    assert get_instrument_spec("CUSTOM", mt5_client=spec_client) is custom_spec

    assert get_instrument_spec("EURUSD.RAW").symbol == "EURUSD.RAW"
    assert get_instrument_spec("#NVDA").symbol == "#NVDA"
    assert get_instrument_spec("SPOTGOLD").symbol == "SPOTGOLD"

    # Non-default Crypto variants (ETHUSDT / BTCUSDT / SOLUSDT / XRPUSD)
    assert get_instrument_spec("ETHUSDT").contract_size == 10
    assert get_instrument_spec("BTCUSDT").contract_size == 1
    assert get_instrument_spec("SOLUSDT").contract_size == 1
    assert get_instrument_spec("XRPUSD").contract_size == 1

    # Commodity & Index synthetic identity fallback branches
    for fake_ident in (
        InstrumentIdentity(
            symbol="XAUFOO",
            canonical_symbol="XAUFOO",
            official_name="Gold",
            asset_class="COMMODITY",
            base_currency="XAU",
            quote_currency="USD",
            pip_size=0.01,
            point_size=0.01,
        ),
        InstrumentIdentity(
            symbol="XAGFOO",
            canonical_symbol="XAGFOO",
            official_name="Silver",
            asset_class="COMMODITY",
            base_currency="XAG",
            quote_currency="USD",
            pip_size=0.01,
            point_size=0.001,
        ),
        InstrumentIdentity(
            symbol="OILFOO",
            canonical_symbol="OILFOO",
            official_name="Oil",
            asset_class="COMMODITY",
            base_currency="OIL",
            quote_currency="USD",
            pip_size=0.01,
            point_size=0.01,
        ),
        InstrumentIdentity(
            symbol="SP500FOO",
            canonical_symbol="SP500FOO",
            official_name="SP",
            asset_class="INDEX",
            base_currency="USD",
            quote_currency="USD",
            pip_size=0.1,
            point_size=0.01,
        ),
        InstrumentIdentity(
            symbol="DE40",
            canonical_symbol="DE40",
            official_name="DAX",
            asset_class="INDEX",
            base_currency="EUR",
            quote_currency="EUR",
            pip_size=1.0,
            point_size=1.0,
        ),
    ):
        with patch("monika.domain.market.instrument_identity.resolve_instrument_identity", return_value=fake_ident):
            assert get_instrument_spec(fake_ident.symbol) is not None

    # 6-char dynamic FX pairs not in DEFAULT_INSTRUMENTS
    assert get_instrument_spec("JPYUSD") is not None
    assert get_instrument_spec("GBPAUD") is not None
    assert get_instrument_spec("NZDCAD") is not None
    with patch.dict(G10_USD_RATES, clear=False):
        G10_USD_RATES.pop("NZD", None)
        assert get_instrument_spec("GBPZND") is None  # unknown code -> None
        assert get_instrument_spec("GBPNZD").pip_value_usd == 10.0

    # TradeProposal + FortressAdmissionValidator remaining branches
    prop_buy_trail = TradeProposal.from_analysis(
        symbol="EURUSD",
        decision="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=0.0,
        lot_size=0.1,
        allow_open_tp=True,
        metadata={"analysis_id": 1, "priced_in_score": 0.4, "confluence_score": 5.0, "pair_group_id": "fx"},
        analysis=SimpleNamespace(id=2, priced_in_score=0.9, confluence_score=9.0, pair_group_id="other"),
    )
    assert prop_buy_trail.metadata["analysis_id"] == 1

    prop_sell_trail = TradeProposal(
        symbol="EURUSD",
        direction="SELL",
        entry_price=1.1000,
        stop_loss=1.1050,
        take_profit=0.0,
        lot_size=0.1,
        allow_open_tp=True,
    )
    ok_bt, rej_bt = FortressAdmissionValidator.validate_proposal(prop_sell_trail, is_backtest=True)
    assert ok_bt is True and rej_bt == []

    prop_eq = TradeProposal(
        symbol="#NVDA",
        direction="BUY",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=115.0,
        lot_size=1.0,
    )
    assert FortressAdmissionValidator.validate_proposal(prop_eq, is_backtest=True)[0] is True
    with patch("monika.domain.risk.instruments.get_instrument_spec", return_value=None):
        ok_eq_none, rej_eq_none = FortressAdmissionValidator.validate_proposal(prop_eq, is_backtest=True)
        assert ok_eq_none is False and any("unavailable" in r for r in rej_eq_none)

    prop_zero_risk = TradeProposal.model_construct(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.1000,
        take_profit=1.1100,
        lot_size=0.1,
        allow_open_tp=False,
        provenance_verified=True,
        timestamp=datetime.now(UTC),
    )
    assert FortressAdmissionValidator.validate_proposal(prop_zero_risk, is_backtest=True)[0] is True


@pytest.mark.asyncio
async def test_risk_rule_plugin_execution_sim_and_correlation_gate_100() -> None:
    # ModularRiskRegistry remaining branches
    reg = ModularRiskRegistry.get_instance()
    orig_rules = dict(reg._rules)
    orig_sizing = dict(reg._sizing_plugins)
    orig_post = dict(reg._post_trade_plugins)

    class _FailPostPlugin(IPostTradeInspectionPlugin):
        metadata = PluginMetadata(id="fail_post", name="Fail Post", version="1.0.0")

        async def inspect_post_trade(self, session, deal_data) -> None:
            raise RuntimeError("post err")

    class _NoReasonRule(IRiskRulePlugin):
        metadata = PluginMetadata(id="no_reason_rule", name="No Reason", version="1.0.0")

        async def validate_pre_order(self, session, symbol, direction, sizing, account_equity=None, **kwargs):
            return RiskRuleVerdict(rule_id="no_reason_rule", passed=False, rejection_reason=None)

    class _NanSizingPlugin(IDynamicSizingPlugin):
        metadata = PluginMetadata(id="nan_sizer", name="NaN Sizer", version="1.0.0")

        async def adjust_sizing(self, session, symbol, base_lots, account_equity, **kwargs) -> float:
            return float("nan")

    try:
        reg._rules.clear()
        reg._sizing_plugins.clear()
        reg._post_trade_plugins.clear()
        reg.register_post_trade_plugin(_FailPostPlugin())
        reg.register_rule(_NoReasonRule())
        reg.register_sizing_plugin(_NanSizingPlugin())

        assert await reg.run_post_trade_inspections(None, {}) == 0
        passed, _, failed, reasons = await reg.evaluate_modular_rules(None, "EURUSD", "BUY", _make_sizing())
        assert passed is False and failed == ["no_reason_rule"] and reasons == []
        assert await reg.apply_dynamic_sizing(None, "EURUSD", 0.0, 10000.0) == 0.0
        assert await reg.apply_dynamic_sizing(None, "EURUSD", 0.1, 10000.0) == 0.0
    finally:
        reg._rules = orig_rules
        reg._sizing_plugins = orig_sizing
        reg._post_trade_plugins = orig_post

    # ExecutionSimulator._load_recent_ticks fallback paths
    mt5_empty = MagicMock()
    mt5_empty.get_ticks = AsyncMock(return_value=[])
    sim_empty = ExecutionSimulator(mt5_client=mt5_empty)
    ticks_empty = await sim_empty.fetch_recent_ticks("EURUSD", count=20, session=None)
    assert len(ticks_empty) == 20

    mt5_partial = MagicMock()
    mt5_partial.get_ticks = AsyncMock(return_value=[{"bid": 0.0, "ask": 1.1}, {"bid": 1.1, "ask": 1.1001}])
    repo_one_bar = MagicMock()
    repo_one_bar.get_recent_price_bars = AsyncMock(
        return_value=[{"open": 1.1, "high": 1.11, "low": 1.09, "close": 1.105}]
    )
    sim_partial = ExecutionSimulator(mt5_client=mt5_partial)
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_one_bar):
        ticks_bars = await sim_partial.fetch_recent_ticks("EURUSD", count=20, session=object())
        assert len(ticks_bars) == 7

    repo_err = MagicMock()
    repo_err.get_recent_price_bars = AsyncMock(side_effect=RuntimeError("bar err"))
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_err):
        ticks_synth = await sim_empty.fetch_recent_ticks("EURUSD", count=5, session=object())
        assert len(ticks_synth) == 5

    # portfolio_correlation_gate remaining branches
    assert resolve_group_position_limits({"trading": {"risk": "invalid"}})["METALS"] == 2
    assert check_single_proposal_concentration("EURUSD", "wait", []) == (True, "concentration_non_directional")
    assert check_single_proposal_concentration("EURUSD", "buy", [{"symbol": "", "direction": "buy"}])[0] is True

    with (
        patch(
            "monika.domain.risk.portfolio_correlation_gate.fetch_open_exposure_positions",
            new=AsyncMock(return_value=[{"symbol": "#NVDA", "direction": "buy"}]),
        ),
        patch(
            "monika.domain.risk.portfolio_correlation_gate.get_rolling_correlation",
            new=AsyncMock(return_value=(None, "missing")),
        ),
    ):
        kept, rejected = await filter_correlated_proposals(
            object(),
            [
                ("EURUSD", {"decision": "BUY", "confidence": 0.9}),
                ("GBPUSD", {"decision": "BUY", "confidence": 0.8}),
            ],
        )
        assert len(kept) == 2 and rejected == []


@pytest.mark.asyncio
async def test_proposal_evaluator_and_risk_gate_100(db_session) -> None:
    gate = RiskGate(
        settings={"trading": {"risk": {"max_daily_drawdown_percent": 4.0, "min_rr_ratio": 1.5}}},
    )
    prop_buy = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        lot_size=0.1,
    )

    # proposal_evaluator: account_equity="bad", dict state (dd>0 and negative pnl fallback), missing current_drawdown,
    # state error with session=None, data_provider() is None with real session, unknown instrument spec
    v_bad_eq = await evaluate_trade_proposal(gate, None, prop_buy, account_equity="bad")
    assert v_bad_eq.approved is False and "equity_unavailable" in v_bad_eq.checks_failed

    for dict_state in (
        {"daily_drawdown_pct": 1.2},
        {"current_drawdown": -50.0, "daily_pnl": -120.0, "starting_equity": 10000.0},
    ):
        gate_dict = RiskGate(
            settings=gate.settings,
            data_provider=SimpleNamespace(
                get_latest_risk_state=AsyncMock(return_value=dict_state),
                get_open_positions=AsyncMock(return_value=[]),
            ),
        )
        v_dict = await evaluate_trade_proposal(
            gate_dict, db_session, prop_buy, account_equity=10000.0, is_backtest=True
        )
        assert isinstance(v_dict.approved, bool)

    gate_plain_st = RiskGate(
        settings=gate.settings,
        data_provider=SimpleNamespace(
            get_latest_risk_state=AsyncMock(return_value=SimpleNamespace(daily_drawdown_pct=0.0))
        ),
    )
    await evaluate_trade_proposal(gate_plain_st, None, prop_buy, account_equity=10000.0, is_backtest=True)

    gate_st_err = RiskGate(
        settings=gate.settings,
        data_provider=SimpleNamespace(get_latest_risk_state=AsyncMock(side_effect=RuntimeError("boom"))),
    )
    await evaluate_trade_proposal(gate_st_err, None, prop_buy, account_equity=10000.0, is_backtest=True)

    gate_no_prov = RiskGate(settings=gate.settings)
    with patch.object(gate_no_prov, "data_provider", return_value=None):
        v_no_prov = await evaluate_trade_proposal(gate_no_prov, db_session, prop_buy, account_equity=10000.0)
        assert v_no_prov.approved is False and "DB_OPEN_POSITIONS_ERROR" in v_no_prov.checks_failed

    prop_unknown = TradeProposal(
        symbol="UNKNOWNXYZ99",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        lot_size=0.1,
    )
    v_unknown = await evaluate_trade_proposal(gate, None, prop_unknown, account_equity=10000.0, is_backtest=True)
    assert v_unknown.approved is False and "instrument_spec_unavailable" in v_unknown.checks_failed

    # RiskGate remaining methods & collaborator/session concurrency branches
    collab = SimpleNamespace(data_provider=MagicMock(), broker_client=MagicMock())
    no_bind_chk = SimpleNamespace()
    gate_collab = RiskGate(
        settings=gate.settings,
        collaborators=collab,
        execution_checks=no_bind_chk,
    )
    assert gate_collab._data_provider is collab.data_provider
    assert gate_collab._mt5 is collab.broker_client
    assert gate._get_sizer() is not None
    assert gate._resolve_risk_provider(db_session) is not None
    assert isinstance(gate._is_hedging_allowed(), bool)
    await gate.sync_risk_override_from_db(db_session)
    await gate.check_slave_limits("acct1", "EURUSD", 0.1, slave_info={"account_equity": 10000.0})
    await gate.clear_edge_status_pause(db_session)
    assert isinstance(await gate.get_current_risk_state(db_session), dict)

    # Concurrent task session fallback (175, 258)
    other_task = asyncio.create_task(asyncio.sleep(10))
    sess_holder = SimpleNamespace(_risk_eval_task=other_task)
    try:
        v_conc_eval = await gate.evaluate(
            sess_holder, "EURUSD", "WAIT", _make_sizing("EURUSD", "WAIT"), 10000.0, is_backtest=True
        )
        assert isinstance(v_conc_eval.approved, bool)
        v_conc_prop = await gate.evaluate_proposal(
            sess_holder,
            TradeProposal(symbol="EURUSD", direction="WAIT"),
            account_equity=10000.0,
            is_backtest=True,
        )
        assert v_conc_prop.approved is True
    finally:
        other_task.cancel()
        await asyncio.gather(other_task, return_exceptions=True)

    # Read-only __dict__ raising TypeError when tagging _risk_eval_task (182-183, 265-266)
    class _ReadOnlyDictSession:
        @property
        def __dict__(self):
            return MappingProxyType({})

    ro_session = _ReadOnlyDictSession()
    await gate.evaluate(ro_session, "EURUSD", "WAIT", _make_sizing("EURUSD", "WAIT"), 10000.0, is_backtest=True)
    await gate.evaluate_proposal(
        ro_session,
        TradeProposal(symbol="EURUSD", direction="WAIT"),
        account_equity=10000.0,
        is_backtest=True,
    )
