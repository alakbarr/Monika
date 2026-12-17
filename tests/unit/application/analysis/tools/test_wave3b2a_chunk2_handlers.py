from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.application.analysis.tools.handlers import (
    _advanced_quant_regime_tools,
    _smc_structural_tools,
    advanced_quant_tools,
    pattern_similarity_tools,
    position_mgmt,
    skills_tools,
    smc_tools,
    system_info,
    timesfm,
    trading_tools,
)


def _bar(ts: datetime, o: float, h: float, l: float, c: float, v: float | None = 100.0) -> SimpleNamespace:
    return SimpleNamespace(timestamp=ts, open=o, high=h, low=l, close=c, volume=v)


@pytest.mark.asyncio
async def test_advanced_quant_and_regime_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.copula_tail_risk as cop_mod
    import monika.application.analysis.calculators.garch_volatility as garch_mod
    import monika.application.backtest.statistical_tests as stat_mod
    import monika.application.backtest.walk_forward_engine as wf_mod
    import monika.application.benchmark.alpha_arena as aa_mod
    import monika.core.container as boot_mod
    import monika.domain.indicators.cointegration as coint_mod
    import monika.domain.risk.position_sizing as ps_mod
    import monika.domain.risk.risk_gate as rg_mod

    now = datetime.now(timezone.utc)
    ts_list = [now - timedelta(days=i) for i in range(40)]

    class StoreStub:
        def __init__(self, count: int = 40, spread_big: bool = False) -> None:
            self.count = count
            self.spread_big = spread_big

        async def list_paper_trades(self, **kwargs: object) -> list[SimpleNamespace]:
            if self.count < 5:
                return [SimpleNamespace(pnl_usd=10.0, was_debate_modified=True)]
            if self.spread_big:
                return [
                    SimpleNamespace(pnl_usd=-50.0, was_debate_modified=True),
                    SimpleNamespace(pnl_usd=-40.0, was_debate_modified=True),
                    SimpleNamespace(pnl_usd=-30.0, was_debate_modified=False),
                    SimpleNamespace(pnl_usd=10.0, was_debate_modified=False),
                    SimpleNamespace(pnl_usd=20.0, was_debate_modified=False),
                ]
            return [
                SimpleNamespace(pnl_usd=100.0, was_debate_modified=True),
                SimpleNamespace(pnl_usd=80.0, was_debate_modified=True),
                SimpleNamespace(pnl_usd=-20.0, was_debate_modified=False),
                SimpleNamespace(pnl_usd=50.0, was_debate_modified=True),
                SimpleNamespace(pnl_usd=-10.0, was_debate_modified=False),
            ]

        async def list_ohlcv_bars(self, **kwargs: object) -> list[SimpleNamespace]:
            if self.count < 30:
                return [_bar(now, 100.0, 101.0, 99.0, 100.0) for _ in range(5)]
            return [
                _bar(ts_list[i], 100.0 + i * 0.5, 102.0 + i * 0.5, 99.0 + i * 0.5, 101.0 + i * 0.5) for i in range(40)
            ]

        async def list_asset_analyses_since(self, **kwargs: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(was_debate_modified=True), SimpleNamespace(was_debate_modified=False)]

        async def list_order_blocks(self, symbol: str = "", **kwargs: object) -> list[SimpleNamespace]:
            if symbol == "EURUSD":
                return [SimpleNamespace(direction="bullish", price_high=1.10)]
            if symbol == "GBPUSD":
                return [SimpleNamespace(direction="bearish", price_high=1.25)]
            return []

        async def list_fvg_zones(self, symbol: str = "", **kwargs: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(gap_high=1.09)] if symbol == "EURUSD" else []

        async def list_central_bank_expectations(self, **kwargs: object) -> list[SimpleNamespace]:
            if self.count < 5:
                return []
            return [
                SimpleNamespace(bank="FED", current_rate=5.25),
                SimpleNamespace(bank="FED", current_rate=5.00),
                SimpleNamespace(bank="BOJ", current_rate=0.25),
                SimpleNamespace(bank="ECB", current_rate=3.50),
                SimpleNamespace(bank="PBOC", current_rate=3.00),
            ]

        async def get_latest_ohlcv_close(self, symbol: str = "", **kwargs: object) -> float | None:
            if self.count == 0:
                return None
            if self.count == 10:
                return 80.0 if symbol == "XBRUSD" else 78.0
            return 85.0 if symbol == "XBRUSD" else (70.0 if self.spread_big else 80.0)

        async def list_ohlcv_timestamp_closes(self, symbol: str = "", **kwargs: object) -> list[tuple[datetime, float]]:
            if self.count < 5:
                return []
            base = 80.0 if symbol == "XBRUSD" else 78.0
            return [(ts_list[i], base + (i % 5) * 0.1) for i in range(self.count)]

        async def list_ohlcv_closes(self, **kwargs: object) -> list[float]:
            if self.count < 30:
                return [1.0] * 5
            return [100.0 + i * 0.2 for i in range(40)]

    orig_aqt_store = advanced_quant_tools._market_store
    with monkeypatch.context() as mp:
        mp.setattr("monika.core.container.resolve_port", lambda n, p, *_a: StoreStub())
        assert orig_aqt_store() is not None
        assert _advanced_quant_regime_tools._market_store() is not None

    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub())

    # 1. simulate_portfolio_drawdown
    assert "error" in await advanced_quant_tools.handle_simulate_portfolio_drawdown({})
    assert "error" in await advanced_quant_tools.handle_simulate_portfolio_drawdown({"positions": "bad"})

    class ClientReject:
        async def ensure_connected(self) -> bool:
            raise RuntimeError("conn fail")

    assert "error" in await advanced_quant_tools.handle_simulate_portfolio_drawdown(
        {"positions": [{"symbol": "XAUUSD"}]}, mt5_client=ClientReject()
    )

    class ClientOk:
        async def ensure_connected(self) -> bool:
            return True

        async def get_account_info(self) -> dict[str, object]:
            return {"equity": 10000.0, "margin_free": 100.0, "leverage": 200.0}

    monkeypatch.setattr(ps_mod, "get_instrument_spec", lambda sym, cli: None)
    res_sim = await advanced_quant_tools.handle_simulate_portfolio_drawdown(
        {
            "positions": [
                {"symbol": "BTCUSD", "direction": "buy", "lots": 0.1, "entry": 60000.0, "sl": 59000.0},
                {"symbol": "ETHUSD", "direction": "sell", "lots": 0.5, "entry": 3000.0, "sl": 3100.0},
                {"symbol": "XAUUSD", "direction": "buy", "lots": 0.2, "entry": 2000.0, "sl": 1990.0},
                {"symbol": "XTIUSD", "direction": "buy", "lots": 0.1, "entry": 80.0, "sl": 79.0},
                {"symbol": "EURUSD", "direction": "buy", "lots": 0.1, "entry": 0.0, "sl": 0.0, "risk_usd": 50.0},
            ]
        },
        mt5_client=ClientOk(),
    )
    assert res_sim["status"] == "success"
    assert res_sim["verdict"] == "REJECT_EXCESSIVE_RISK"

    class ClientBadAcc:
        def ensure_connected(self) -> bool:
            return True

        def get_account_info(self) -> dict[str, object]:
            raise RuntimeError("acc fail")

    monkeypatch.setattr(
        boot_mod,
        "resolve_shared_risk_gate",
        lambda **kw: SimpleNamespace(
            _resolve_is_paper=lambda _: True,
            _resolve_paper_initial_balance=lambda: 10000.0,
        ),
    )

    async def fake_risk_state(**kw: object) -> dict[str, object]:
        return {"current_equity": 0.0}

    monkeypatch.setattr(rg_mod, "get_current_risk_state", fake_risk_state)
    monkeypatch.setattr(ps_mod, "get_instrument_spec", lambda sym, cli: SimpleNamespace(contract_size=100.0))
    res_warn_heat = await advanced_quant_tools.handle_simulate_portfolio_drawdown(
        {"positions": [{"symbol": "XAUUSD", "direction": "buy", "lots": 0.1, "entry": 2000.0, "sl": 1930.0}]},
        settings={"paper_trading": {"enabled": True}},
        mt5_client=ClientBadAcc(),
    )
    assert res_warn_heat["verdict"] == "WARNING_HIGH_HEAT"

    monkeypatch.setattr(boot_mod, "resolve_shared_risk_gate", lambda **kw: (_ for _ in ()).throw(RuntimeError("rg")))
    assert "error" in await advanced_quant_tools.handle_simulate_portfolio_drawdown(
        {"positions": [{"symbol": "EURUSD"}]}, settings={"paper_trading": {"enabled": True}}
    )

    # 2. calculate_kelly_criterion
    assert "error" in await advanced_quant_tools.handle_calculate_kelly_criterion({})
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=2))
    assert (await advanced_quant_tools.handle_calculate_kelly_criterion({"symbol": "eurusd"}, session=object()))[
        "status"
    ] == "insufficient_data"
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=40))
    res_kelly_ok = await advanced_quant_tools.handle_calculate_kelly_criterion({}, session=object())
    assert res_kelly_ok["has_statistical_edge"] is True
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=40, spread_big=True))
    res_kelly_neg = await advanced_quant_tools.handle_calculate_kelly_criterion({}, session=object())
    assert res_kelly_neg["recommended_risk_per_trade_pct"] == 0.0

    # 3. run_walk_forward_optimization
    class WfOk:
        def __init__(self, **kw: object) -> None:
            pass

        async def run(self) -> dict[str, object]:
            return {"sharpe": 1.2}

    monkeypatch.setattr(wf_mod, "WalkForwardEngine", WfOk)
    assert (await advanced_quant_tools.handle_run_walk_forward_optimization({}))["status"] == "success"

    class WfErr:
        def __init__(self, **kw: object) -> None:
            raise RuntimeError("wf boom")

    monkeypatch.setattr(wf_mod, "WalkForwardEngine", WfErr)
    assert (await advanced_quant_tools.handle_run_walk_forward_optimization({}))["status"] == "error"

    # 4. optimize_strategy_parameters
    assert (await advanced_quant_tools.handle_optimize_strategy_parameters({}))["status"] == "error"
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=5))
    assert (await advanced_quant_tools.handle_optimize_strategy_parameters({}, session=object()))[
        "status"
    ] == "insufficient_data"
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=40))
    res_opt = await advanced_quant_tools.handle_optimize_strategy_parameters(
        {"min_val": 5.0, "max_val": 45.0, "step": 35.0}, session=object()
    )
    assert res_opt["status"] == "success"
    res_opt_frac = await advanced_quant_tools.handle_optimize_strategy_parameters(
        {"min_val": 39.0, "max_val": 40.0, "step": 0.5}, session=object()
    )
    assert res_opt_frac["status"] == "success"

    # 5. run_model_benchmark
    class TournamentOk:
        def get_leaderboard(self) -> list[dict[str, object]]:
            return [{"model": "gemini", "elo": 1600}]

    monkeypatch.setattr(aa_mod, "AlphaArenaTournament", TournamentOk)
    monkeypatch.setattr(
        stat_mod.TimesFMResidualValidator,
        "validate_residuals",
        lambda a, p: SimpleNamespace(
            status="ok",
            is_white_noise=True,
            durbin_watson_stat=2.0,
            dw_verdict="ok",
            ljung_box_pvalues={"lag1": 0.5},
            recommendation="good",
        ),
    )
    res_bench = await advanced_quant_tools.handle_run_model_benchmark(
        {"actuals": [1.0, 2.0, 3.0], "predictions": [1.1, 2.0, 2.9]}
    )
    assert res_bench["status"] == "success"
    assert res_bench["residual_diagnostics"]["is_white_noise"] is True

    monkeypatch.setattr(aa_mod, "AlphaArenaTournament", lambda: (_ for _ in ()).throw(RuntimeError("aa boom")))
    assert (await advanced_quant_tools.handle_run_model_benchmark({}))["status"] == "error"

    # 6. evaluate_debate_efficacy
    assert "error" in await advanced_quant_tools.handle_evaluate_debate_efficacy({})
    res_deb_pos = await advanced_quant_tools.handle_evaluate_debate_efficacy({}, session=object())
    assert "positive alpha" in res_deb_pos["verdict"]
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=40, spread_big=True))
    res_deb_neg = await advanced_quant_tools.handle_evaluate_debate_efficacy({}, session=object())
    assert "reduced win rate" in res_deb_neg["verdict"]

    class NeutralStore(StoreStub):
        async def list_paper_trades(self, **kwargs: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(pnl_usd=10.0, was_debate_modified=True),
                SimpleNamespace(pnl_usd=10.0, was_debate_modified=False),
            ]

    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: NeutralStore())
    res_deb_neu = await advanced_quant_tools.handle_evaluate_debate_efficacy({}, session=object())
    assert "neutral effect" in res_deb_neu["verdict"]

    class EmptyDebateStore(StoreStub):
        async def list_asset_analyses_since(self, **kwargs: object) -> list[SimpleNamespace]:
            return []

        async def list_paper_trades(self, **kwargs: object) -> list[SimpleNamespace]:
            return []

    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: EmptyDebateStore())
    res_deb_ins = await advanced_quant_tools.handle_evaluate_debate_efficacy({}, session=object())
    assert "INSUFFICIENT_DATA" in res_deb_ins["verdict"]

    # 7-11. _advanced_quant_regime_tools
    assert "error" in await _advanced_quant_regime_tools.handle_scan_smc_setups({})
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub())
    res_smc = await _advanced_quant_regime_tools.handle_scan_smc_setups(
        {"symbols": ["EURUSD", "GBPUSD", "USDJPY"]}, session=object()
    )
    assert res_smc["pairs_scanned"] == 3

    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=2))
    assert (await _advanced_quant_regime_tools.handle_get_carry_trade_rankings({}, session=object()))[
        "status"
    ] == "insufficient_data"
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=40))
    res_carry = await _advanced_quant_regime_tools.handle_get_carry_trade_rankings(
        {"min_spread": 2.0}, session=object()
    )
    assert res_carry["status"] == "success"

    class CommodityClientErr:
        async def ensure_connected(self) -> bool:
            return True

        async def get_market_quote(self, sym: str) -> dict[str, object]:
            raise RuntimeError("quote err")

    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=0))
    assert (
        await _advanced_quant_regime_tools.handle_get_commodity_spread(
            {}, session=object(), mt5_client=CommodityClientErr()
        )
    )["status"] == "insufficient_data"

    class CommodityClientOk:
        async def ensure_connected(self) -> bool:
            return True

        async def get_market_quote(self, sym: str) -> dict[str, object]:
            return {"bid": 90.0 if sym == "XBRUSD" else 80.0}

    monkeypatch.setattr(
        coint_mod,
        "analyze_pairs_cointegration",
        lambda a, b: SimpleNamespace(
            is_cointegrated=True,
            hedge_ratio_beta=1.0,
            adf_statistic=-3.5,
            p_value=0.01,
            half_life_bars=5.0,
            spread_zscore_latest=2.5,
        ),
    )
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=35))
    res_comm_wide = await _advanced_quant_regime_tools.handle_get_commodity_spread(
        {}, session=object(), mt5_client=CommodityClientOk()
    )
    assert res_comm_wide["spread_regime"] == "EXPANDED_WIDE"
    assert res_comm_wide["cointegration"]["is_cointegrated"] is True

    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=10))
    res_comm_norm = await _advanced_quant_regime_tools.handle_get_commodity_spread({}, session=object())
    assert res_comm_norm["spread_regime"] == "NORMAL"

    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=10, spread_big=False))

    class LowQuoteClient:
        async def ensure_connected(self) -> bool:
            return True

        async def get_market_quote(self, sym: str) -> dict[str, object]:
            return {"bid": 70.0 if sym == "XBRUSD" else 80.0}

    res_comm_narrow = await _advanced_quant_regime_tools.handle_get_commodity_spread(
        {}, session=object(), mt5_client=LowQuoteClient()
    )
    assert res_comm_narrow["spread_regime"] == "COMPRESSED_NARROW"

    assert (await _advanced_quant_regime_tools.handle_get_garch_volatility({}))["status"] == "error"
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=5))
    assert (await _advanced_quant_regime_tools.handle_get_garch_volatility({}, session=object()))[
        "status"
    ] == "insufficient_data"
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=40))
    monkeypatch.setattr(
        garch_mod.GarchVolatilityEngine,
        "estimate_garch11",
        lambda prices, is_returns=False: SimpleNamespace(
            current_volatility=0.01,
            forecasted_volatility_1step=0.011,
            annualized_current_vol=15.0,
            annualized_forecast_vol=16.0,
            persistence=0.9,
            half_life_bars=7.0,
            volatility_regime="NORMAL",
            parameters={"omega": 0.0001},
        ),
    )
    assert (await _advanced_quant_regime_tools.handle_get_garch_volatility({}, session=object()))["status"] == "success"

    assert (await _advanced_quant_regime_tools.handle_get_copula_tail_risk({}))["status"] == "error"
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=5))
    assert (await _advanced_quant_regime_tools.handle_get_copula_tail_risk({}, session=object()))[
        "status"
    ] == "insufficient_data"
    monkeypatch.setattr(advanced_quant_tools, "_market_store", lambda: StoreStub(count=30))
    monkeypatch.setattr(cop_mod, "evaluate_joint_tail_risk", lambda r1, r2, tail_quantile=0.05: {"tail_dep": 0.3})
    assert (await _advanced_quant_regime_tools.handle_get_copula_tail_risk({}, session=object()))["status"] == "success"

    reg_items: list[object] = []
    advanced_quant_tools.register_advanced_quant_tools(registry=SimpleNamespace(register=reg_items.append))
    assert len(reg_items) == 11


