"""Comprehensive unit & integration tests for MT5 Universe Discovery, Multi-TF Scanner, and Decision Triage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.scanner.decision_opportunity_triage import triage_scanner_candidates
from monika.application.analysis.scanner.multitf_opportunity_scanner import (
    load_and_scan_from_store,
    scan_multitf_opportunities,
)
from monika.domain.market.universe_discovery import (
    MACRO_CORRELATION_CLUSTERS,
    classify_macro_cluster,
    filter_liquid_broker_symbols,
)
from monika.infrastructure.adapters.broker_gateway_adapter import InfrastructureBrokerGatewayAdapter
from monika.infrastructure.brokers.mt5.universe_discovery import discover_broker_universe


def _series_bars(closes: list[float], *, spread: float = 0.0020) -> list[dict[str, object]]:
    t0 = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    bars: list[dict[str, object]] = []
    for idx, c in enumerate(closes):
        o = closes[idx - 1] if idx > 0 else c
        hi = max(o, c) + spread * 0.5
        lo = max(0.0001, min(o, c) - spread * 0.5)
        bars.append({"timestamp": t0 + timedelta(hours=idx), "open": o, "high": hi, "low": lo, "close": c})
    return bars


def _bull_flush_bars() -> dict[str, list[dict[str, object]]]:
    # H4 oversold flush + H1 extreme flush with recovery close (IBS >= 0.45 so H1 stabilization passes)
    h4 = _series_bars([1.1000] * 18 + [1.0970, 1.0940, 1.0900], spread=0.0030)
    h1 = _series_bars([1.0990] * 17 + [1.0970, 1.0950, 1.0910, 1.0890], spread=0.0025)
    # Force high IBS on latest H1 bar so h1_ibs >= 0.25 & <= 0.75 while close remains stretched down
    h1[-1]["low"] = 1.0860
    h1[-1]["high"] = 1.0915
    h1[-1]["close"] = 1.0900
    d1 = _series_bars([1.0800 + 0.001 * i for i in range(21)], spread=0.0040)
    return {"H4": h4, "H1": h1, "D1": d1}


def _bear_flush_bars() -> dict[str, list[dict[str, object]]]:
    h4 = _series_bars([1.2500] * 18 + [1.2540, 1.2590, 1.2650], spread=0.0030)
    h1 = _series_bars([1.2510] * 17 + [1.2535, 1.2570, 1.2610, 1.2640], spread=0.0025)
    h1[-1]["high"] = 1.2670
    h1[-1]["low"] = 1.2620
    h1[-1]["close"] = 1.2645
    d1 = _series_bars([1.2800 - 0.001 * i for i in range(21)], spread=0.0040)
    return {"H4": h4, "H1": h1, "D1": d1}


def test_cluster_classification_and_liquid_symbol_filter() -> None:
    assert len(MACRO_CORRELATION_CLUSTERS) == 9
    assert classify_macro_cluster("EURUSDm") == "USD_EUR_CORE"
    assert classify_macro_cluster("GBPUSD.pro") == "USD_GBP_CORE"
    assert classify_macro_cluster("AUDUSD") == "USD_COMM"
    assert classify_macro_cluster("CADJPY") == "JPY_CROSSES"
    assert classify_macro_cluster("EURGBP") == "EUR_GBP_CROSSES"
    assert classify_macro_cluster("XAUUSD") == "PRECIOUS_METALS"
    assert classify_macro_cluster("XPTUSD") == "PRECIOUS_METALS"
    assert classify_macro_cluster("XTIUSD") == "ENERGY"
    assert classify_macro_cluster("NGAS") == "ENERGY"
    assert classify_macro_cluster("BTCUSD") == "CRYPTO"
    assert classify_macro_cluster("SOLUSD") == "CRYPTO"
    assert classify_macro_cluster("US500.cash") == "EQUITY_INDICES"
    assert classify_macro_cluster("#NVDA") == "EQUITY_CFD"
    assert classify_macro_cluster("EURPLN") == "EUR_GBP_CROSSES"
    assert classify_macro_cluster("USDTRY") == "OTHER_FX"

    raw = [
        {"name": "", "point": 0.0001, "spread": 10},
        {"name": "DEAD", "trade_mode": 0, "point": 0.0001, "spread": 10},
        {"name": "BADSPREAD", "point": 0.0001, "spread": -1},
        {"name": "STRSPREAD", "point": 0.0001, "spread": "bad"},
        {"name": "ZEROPT", "point": 0.0, "spread": 10},
        {"name": "AAPL.NAS", "path": "Stocks\\US\\AAPL", "point": 0.01, "spread": 5},
        {"name": "EURUSDm", "point": 0.00001, "spread": 14, "visible": True},
        {"name": "EURUSD.pro", "point": 0.00001, "spread": 6, "visible": True},
        {"name": "EURUSD.ecn", "point": 0.00001, "spread": 2, "visible": False},
        {"name": "XAUUSD", "point": 0.01, "spread": 18, "visible": True},
    ]
    no_eq = filter_liquid_broker_symbols(raw, include_equities=False, max_symbols=10)
    syms = [r["canonical"] for r in no_eq]
    assert syms == ["EURUSD", "XAUUSD"]
    # Prefers visible lowest spread EURUSD.pro over EURUSDm and invisible EURUSD.hid
    assert no_eq[0]["symbol"] == "EURUSD.pro"

    with_eq = filter_liquid_broker_symbols(raw, include_equities=True, max_symbols=10)
    assert any(r["symbol"] == "AAPL.NAS" and r["is_equity"] is True for r in with_eq)


@pytest.mark.asyncio
async def test_mt5_universe_discovery_and_adapter_fallback() -> None:
    gateway = InfrastructureBrokerGatewayAdapter()

    # Offline/None client falls back to base_watchlist
    offline = await gateway.discover_broker_universe(
        None,
        base_watchlist=["", "EURUSD", "eurusd", "XAUUSD", "USDJPY"],
        max_symbols=2,
    )
    assert [r["symbol"] for r in offline] == ["EURUSD", "XAUUSD"]

    # Non-list response falls back cleanly to watchlist
    none_client = SimpleNamespace(get_all_tradable_symbols=lambda: None)
    fallback_none = await discover_broker_universe(none_client, base_watchlist=["EURUSD"])
    assert [r["canonical"] for r in fallback_none] == ["EURUSD"]

    fake_client = SimpleNamespace(
        get_all_tradable_symbols=AsyncMock(
            return_value=[
                "ignore-non-dict",
                {"name": "EURUSDm", "point": 0.00001, "spread": 8, "visible": True},
                {"name": "US500", "point": 0.1, "spread": 40, "visible": True},
            ]
        )
    )
    discovered = await discover_broker_universe(
        fake_client,
        include_equities=False,
        base_watchlist=["EURUSD", "XAUUSD"],
        max_symbols=10,
    )
    canons = [r["canonical"] for r in discovered]
    assert canons == ["EURUSD", "US500", "XAUUSD"]
    assert discovered[0]["symbol"] == "EURUSDm"


def test_multitf_opportunity_scanner_all_sleeves_spread_knife_and_dedup() -> None:
    with pytest.raises(ValueError):
        scan_multitf_opportunities(universe=[], bars_by_symbol={}, profile="unknown")
    with pytest.raises(ValueError):
        scan_multitf_opportunities(universe=[], bars_by_symbol={}, max_spread_atr_ratio=0.0)

    bars = {
        "EURUSD": _bull_flush_bars(),
        "EURUSD_2": _bull_flush_bars(),  # same USD_EUR_CORE cluster -> cluster deduped
        "GBPUSD": _bear_flush_bars(),
        "USDJPY": _bull_flush_bars(),
        "XAUUSD": {
            "H4": _series_bars([2700.0] * 18 + [2695.0, 2690.0, 2682.0], spread=12.0),
            "H1": _series_bars([2700.0] * 18 + [2692.0, 2686.0, 2683.0], spread=10.0),
            "D1": _series_bars([2750.0] * 18 + [2715.0, 2695.0, 2675.0], spread=20.0),
        },
        "FLATUSD": {"H4": _series_bars([1.1] * 25, spread=0.0), "H1": _series_bars([1.1] * 25, spread=0.0)},
        "NOSETUP": {
            "H4": _series_bars([1.1 + (0.001 if i % 2 == 0 else -0.001) for i in range(21)]),
            "H1": _series_bars([1.1 + (0.0005 if i % 2 == 0 else -0.0005) for i in range(21)]),
        },
        "WIDESPREAD": _bull_flush_bars(),
    }
    # Force XAUUSD falling knife on D1 + H1 so knife gate blocks BUY
    bars["XAUUSD"]["D1"][-1]["low"] = 2674.0
    bars["XAUUSD"]["D1"][-1]["high"] = 2715.0
    bars["XAUUSD"]["D1"][-1]["open"] = 2714.0
    bars["XAUUSD"]["H1"][-1]["open"] = 2705.0
    bars["XAUUSD"]["H1"][-1]["high"] = 2706.0
    bars["XAUUSD"]["H1"][-1]["low"] = 2682.0
    bars["XAUUSD"]["H1"][-1]["close"] = 2683.0

    # Extra assets for all_4_multitf Sleeve C & D
    d1_pull_buy = {
        "H4": _series_bars([1.4000] * 18 + [1.3985, 1.3965, 1.3950], spread=0.0030),
        "H1": _series_bars([1.3990] * 18 + [1.3970, 1.3955, 1.3960], spread=0.0020),
        "D1": _series_bars([1.3700 + 0.001 * i for i in range(20)] + [1.3960], spread=0.0030),
    }
    d1_pull_buy["H1"][-1]["low"] = 1.3940
    d1_pull_buy["H1"][-1]["high"] = 1.3965
    bars["AUDUSD"] = d1_pull_buy

    d1_pull_sell = {
        "H4": _series_bars([1.0500] * 18 + [1.0510, 1.0525, 1.0540], spread=0.0030),
        "H1": _series_bars([1.0510] * 18 + [1.0520, 1.0530, 1.0525], spread=0.0020),
        "D1": _series_bars([1.0800 - 0.001 * i for i in range(20)] + [1.0550], spread=0.0030),
    }
    d1_pull_sell["H1"][-1]["low"] = 1.0520
    d1_pull_sell["H1"][-1]["high"] = 1.0555
    bars["USDCAD"] = d1_pull_sell

    snap_sell = {
        "H4": _series_bars([100.0] * 17 + [100.2, 100.4, 100.6, 100.8], spread=0.5),
        "H1": _series_bars([100.0] * 17 + [100.3, 100.6, 101.0, 102.5], spread=0.5),
        "D1": _series_bars([105.0 - 0.2 * i for i in range(21)], spread=0.6),
    }
    snap_sell["H1"][-1]["low"] = 101.5
    snap_sell["H1"][-1]["high"] = 102.6
    bars["NZDUSD"] = snap_sell

    universe = [
        {"symbol": ""},
        {"symbol": "SHORTY"},
        {"symbol": "BLACKOUT"},
        {"symbol": "FLATUSD"},
        {"symbol": "WIDESPREAD", "spread_price": 0.50},
        {"symbol": "NOSETUP"},
        {"symbol": "XAUUSD", "spread_price": 0.50},
        {"symbol": "EURUSD", "canonical": "EURUSD", "cluster": "USD_EUR_CORE"},
        {"symbol": "EURUSD_2", "canonical": "EURUSD", "cluster": "USD_EUR_CORE"},
        {"symbol": "GBPUSD", "spread": 10, "point": 0.00001},
        {"symbol": "USDJPY"},
        {"symbol": "AUDUSD"},
        {"symbol": "USDCAD", "spread_price": 0.0001},
        {"symbol": "NZDUSD"},
    ]
    dxy = _series_bars([102.0] * 16 + [102.4, 102.9, 103.5, 104.2], spread=0.4)

    res = scan_multitf_opportunities(
        universe=universe,
        bars_by_symbol=bars,
        dxy_bars=dxy,
        profile="all_4_multitf",
        max_per_cluster=1,
        blackout_symbols={"BLACKOUT"},
        max_triage_cards=2,
    )
    assert res["scanned_count"] == len(universe)
    assert res["passed_count"] == 2
    reasons = {r["reason"] for r in res["rejected"]}
    assert "news_blackout" in reasons
    assert "insufficient_bars" in reasons
    assert "invalid_atr" in reasons
    assert "spread_exceeds_budget" in reasons
    assert "no_qualifying_setup" in reasons
    assert "falling_knife_blocked" in reasons

    # Exercise H1_IBS_SNAPBACK BUY without Sleeve A/B overriding & cluster dedup check
    snap_buy = {
        "H4": _series_bars([100.0] * 18 + [100.5, 100.2, 99.9], spread=0.5),
        "H1": _series_bars([100.0] * 18 + [99.8, 99.6, 98.2], spread=0.5),
        "D1": _series_bars([95.0 + 0.2 * i for i in range(21)], spread=0.6),
    }
    snap_buy["H1"][-1]["low"] = 98.1
    snap_buy["H1"][-1]["high"] = 99.2
    snap_buy_res = scan_multitf_opportunities(
        universe=[{"symbol": "CADJPY", "spread_price": 0.01}],
        bars_by_symbol={"CADJPY": snap_buy},
        profile="all_4_multitf",
    )
    assert snap_buy_res["passed_count"] == 1
    assert snap_buy_res["candidates"][0]["setup"] == "H1_IBS_SNAPBACK"

    # Full cluster_dedup check with higher max_triage_cards
    dedup_res = scan_multitf_opportunities(
        universe=[
            {"symbol": "EURUSD", "canonical": "EURUSD", "cluster": "USD_EUR_CORE"},
            {"symbol": "EURUSD_2", "canonical": "EURUSD", "cluster": "USD_EUR_CORE"},
        ],
        bars_by_symbol=bars,
        profile="dual_tf_core",
        max_per_cluster=1,
    )
    assert dedup_res["passed_count"] == 1
    assert dedup_res["rejected"][0]["reason"] == "cluster_dedup:USD_EUR_CORE"

    # BTC/ETH/XAG fallback pip sizing check
    res_metal_empty = scan_multitf_opportunities(
        universe=[{"symbol": "XAGUSD"}, {"symbol": "XAUUSD"}],
        bars_by_symbol={"XAGUSD": _bull_flush_bars()},
        profile="dual_tf_core",
    )
    assert isinstance(res_metal_empty["candidates"], list)

    # Sub-tick H4 ATR collapses bracket after precision rounding -> fail-closed rejection (no KeyError)
    micro_h4 = _series_bars([60000.0] * 18 + [59999.997, 59999.994, 59999.990], spread=0.0030)
    micro_h1 = _series_bars([59999.999] * 17 + [59999.997, 59999.995, 59999.991, 59999.989], spread=0.0025)
    micro_h1[-1]["low"] = 59999.986
    micro_h1[-1]["high"] = 59999.9915
    micro_h1[-1]["close"] = 59999.990
    res_subtick = scan_multitf_opportunities(
        universe=[{"symbol": "BTCUSD", "spread_price": 1e-4}],
        bars_by_symbol={"BTCUSD": {"H4": micro_h4, "H1": micro_h1}},
        profile="dual_tf_core",
    )
    assert res_subtick["passed_count"] == 0
    assert res_subtick["rejected"] == [{"symbol": "BTCUSD", "reason": "degenerate_bracket_after_rounding"}]


@pytest.mark.asyncio
async def test_load_and_scan_from_store_and_decision_triage() -> None:
    store = MagicMock()
    bars = _bull_flush_bars()
    store.list_ohlcv_bars = AsyncMock(side_effect=lambda symbol, timeframe, **_kw: bars.get(timeframe, []))
    res = await load_and_scan_from_store(
        store,
        tx=object(),
        universe=["", "EURUSD"],
        profile="dual_tf_core",
    )
    assert res["scanned_count"] == 2
    assert res["passed_count"] == 1

    # Triage edge cases: empty, no client -> deterministic fallback
    empty_tr = await triage_scanner_candidates([])
    assert empty_tr["triage_mode"] == "empty"

    cands = [
        {"symbol": "EURUSD", "cluster": "USD_EUR_CORE", "setup": "H4_V6_FLUSH", "direction": "BUY", "edge_score": 88.0},
        {
            "symbol": "GBPUSD",
            "cluster": "USD_GBP_CORE",
            "setup": "H1_H4_SYNC_FLUSH",
            "direction": "SELL",
            "edge_score": 76.0,
        },
        {"symbol": "USDJPY", "cluster": "JPY_CROSSES", "setup": "H4_V6_FLUSH", "direction": "BUY", "edge_score": 70.0},
        {
            "symbol": "XAUUSD",
            "cluster": "PRECIOUS_METALS",
            "setup": "H4_V6_FLUSH",
            "direction": "BUY",
            "edge_score": 65.0,
        },
    ]
    det = await triage_scanner_candidates(cands, client=None, max_candidates=2)
    assert det["triage_mode"] == "deterministic_fallback"
    assert [c["symbol"] for c in det["promoted"]] == ["EURUSD", "GBPUSD"]

    # Fake Jev/OpenCode client (chunk <= 3): chunk 1 promotes 1, chunk 2 skips, so min_candidates=3 backfills!
    chunk_calls = {"n": 0}

    async def _jev_decide(**_kw: object) -> object:
        chunk_calls["n"] += 1
        if chunk_calls["n"] == 1:
            return SimpleNamespace(
                answers={
                    "c1_action": SimpleNamespace(value="PROMOTE_TIER2"),
                    "c1_priority": SimpleNamespace(value=4),
                    "c2_action": {"value": "SKIP_NOISE"},
                    "c2_priority": {"value": "not-a-float"},
                    "c3_action": "SKIP_NOISE",
                    "c3_priority": 40.0,
                }
            )
        return SimpleNamespace(answers={"c1_action": "SKIP_NOISE", "c1_priority": 1})

    fake_jev = SimpleNamespace(
        model="opencode/jev-1.13-free",
        provider_name="opencode",
        supports_native_decisions=True,
        decide=AsyncMock(side_effect=_jev_decide),
    )
    tri_jev = await triage_scanner_candidates(cands, client=fake_jev, min_candidates=3, max_candidates=4)
    assert tri_jev["triage_mode"] == "decision_model"
    assert len(tri_jev["promoted"]) == 3
    assert tri_jev["promoted"][0]["symbol"] == "EURUSD"
    assert tri_jev["promoted"][1]["triage_action"] == "MIN_FLOOR_BACKFILL"
    assert tri_jev["promoted"][2]["triage_action"] == "MIN_FLOOR_BACKFILL"

    # Gemini Decision single-chunk client (chunk <= 12) where min_candidates > len(cands) exhausts backfill loop
    gemini_ok = SimpleNamespace(
        model="gemini-decision-1",
        supports_native_decisions=True,
        decide=AsyncMock(return_value=SimpleNamespace(answers={"c1_action": "SKIP_NOISE", "c1_priority": 1})),
    )
    tri_exhaust = await triage_scanner_candidates(cands[:2], client=gemini_ok, min_candidates=5, max_candidates=6)
    assert len(tri_exhaust["promoted"]) == 2

    # Direct full promotion meeting min_candidates without needing backfill (covers branch 170->179)
    gemini_full = SimpleNamespace(
        model="gemini-decision-1",
        supports_native_decisions=True,
        decide=AsyncMock(
            return_value=SimpleNamespace(
                answers={
                    "c1_action": "PROMOTE_TIER2",
                    "c1_priority": 4,
                    "c2_action": "PROMOTE_TIER2",
                    "c2_priority": 3,
                }
            )
        ),
    )
    tri_direct = await triage_scanner_candidates(cands[:2], client=gemini_full, min_candidates=1, max_candidates=2)
    assert [c["symbol"] for c in tri_direct["promoted"]] == ["EURUSD", "GBPUSD"]

    # Gemini Decision timeout/error -> deterministic fallback
    err_client = SimpleNamespace(
        model="gemini-decision-1",
        supports_native_decisions=True,
        decide=AsyncMock(side_effect=RuntimeError("429 rate limit")),
    )
    tri_err = await triage_scanner_candidates(cands, client=err_client, max_candidates=2)
    assert tri_err["triage_mode"] == "deterministic_fallback"
    assert len(tri_err["errors"]) == 1

    # Empty response dict branch
    empty_resp_client = SimpleNamespace(
        model="gemini-decision-1",
        supports_native_decisions=True,
        decide=AsyncMock(return_value=SimpleNamespace(answers={})),
    )
    tri_empty_resp = await triage_scanner_candidates(cands, client=empty_resp_client, max_candidates=2)
    assert tri_empty_resp["triage_mode"] == "deterministic_fallback"
    assert "empty_decision_response" in tri_empty_resp["errors"]


@pytest.mark.asyncio
async def test_mt5_symbols_rpc_and_scheduler_orchestrator_toolkit_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from monika.application.analysis.stages.per_asset.runner_mixins.batch_orchestrator import BatchOrchestratorComponent
    from monika.application.analysis.tools.handlers.mt5_trader_toolkit import handle_scan_watchlist_setups
    from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
    from monika.infrastructure.brokers.mt5 import market_data as md_mod, primitives as prim_mod

    # 1. primitives._get_all_tradable_symbols + MT5MarketDataComponent.get_all_tradable_symbols
    fake_mt5 = SimpleNamespace(
        SYMBOL_TRADE_MODE_DISABLED=0,
        symbols_get=lambda: [
            SimpleNamespace(name="", trade_mode=4),
            SimpleNamespace(name="DISABLED", trade_mode=0),
            SimpleNamespace(
                name="EURUSD",
                path="Forex\\Majors",
                digits=5,
                point=0.00001,
                spread=8,
                trade_contract_size=100000.0,
                volume_min=0.01,
                volume_step=0.01,
                currency_base="EUR",
                currency_profit="USD",
                trade_mode=4,
                visible=True,
            ),
        ],
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
    rows = prim_mod._get_all_tradable_symbols()
    assert len(rows) == 1 and rows[0]["name"] == "EURUSD"
    monkeypatch.setitem(sys.modules, "MetaTrader5", SimpleNamespace(symbols_get=lambda: []))
    assert prim_mod._get_all_tradable_symbols() == []

    # MT5MarketDataComponent offline + online paths
    comp = md_mod.MT5MarketDataComponent.__new__(md_mod.MT5MarketDataComponent)
    monkeypatch.setattr(comp, "ensure_connected", AsyncMock(return_value=False))
    assert await comp.get_all_tradable_symbols() == []
    monkeypatch.setattr(comp, "ensure_connected", AsyncMock(return_value=True))
    monkeypatch.setattr(comp, "_run", AsyncMock(return_value=rows))
    assert await comp.get_all_tradable_symbols() == rows

    # 2. MarketDataScheduler._resolve_active_sync_symbols
    now_utc = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
    sched_off = MarketDataScheduler(settings={"trading": {"asset_universe": ["EURUSD"]}}, mt5_client=None)
    assert await sched_off._resolve_active_sync_symbols(now_utc) == ["EURUSD"]

    fake_mt5_cli = SimpleNamespace(
        get_all_tradable_symbols=AsyncMock(return_value=[{"name": "XAUUSD", "point": 0.01, "spread": 15}])
    )
    sched_on = MarketDataScheduler(
        settings={"trading": {"asset_universe": ["EURUSD"], "scanner": {"universe_mode": "mt5_liquid"}}},
        mt5_client=fake_mt5_cli,
    )
    res_syms = await sched_on._resolve_active_sync_symbols(now_utc)
    assert "EURUSD" in res_syms and "XAUUSD" in res_syms
    # Cache hit within 6h avoids repeat RPC
    assert await sched_on._resolve_active_sync_symbols(now_utc + timedelta(minutes=30)) == res_syms
    assert fake_mt5_cli.get_all_tradable_symbols.call_count == 1

    # 3. BatchOrchestratorComponent._resolve_scanner_targets
    orch = BatchOrchestratorComponent.__new__(BatchOrchestratorComponent)
    orch.settings = {"trading": {"scanner": {"enabled": False}}}
    orch.asset_universe = ["EURUSD", "XAUUSD"]
    assert await orch._resolve_scanner_targets(object()) == ["EURUSD", "XAUUSD"]

    orch.settings = {
        "trading": {"scanner": {"enabled": True, "universe_mode": "watchlist_only", "triage_enabled": False}}
    }
    xau_bull = {
        "H4": _series_bars([2700.0] * 18 + [2692.0, 2684.0, 2672.0], spread=12.0),
        "H1": _series_bars([2700.0] * 18 + [2694.0, 2686.0, 2678.0], spread=8.0),
        "D1": _series_bars([2650.0 + 2.0 * i for i in range(21)], spread=15.0),
    }
    xau_bull["H1"][-1]["low"] = 2674.0
    xau_bull["H1"][-1]["high"] = 2683.0
    xau_bull["H1"][-1]["close"] = 2680.0
    eur_bull = _bull_flush_bars()
    mock_store = SimpleNamespace(
        list_ohlcv_bars=AsyncMock(
            side_effect=lambda symbol, timeframe, **_kw: (
                xau_bull.get(timeframe, []) if "XAU" in str(symbol) else eur_bull.get(timeframe, [])
            )
        )
    )
    mock_runtime = SimpleNamespace(get_broker_client=lambda: fake_mt5_cli)
    mock_gateway = InfrastructureBrokerGatewayAdapter()

    def _fake_port(name: str, _proto=None):
        if name == "broker_gateway_port":
            return mock_gateway
        if name == "tool_market_runtime_port":
            return mock_runtime
        return mock_store

    monkeypatch.setattr("monika.application.bootstrap.resolve_port", _fake_port)
    monkeypatch.setattr("monika.application.analysis.tools.handlers.mt5_trader_toolkit.resolve_port", _fake_port)
    promoted = await orch._resolve_scanner_targets(object(), macro_regime="RISK_ON")
    assert promoted == ["EURUSD", "XAUUSD"]

    # 4. handle_scan_watchlist_setups V7 mt5_liquid mode with broker discovery
    scan_out = await handle_scan_watchlist_setups({"universe_mode": "mt5_liquid", "top_n": 3}, session=object())
    assert scan_out["status"] == "success"
    assert scan_out["universe_mode"] == "mt5_liquid"
