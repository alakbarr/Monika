"""Full-coverage unit tests for all application/benchmark/task_specs modules."""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from monika.application.benchmark import fixture_loader
from monika.application.benchmark.task_specs import (
    TASKS,
    BenchmarkCase,
    _sym,
    chat_cases,
    debate_cases,
    macro_cases,
    news_cases,
    reflex_cases,
    risk_cases,
    specialist_cases,
    stage2_cases,
)


@pytest.mark.asyncio
async def test_task_specs_base_and_all_cases_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. base.py
    bc_none = BenchmarkCase(context_key="EURUSD", category="macro", role_kwargs=None)
    assert bc_none.role_kwargs == {}
    assert _sym({"trading": {"asset_universe": ["GBPUSD"]}}) == "GBPUSD"
    assert _sym({"_benchmark_symbol": "XAUUSD"}) == "XAUUSD"

    class _FakeEx:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        async def execute(self, name: str, inp: dict[str, Any]) -> dict[str, Any]:
            if self.fail:
                raise RuntimeError("ex fail")
            if name == "get_risk_state":
                return {"daily_pnl_pct": -0.5, "trading_paused": False}
            if name == "get_open_positions":
                return {"count": 1}
            if name == "get_vix":
                return {"latest": {"close": 18.5}}
            return {}

    fake_analysis = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        decision="buy",
        rationale="H1 displacement.",
        confluence_score=12,
        priced_in_score=4,
        confluence_factors_json='["BOS"]',
        entry_zone='{"price": 1.08}',
        price_at_analysis=1.08,
        stop_loss=1.075,
        take_profit=1.09,
        invalidation="1.074",
        specialist_biases_json=json.dumps({"biases": {"technical": "BULLISH"}, "confidence": {"technical": "HIGH"}}),
    )

    # 2. chat_cases.py (DB hit, None fallback, error fallback, all 14 task entries)
    monkeypatch.setattr(chat_cases, "latest_user_message", lambda s: asyncio.sleep(0, result="Custom DB chat msg"))
    c_hit = await chat_cases._case_chat_telegram(object(), {"_use_fixtures": False}, None)
    assert c_hit.user_prompt == "Custom DB chat msg"
    assert (await chat_cases._case_chat_telegram(None, {"_use_fixtures": True}, None)).category == "chat"
    monkeypatch.setattr(chat_cases, "latest_user_message", lambda s: asyncio.sleep(0, result=None))
    assert "fundamental" in (await chat_cases._case_chat_telegram_medium(object(), {}, None)).user_prompt.lower()
    monkeypatch.setattr(
        chat_cases,
        "latest_user_message",
        lambda s: (_ for _ in ()).throw(RuntimeError("chat db err")),
    )
    assert (await chat_cases._case_chat_telegram_complex(object(), {}, None)).category == "chat"
    for chat_fn in (
        chat_cases._case_decision_telegram_intent,
        chat_cases._case_chat_interactive_fast,
        chat_cases._case_chat_interactive_balanced,
        chat_cases._case_chat_interactive_reasoning,
        chat_cases._case_chat_interactive_pro,
        chat_cases._case_voice_transcription,
        chat_cases._case_coding_agent,
        chat_cases._case_code_reviewer,
        chat_cases._case_repo_researcher,
        chat_cases._case_plan_architect,
        chat_cases._case_cua_desktop_operator,
    ):
        assert isinstance(await chat_fn(None, {"_use_fixtures": True}, None), BenchmarkCase)

    # 3. debate_cases.py
    monkeypatch.setattr(debate_cases, "pick_asset_analysis", lambda s, sym: asyncio.sleep(0, result=fake_analysis))
    monkeypatch.setattr(debate_cases, "build_fact_sheet", lambda s, aid: asyncio.sleep(0, result={"fs": 1}))
    ctx_db, fs_db = await debate_cases._get_debate_context(object(), {"_use_fixtures": False}, "EURUSD")
    assert ctx_db["decision"] == "BUY" and fs_db == {"fs": 1}

    monkeypatch.setattr(
        debate_cases,
        "pick_asset_analysis",
        lambda s, sym: (_ for _ in ()).throw(RuntimeError("no analysis")),
    )
    for sym in ("EURUSD", "XAUUSD", "USDJPY", "GBPUSD", "BTCUSD", "XTIUSD", "AUDUSD"):
        c_sym, f_sym = await debate_cases._get_debate_context(object(), {"_use_fixtures": False}, sym)
        assert c_sym["symbol"] == sym and f_sym["symbol"] == sym

    monkeypatch.setattr(debate_cases, "make_client", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setattr(debate_cases, "generate_bull_advocacy", lambda *a: asyncio.sleep(0, result={"bull": 1}))
    monkeypatch.setattr(debate_cases, "generate_bear_dissent", lambda *a: asyncio.sleep(0, result={"bear": 1}))
    assert (await debate_cases._case_debate_bull(object(), {"_use_fixtures": False}, None)).category == "debate"
    assert (await debate_cases._case_debate_bear(object(), {"_use_fixtures": False}, None)).custom_args[2] == {
        "bull": 1
    }
    assert (await debate_cases._case_debate_judge(object(), {"_use_fixtures": False}, None)).custom_args[3] == {
        "bear": 1
    }

    monkeypatch.setattr(
        debate_cases,
        "generate_bull_advocacy",
        lambda *a: (_ for _ in ()).throw(RuntimeError("bull fail")),
    )
    assert (await debate_cases._case_debate_bear(object(), {"_use_fixtures": False}, None)).category == "debate"
    assert (await debate_cases._case_debate_judge(object(), {"_use_fixtures": False}, None)).category == "debate"

    assert (await debate_cases._case_stage2_adjudicator(object(), {"_use_fixtures": True}, None)).category == "debate"
    assert (await debate_cases._case_stage2_adjudicator(object(), {"_use_fixtures": False}, None)).category == "debate"
    monkeypatch.setattr(debate_cases, "pick_asset_analysis", lambda s, sym: asyncio.sleep(0, result=fake_analysis))
    assert (await debate_cases._case_stage2_adjudicator(object(), {"_use_fixtures": False}, None)).category == "debate"
    assert (
        await debate_cases._case_decision_debate_evaluator(None, {"_use_fixtures": True}, None)
    ).category == "debate"
    assert (
        await debate_cases._case_decision_debate_evaluator(None, {"_use_fixtures": False}, None)
    ).category == "debate"
    assert (await debate_cases._case_adjudication_verifier(None, {"_use_fixtures": True}, None)).category == "debate"

    # 4. macro_cases.py
    assert isinstance(macro_cases._stage1_system_prompt({"trading": {"caveman_mode": True}}), str)
    assert (
        await macro_cases._case_stage1_fundamental(None, {"analysis": {"agentic": {"enabled": True}}}, None)
    ).context_key == "stage1"

    class _OkStage1Bundler:
        def __init__(self, s: Any, st: dict[str, Any]) -> None:
            pass

        async def prefetch_all_data(self) -> tuple[str, dict[str, Any], dict[str, Any]]:
            return "BUNDLED_MACRO_OK", {}, {}

    class _ErrStage1Bundler:
        def __init__(self, s: Any, st: dict[str, Any]) -> None:
            pass

        async def prefetch_all_data(self) -> tuple[str, dict[str, Any], dict[str, Any]]:
            raise RuntimeError("bundle fail")

    monkeypatch.setattr(macro_cases, "Stage1DataBundler", _OkStage1Bundler)
    monkeypatch.setattr(
        macro_cases,
        "latest_brief",
        lambda s: asyncio.sleep(0, result=SimpleNamespace(structured_json='{"currency_bias":{"USD":"bullish"}}')),
    )
    assert "BUNDLED_MACRO_OK" in (await macro_cases._case_stage1_fundamental(object(), {}, None)).user_prompt
    assert "BUNDLED_MACRO_OK" in (await macro_cases._case_stage1_escalation(object(), {}, None)).user_prompt
    assert "BUNDLED_MACRO_OK" in (await macro_cases._case_stage1_shadow_check(object(), {}, None)).user_prompt
    assert (await macro_cases._case_fundamental_verifier(object(), {}, None)).category == "macro"

    monkeypatch.setattr(macro_cases, "Stage1DataBundler", _ErrStage1Bundler)
    monkeypatch.setattr(macro_cases, "latest_brief", lambda s: (_ for _ in ()).throw(RuntimeError("no brief")))
    assert (await macro_cases._case_stage1_fundamental(object(), {}, None)).category == "macro"
    assert (await macro_cases._case_stage1_escalation(object(), {}, None)).category == "macro"
    assert (await macro_cases._case_stage1_escalation(None, {"_use_fixtures": True}, None)).category == "macro"
    assert (await macro_cases._case_stage1_escalation(None, {"_use_fixtures": False}, None)).category == "macro"
    assert (await macro_cases._case_stage1_shadow_check(object(), {}, None)).category == "macro"
    assert (await macro_cases._case_stage1_shadow_check(None, {"_use_fixtures": True}, None)).category == "macro"
    assert (await macro_cases._case_fundamental_verifier(object(), {}, None)).category == "macro"
    for macro_fn in (
        macro_cases._case_deep_research,
        macro_cases._case_strategy_discovery,
        macro_cases._case_report_synthesizer,
        macro_cases._case_context_compaction,
        macro_cases._case_summarizer,
        macro_cases._case_macro_analyst,
        macro_cases._case_stage1_delta_revision,
        macro_cases._case_macro_chronicle_curator,
        macro_cases._case_deep_research_synthesizer,
    ):
        assert isinstance(await macro_fn(None, {"_use_fixtures": True}, None), BenchmarkCase)

    # 5. news_cases.py
    mock_news = [SimpleNamespace(title=f"N{i}", summary="S", fetched_at="2026-10-01", impact="HIGH") for i in range(12)]
    monkeypatch.setattr(news_cases, "recent_news", lambda s, limit=25: asyncio.sleep(0, result=mock_news))
    assert len(await news_cases._get_news_items_list(object(), {}, limit=20)) == 12
    monkeypatch.setattr(news_cases, "recent_news", lambda s, limit=25: asyncio.sleep(0, result=mock_news[:2]))
    assert len(await news_cases._get_news_items_list(object(), {}, limit=15)) == 15
    monkeypatch.setattr(news_cases, "recent_news", lambda s, limit=25: (_ for _ in ()).throw(RuntimeError("no news")))
    assert len(await news_cases._get_news_items_list(object(), {}, limit=5)) == 5

    for news_fn in (
        news_cases._case_news_classification,
        news_cases._case_news_classification_escalation,
        news_cases._case_news_classification_verifier,
        news_cases._case_news_digest,
        news_cases._case_news_digest_macro_overview,
    ):
        assert isinstance(await news_fn(None, {"_use_fixtures": True}, None), BenchmarkCase)

    monkeypatch.setattr(
        news_cases, "latest_digest", lambda s: asyncio.sleep(0, result=SimpleNamespace(digest_text="DB digest content"))
    )
    assert "DB digest content" in (await news_cases._case_news_digest_verifier(object(), {}, None)).user_prompt
    monkeypatch.setattr(news_cases, "latest_digest", lambda s: (_ for _ in ()).throw(RuntimeError("no digest")))
    with monkeypatch.context() as mp:
        mp.setattr(news_cases, "get_synthetic_news_digest", lambda: "")
        assert "Hormuz" in (await news_cases._case_news_digest_verifier(object(), {}, None)).user_prompt

    class _OkPreproc:
        def __init__(self, settings: dict[str, Any]) -> None:
            pass

        async def compute_cot_signals(self, session: Any) -> dict[str, Any]:
            return {"EUR": {"bias": "BULLISH"}}

    class _ErrPreproc:
        def __init__(self, settings: dict[str, Any]) -> None:
            pass

        async def compute_cot_signals(self, session: Any) -> dict[str, Any]:
            raise RuntimeError("cot err")

    monkeypatch.setattr(news_cases, "MacroPreprocessor", _OkPreproc)
    assert (await news_cases._case_cot_precompute(object(), {}, None)).context_key == "cot"
    monkeypatch.setattr(news_cases, "MacroPreprocessor", _ErrPreproc)
    with monkeypatch.context() as mp:
        mp.setattr(news_cases, "get_golden_sentiment_matrix", lambda: {"assets": {"EUR": {}}})
        assert (await news_cases._case_cot_precompute(object(), {}, None)).context_key == "cot"
        mp.setattr(news_cases, "get_golden_sentiment_matrix", lambda: {})
        assert (await news_cases._case_cot_precompute(object(), {}, None)).context_key == "cot"

    # 6. reflex_cases.py
    fake_ref = SimpleNamespace(
        id=9,
        was_profitable=True,
        outcome_pnl_usd=150.0,
        rationale_summary="BOS pull",
        decision="BUY",
        confidence=0.8,
        exit_reason="TP_HIT",
        holding_hours=4.0,
    )
    monkeypatch.setattr(reflex_cases, "resolved_reflection", lambda s: asyncio.sleep(0, result=fake_ref))
    monkeypatch.setattr(
        reflex_cases.TradeReflector,
        "_fetch_enrichment_context",
        lambda self, s, r: asyncio.sleep(0, result={"vix": 15.0}),
    )
    assert (await reflex_cases._case_trade_reflection(object(), {}, None)).context_key == "9"
    monkeypatch.setattr(reflex_cases, "resolved_reflection", lambda s: (_ for _ in ()).throw(RuntimeError("ref err")))
    assert (await reflex_cases._case_trade_reflection(object(), {}, None)).context_key == "golden_reflection_01"
    for ref_fn in (
        reflex_cases._case_harness_hallucination_detect,
        reflex_cases._case_harness_context_efficiency,
        reflex_cases._case_harness_self_correction,
        reflex_cases._case_decision_news_realtime,
        reflex_cases._case_decision_trigger_validator,
        reflex_cases._case_decision_position_guard,
        reflex_cases._case_decision_exit_prescreen,
    ):
        assert isinstance(await ref_fn(None, {"_use_fixtures": True}, None), BenchmarkCase)

    # 7. risk_cases.py
    monkeypatch.setattr(risk_cases, "pick_asset_analysis", lambda s, sym: asyncio.sleep(0, result=fake_analysis))
    rc_ok, _ = await risk_cases._build_strict_risk_context(object(), {}, _FakeEx(), "EURUSD")
    assert rc_ok["actual_risk_state"]["open_positions"] == 1
    no_sl_analysis = SimpleNamespace(**{**fake_analysis.__dict__, "stop_loss": None})
    monkeypatch.setattr(risk_cases, "pick_asset_analysis", lambda s, sym: asyncio.sleep(0, result=no_sl_analysis))
    rc_notsl, _ = await risk_cases._build_strict_risk_context(object(), {}, None, "EURUSD")
    assert rc_notsl["rr_ratio"] is None
    monkeypatch.setattr(risk_cases, "pick_asset_analysis", lambda s, sym: (_ for _ in ()).throw(RuntimeError("no ana")))
    rc_fb, _ = await risk_cases._build_strict_risk_context(object(), {}, _FakeEx(), "EURUSD")
    assert rc_fb["symbol"] == "EURUSD"

    for risk_fn in (
        risk_cases._case_risk_gate_conservative,
        risk_cases._case_risk_gate_aggressive,
        risk_cases._case_risk_gate_neutral,
        risk_cases._case_portfolio_manager_per_trade,
        risk_cases._case_risk_gate_task,
    ):
        assert isinstance(await risk_fn(None, {"_use_fixtures": True}, None), BenchmarkCase)

    # portfolio_synthesis DB & fallback branches
    class _SynPort:
        def __init__(self, count: int) -> None:
            self.count = count

        async def get_recent_analyses(self, limit: int = 10) -> list[dict[str, Any]]:
            return [{"symbol": f"S{i}", "decision": "buy", "confidence": 0.8} for i in range(self.count)]

    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda s: _SynPort(3))
    monkeypatch.setattr(
        risk_cases,
        "latest_brief",
        lambda s: asyncio.sleep(0, result=SimpleNamespace(risk_sentiment="risk_on", confidence=0.85)),
    )
    assert (await risk_cases._case_portfolio_synthesis(object(), {}, _FakeEx())).context_key == "portfolio"
    monkeypatch.setattr(risk_cases, "latest_brief", lambda s: (_ for _ in ()).throw(RuntimeError("no brief")))
    assert (await risk_cases._case_portfolio_synthesis(object(), {}, _FakeEx(fail=True))).context_key == "portfolio"

    monkeypatch.setattr(
        "monika.domain.ports.analysis_repository.get_analysis_data_port",
        lambda s: (_ for _ in ()).throw(RuntimeError("port err")),
    )
    with monkeypatch.context() as mp:
        mp.setattr(risk_cases, "get_golden_concurrent_orders", lambda: {"simultaneous_order_proposals": []})
        assert (
            await risk_cases._case_portfolio_synthesis(object(), {"_use_fixtures": True}, None)
        ).context_key == "portfolio"
    assert (
        await risk_cases._case_portfolio_synthesis(object(), {"_use_fixtures": True}, None)
    ).context_key == "portfolio"

    assert (await risk_cases._case_adversarial_check(None, {"_use_fixtures": True}, None)).category == "risk"
    assert (await risk_cases._case_adversarial_check(object(), {"_use_fixtures": False}, None)).category == "risk"
    monkeypatch.setattr(risk_cases, "pick_asset_analysis", lambda s, sym: asyncio.sleep(0, result=fake_analysis))
    assert (await risk_cases._case_adversarial_check(object(), {"_use_fixtures": False}, None)).category == "risk"

    # 8. specialist_cases.py
    class _OkSpecBundler:
        def __init__(self, s: Any, st: dict[str, Any]) -> None:
            pass

        async def fetch_bundle(self, sym: str, cot_code: str | None = None) -> Any:
            if sym == "EMPTY":
                return ("txt", {})
            return ("txt", {"technical": {"rsi": 55}})

    class _ErrSpecBundler:
        def __init__(self, s: Any, st: dict[str, Any]) -> None:
            pass

        async def fetch_bundle(self, sym: str, cot_code: str | None = None) -> Any:
            raise RuntimeError("spec fail")

    monkeypatch.setattr(specialist_cases, "Stage2DataBundler", _OkSpecBundler)
    monkeypatch.setattr(specialist_cases, "get_base_quote_tags", lambda s: "EUR" if s == "EMPTY" else "EUR,USD")
    assert (await specialist_cases._build_specialist_case(object(), {}, "EURUSD", "technical")).category == "specialist"
    assert (await specialist_cases._build_specialist_case(object(), {}, "EMPTY", "macro")).category == "specialist"
    monkeypatch.setattr(specialist_cases, "Stage2DataBundler", _ErrSpecBundler)
    assert (await specialist_cases._case_specialist_technical(object(), {}, None)).category == "specialist"
    assert (await specialist_cases._case_specialist_sentiment(object(), {}, None)).category == "specialist"
    assert (await specialist_cases._case_specialist_macro(object(), {}, None)).category == "specialist"
    assert (await specialist_cases._case_sentiment_analyst(None, {}, None)).category == "specialist"
    assert (await specialist_cases._case_pattern_context_verifier(None, {}, None)).category == "specialist"

    # 9. stage2_cases.py
    assert isinstance(stage2_cases._stage2_system_prompt({"trading": {"caveman_mode": True}}, "XAUUSD", "C1", 9), str)
    assert isinstance(stage2_cases._stage2_system_prompt({}, "BTCUSD", "", 8), str)

    monkeypatch.setattr(
        stage2_cases, "compute_unified_confluence_threshold", lambda s, sym, st: asyncio.sleep(0, result=(11, {}))
    )
    assert (
        await stage2_cases._build_stage2_case(object(), {"analysis": {"agentic": {"enabled": True}}}, "EURUSD", "s2")
    ).category == "trade_decision"

    class _BriefPort:
        def __init__(self) -> None:
            self.created: list[dict[str, Any]] = []

        async def get_latest_fundamental_brief(self) -> Any:
            return None

        async def create_fundamental_brief(self, data: dict[str, Any]) -> None:
            self.created.append(data)

    b_port = _BriefPort()

    class _OkS2Bundler:
        def __init__(self, s: Any, st: dict[str, Any]) -> None:
            pass

        async def fetch_bundle(self, sym: str, cot_code: str | None = None) -> tuple[str, dict[str, Any]]:
            return ("VALID_LONG_" * 80, {})

    class _BadS2Bundler:
        def __init__(self, s: Any, st: dict[str, Any]) -> None:
            pass

        async def fetch_bundle(self, sym: str, cot_code: str | None = None) -> tuple[str, dict[str, Any]]:
            return ("CORE DATA INVALID", {})

    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda s: b_port)
    monkeypatch.setattr(stage2_cases, "Stage2DataBundler", _OkS2Bundler)
    res_s2_ok = await stage2_cases._build_stage2_case(object(), {}, "EURUSD", "p")
    assert "VALID_LONG_" in res_s2_ok.user_prompt and len(b_port.created) == 1

    monkeypatch.setattr(
        stage2_cases,
        "compute_unified_confluence_threshold",
        lambda s, sym, st: (_ for _ in ()).throw(RuntimeError("thresh fail")),
    )
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda s: None)
    monkeypatch.setattr(stage2_cases, "Stage2DataBundler", _BadS2Bundler)
    assert (await stage2_cases._case_stage2_primary(object(), {}, None)).category == "trade_decision"
    monkeypatch.setattr(stage2_cases, "Stage2DataBundler", _ErrSpecBundler)
    assert (await stage2_cases._case_stage2_secondary(object(), {}, None)).category == "trade_decision"
    assert (
        await stage2_cases._case_stage2_session_trigger(None, {"_use_fixtures": True}, None)
    ).category == "trade_decision"

    # Existing non-None brief branch in stage2_cases (94->110)
    class _ExistingBriefPort(_BriefPort):
        async def get_latest_fundamental_brief(self) -> Any:
            return {"id": 99}

    monkeypatch.setattr(
        "monika.domain.ports.analysis_repository.get_analysis_data_port", lambda s: _ExistingBriefPort()
    )
    monkeypatch.setattr(stage2_cases, "Stage2DataBundler", _OkS2Bundler)
    assert (await stage2_cases._build_stage2_case(object(), {}, "EURUSD", "p")).category == "trade_decision"

    # prescreen branches
    assert (
        await stage2_cases._case_stage2_prescreen(None, {"_use_fixtures": True, "_benchmark_symbol": "EURUSD"}, None)
    ).category == "trade_decision"
    assert (
        await stage2_cases._case_stage2_prescreen(
            None, {"_use_fixtures": True, "_benchmark_symbol": "UNKNOWN_PAIR"}, None
        )
    ).category == "trade_decision"
    assert (
        await stage2_cases._case_stage2_prescreen(None, {"_use_fixtures": False}, _FakeEx())
    ).category == "trade_decision"
    assert (
        await stage2_cases._case_stage2_prescreen(None, {"_use_fixtures": False}, _FakeEx(fail=True))
    ).category == "trade_decision"

    # Remaining session=None / _use_fixtures=True / empty-port edge branches across task_specs
    assert (await debate_cases._get_debate_context(None, {"_use_fixtures": False}, "EURUSD"))[0]["symbol"] == "EURUSD"
    assert (await debate_cases._case_debate_bear(None, {"_use_fixtures": True}, None)).category == "debate"
    assert (await debate_cases._case_debate_judge(None, {"_use_fixtures": True}, None)).category == "debate"
    assert (await debate_cases._case_stage2_adjudicator(None, {"_use_fixtures": False}, None)).category == "debate"
    assert (await macro_cases._case_stage1_fundamental(None, {"_use_fixtures": True}, None)).category == "macro"
    assert (await macro_cases._case_stage1_shadow_check(None, {"_use_fixtures": False}, None)).category == "macro"
    assert (await macro_cases._case_fundamental_verifier(None, {"_use_fixtures": False}, None)).category == "macro"
    assert (await news_cases._case_news_digest_verifier(None, {"_use_fixtures": True}, None)).category == "news"
    monkeypatch.setattr(news_cases, "latest_digest", lambda s: asyncio.sleep(0, result=SimpleNamespace(digest_text="")))
    assert (await news_cases._case_news_digest_verifier(object(), {"_use_fixtures": False}, None)).category == "news"
    assert (await news_cases._case_cot_precompute(None, {"_use_fixtures": True}, None)).category == "news"
    assert (await reflex_cases._case_trade_reflection(None, {"_use_fixtures": True}, None)).category == "reflection"
    monkeypatch.setattr(reflex_cases, "resolved_reflection", lambda s: asyncio.sleep(0, result=None))
    assert (
        await reflex_cases._case_trade_reflection(object(), {"_use_fixtures": False}, None)
    ).category == "reflection"

    class _ErrRecentPort:
        async def get_recent_analyses(self, limit: int = 10) -> list[dict[str, Any]]:
            raise RuntimeError("recent err")

    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda s: _ErrRecentPort())
    assert (
        await risk_cases._case_portfolio_synthesis(object(), {"_use_fixtures": False}, None)
    ).context_key == "portfolio"
    assert (await risk_cases._case_adversarial_check(None, {"_use_fixtures": False}, None)).category == "risk"
    assert (
        await specialist_cases._case_specialist_technical(None, {"_use_fixtures": True}, None)
    ).category == "specialist"
    assert len(TASKS) >= 50