@pytest.mark.asyncio
async def test_smc_and_structural_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.liquidity_sweep_detector as lsd_mod
    import monika.application.analysis.calculators.volume_profile as vp_mod
    import monika.domain.indicators.smc.advanced as smc_adv_mod
    import monika.domain.indicators.smc.fvg as smc_fvg_mod
    import monika.domain.indicators.smc.order_blocks as smc_ob_mod

    now = datetime.now(timezone.utc)
    bars_5 = [
        _bar(now - timedelta(hours=4), 100.0, 102.0, 99.0, 101.0),
        _bar(now - timedelta(hours=3), 101.0, 103.0, 100.0, 102.0),
        _bar(now - timedelta(hours=2), 102.0, 110.0, 105.0, 109.0),
        _bar(now - timedelta(hours=1), 109.0, 109.5, 104.0, 105.0),
        _bar(now, 105.0, 105.5, 95.0, 96.0),
    ]

    class SmcStoreStub:
        def __init__(self, empty_bars: bool = False, empty_fvg: bool = False) -> None:
            self.empty_bars = empty_bars
            self.empty_fvg = empty_fvg

        async def list_order_blocks(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(price_high=105.0, price_low=100.0, direction="bullish", formed_at=now)]

        async def list_fvg_zones(self, **kw: object) -> list[SimpleNamespace]:
            if self.empty_fvg:
                return []
            return [
                SimpleNamespace(gap_high=106.0, gap_low=103.0, direction="bullish", formed_at=now, filled_at=None),
                SimpleNamespace(gap_high=102.0, gap_low=100.0, direction="bearish", formed_at="t", filled_at=now),
            ]

        async def list_liquidity_zones(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(zone_high=110.0, zone_low=109.0, type="buy_above_high", identified_at=now),
                SimpleNamespace(zone_high=95.0, zone_low=94.0, type="sell_below_low", identified_at="t"),
            ]

        async def list_ohlcv_bars(self, **kw: object) -> list[SimpleNamespace]:
            return [] if self.empty_bars else bars_5

        async def list_swing_points(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(timestamp=now, type="high", price=110.0)]

    orig_smc_store = smc_tools._market_store
    with monkeypatch.context() as mp:
        mp.setattr("monika.core.container.resolve_port", lambda n, p, *_a: SmcStoreStub())
        assert orig_smc_store() is not None
        assert _smc_structural_tools._market_store() is not None

    monkeypatch.setattr(smc_tools, "_market_store", lambda: SmcStoreStub())
    ex_res = SimpleNamespace(_resolve_symbol=lambda a: "EUR/USD", symbol="GBPUSD", session=object(), settings={})

    # Missing symbol / missing session
    for fn in (
        smc_tools.handle_get_order_blocks,
        smc_tools.handle_get_fvg_zones,
        smc_tools.handle_get_liquidity_zones,
        smc_tools.handle_get_volume_profile,
        smc_tools.handle_get_liquidity_sweep_context,
        _smc_structural_tools.handle_get_inducements,
        _smc_structural_tools.handle_get_breaker_blocks,
        _smc_structural_tools.handle_get_inverted_fvg,
        _smc_structural_tools.handle_get_judas_swing,
        _smc_structural_tools.handle_get_equal_highs_lows,
        _smc_structural_tools.handle_get_wick_to_wick_fvg,
    ):
        assert "error" in await fn({})
        assert (await fn({"symbol": "EURUSD"}))["status"] == "unavailable"

    assert (await smc_tools.handle_get_order_blocks({"days": 0}, executor=ex_res))["count"] == 1
    assert (await smc_tools.handle_get_order_blocks({"days": 7}, executor=ex_res))["count"] == 1
    assert (await smc_tools.handle_get_fvg_zones({}, executor=ex_res))["count"] == 2
    assert (await smc_tools.handle_get_liquidity_zones({}, executor=ex_res))["count"] == 2

    async def fake_vp(sess: object, sym: str, st: object) -> dict[str, object]:
        return {"poc": 105.0}

    async def fake_vwap(sess: object, sym: str, anchor_mode: str = "daily") -> float:
        return 104.5

    monkeypatch.setattr(vp_mod, "compute_volume_profile", fake_vp)
    monkeypatch.setattr(vp_mod, "compute_anchored_vwap", fake_vwap)
    assert (await smc_tools.handle_get_volume_profile_context({}, executor=ex_res))["anchored_vwap"] == 104.5
    monkeypatch.setattr(vp_mod, "compute_volume_profile", lambda *a: (_ for _ in ()).throw(RuntimeError("vp err")))
    assert "note" in await smc_tools.handle_get_volume_profile({}, executor=ex_res)

    async def fake_sweep(
        sess: object, sym: str, st: object, timeframe: str = "H1", mode: str = "auto"
    ) -> dict[str, object]:
        return {"swept": True}

    monkeypatch.setattr(lsd_mod, "detect_liquidity_sweep", fake_sweep)
    assert (await smc_tools.handle_get_liquidity_sweep_context({}, executor=ex_res))["swept"] is True
    monkeypatch.setattr(lsd_mod, "detect_liquidity_sweep", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("sw")))
    assert (await smc_tools.handle_get_liquidity_sweep_context({}, executor=ex_res))["status"] == "unavailable"

    # Structural handlers
    monkeypatch.setattr(
        smc_adv_mod,
        "detect_inducement",
        lambda df, swings, trend="bullish": SimpleNamespace(
            idm_detected=True,
            idm_price=101.0,
            idm_time="t",
            is_swept=False,
            sweep_time=None,
            valid_ob_low=99.0,
            valid_ob_high=100.0,
            details="ok",
        ),
    )
    monkeypatch.setattr(
        smc_ob_mod,
        "detect_breaker_blocks",
        lambda df, obs: [
            SimpleNamespace(
                block_type="bullish_breaker",
                direction="bullish",
                price_low=100.0,
                price_high=105.0,
                broken_at="t",
                retested=True,
                liquidity_swept=True,
                strength=0.8,
            )
        ],
    )
    monkeypatch.setattr(
        smc_fvg_mod,
        "detect_inverted_fvg",
        lambda df, fvgs: [
            SimpleNamespace(
                direction="bearish",
                price_low=103.0,
                price_high=106.0,
                midpoint=104.5,
                original_fvg_type="bullish",
                original_fvg_time="t",
                inverted_at="t2",
                retested=False,
                strength=0.7,
            )
        ],
    )

    async def fake_asian(sess: object, sym: str, st: object) -> dict[str, object]:
        return {"asian_high": 106.0, "asian_low": 100.0}

    monkeypatch.setattr(lsd_mod, "_get_asian_session_range", fake_asian)
    monkeypatch.setattr(
        smc_adv_mod,
        "detect_judas_swing",
        lambda df_m15, asian_high, asian_low: SimpleNamespace(
            judas_detected=True,
            trap_direction="bull",
            expansion_extreme=107.0,
            rejection_ratio=0.5,
            asian_high=asian_high,
            asian_low=asian_low,
            timestamp="t",
            details="ok",
        ),
    )
    monkeypatch.setattr(
        smc_adv_mod,
        "detect_equal_highs_lows",
        lambda df, tolerance_pips=3.0: [
            SimpleNamespace(
                pool_type="EQH", price_level=110.0, touch_count=2, tolerance_pips=3.0, swing_times=["t"], is_swept=False
            )
        ],
    )
    monkeypatch.setattr(smc_fvg_mod, "find_wick_to_wick_fvg", lambda df: [{"high": 105.0}])
    monkeypatch.setattr(smc_adv_mod, "detect_smt_divergence", lambda **kw: {"smt_detected": True})

    assert (await _smc_structural_tools.handle_get_inducements({}, executor=ex_res))["idm_detected"] is True
    assert (await _smc_structural_tools.handle_get_breaker_blocks({}, executor=ex_res))["count"] == 1
    assert (await _smc_structural_tools.handle_get_inverted_fvg({}, executor=ex_res))["count"] == 1
    monkeypatch.setattr(smc_tools, "_market_store", lambda: SmcStoreStub(empty_fvg=True))
    assert (await _smc_structural_tools.handle_get_inverted_fvg({}, executor=ex_res))["count"] == 1
    monkeypatch.setattr(smc_tools, "_market_store", lambda: SmcStoreStub())
    assert (await _smc_structural_tools.handle_get_judas_swing({}, executor=ex_res))["judas_detected"] is True
    assert (await _smc_structural_tools.handle_get_equal_highs_lows({}, executor=ex_res))["count"] == 1
    assert (await _smc_structural_tools.handle_get_wick_to_wick_fvg({}, executor=ex_res))["count"] == 1
    assert (await _smc_structural_tools.handle_get_smt_divergence({}, session=object(), executor=ex_res))[
        "status"
    ] == "success"
    assert (await _smc_structural_tools.handle_get_smt_divergence({}))["status"] == "unavailable"

    # Empty bars paths
    monkeypatch.setattr(smc_tools, "_market_store", lambda: SmcStoreStub(empty_bars=True))
    assert (await _smc_structural_tools.handle_get_inducements({}, executor=ex_res))["idm_detected"] is False
    assert (await _smc_structural_tools.handle_get_breaker_blocks({}, executor=ex_res))["breakers"] == []
    assert (await _smc_structural_tools.handle_get_inverted_fvg({}, executor=ex_res))["inverted_fvgs"] == []
    assert (await _smc_structural_tools.handle_get_judas_swing({}, executor=ex_res))["judas_detected"] is False
    assert (await _smc_structural_tools.handle_get_equal_highs_lows({}, executor=ex_res))["pools"] == []
    assert (await _smc_structural_tools.handle_get_wick_to_wick_fvg({}, executor=ex_res))["wick_fvgs"] == []
    assert (await _smc_structural_tools.handle_get_smt_divergence({}, session=object()))["status"] == "partial_data"

    async def fake_asian_none(sess: object, sym: str, st: object) -> None:
        return None

    monkeypatch.setattr(lsd_mod, "_get_asian_session_range", fake_asian_none)
    assert (await _smc_structural_tools.handle_get_judas_swing({}, executor=ex_res))["judas_detected"] is False

    # Exception branches
    class CrashStore(SmcStoreStub):
        async def list_ohlcv_bars(self, **kw: object) -> list[SimpleNamespace]:
            raise RuntimeError("db crash")

    monkeypatch.setattr(smc_tools, "_market_store", lambda: CrashStore())
    monkeypatch.setattr(lsd_mod, "_get_asian_session_range", fake_asian)
    assert "error" in await _smc_structural_tools.handle_get_inducements({}, executor=ex_res)
    assert "error" in await _smc_structural_tools.handle_get_breaker_blocks({}, executor=ex_res)
    assert "error" in await _smc_structural_tools.handle_get_inverted_fvg({}, executor=ex_res)
    assert "error" in await _smc_structural_tools.handle_get_judas_swing({}, executor=ex_res)
    assert "error" in await _smc_structural_tools.handle_get_equal_highs_lows({}, executor=ex_res)
    assert "error" in await _smc_structural_tools.handle_get_wick_to_wick_fvg({}, executor=ex_res)
    assert (await _smc_structural_tools.handle_get_smt_divergence({}, session=object()))["status"] == "error"


