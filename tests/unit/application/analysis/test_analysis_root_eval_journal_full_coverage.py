"""Honest full-coverage tests for analysis root modules, evaluation, and journal."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

import pandas as pd
import pytest

import monika.application.analysis as analysis_pkg
from monika.application.analysis import event_broadcaster
from monika.application.analysis.evaluation import DecisionQualityEvaluator, EvaluationOutcome
from monika.application.analysis.journal import BrokerTrade, JournalParser, ShadowRuleExtractor
from monika.application.analysis.pipeline_plugin import AnalysisPipelinePlugin
from monika.application.analysis.scenario_tree import ScenarioTreeEngine
from monika.application.analysis.subagent.spawner_models import SubagentSpec
from monika.application.analysis.subagent_blackboard import SubagentBlackboard
from monika.application.analysis.subagent_spawner import DynamicSubagentPool


class _MinimalPipelinePlugin(AnalysisPipelinePlugin):
    async def execute_analysis_cycle(self, session: Any, asset_universe: list[str], forced: bool = False, **kwargs):
        return await AnalysisPipelinePlugin.execute_analysis_cycle(
            self, session, asset_universe, forced=forced, **kwargs
        )

    def get_pipeline_telemetry(self) -> dict[str, Any]:
        return AnalysisPipelinePlugin.get_pipeline_telemetry(self)


def test_analysis_package_and_pipeline_plugin_without_metadata() -> None:
    assert "Monika" in (analysis_pkg.__doc__ or "")
    plugin = _MinimalPipelinePlugin()
    assert not hasattr(plugin, "metadata")
    assert plugin.get_pipeline_telemetry() == {}
    res = asyncio.run(plugin.execute_analysis_cycle(None, ["EURUSD"]))
    assert res is None


@pytest.mark.asyncio
async def test_event_broadcaster_full_paths() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    done = asyncio.Event()

    def sync_ok(evt: str, pl: dict[str, Any]) -> None:
        seen.append((evt, pl))

    async def async_ok(evt: str, pl: dict[str, Any]) -> None:
        seen.append((evt, pl))
        done.set()

    async def async_boom(evt: str, pl: dict[str, Any]) -> None:
        raise RuntimeError("async listener failure")

    def sync_returns_awaitable_ok(evt: str, pl: dict[str, Any]):
        async def _inner() -> None:
            seen.append((f"inner:{evt}", pl))
            done.set()

        return _inner()

    event_broadcaster.register_event_listener(sync_ok)
    event_broadcaster.register_event_listener(sync_ok)
    event_broadcaster.register_event_listener(async_boom)
    event_broadcaster.register_event_listener(sync_returns_awaitable_ok)
    try:
        event_broadcaster.emit_analysis_event("custom_evt", {"timestamp": "2026-01-01T00:00:00Z", "k": 1})
        await asyncio.wait_for(done.wait(), timeout=1.0)
        assert any(evt == "custom_evt" for evt, _ in seen)
        assert any(evt == "inner:custom_evt" for evt, _ in seen)

        event_broadcaster.unregister_event_listener(sync_returns_awaitable_ok)
        event_broadcaster.unregister_event_listener(async_boom)
        event_broadcaster.unregister_event_listener(async_boom)

        # Invalid payload triggers outer exception handler cleanly
        emit_dyn: Any = event_broadcaster.emit_analysis_event
        emit_async_dyn: Any = event_broadcaster.emit_analysis_event_async
        emit_dyn("bad_evt", 12345)

        # Async emission paths
        await event_broadcaster.emit_analysis_event_async("no_listeners", {"timestamp": "fixed"})
        done.clear()
        event_broadcaster.register_event_listener(async_ok)
        event_broadcaster.register_event_listener(async_boom)
        await event_broadcaster.emit_analysis_event_async("async_evt", {"v": 2})
        assert any(evt == "async_evt" and "timestamp" in pl for evt, pl in seen)
        await emit_async_dyn("bad_async", 12345)
    finally:
        for fn in (sync_ok, async_ok, async_boom, sync_returns_awaitable_ok):
            event_broadcaster.unregister_event_listener(fn)

    # Clear-all path (empty listener list)
    event_broadcaster.emit_analysis_event("empty_evt", {"x": 1})
    await event_broadcaster.emit_analysis_event_async("empty_evt_async", {"timestamp": "t0"})


def test_event_broadcaster_sync_awaitable_without_running_loop() -> None:
    called: list[str] = []

    def returns_coro(evt: str, pl: dict[str, Any]):
        called.append("coro")

        async def _c() -> None:
            return None

        return _c()

    class _CustomAwaitable:
        def __await__(self):
            yield None

    def returns_custom_awaitable(evt: str, pl: dict[str, Any]):
        called.append("awaitable")
        return _CustomAwaitable()

    event_broadcaster.register_event_listener(returns_coro)
    event_broadcaster.register_event_listener(returns_custom_awaitable)
    try:
        event_broadcaster.emit_analysis_event("sync_coro_evt", {})
    finally:
        event_broadcaster.unregister_event_listener(returns_coro)
        event_broadcaster.unregister_event_listener(returns_custom_awaitable)
    assert called == ["coro", "awaitable"]


def test_scenario_tree_remaining_branches() -> None:
    engine = ScenarioTreeEngine(settings={"scenario_tree": {"ev_threshold": 0.40, "min_dominant_prob": 0.38}})

    # Neutral trend & macro, spread_drift > 1.0, RSI bands, TimesFM skews
    probs_mid = engine.compute_empirical_probabilities(
        d1_trend="SIDEWAYS",
        macro_bias="NEUTRAL",
        confluence_score=7,
        spread_drift=2.0,
        rsi=50.0,
        timesfm_skew=0.0,
    )
    assert abs(sum(probs_mid.values()) - 1.0) <= 0.02

    probs_bull = engine.compute_empirical_probabilities(
        d1_trend="BULLISH",
        macro_bias="BULLISH",
        confluence_score=14,
        spread_drift=1.0,
        rsi=65.0,
        timesfm_skew=0.40,
    )
    assert probs_bull["bull"] > probs_bull["bear"]

    probs_bear = engine.compute_empirical_probabilities(
        d1_trend="BEARISH",
        macro_bias="BEARISH",
        confluence_score=14,
        spread_drift=1.0,
        rsi=35.0,
        timesfm_skew=-0.40,
    )
    assert probs_bear["bear"] > probs_bear["bull"]

    # Force p_ch clamping branch via neutral/high rsi 58 without skew (covers rsi else branch too)
    probs_rsi58 = engine.compute_empirical_probabilities(
        d1_trend="BULL",
        macro_bias="HAWKISH",
        confluence_score=14,
        rsi=58.0,
        timesfm_skew=0.5,
    )
    assert abs(sum(probs_rsi58.values()) - 1.0) <= 0.02

    # Rounding correction branches for both p_b >= p_be and p_b < p_be
    probs_round_bull = engine.compute_empirical_probabilities(
        d1_trend="BULL",
        macro_bias="BULL",
        confluence_score=0,
        spread_drift=1.0,
        rsi=50.0,
        timesfm_skew=None,
    )
    assert abs(sum(probs_round_bull.values()) - 1.0) <= 0.02

    probs_round_bear = engine.compute_empirical_probabilities(
        d1_trend="BEAR",
        macro_bias="BEAR",
        confluence_score=0,
        spread_drift=1.0,
        rsi=50.0,
        timesfm_skew=None,
    )
    assert abs(sum(probs_round_bear.values()) - 1.0) <= 0.02

    # Build trees covering atr_14 <= 0 fallback (both price > 0 and price <= 0), WAIT branch, and serialize without convergence
    t_wait = engine.create_deterministic_tree(
        symbol="EURUSD",
        current_price=1.1000,
        d1_trend="NEUTRAL",
        atr_14=0.0,
        macro_bias="NEUTRAL",
        confluence_score=7,
    )
    assert t_wait.final_decision == "WAIT"
    t_wait.convergence = None
    assert "convergence" not in t_wait.serialize_jsonl()

    t_zero = engine.create_deterministic_tree(symbol="XAUUSD", current_price=0.0, atr_14=-1.0)
    assert t_zero.branches["bull"].invalidation_level < 0.0


def test_subagent_blackboard_full_coverage() -> None:
    bb = SubagentBlackboard("EUR/USD")
    assert bb.symbol == "EURUSD"
    bb.set_slot("unknown_slot", {"x": 1})
    assert bb.get_slot("unknown_slot", default="fallback") == "fallback"

    # Empty distilled context
    assert bb.export_distilled_context(max_tokens=500) == ""

    # Populate every remaining slot including bull without argument vs with argument
    bb.set_slot("market_invariants", {"price": 1.10, "atr": None})
    bb.set_slot("technical_poi", {"directional_bias": "BUY", "confidence": 0.8, "nearest_entry_zone": {"lo": 1.09}})
    bb.set_slot("sentiment_positioning", {"directional_bias": "BULLISH", "cot_net_position": {"net": 100}})
    bb.set_slot("macro_drivers", {"directional_bias": "HAWKISH", "dxy_alignment": "SUPPORTIVE"})
    bb.set_slot("bull_thesis", {"thesis": "Breakout confirmed"})
    bb.set_slot("bear_dissent", {})
    bb.set_slot("adjudication_consensus", {"decision": "BUY", "confidence": 0.78})
    ctx = bb.export_distilled_context(max_tokens=2000)
    assert "TECH_POI:" in ctx
    assert "SENTIMENT:" in ctx
    assert "MACRO:" in ctx
    assert "BULL_THESIS:" in ctx
    assert "BEAR_DISSENT:" not in ctx
    assert "ADJUDICATION:" in ctx

    bb.set_slot("bull_thesis", {})
    bb.set_slot("bear_dissent", {"core_argument": "Bear counterargument holds below resistance"})
    ctx_bear = bb.export_distilled_context(max_tokens=2000)
    assert "BULL_THESIS:" not in ctx_bear
    assert "BEAR_DISSENT:" in ctx_bear


@pytest.mark.asyncio
async def test_subagent_spawner_pool_remaining_branches() -> None:
    pool = DynamicSubagentPool(max_concurrency=2, max_spawn_depth=2, max_cost_usd=0.01)
    assert await pool.run_parallel([]) == []

    # Cost ceiling triggered immediately when _total_cost_usd >= max_cost_usd
    pool._total_cost_usd = 0.02
    spec_cost = SubagentSpec(worker_id="w_cost", role="technical", system_prompt="sys", query="task")
    res_cost = await pool.spawn_worker(spec_cost)
    assert res_cost.success is False
    assert "cost ceiling" in (res_cost.error or "").lower()

    # Reset cost, test progress_callback returning coroutine + sync + raising exception
    pool._total_cost_usd = 0.0

    class _FakeLLMClient:
        async def generate_with_tools(self, **kwargs):
            return {"content": "Final answer", "tool_calls": [], "cost_usd": 0.001}

        async def generate(self, **kwargs):
            return {"content": "Final answer", "cost_usd": 0.001}

    events: list[str] = []

    async def async_cb(msg: str) -> None:
        events.append(msg)

    def failing_cb(msg: str) -> None:
        raise RuntimeError("cb error")

    spec_ok = SubagentSpec(
        worker_id="w_ok",
        role="general_research",
        system_prompt="sys",
        query="say ok",
        can_spawn=True,
    )
    res_async = await pool.spawn_worker(spec_ok, client=_FakeLLMClient(), progress_callback=async_cb)
    assert res_async.role == "general_research"
    assert len(events) == 2

    res_no_cb = await pool.spawn_worker(spec_ok, client=_FakeLLMClient())
    assert res_no_cb.role == "general_research"

    res_fail_cb = await pool.spawn_worker(spec_ok, client=_FakeLLMClient(), progress_callback=failing_cb)
    assert res_fail_cb.role == "general_research"

    # Non-dict / empty tool filtering + general domain_profile
    bad_tools: list[Any] = [
        "not_a_dict",
        {"type": "function", "function": {}},
        {"type": "function", "function": {"name": "search_web", "description": "web"}},
    ]
    specs_gen = pool.decompose_research_query(
        query="Compare macro policy",
        base_system_prompt="base",
        available_tools=bad_tools,
        domain_profile="general",
    )
    assert isinstance(specs_gen, list) and len(specs_gen) >= 1


def test_decision_quality_remaining_branches() -> None:
    ev = DecisionQualityEvaluator(horizon_bars=5, atr_regret_multiple=1.5)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    # Empty forward bars unscored + aggregate with no scored outcomes
    empty_df = pd.DataFrame(columns=["open", "high", "low", "close"])
    out_empty = ev.evaluate_decision("EURUSD", "buy", now, 0.7, empty_df, atr=0.005)
    assert out_empty.actual_outcome is None
    assert ev.calculate_aggregate_metrics([]).total_decisions == 0
    assert ev.calculate_aggregate_metrics([out_empty]).total_decisions == 1

    # Default brackets (stop_loss=None / take_profit=None) for both BUY (timeout loss) and SELL (SL hit + TP hit + timeout win)
    bars_timeout_down = pd.DataFrame(
        [
            {"open": 1.1000, "high": 1.1020, "low": 1.0980, "close": 1.0970},
            {"open": 1.0970, "high": 1.0990, "low": 1.0950, "close": 1.0960},
        ]
    )
    out_buy_to = ev.evaluate_decision("EURUSD", "buy", now, 0.6, bars_timeout_down, entry_price=1.1000, atr=0.0100)
    assert out_buy_to.timeout is True and out_buy_to.loss is True

    out_sell_to = ev.evaluate_decision("EURUSD", "sell", now, 0.7, bars_timeout_down, entry_price=1.1000, atr=0.0100)
    assert out_sell_to.timeout is True and out_sell_to.win is True

    bars_sell_sl = pd.DataFrame([{"open": 1.1000, "high": 1.1200, "low": 1.0990, "close": 1.1150}])
    out_sell_sl = ev.evaluate_decision(
        "EURUSD", "sell", now, 0.8, bars_sell_sl, entry_price=1.1000, stop_loss=1.1100, take_profit=1.0800, atr=0.0050
    )
    assert out_sell_sl.loss is True and out_sell_sl.r_multiple == -1.0

    agg = ev.calculate_aggregate_metrics([out_buy_to, out_sell_to, out_sell_sl])
    assert agg.total_decisions == 3 and agg.timeout_count == 2


def test_journal_parser_and_shadow_extractor_full_coverage() -> None:
    # Encodings including utf-16, latin-1, gbk fallback
    utf16_bytes = "Symbol,Action,Lots,Open Time,Profit\nEURUSD,Buy,0.1,2026-01-05 10:00:00,25.0\n".encode("utf-16")
    assert len(JournalParser.parse_statement(utf16_bytes)) == 1
    bad_odd_bytes = b"\xff\x80\x81"
    decoded = JournalParser.read_text_with_fallback(bad_odd_bytes)
    assert isinstance(decoded, str)

    assert JournalParser._parse_datetime("") is None
    assert JournalParser._parse_datetime("not-a-date") is None
    assert JournalParser._parse_datetime("2026.01.05 12:30:00") is not None

    # CSV: empty, sniff fallback, blank-cell row, preamble lines before header, skip balance & invalid action & bad open_time, short row
    assert JournalParser.parse_csv("") == []
    assert JournalParser.parse_csv('"unclosed,preamble\n"') == []
    csv_tricky = "\n".join(
        [
            "Account, Report Preamble Without Header Columns",
            ",,,",
            "Ticket,Symbol,Type,Volume,Open Time,Open Price,Close Price,Close Time,S/L,T/P,Commission,Swap,Profit,Comment",
            "1,BALANCE,deposit,0,2026-01-01 00:00:00,0,0,2026-01-01 00:00:00,0,0,0,0,1000,dep",
            "2,EURUSD,pending_limit,0.1,2026-01-02 09:00:00,1.10,1.11,2026-01-02 10:00:00,1.09,1.12,0,0,10,skip",
            "3,EURUSD,long,0.2,bad-date,1.10,1.11,2026-01-02 10:00:00,1.09,1.12,0,0,10,skip_dt",
            "4,EUR/USD,buy,0.2,2026-01-05 08:00:00,1.1000,1.1050,2026-01-05 09:00:00,1.0950,1.1100,-1.5,-0.2,50.0",
            "5,GBP/USD,sell,0.1,2026-01-05 10:00:00,1.2500,1.2450,,1.2550,1.2400,-1.0,0.0,30.0,good_sell",
        ]
    )
    csv_trades = JournalParser.parse_csv(csv_tricky)
    assert len(csv_trades) == 2
    assert csv_trades[0].symbol == "EURUSD" and csv_trades[0].holding_seconds == 3600.0
    assert csv_trades[1].holding_seconds == 0.0

    # HTML statement parsing via parse_statement
    html_doc = """
    <html><body><table>
      <tr><td>Short</td><td>Row</td></tr>
      <tr><td>abc</td><td>2026.01.05 10:00:00</td><td>buy</td><td>0.1</td><td>EURUSD</td><td>1.1</td><td>1.0</td><td>1.2</td><td>2026.01.05 11:00:00</td><td>1.2</td><td>0</td><td>0</td><td>10</td></tr>
      <tr><td>101</td><td>2026.01.05 10:00:00</td><td>credit</td><td>0.1</td><td>EURUSD</td><td>1.1</td><td>1.0</td><td>1.2</td><td>2026.01.05 11:00:00</td><td>1.2</td><td>0</td><td>0</td><td>10</td></tr>
      <tr><td>102</td><td>bad_time</td><td>buy</td><td>0.1</td><td>EURUSD</td><td>1.1</td><td>1.0</td><td>1.2</td><td>2026.01.05 11:00:00</td><td>1.2</td><td>0</td><td>0</td><td>10</td></tr>
      <tr><td>103</td><td>2026.01.05 10:00:00</td><td>sell</td><td>0.2</td><td>XAUUSD</td><td>2000</td><td>2010</td><td>1980</td><td>bad_close</td><td>1990</td><td>-2.0</td><td>0</td><td>-0.5</td><td>40.0</td></tr>
      <tr><td>104</td><td>2026.01.05 10:00:00</td><td>buy</td><td>0.2</td><td>EURUSD</td><td>1.10</td><td>1.09</td><td>1.12</td><td>2026.01.05 11:00:00</td><td>1.11</td><td>0</td><td>0</td><td>0</td><td>50.0</td></tr>
    </table></body></html>
    """
    html_trades = JournalParser.parse_statement(html_doc)
    assert (
        len(html_trades) == 2
        and html_trades[0].ticket == "103"
        and html_trades[0].holding_seconds == 0.0
        and html_trades[1].holding_seconds == 3600.0
    )

    # JSON statement parsing: scalar JSON, non-dict entries, skip balance/unknown, missing close_time, invalid json
    assert JournalParser.parse_json("123") == []
    assert JournalParser.parse_json("{broken") == []
    json_payload = json.dumps(
        {
            "trades": [
                "not_a_dict",
                {"ticket": "1", "symbol": "USD", "action": "deposit", "open_time": "2026-01-05T08:00:00Z"},
                {"ticket": "2", "symbol": "EURUSD", "action": "hold", "open_time": "2026-01-05T08:00:00Z"},
                {"ticket": "3", "symbol": "EURUSD", "action": "long", "open_time": "bad"},
                {"ticket": "4", "symbol": "EURUSD", "side": "short", "open_time": "2026-01-05T08:00:00Z", "pnl": 15.0},
            ]
        }
    )
    json_trades = JournalParser.parse_statement(json_payload)
    assert len(json_trades) == 1 and json_trades[0].action == "sell"
    assert (
        len(
            JournalParser.parse_statement(
                json.dumps(
                    [
                        {
                            "ticket": "5",
                            "symbol": "EURUSD",
                            "action": "buy",
                            "open_time": "2026-01-05T08:00:00Z",
                            "close_time": "2026-01-05T09:00:00Z",
                            "pnl": 20.0,
                        }
                    ]
                )
            )
        )
        == 1
    )

    # Invalid JSON & empty HTML falling through to CSV in parse_statement
    assert JournalParser.parse_statement("{bad json}") == []
    assert JournalParser.parse_statement("<table></table>") == []

    # ShadowRuleExtractor: empty list, cluster below min_cluster_trades, winning cluster with losses
    assert ShadowRuleExtractor.extract_rules([]) == []
    t_base = datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc)
    trades: list[BrokerTrade] = []
    for i in range(6):
        trades.append(
            BrokerTrade(
                ticket=f"w{i}",
                symbol="EURUSD",
                action="buy",
                lots=0.1,
                open_time=t_base,
                close_time=t_base,
                open_price=1.1,
                close_price=1.11,
                pnl=50.0,
                holding_seconds=300.0 + i * 60.0,
            )
        )
    trades.append(
        BrokerTrade(
            ticket="l1",
            symbol="EURUSD",
            action="buy",
            lots=0.1,
            open_time=t_base,
            close_time=t_base,
            open_price=1.1,
            close_price=1.09,
            pnl=-20.0,
            holding_seconds=120.0,
        )
    )
    trades.append(
        BrokerTrade(
            ticket="small1",
            symbol="GBPUSD",
            action="sell",
            lots=0.1,
            open_time=t_base,
            close_time=t_base,
            open_price=1.2,
            close_price=1.19,
            pnl=10.0,
            holding_seconds=60.0,
        )
    )
    rules = ShadowRuleExtractor.extract_rules(trades, min_cluster_trades=5)
    assert len(rules) == 1 and rules[0].symbol == "EURUSD" and rules[0].sample_trades == 6