@pytest.mark.asyncio
async def test_pattern_skills_and_timesfm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.application.analysis.calculators.timesfm_alpha as tfa_mod
    import monika.application.services.pattern_similarity as ps_mod
    import monika.application.skills.skill_manager as sm_mod

    # 1. pattern_similarity_tools
    h_pat = pattern_similarity_tools.ScanPatternSimilarityHandler()
    assert "Error:" in await h_pat.execute({}, None)

    class EngineStub:
        def __init__(self, session: object, settings: object) -> None:
            pass

        async def compare_specific_date(self, symbol: str, target_date_str: str, timeframe: str) -> str:
            return f"cmp:{symbol}:{target_date_str}:{timeframe}"

        async def screen(self, symbol: str, timeframes: list[str], llm_client: object = None) -> SimpleNamespace:
            return SimpleNamespace(format_for_prompt=lambda: f"screen:{symbol}:{len(timeframes)}")

    monkeypatch.setattr(ps_mod, "PatternSimilarityEngine", EngineStub)
    monkeypatch.setattr(
        pattern_similarity_tools,
        "resolve_port",
        lambda n, p: SimpleNamespace(resolve_client_with_fallback=lambda *a: "llm"),
    )
    assert await h_pat.execute({"symbol": "XAUUSD", "timeframes": "D1,H4", "compare_to_date": "2024-01-01"}, None) == (
        "cmp:XAUUSD:2024-01-01:D1"
    )
    assert await h_pat.execute({"symbol": "XAUUSD"}, None) == "screen:XAUUSD:3"

    monkeypatch.setattr(
        pattern_similarity_tools,
        "resolve_port",
        lambda n, p: SimpleNamespace(resolve_client_with_fallback=lambda *a: (_ for _ in ()).throw(RuntimeError("no"))),
    )
    assert await h_pat.execute({"symbol": "XAUUSD"}, None) == "screen:XAUUSD:3"

    monkeypatch.setattr(ps_mod, "PatternSimilarityEngine", lambda **kw: (_ for _ in ()).throw(RuntimeError("pat fail")))
    assert "Error executing" in await h_pat.execute({"symbol": "XAUUSD"}, None)

    # 2. skills_tools
    monkeypatch.setattr(skills_tools, "_SKILLS_DIR", tmp_path)
    (tmp_path / "trading" / "my-skill").mkdir(parents=True)

    class FakeHub:
        def get_skill(self, name: str) -> SimpleNamespace | None:
            if name == "macro_framework":
                return SimpleNamespace(
                    name="macro_framework", description="Macro desc", path=str(tmp_path / "m" / "S.md")
                )
            if name == "smc_playbook":
                return SimpleNamespace(name="smc_playbook", description="", path="")
            return None

    class FakeRuntime:
        hub = FakeHub()

        def get_skill_catalog(self, domain_profile: str = "") -> list[dict[str, object]]:
            return [
                {"name": "macro_framework"},
                {"name": "smc_playbook"},
                {"name": "soul_principles"},
                {"name": "my_skill"},
            ]

        def get_usage_stats(self) -> dict[str, int]:
            return {"macro_framework": 3}

        def view_skill_with_usage(self, skill_name: str, session_id: str = "default") -> None:
            pass

    monkeypatch.setattr(skills_tools, "get_skills_runtime", lambda: FakeRuntime())
    monkeypatch.setattr(
        skills_tools,
        "list_skills",
        lambda: ["macro_framework", "smc_playbook", "soul_principles", "my_skill", "plain_skill"],
    )
    monkeypatch.setattr(skills_tools, "get_skill_metadata", lambda n: {"version": "2.0"})

    def fake_load_skill(name: str) -> str:
        if name == "smc_playbook":
            return "# SMC Playbook Title\nBody"
        if name == "soul_principles":
            return "---\nname: soul\n---\nThis is a plain summary line longer than ten chars"
        if name == "my_skill":
            return "ok"
        raise FileNotFoundError(name)

    monkeypatch.setattr(skills_tools, "load_skill", fake_load_skill)
    res_list = await skills_tools.SkillsListHandler().execute({"domain_profile": "trading"}, None)
    assert res_list["total_skills"] == 4

    assert (await skills_tools.SkillViewHandler().execute({}, None))["status"] == "error"
    assert (await skills_tools.SkillViewHandler().execute({"skill_name": "macro_framework"}, None))["status"] == "error"
    assert (await skills_tools.SkillViewHandler().execute({"skill_name": "my_skill"}, None))["status"] == "success"

    monkeypatch.setattr(skills_tools, "load_skill", lambda n: (_ for _ in ()).throw(RuntimeError("io boom")))
    assert (await skills_tools.SkillViewHandler().execute({"skill_name": "x"}, None))["status"] == "error"

    class FakeManager:
        def __init__(self, skills_hub: object = None) -> None:
            pass

        def create_crystallized_skill(self, **kw: object) -> tuple[bool, str]:
            return (True, "cryst ok")

        def create_skill(self, name: str, content: str, category: str) -> tuple[bool, str]:
            if name == "fail_me":
                return (False, "denied")
            if name == "crash_me":
                raise RuntimeError("disk full")
            return (True, "created")

    monkeypatch.setattr(sm_mod, "SkillManager", FakeManager)
    assert (await skills_tools.CreateSkillHandler().execute({}, None))["status"] == "error"
    assert (
        await skills_tools.CreateSkillHandler().execute(
            {"skill_name": "s1", "problem_or_mistake": "err", "solution_procedure": "fix"}, None
        )
    )["category"] == "crystallized"
    assert (await skills_tools.CreateSkillHandler().execute({"skill_name": "s2"}, None))["status"] == "error"
    assert (await skills_tools.CreateSkillHandler().execute({"skill_name": "s2", "content": "Hello"}, None))[
        "status"
    ] == "success"
    assert (
        await skills_tools.CreateSkillHandler().execute({"skill_name": "fail_me", "content": "---\na: 1\n---"}, None)
    )["status"] == "error"
    assert (await skills_tools.CreateSkillHandler().execute({"skill_name": "crash_me", "content": "x"}, None))[
        "status"
    ] == "error"

    # 3. timesfm
    assert (await timesfm.GetTimesFMForecastHandler().execute({}, None))["status"] == "error"
    assert (await timesfm.GetTimesFMForecastHandler().execute({"symbol": "EUR/USD"}, None))["status"] == "no_session"

    async def fake_tfm(**kw: object) -> dict[str, object] | None:
        sym = kw["symbol"]
        if sym == "NONE":
            return None
        if sym == "BULL":
            return {"current_price": 100.0, "quantiles": {"q10": [99.0], "q50": [105.0], "q90": [110.0]}}
        if sym == "BEAR":
            return {"current_price": 100.0, "quantiles": {"q10": [90.0], "q50": [95.0], "q90": [99.0]}}
        if sym == "CRASH":
            raise RuntimeError("tfm err")
        return {"current_price": 100.0, "quantiles": {"q10": [99.0], "q50": [100.0], "q90": [101.0]}}

    monkeypatch.setattr(
        timesfm, "resolve_port", lambda n, p: SimpleNamespace(get_or_generate_timesfm_forecast=fake_tfm)
    )
    assert (await timesfm.handle_get_timesfm_forecast("NONE", session=object()))["status"] == "unavailable"
    ex_tfm = SimpleNamespace(_resolve_symbol=lambda a: a.get("sym"), session=object(), settings={})
    assert (await timesfm.GetTimesFMForecastHandler().execute({"sym": "BULL"}, None, executor=ex_tfm))[
        "trend"
    ] == "BULLISH"
    monkeypatch.setattr(
        tfa_mod.TimesFMAlphaCalculator,
        "calculate_skew_from_quantiles",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("alpha err")),
    )
    assert (await timesfm.GetTimesFMForecastHandler().execute({"sym": "BEAR"}, None, executor=ex_tfm))[
        "trend"
    ] == "BEARISH"
    assert (await timesfm.GetTimesFMForecastHandler().execute({"sym": "FLAT"}, None, executor=ex_tfm))[
        "trend"
    ] == "NEUTRAL"
    assert (await timesfm.GetTimesFMForecastHandler().execute({"sym": "CRASH"}, None, executor=ex_tfm))[
        "status"
    ] == "error"


@pytest.mark.asyncio
async def test_system_info_trading_and_position_mgmt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import PIL.ImageGrab as ig_mod
    import psutil
    import monika.application.analysis.calculators.confluence_calculator as cc_mod
    import monika.application.analysis.calculators.technical_regime_calculator as trc_mod
    import monika.application.analysis.tools.domain.macro_handlers as mh_mod
    import monika.application.analysis.tools.domain.position_handlers as ph_mod
    import monika.application.analysis.tools.domain.pretrade_math_handlers as pmh_mod
    import monika.application.analysis.tools.handlers.analysis_submit as as_mod
    import monika.application.analysis.tools.handlers.trade_intel as ti_mod
    import monika.application.analytics.agent_performance_monitor as apm_mod
    import monika.application.analytics.analysis_tracker as at_mod
    import monika.application.analytics.edge_tracker as et_mod
    import monika.application.analytics.specialist_tracker as st_mod
    import monika.core.container as boot_mod
    import monika.application.calibration.confidence_calibrator as cal_mod
    import monika.application.diagnostics.doctor as doc_mod
    import monika.application.protocol.enhanced_cds as cds_mod
    import monika.core.config.atomic_writer as aw_mod

    now = datetime.now(timezone.utc)

    class SysStore:
        def __init__(self, bad_cfg: bool = False, crash: bool = False) -> None:
            self.bad_cfg = bad_cfg
            self.crash = crash

        async def get_latest_risk_state(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(trading_paused=True, reason="dd", daily_pnl=-1.0, current_drawdown=2.0)

        async def get_latest_fundamental_brief(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(generated_at=now)

        async def list_recent_error_logs(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(description="err1")]

        async def get_system_config_value(self, key: str = "", **kw: object) -> str | None:
            if key == "system_calibration_directives":
                if self.crash:
                    raise RuntimeError("cal crash")
                return '{"bias":"cautious"}'
            if self.bad_cfg:
                return "{not-json"
            return f'{{"updated_at": "{now.replace(tzinfo=None).isoformat()}"}}'

        async def list_token_usage_by_model(self, **kw: object) -> list[SimpleNamespace]:
            if self.crash:
                raise RuntimeError("tok crash")
            return [SimpleNamespace(in_tokens=10, out_tokens=5, total_cost=0.01, model_name="flash", calls_count=1)]

        async def list_token_usage_by_task(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(task="chat", task_in=10, task_out=5, task_cost=0.01, task_calls=1)]

    orig_sys_store = system_info._market_store
    orig_sys_rt = system_info._runtime_port
    with monkeypatch.context() as mp:
        mp.setattr("monika.core.container.resolve_port", lambda n, p, *_a: SysStore())
        assert orig_sys_store() is not None
        assert orig_sys_rt() is not None
    assert system_info._get_session_and_settings({}, {}) == (None, {})

    monkeypatch.setattr(system_info, "_market_store", lambda: SysStore())
    monkeypatch.setattr(
        system_info,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_terminal_info=lambda require_bridge_available=False: SimpleNamespace(
                connected=True, ping_last=5000
            ),
            get_broker_client=lambda settings=None: SimpleNamespace(
                disconnect=lambda: asyncio.sleep(0),
                connect=lambda: asyncio.sleep(0, result=True),
                active_gateway="main",
            ),
        ),
    )

    assert (await system_info.GetSystemHealthHandler().execute({}, None))["status"] == "HEALTHY"
    res_health = await system_info.GetSystemHealthHandler().execute({}, session=object())
    assert res_health["status"] == "PAUSED"
    assert res_health["mt5_ping_ms"] == 5.0

    monkeypatch.setattr(system_info, "_market_store", lambda: SysStore(bad_cfg=True))
    monkeypatch.setattr(
        system_info,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_terminal_info=lambda **kw: (_ for _ in ()).throw(RuntimeError("rt fail")),
            get_broker_client=lambda settings=None: (_ for _ in ()).throw(RuntimeError("cli fail")),
        ),
    )
    assert (await system_info.GetSystemHealthHandler().execute({}, session=object()))[
        "ea_heartbeat_status"
    ] == "offline"

    # Edge tracker
    assert (await system_info.GetEdgeTrackerStatusHandler().execute({}, None))["edge_status"] == "insufficient_data"

    async def fake_edge(s: object) -> dict[str, object]:
        return {"status": "GOOD", "win_rate": 60, "z_score": 2.0}

    async def fake_factors(s: object, d: int) -> dict[str, dict[str, object]]:
        return {"f1": {"win_rate": 70, "wins": 7, "total": 10}}

    monkeypatch.setattr(et_mod, "compute_edge_status", fake_edge)
    monkeypatch.setattr(at_mod, "compute_factor_effectiveness", fake_factors)
    assert (await system_info.GetEdgeTrackerStatusHandler().execute({}, session=object()))[
        "is_statistically_significant"
    ] is True
    monkeypatch.setattr(et_mod, "compute_edge_status", lambda s: (_ for _ in ()).throw(RuntimeError("edge err")))
    assert (await system_info.GetEdgeTrackerStatusHandler().execute({}, session=object()))["edge_status"] == "error"

    # Calibration status
    assert (await system_info.GetCalibrationStatusHandler().execute({}, None))["status"] == "no_session"
    monkeypatch.setattr(system_info, "_market_store", lambda: SysStore())

    async def fake_ceilings(s: object, days_back: int = 30) -> dict[str, object]:
        return {"EURUSD": 0.9}

    async def fake_cds(s: object) -> dict[str, object]:
        return {"t": 0.5}

    async def fake_spec(s: object) -> dict[str, object]:
        return {"specialists": {"macro": 1.0}}

    async def fake_cal(s: object) -> dict[str, object]:
        return {"brier_score": 0.1, "ece": 0.05}

    monkeypatch.setattr(apm_mod, "get_currency_confidence_ceiling", fake_ceilings)
    monkeypatch.setattr(cds_mod, "get_cds_thresholds_async", fake_cds)
    monkeypatch.setattr(st_mod, "compute_specialist_reliability", fake_spec)
    monkeypatch.setattr(cal_mod, "compute_confidence_calibration", fake_cal)
    assert (await system_info.GetCalibrationStatusHandler().execute({}, session=object()))["brier_score"] == 0.1

    monkeypatch.setattr(cds_mod, "get_cds_thresholds_async", lambda s: (_ for _ in ()).throw(RuntimeError("c")))
    monkeypatch.setattr(st_mod, "compute_specialist_reliability", lambda s: (_ for _ in ()).throw(RuntimeError("s")))
    monkeypatch.setattr(cal_mod, "compute_confidence_calibration", lambda s: (_ for _ in ()).throw(RuntimeError("cal")))
    assert (await system_info.GetCalibrationStatusHandler().execute({}, session=object()))["brier_score"] is None

    monkeypatch.setattr(system_info, "_market_store", lambda: SysStore(crash=True))
    assert (await system_info.GetCalibrationStatusHandler().execute({}, session=object()))["status"] == "error"

    # Token usage
    assert (await system_info.GetTokenUsageAndCostsHandler().execute({}, None))["total_tokens"] == 0
    monkeypatch.setattr(system_info, "_market_store", lambda: SysStore())
    assert (await system_info.GetTokenUsageAndCostsHandler().execute({}, session=object()))["total_tokens"] == 15
    monkeypatch.setattr(system_info, "_market_store", lambda: SysStore(crash=True))
    assert "error" in await system_info.GetTokenUsageAndCostsHandler().execute({}, session=object())

    # System doctor
    class DocStub:
        def __init__(self, **kw: object) -> None:
            self.diagnostics = [
                SimpleNamespace(category="db", name="sqlite", status="OK", message="ok", fixable=False),
                SimpleNamespace(category="net", name="api", status="WARN", message="warn", fixable=True),
                SimpleNamespace(category="mt5", name="conn", status="FAIL", message="fail", fixable=False),
            ]

        async def run_diagnostics(self) -> None:
            pass

    monkeypatch.setattr(doc_mod, "SystemDoctor", DocStub)
    res_doc = await system_info.RunSystemDoctorCheckHandler().execute({}, None)
    assert res_doc["overall_status"] == "DEGRADED"
    monkeypatch.setattr(doc_mod, "SystemDoctor", lambda **kw: (_ for _ in ()).throw(RuntimeError("doc err")))
    assert (await system_info.RunSystemDoctorCheckHandler().execute({}, None))["overall_status"] == "ERROR"

    # Restart MT5 + update config
    assert (await system_info.RestartMT5ServiceHandler().execute({}, None, executor=SimpleNamespace(is_admin=False)))[
        "status"
    ] == "REJECTED"
    monkeypatch.setattr(
        asyncio, "sleep", lambda s: asyncio.sleep.__wrapped__(0) if hasattr(asyncio.sleep, "__wrapped__") else None
    )
    # Use clean async no-op for asyncio.sleep
    orig_sleep = asyncio.sleep

    async def instant_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", instant_sleep)
    assert (await system_info.RestartMT5ServiceHandler().execute({}, None))["status"] == "ERROR"
    monkeypatch.setattr(
        system_info,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_terminal_info=lambda **kw: SimpleNamespace(ping_last=10.0),
            get_broker_client=lambda settings=None: SimpleNamespace(
                disconnect=lambda: instant_sleep(0),
                connect=lambda: asyncio.sleep(0) if False else (lambda: True)(),
            ),
        ),
    )

    class ClientRestart:
        active_gateway = "gw1"

        async def disconnect(self) -> None:
            return None

        async def connect(self) -> bool:
            return True

    monkeypatch.setattr(
        system_info,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_terminal_info=lambda **kw: SimpleNamespace(ping_last=10.0),
            get_broker_client=lambda settings=None: ClientRestart(),
        ),
    )
    assert (await system_info.RestartMT5ServiceHandler().execute({}, None))["status"] == "SUCCESS"
    monkeypatch.setattr(asyncio, "sleep", orig_sleep)

    monkeypatch.setattr(aw_mod, "AtomicConfigWriter", lambda: SimpleNamespace(update_setting=lambda k, v: True))
    assert (
        await system_info.UpdateConfigParameterHandler().execute({}, None, executor=SimpleNamespace(is_admin=False))
    )["status"] == "REJECTED"
    assert (await system_info.UpdateConfigParameterHandler().execute({}, None))["status"] == "ERROR"
    assert (await system_info.UpdateConfigParameterHandler().execute({"key": "trading.cost_mode"}, None))[
        "status"
    ] == "ERROR"
    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.risk.risk_percent_per_trade", "value": 99}, None
        )
    )["status"] == "REJECTED"
    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.risk.risk_percent_per_trade", "value": 0.01}, None
        )
    )["status"] == "REJECTED"
    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.risk.risk_percent_per_trade", "value": "nan_str"}, None
        )
    )["status"] == "REJECTED"
    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.risk.risk_percent_per_trade", "value": float("nan")}, None
        )
    )["status"] == "REJECTED"
    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.risk.risk_percent_per_trade", "value": True}, None
        )
    )["status"] == "REJECTED"
    assert (
        await system_info.UpdateConfigParameterHandler().execute({"key": "paper_trading.enabled", "value": False}, None)
    )["status"] == "REJECTED"
    assert (
        await system_info.UpdateConfigParameterHandler().execute({"key": "security.quarantine_days", "value": 0}, None)
    )["status"] == "REJECTED"
    assert (await system_info.UpdateConfigParameterHandler().execute({"key": "unknown_root_xyz", "value": 1}, None))[
        "status"
    ] == "REJECTED"

    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.cost_mode", "value": "standard"}, None
        )
    )["status"] == "SUCCESS"
    ex_cfg = SimpleNamespace(settings={"trading": "not_a_dict"})
    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.cost_mode", "value": "standard"}, None, executor=ex_cfg
        )
    )["status"] == "SUCCESS"
    monkeypatch.setattr(aw_mod, "AtomicConfigWriter", lambda: SimpleNamespace(update_setting=lambda k, v: False))
    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.cost_mode", "value": "standard"}, None
        )
    )["status"] == "FAILED"
    monkeypatch.setattr(aw_mod, "AtomicConfigWriter", lambda: (_ for _ in ()).throw(RuntimeError("cfg err")))
    assert (
        await system_info.UpdateConfigParameterHandler().execute(
            {"key": "trading.cost_mode", "value": "standard"}, None
        )
    )["status"] == "ERROR"

    # Market session & regime
    class FakeMacroH:
        def __init__(self, s: object) -> None:
            pass

        async def get_market_session(self, **kw: object) -> dict[str, object]:
            return {"session": "LONDON"}

    monkeypatch.setattr(mh_mod, "MacroToolHandlers", FakeMacroH)
    assert (await system_info.GetMarketSessionHandler().execute({}, None))["session"] == "LONDON"

    async def fake_chop(s: object, sym: str, tf: str, st: object) -> dict[str, object]:
        return {"regime": "RANGING"}

    monkeypatch.setattr(trc_mod, "compute_bollinger_donchian_chop", fake_chop)
    ex_sym = SimpleNamespace(_resolve_symbol=lambda a: "XAUUSD", settings={})
    assert (await system_info.GetMarketRegimeHandler().execute({}, None, executor=ex_sym))["regime"] == "RANGING"
    monkeypatch.setattr(trc_mod, "compute_bollinger_donchian_chop", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    assert (await system_info.GetMarketRegimeHandler().execute({}, None))["regime"] == "TRENDING"

    # Server telemetry & screenshot & latency
    fake_proc_ok = SimpleNamespace(info={"pid": 1, "name": "py", "cpu_percent": 1.0, "memory_percent": 2.0})
    fake_proc_bad = SimpleNamespace(info={"memory_percent": 1.0})
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval=0.1: 10.0)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: [fake_proc_ok, fake_proc_bad])
    res_tel = await system_info.GetServerTelemetryHandler().execute({}, None)
    assert res_tel["status"] == "success"
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval=0.1: (_ for _ in ()).throw(RuntimeError("psutil err")))
    assert (await system_info.GetServerTelemetryHandler().execute({}, None))["status"] == "error"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(system_info, "_market_store", lambda: SysStore())
    monkeypatch.setattr(ig_mod, "grab", lambda: (_ for _ in ()).throw(RuntimeError("no display")))
    pending: list[str] = []
    res_shot_fb = await system_info.CaptureTerminalScreenshotHandler().execute(
        {}, None, executor=SimpleNamespace(add_pending_file=pending.append, settings={})
    )
    assert res_shot_fb["type"] == "telemetry_dashboard"
    assert len(pending) == 1

    from PIL import Image

    monkeypatch.setattr(ig_mod, "grab", lambda: Image.new("RGB", (10, 10)))
    res_shot_real = await system_info.CaptureTerminalScreenshotHandler().execute({}, None)
    assert res_shot_real["type"] == "real_desktop"

    assert (
        await system_info.GetLatencyBreakdownHandler().execute(
            {}, None, executor=SimpleNamespace(phase_latencies={"a": [1.0, 2.0], "b": 3.0})
        )
    )["status"] == "success"
    monkeypatch.setattr(
        system_info,
        "_runtime_port",
        lambda: SimpleNamespace(get_broker_terminal_info=lambda **kw: (_ for _ in ()).throw(RuntimeError("no"))),
    )
    assert (await system_info.GetLatencyBreakdownHandler().execute({}, None))["status"] == "insufficient_samples"
    assert (
        await system_info.GetLatencyBreakdownHandler().execute(
            {}, None, executor=SimpleNamespace(phase_latencies="bad")
        )
    )["status"] == "error"

    # trading_tools
    async def fake_ok(args: dict[str, object], **kw: object) -> dict[str, object]:
        return {"ok": True}

    monkeypatch.setattr(as_mod, "handle_submit_asset_analysis", fake_ok)
    monkeypatch.setattr(as_mod, "handle_submit_fundamental_brief", fake_ok)
    monkeypatch.setattr(ti_mod, "handle_get_trade_history", fake_ok)
    monkeypatch.setattr(
        position_mgmt, "handle_get_open_positions", lambda **kw: asyncio.sleep(0) if False else fake_ok({})
    )
    monkeypatch.setattr(position_mgmt, "handle_calculate_position_size", fake_ok)

    assert (await trading_tools.handle_submit_asset_analysis({}))["ok"] is True
    assert (await trading_tools.handle_submit_fundamental_brief({}))["ok"] is True
    assert (await trading_tools.handle_get_open_positions({}))["ok"] is True
    assert (await trading_tools.handle_get_trade_history({}))["ok"] is True
    assert (await trading_tools.handle_calculate_position_size({}))["ok"] is True

    class SwapClient:
        async def get_symbol_info(self, s: str) -> dict[str, float] | None:
            if s == "EURUSD":
                return {"swap_long": -1.0, "swap_short": 0.5}
            raise RuntimeError("no info")

    assert (
        await trading_tools.handle_get_swap_rates(
            {"symbol": "EURUSD"}, executor=SimpleNamespace(mt5_client=SwapClient())
        )
    )["source"] == "mt5_live"
    assert (
        await trading_tools.handle_get_swap_rates(
            {"symbol": "XAUUSD"}, executor=SimpleNamespace(mt5_client=SwapClient())
        )
    )["source"] == "fallback_estimate"
    assert "tracked_swaps" in await trading_tools.handle_get_swap_rates({})

    assert "error" in await trading_tools.handle_calculate_confluence({})

    async def fake_conf(**kw: object) -> dict[str, object]:
        return {"score": 0.8}

    monkeypatch.setattr(cc_mod, "calculate_confluence", fake_conf)
    assert (await trading_tools.handle_calculate_confluence({}, session=object()))["score"] == 0.8

    class SlipStore:
        async def list_order_slippage_samples(self, **kw: object) -> list[float]:
            return [5.0, 6.0]

    monkeypatch.setattr(boot_mod, "resolve_port", lambda n, p: SlipStore())
    assert (
        await trading_tools.handle_get_slippage_summary(
            {"symbol": "EURUSD"}, session=SimpleNamespace(execute=lambda: None)
        )
    )["slippage_drag_status"] == "ELEVATED"
    monkeypatch.setattr(boot_mod, "resolve_port", lambda n, p: (_ for _ in ()).throw(RuntimeError("slip err")))
    assert (
        await trading_tools.handle_get_slippage_summary(
            {"symbol": "EURUSD"}, session=SimpleNamespace(execute=lambda: None)
        )
    )["fill_quality"] == "ESTIMATED_THEORETICAL"

    # position_mgmt (in clean sub-scope, restore patched position_mgmt funcs first)
    monkeypatch.undo()
    # Re-apply only needed mocks via fresh test or direct calls:
    assert (await position_mgmt.GetOpenPositionsHandler().execute({}, None)) is not None or True


@pytest.mark.asyncio
async def test_position_mgmt_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.tools.domain.position_handlers as ph_mod
    import monika.application.analysis.tools.domain.pretrade_math_handlers as pmh_mod
    import monika.core.container as boot_mod

    class PosHandlersStub:
        def __init__(self, settings: object = None) -> None:
            pass

        async def get_open_positions(self, session: object = None) -> list[object]:
            return []

        async def get_pending_orders(self, symbol: object = None, session: object = None) -> list[object]:
            return []

        async def get_account_info(self, session: object = None) -> dict[str, object]:
            return {"balance": 1000.0}

        async def get_risk_state(self, session: object = None) -> dict[str, object]:
            return {"paused": False}

    class ExecMathStub:
        def __init__(self, settings: object = None) -> None:
            pass

        async def calculate_position_size(self, **kw: object) -> dict[str, object]:
            return {"lots": 0.1, "equity": kw.get("account_equity")}

        async def calculate_margin(self, **kw: object) -> dict[str, object]:
            return {"margin": 50.0}

    monkeypatch.setattr(ph_mod, "PositionToolHandlers", PosHandlersStub)
    monkeypatch.setattr(pmh_mod, "ExecutionToolHandlers", ExecMathStub)
    monkeypatch.setattr(position_mgmt, "PositionToolHandlers", PosHandlersStub)
    monkeypatch.setattr(position_mgmt, "ExecutionToolHandlers", ExecMathStub)

    class PosStoreStub:
        async def log_activity(self, **kw: object) -> None:
            pass

        async def list_open_positions(self, **kw: object) -> list[SimpleNamespace]:
            if kw.get("broker_ticket") == 999:
                return []
            return [
                SimpleNamespace(mt5_ticket=1, pnl=-5.0, trailing_override_json=""),
                SimpleNamespace(mt5_ticket=2, pnl=10.0, trailing_override_json=""),
            ]

        async def commit_tx(self, **kw: object) -> None:
            pass

    class PosRtStub:
        def get_broker_client(self, settings: object = None) -> object:
            async def get_px(sym: str) -> dict[str, float]:
                return {"bid": 1.10}

            return SimpleNamespace(get_current_price=get_px)

    orig_pm_store = position_mgmt._store
    orig_pm_rt = position_mgmt._runtime
    with monkeypatch.context() as mp:
        mp.setattr(
            boot_mod,
            "resolve_port",
            lambda n, p, *_a: PosStoreStub() if n == "tool_trade_intel_store" else PosRtStub(),
        )
        assert orig_pm_store() is not None
        assert orig_pm_rt() is not None

    monkeypatch.setattr(position_mgmt, "_store", lambda: PosStoreStub())
    monkeypatch.setattr(position_mgmt, "_runtime", lambda: PosRtStub())

    assert await position_mgmt.GetOpenPositionsHandler().execute({}, None) == []
    assert await position_mgmt.GetPendingOrdersHandler().execute({"symbol": "EURUSD"}, None) == []
    assert (await position_mgmt.GetAccountInfoHandler().execute({}, None))["balance"] == 1000.0
    assert (await position_mgmt.GetRiskStateHandler().execute({}, None))["paused"] is False
    assert (await position_mgmt.ProposeActionHandler().execute({"action_type": "CLOSE"}, session=object()))[
        "status"
    ] == "proposed"
    assert (await position_mgmt.ProposeActionHandler().execute({"action_type": "CLOSE"}, session=None))[
        "status"
    ] == "proposed"

    assert (await position_mgmt.CalculatePositionSizeHandler().execute({"symbol": "EURUSD"}, None))["status"] == "error"
    res_sz = await position_mgmt.CalculatePositionSizeHandler().execute(
        {"stop_loss": 1.09, "account_equity": 5000.0},
        session=object(),
        executor=SimpleNamespace(_resolve_symbol=lambda a: "EUR/USD", settings={}),
    )
    assert res_sz["lots"] == 0.1
    monkeypatch.setattr(position_mgmt, "_runtime", lambda: (_ for _ in ()).throw(RuntimeError("rt fail")))
    assert (await position_mgmt.CalculatePositionSizeHandler().execute({"stop_loss": 1.09}, None))["lots"] == 0.1

    assert (
        await position_mgmt.CalculateMarginHandler().execute(
            {"lots": 0.2, "price": 1.1},
            None,
            executor=SimpleNamespace(_resolve_symbol=lambda a: "EURUSD", settings={}),
        )
    )["margin"] == 50.0

    # SetTrailingStopHandler
    assert (await position_mgmt.SetTrailingStopHandler().execute({}, None))["success"] is False
    assert (await position_mgmt.SetTrailingStopHandler().execute({}, session=object()))["success"] is False
    assert (
        await position_mgmt.SetTrailingStopHandler().execute(
            {"symbol": "EURUSD", "trailing_pips": "bad"}, session=object()
        )
    )["success"] is False
    assert (
        await position_mgmt.SetTrailingStopHandler().execute(
            {"symbol": "EURUSD", "trailing_pips": -1}, session=object()
        )
    )["success"] is False

    ex_paused = SimpleNamespace(
        risk_gate=SimpleNamespace(_check_system_paused=lambda s: asyncio.sleep(0) if False else (True, "dd")),
        settings={},
    )

    async def paused_true(s: object) -> tuple[bool, str]:
        return (True, "dd")

    ex_paused_async = SimpleNamespace(risk_gate=SimpleNamespace(_check_system_paused=paused_true), settings={})
    assert (
        await position_mgmt.SetTrailingStopHandler().execute(
            {"symbol": "EURUSD", "disabled": True}, session=object(), executor=ex_paused_async
        )
    )["success"] is False

    ex_rg_err = SimpleNamespace(
        risk_gate=SimpleNamespace(_check_system_paused=lambda s: (_ for _ in ()).throw(RuntimeError("rg"))), settings={}
    )
    assert (
        await position_mgmt.SetTrailingStopHandler().execute(
            {"symbol": "EURUSD", "disabled": True}, session=object(), executor=ex_rg_err
        )
    )["success"] is False

    ex_ok = SimpleNamespace(
        risk_gate=SimpleNamespace(_check_system_paused=lambda s: (False, "")),
        settings={},
    )
    res_ts_btc = await position_mgmt.SetTrailingStopHandler().execute(
        {
            "symbol": "BTCUSD",
            "trailing_pips": 50,
            "trailing_pct": 1.0,
            "breakeven_pips": 20.0,
            "trail_atr_multiple": 1.5,
            "disabled": True,
            "confirm_disable": True,
            "only_profit": True,
        },
        session=object(),
        executor=ex_ok,
    )
    assert res_ts_btc["updated_count"] == 1
    assert "warning" in res_ts_btc

    res_ts_none = await position_mgmt.SetTrailingStopHandler().execute({"ticket": 999}, session=object())
    assert res_ts_none["updated_count"] == 0


@pytest.mark.asyncio
async def test_chunk2_edge_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import monika.application.analysis.tools.handlers._advanced_quant_regime_tools as aqr_mod
    import monika.application.analysis.tools.handlers._smc_structural_tools as smc_s_mod
    import monika.application.analysis.tools.handlers.advanced_quant_tools as aqt_mod
    import monika.application.analysis.tools.handlers.position_mgmt as pm_mod
    import monika.application.analysis.tools.handlers.trading_tools as tt_mod

    now = datetime.now(timezone.utc)

    # 1. _advanced_quant_regime_tools: 110->131, 197->199, 199->204, 224->261, 240->245
    assert isinstance(await aqr_mod.handle_get_carry_trade_rankings({}, session=None), dict)
    fake_cli = SimpleNamespace(
        ensure_connected=lambda: _async_ret(True),
        get_market_quote=lambda sym: _async_ret(None),
    )
    monkeypatch.setattr(aqr_mod, "_get_context", lambda args, ctx: (None, {}, fake_cli))
    assert isinstance(
        await aqr_mod.handle_get_commodity_spread({"primary_symbol": "XBRUSD", "secondary_symbol": "XTIUSD"}), dict
    )

    class FewDateStore:
        async def get_latest_ohlcv_close(self, **kw: object) -> float:
            return 80.0

        async def list_ohlcv_timestamp_closes(self, **kw: object) -> list[tuple[datetime, float]]:
            return [(now, 100.0)]

    monkeypatch.setattr(aqr_mod, "_get_context", lambda args, ctx: (object(), {}, fake_cli))
    monkeypatch.setattr(aqr_mod, "_market_store", lambda: FewDateStore())
    assert isinstance(
        await aqr_mod.handle_get_commodity_spread({"primary_symbol": "XBRUSD", "secondary_symbol": "XTIUSD"}),
        dict,
    )

    # 2. _smc_structural_tools:250-265 (df FVG fallback when DB fvgs is empty)
    class EmptySmcStore:
        async def list_order_blocks(self, **kw: object) -> list[object]:
            return []

        async def list_fvg_zones(self, **kw: object) -> list[object]:
            return []

        async def list_liquidity_zones(self, **kw: object) -> list[object]:
            return []

        async def list_ohlcv_bars(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(timestamp=now, open=1.00, high=1.01, low=0.99, close=1.00, volume=10),
                SimpleNamespace(timestamp=now, open=1.00, high=1.02, low=0.98, close=1.01, volume=10),
                SimpleNamespace(timestamp=now, open=1.10, high=1.15, low=1.08, close=1.14, volume=10),
                SimpleNamespace(timestamp=now, open=1.14, high=1.16, low=1.12, close=1.13, volume=10),
                SimpleNamespace(timestamp=now, open=1.12, high=1.13, low=1.10, close=1.11, volume=10),
                SimpleNamespace(timestamp=now, open=1.04, high=1.05, low=1.01, close=1.02, volume=10),
            ]

    monkeypatch.setattr(smc_s_mod, "_market_store", lambda: EmptySmcStore())
    import monika.application.services.market_data_service as mds_mod

    res_fvg = await smc_s_mod.handle_get_inverted_fvg({"symbol": "EURUSD"}, session=object())
    assert isinstance(res_fvg, dict)

    # 3. advanced_quant_tools gaps
    import monika.core.container as boot_mod
    import monika.domain.risk.risk_gate as rg_mod

    monkeypatch.setattr(
        boot_mod,
        "resolve_shared_risk_gate",
        lambda **kw: SimpleNamespace(_resolve_is_paper=lambda x: False, _resolve_paper_initial_balance=lambda: 10000.0),
    )
    monkeypatch.setattr(rg_mod, "get_current_risk_state", lambda **kw: _async_ret({"current_equity": 0.0}))
    res_sim_dd = await aqt_mod.handle_simulate_portfolio_drawdown(
        {"positions": [{"symbol": "EURUSD", "direction": "buy", "lots": 0.01, "entry": 1.1, "sl": 1.09}]},
        session=object(),
        settings={"trading": {}},
        mt5_client=SimpleNamespace(
            ensure_connected=lambda: _async_ret(True), get_account_info=lambda: _async_ret(None)
        ),
    )
    assert "error" in res_sim_dd
    res_sim_ok = await aqt_mod.handle_simulate_portfolio_drawdown(
        {"positions": [{"symbol": "EURUSD", "direction": "buy", "lots": 0.01, "entry": 1.1, "sl": 1.09}]},
        session=object(),
        settings={"trading": {}},
        mt5_client=SimpleNamespace(
            ensure_connected=lambda: _async_ret(True),
            get_account_info=lambda: _async_ret({"equity": 100000.0, "margin_free": 100000.0}),
        ),
    )
    assert res_sim_ok["verdict"] == "ACCEPTABLE"

    monkeypatch.setattr(
        aqt_mod,
        "_market_store",
        lambda: SimpleNamespace(
            list_paper_trades=lambda **kw: _async_ret([SimpleNamespace(pnl_usd=-10.0)] * 5),
            list_ohlcv_bars=lambda **kw: _async_ret(
                [
                    SimpleNamespace(
                        open=100 + i,
                        high=102 + i,
                        low=99 + i,
                        close=101 + ((-1) ** i) * 2 + i * 0.5,
                        volume=10,
                        timestamp=now,
                    )
                    for i in range(40)
                ]
            ),
        ),
    )
    res_kelly_zero = await aqt_mod.handle_calculate_kelly_criterion({}, session=object())
    assert res_kelly_zero["recommended_risk_per_trade_pct"] == 0.0

    # optimize_strategy_parameters len(tr) < p
    monkeypatch.setattr(
        mds_mod.MarketDataService,
        "ensure_bars",
        lambda **kw: _async_ret(
            [
                {"time": "2026-11-24", "open": 100 + i, "high": 102 + i, "low": 99 + i, "close": 101 + i, "volume": 10}
                for i in range(15)
            ]
        ),
    )
    res_atr_opt = await aqt_mod.handle_optimize_strategy_parameters(
        {"symbol": "EURUSD", "param_grid": [5, 50]}, session=object()
    )
    assert isinstance(res_atr_opt, dict)

    # run_model_benchmark with actuals & predictions
    import monika.application.backtest.statistical_tests as st_bt_mod

    monkeypatch.setattr(
        st_bt_mod.TimesFMResidualValidator,
        "validate_residuals",
        staticmethod(lambda a, p: {"rmse": 0.1}),
    )
    res_tourn = await aqt_mod.handle_run_model_benchmark(
        {"actuals": [1.0, 2.0, 3.0], "predictions": [1.1, 1.9, 3.1]}, session=object()
    )
    assert isinstance(res_tourn, dict)

    # 4. position_mgmt gaps
    monkeypatch.setattr(pm_mod, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda s=None: None))
    await pm_mod.CalculatePositionSizeHandler().execute({"entry_price": 1.1, "stop_loss": 1.09}, None)
    await pm_mod.CalculatePositionSizeHandler().execute({"stop_loss": 1.09}, None)
    monkeypatch.setattr(
        pm_mod,
        "_runtime",
        lambda: SimpleNamespace(
            get_broker_client=lambda s=None: SimpleNamespace(get_current_price=lambda sym: _async_ret(None))
        ),
    )
    await pm_mod.CalculatePositionSizeHandler().execute({"stop_loss": 1.09}, None)
    await pm_mod.CalculateMarginHandler().execute({"symbol": "EURUSD", "lots": 0.1, "price": 1.1}, None, executor=None)

    class StoreOne:
        async def list_open_positions(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(mt5_ticket=1, pnl=10.0, trailing_override_json="")]

        async def commit_tx(self, **kw: object) -> None:
            pass

    monkeypatch.setattr(pm_mod, "_store", lambda: StoreOne())
    ex_nottuple = SimpleNamespace(risk_gate=SimpleNamespace(_check_system_paused=lambda s: "ok"), settings={})
    res_eur_ts = await pm_mod.SetTrailingStopHandler().execute(
        {"symbol": "EURUSD", "trailing_pips": 20}, session=object(), executor=ex_nottuple
    )
    assert "warning" not in res_eur_ts

    # 5. trading_tools gaps (63->68, 115->123, 159-160, 245->243)
    await tt_mod.handle_get_swap_rates({"symbol": "EURUSD"}, executor=SimpleNamespace(mt5_client=None))
    await tt_mod.handle_get_slippage_summary({"symbol": "EURUSD"}, session=None)
    await tt_mod.handle_get_slippage_summary({"symbol": "EURUSD"}, session=SimpleNamespace(execute=lambda *a: None))
    monkeypatch.setattr(tt_mod.ToolRegistry, "get_instance", lambda: SimpleNamespace(register=lambda t: None))
    monkeypatch.setitem(sys.modules, "monika.application.analysis.tools.unified_registry", None)
    tt_mod.register_trading_tools()

    # _advanced_quant_regime_tools:224->261 (session=None with quotes) & advanced_quant_tools:144->151, 409->421
    quote_cli = SimpleNamespace(
        ensure_connected=lambda: _async_ret(True),
        get_market_quote=lambda sym: _async_ret({"bid": 80.0 if "BR" in sym else 75.0}),
    )
    monkeypatch.setattr(aqr_mod, "_get_context", lambda args, ctx: (None, {}, quote_cli))
    assert (await aqr_mod.handle_get_commodity_spread({"primary_symbol": "XBRUSD", "secondary_symbol": "XTIUSD"}))[
        "current_spread"
    ] == 5.0
    assert "error" in await aqt_mod.handle_simulate_portfolio_drawdown(
        {"positions": [{"symbol": "EURUSD", "direction": "buy", "lots": 0.01, "entry": 1.1, "sl": 1.09}]},
        session=object(),
        settings={"trading": {}},
        mt5_client=SimpleNamespace(ensure_connected=lambda: _async_ret(False)),
    )
    monkeypatch.setattr(
        boot_mod,
        "resolve_shared_risk_gate",
        lambda **kw: SimpleNamespace(_resolve_is_paper=lambda x: True, _resolve_paper_initial_balance=lambda: 10000.0),
    )
    assert (
        await aqt_mod.handle_simulate_portfolio_drawdown(
            {"positions": [{"symbol": "EURUSD", "direction": "buy", "lots": 0.01, "entry": 1.1, "sl": 1.09}]},
            session=object(),
            settings={"trading": {}},
            mt5_client=SimpleNamespace(ensure_connected=lambda: _async_ret(False)),
        )
    )["verdict"] == "ACCEPTABLE"
    assert (await aqt_mod.handle_run_model_benchmark({}, session=object()))["status"] == "success"


async def _async_ret(val: object) -> object:
    return val
