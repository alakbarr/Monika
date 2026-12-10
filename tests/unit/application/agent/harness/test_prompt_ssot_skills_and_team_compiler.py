# ==============================================================================
# Package: tests.agent
# File: test_p3_prompt_ssot_skills_and_team_compiler.py
# ==============================================================================

"""Phase P3 verification tests covering SSoT prompts, domain skill isolation, playbook priors, and TeamCompiler."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prompt.prompt_compiler import (
    PromptCompiler,
    compile_four_block_prompt,
    quarantine_volatile_context,
    resolve_prompt_ssot_params,
)
from monika.application.analysis.tools.domain.skill_tools import SkillViewInput, handle_skill_view
from monika.application.graph.team_compiler import (
    DeskRole,
    TeamCompiler,
    _ScopedDeskToolExecutor,
)
from monika.application.skills.unified_runtime import get_skills_runtime
from monika.core.config.risk_defaults import (
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE,
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT,
    DEFAULT_MIN_RR_RATIO,
    DEFAULT_MIN_VERIFIABLE_CONFLUENCE,
)
from monika.domain.market.playbook_screener import PlaybookRegistry, PlaybookScreener
from monika.infrastructure.llm.prompt_tiers import PromptCapacityTier
from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository


def _make_h1_breakout_bars(base_price: float = 2640.0, count: int = 30) -> List[Dict[str, Any]]:
    bars: List[Dict[str, Any]] = []
    for i in range(count):
        p = base_price + (i * 0.2)
        bars.append(
            {
                "time": f"2026-10-15T{i % 24:02d}:00:00Z",
                "open": p,
                "high": p + 2.0,
                "low": p - 2.0,
                "close": p + 0.5,
                "tick_volume": 1000.0,
            }
        )
    bars[-1]["open"] = base_price + 5.0
    bars[-1]["high"] = base_price + 18.0
    bars[-1]["low"] = base_price + 4.5
    bars[-1]["close"] = base_price + 16.5
    bars[-1]["tick_volume"] = 2500.0
    return bars


def test_p3_ssot_prompt_parameters_and_settings_override() -> None:
    """Verify PromptCompiler resolves defaults from risk_defaults.py and applies settings overrides."""
    defaults = resolve_prompt_ssot_params()
    assert defaults.max_daily_drawdown_percent == pytest.approx(DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT)
    assert defaults.max_weekly_drawdown_percent == pytest.approx(DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT)
    assert defaults.min_rr_ratio == pytest.approx(DEFAULT_MIN_RR_RATIO)
    assert defaults.auto_execute_min_confluence == DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE
    assert defaults.min_verifiable_confluence == DEFAULT_MIN_VERIFIABLE_CONFLUENCE
    assert defaults.auto_execute_min_confidence == pytest.approx(DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE)
    assert defaults.impulse_atr_threshold == pytest.approx(1.25)
    assert defaults.discount_zone_max_pos == pytest.approx(0.38)
    assert defaults.deep_discount_max_pos == pytest.approx(0.35)
    assert defaults.premium_zone_min_pos == pytest.approx(0.62)
    assert defaults.deep_premium_min_pos == pytest.approx(0.65)

    custom = PromptCompiler(
        {"trading": {"risk": {"min_rr_ratio": 2.25, "max_daily_drawdown_percent": 3.5}}}
    ).resolve_params("EURUSD")
    assert custom.symbol == "EURUSD"
    assert custom.min_rr_ratio == pytest.approx(2.25)
    assert custom.max_daily_drawdown_percent == pytest.approx(3.5)


def test_p3_four_block_prompt_kv_cache_invariance_and_capacity_tiers() -> None:
    """Verify timestamps/heat/PnL stay quarantined in Block 3 so Block 1+2 hashes stay byte-identical across turns."""
    t1_ctx = (
        "HEAT: 1.2%\n"
        "UNREALIZED_PNL: +$145.00\n"
        "UPDATED_AT: 2026-11-14T10:00:00Z\n"
        "EURUSD shows bullish H4 displacement above London Open."
    )
    t2_ctx = (
        "HEAT: 2.9%\n"
        "UNREALIZED_PNL: -$210.00\n"
        "UPDATED_AT: 2026-11-14T10:07:00Z\n"
        "EURUSD shows bullish H4 displacement above London Open."
    )
    t1_mem = "SESSION THEME: London reversal.\nTIMESTAMP: 10:00:00Z"
    t2_mem = "SESSION THEME: London reversal.\nTIMESTAMP: 10:07:00Z"

    c1 = compile_four_block_prompt(
        task_role="debate_bull",
        domain_profile="trading",
        role_directive="Evaluate long setup.",
        task_prompt="Assess EURUSD.",
        dynamic_context=t1_ctx,
        core_memory=t1_mem,
        extra_volatile=("CURRENT_TIME: 10:00:00Z",),
        symbol="EURUSD",
        model_name="claude-sonnet-4-5",
        provider_name="anthropic",
        include_workspace_instructions=False,
    )
    c2 = compile_four_block_prompt(
        task_role="debate_bull",
        domain_profile="trading",
        role_directive="Evaluate long setup.",
        task_prompt="Assess EURUSD.",
        dynamic_context=t2_ctx,
        core_memory=t2_mem,
        extra_volatile=("CURRENT_TIME: 10:07:00Z",),
        symbol="EURUSD",
        model_name="claude-sonnet-4-5",
        provider_name="anthropic",
        include_workspace_instructions=False,
    )

    assert c1.capacity_tier == PromptCapacityTier.FULL
    assert c1.block1_frozen_prefix == c2.block1_frozen_prefix
    assert c1.system_prompt == c2.system_prompt
    assert c1.cache_prefix_sha256 == c2.cache_prefix_sha256
    assert c1.compiled_system_sha256 == c2.compiled_system_sha256
    assert c1.user_message != c2.user_message
    assert "HEAT:" not in c1.system_prompt
    assert "10:00:00Z" in c1.block3_volatile_user
    assert "10:07:00Z" in c2.block3_volatile_user
    assert "epistemic_verification_and_stopping_rubric" in c1.block4_scaffold

    compact_prompt = compile_four_block_prompt(
        task_role="coding_agent",
        domain_profile="coding",
        task_prompt="Fix failing parser test.",
        model_name="meta-llama/llama-3.2-3b-instruct:free",
        provider_name="openrouter",
        include_workspace_instructions=False,
    )
    assert compact_prompt.capacity_tier == PromptCapacityTier.COMPACT
    assert "smc-ict-playbook" not in compact_prompt.system_prompt.lower()
    assert "intent-resolution" not in compact_prompt.system_prompt.lower()


def test_p3_quarantine_volatile_context_splits_stable_and_volatile() -> None:
    """Volatile lines move strictly to volatile block while durable lines stay in stable memory."""
    stable, volatile = quarantine_volatile_context(
        dynamic_context="VOLATILE_SNAPSHOT: 1.0850\nHEAT: 3.1%",
        core_memory="DURABLE_RULE: Keep SL >= 1.0x ATR\nREGIME_NOW=risk_off\nBIAS: Bullish HTF",
        extra_volatile=("FLOATING_PNL=-42.5",),
    )
    assert "DURABLE_RULE" in stable
    assert "BIAS: Bullish HTF" in stable
    assert "HEAT:" not in stable
    assert "REGIME_NOW" not in stable
    assert "VOLATILE_SNAPSHOT" not in stable
    assert "HEAT: 3.1%" in volatile
    assert "REGIME_NOW=risk_off" in volatile
    assert "FLOATING_PNL=-42.5" in volatile


def test_p3_skills_domain_filtering_and_intent_resolution_split() -> None:
    """Coding/research domains exclude trading skills; intent-resolution SKILL.md stays slim and linked."""
    runtime = get_skills_runtime()
    coding_skills = runtime.list_skills(domain_profile="coding")
    coding_names = {s["name"] for s in coding_skills}
    coding_cats = {str(s["category"]).upper() for s in coding_skills}
    assert "TRADING" not in coding_cats
    assert "ONBOARDING_EDUCATION" not in coding_cats
    assert "CRYSTALLIZED" not in coding_cats
    assert "smc-ict-playbook" not in coding_names
    assert "intent-resolution" not in coding_names
    assert {"software-development", "systematic-debugging", "codebase-inspection"} <= coding_names

    coding_catalog = runtime.get_skill_catalog(domain_profile="coding")
    assert "smc-ict-playbook" not in coding_catalog
    coding_index = runtime.get_compact_prompt_index(domain_profile="coding", max_skills=12)
    assert "smc-ict-playbook" not in coding_index

    matched_coding = runtime.match_skills_for_prompt("trade eurusd smc order block", domain_profile="coding")
    assert all(str(m["name"]) != "smc-ict-playbook" for m in matched_coding)

    root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    ir_skill = root / "skills" / "trading" / "intent-resolution" / "SKILL.md"
    ir_ref = root / "skills" / "trading" / "intent-resolution" / "references" / "intent_matrix.md"
    assert ir_skill.exists()
    assert ir_ref.exists()
    assert ir_skill.stat().st_size <= 3072
    assert "references/intent_matrix.md" in ir_skill.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_p3_skill_view_handler_records_usage_through_unified_runtime() -> None:
    """Verify handle_skill_view routes via UnifiedSkillsRuntime and increments session usage."""
    out = await handle_skill_view(
        SkillViewInput(skill_name="intent-resolution", file_path=None, session_id="p3-test-session")
    )
    assert "references/intent_matrix.md" in out
    stats = get_skills_runtime().get_usage_stats()
    assert stats.get("intent-resolution", 0) >= 1


def test_p3_playbook_legacy_unvalidated_disclosure_and_ascii() -> None:
    """Catalog playbooks must fail-closed missing Sharpe to 0.0 and emit pure ASCII legacy warning."""
    repo = PlaybookCatalogRepository()
    pb_text = (
        "---\n"
        "name: test_legacy_pb\n"
        "symbol: EURUSD\n"
        "direction: BUY\n"
        "archetype: london_expansion\n"
        "sharpe_ratio: null\n"
        "win_rate_pct: 58.0\n"
        "profit_factor: 1.45\n"
        "total_trades: 35\n"
        "sl_atr_mult: 1.2\n"
        "tp_atr_mult: 2.0\n"
        "---\n"
        "Test playbook body.\n"
    )
    spec = repo.parse_playbook_text(pb_text, "EURUSD")
    assert spec is not None
    assert spec.sharpe_ratio == pytest.approx(0.0)
    assert spec.legacy_unvalidated is True

    bars = _make_h1_breakout_bars(base_price=2640.0)
    report = PlaybookScreener.screen(
        symbol="XAUUSD",
        bars=bars,
        now_utc=datetime(2026, 10, 15, 8, 0, tzinfo=timezone.utc),
        macro_regime="risk_on_bullish",
    )
    assert len(PlaybookRegistry.load_playbooks_for_symbol("XAUUSD")) >= 25
    assert report.legacy_unvalidated_count >= 1
    card = report.format_for_prompt()
    assert "[LEGACY UNVALIDATED STATISTICAL PRIOR]" in card
    card.encode("ascii", errors="strict")


@pytest.mark.asyncio
async def test_p3_unified_loop_ignores_unconfigured_sync_magicmock_methods() -> None:
    """Bare MagicMock stubs configuring only generate_content must execute cleanly without awaiting sync MagicMock."""
    mock_client = MagicMock()
    mock_client.generate_content = AsyncMock(
        return_value=json.dumps(
            {
                "stance": "bullish",
                "conviction": 0.82,
                "key_factors": ["H4 demand zone", "DXY softening"],
                "risk_veto": False,
                "rationale": "Bullish alignment at 1.0850 with 1.50 R:R.",
            }
        )
    )
    loop = UnifiedAgentLoop(llm_client=mock_client, domain_profile="trading", task_role="debate_bull")
    res = await loop.run_loop(
        session=None,
        system_prompt="You are a quantitative analyst.",
        messages=[{"role": "user", "content": "Evaluate EURUSD"}],
        tools=[],
        max_turns=2,
        stage_name="desk_test",
        response_schema={"type": "object"},
        temperature=0.2,
        max_tokens=1024,
    )
    assert res.success is True
    assert '"stance": "bullish"' in res.final_text
    mock_client.generate_content.assert_awaited_once()
    mock_client.run_tool_agent.assert_not_called()
    mock_client._save_token_usage.assert_not_called()


@pytest.mark.asyncio
async def test_p3_team_compiler_scoped_tool_executor_and_all_four_presets() -> None:
    """Verify scoped read-only tool guardrails and consensus protocols across all 4 YAML desk presets."""
    scoped = _ScopedDeskToolExecutor(
        role_id="funding_basis_analyst",
        allowed_tools=frozenset({"get_funding_rate"}),
        symbol="BTCUSD",
    )
    denied_undeclared = await scoped.execute("get_economic_calendar", {})
    assert isinstance(denied_undeclared, dict)
    assert denied_undeclared["error_code"] == "DESK_TOOL_SCOPE_DENIED"

    denied_mutation = await scoped.execute("place_order", {"symbol": "BTCUSD"})
    assert isinstance(denied_mutation, dict)
    assert denied_mutation["error_code"] == "DESK_TOOL_SCOPE_DENIED"

    denied_write = await scoped.execute("write_file", {"path": "x.py", "content": "bad"})
    assert isinstance(denied_write, dict)
    assert denied_write["error_code"] == "DESK_TOOL_SCOPE_DENIED"

    async def _role_client(role: str, _settings: Any = None) -> MagicMock:
        return MagicMock()

    # 1. unanimous_macro_confirmation (gold_commodity_desk, threshold=0.70): fails on 3v1 dissent
    gold_responses = {
        "TIPS Real Yield": {
            "stance": "bullish",
            "conviction": 0.85,
            "key_factors": ["Real yields < 1%"],
            "risk_veto": False,
            "rationale": "Bullish real rates.",
        },
        "Physical Bullion": {
            "stance": "bullish",
            "conviction": 0.80,
            "key_factors": ["Vault inflows"],
            "risk_veto": False,
            "rationale": "Bullish physical.",
        },
        "Geopolitical Risk": {
            "stance": "bullish",
            "conviction": 0.80,
            "key_factors": ["Safe haven"],
            "risk_veto": False,
            "rationale": "Bullish geo.",
        },
        "Commodity Desk Lead": {
            "stance": "bearish",
            "conviction": 0.75,
            "key_factors": ["Resistance"],
            "risk_veto": False,
            "rationale": "Lead dissents.",
        },
    }

    async def _gold_gen_content(system_prompt: str = "", user_message: str = "", **_kw: Any) -> str:
        for marker, payload in gold_responses.items():
            if marker in system_prompt or marker in user_message:
                return json.dumps(payload)
        return json.dumps(gold_responses["TIPS Real Yield"])

    gold_client = MagicMock()
    gold_client.generate_content = AsyncMock(side_effect=_gold_gen_content)
    with patch("monika.application.graph.team_compiler.get_client_for_task", return_value=gold_client):
        gold_res = await TeamCompiler.execute_desk_swarm("gold_commodity_desk", "XAUUSD", {"vix": 18.0}, {})
    assert gold_res["consensus_protocol"] == "unanimous_macro_confirmation"
    assert gold_res["bull_count"] == 3
    assert gold_res["bear_count"] == 1
    assert gold_res["consensus_passed"] is False
    assert gold_res["consensus_decision"] == "neutral"

    # 2. majority_with_risk_veto (crypto_trading_desk, threshold=0.65): passes on 3v1 without hard veto
    crypto_idx = {"i": 0}
    crypto_payloads = [
        {
            "stance": "bullish",
            "conviction": 0.80,
            "key_factors": ["Positive basis"],
            "risk_veto": False,
            "rationale": "Bull 1.",
        },
        {
            "stance": "bullish",
            "conviction": 0.78,
            "key_factors": ["Bid depth"],
            "risk_veto": False,
            "rationale": "Bull 2.",
        },
        {
            "stance": "bullish",
            "conviction": 0.74,
            "key_factors": ["Outflows"],
            "risk_veto": False,
            "rationale": "Bull 3.",
        },
        {
            "stance": "neutral",
            "conviction": 0.60,
            "key_factors": ["Slightly wide spread"],
            "risk_veto": True,
            "veto_reason": "Elevated taker fee only",
            "rationale": "Caution.",
        },
    ]

    async def _crypto_gen_content(**_kw: Any) -> str:
        idx = crypto_idx["i"] % len(crypto_payloads)
        crypto_idx["i"] += 1
        return json.dumps(crypto_payloads[idx])

    crypto_client = MagicMock()
    crypto_client.generate_content = AsyncMock(side_effect=_crypto_gen_content)
    with patch("monika.application.graph.team_compiler.get_client_for_task", return_value=crypto_client):
        crypto_res = await TeamCompiler.execute_desk_swarm("crypto_trading_desk", "BTCUSD", {"vix": 20.0}, {})
    assert crypto_res["consensus_protocol"] == "majority_with_risk_veto"
    assert crypto_res["bull_count"] == 3
    assert crypto_res["caution_flag"] is False
    assert crypto_res["risk_veto"] is True
    assert crypto_res["consensus_passed"] is False
    assert crypto_res["consensus_decision"] == "neutral"

    # 3. judicial_arbitration (investment_committee, threshold=0.65): follows Chair when >= 0.65 and no veto
    ic_payloads = {
        "Senior Bull Advocate": {
            "stance": "bullish",
            "conviction": 0.82,
            "key_factors": ["OB bounce"],
            "risk_veto": False,
            "rationale": "Long.",
        },
        "Senior Bear Advocate": {
            "stance": "bearish",
            "conviction": 0.70,
            "key_factors": ["DXY strength"],
            "risk_veto": False,
            "rationale": "Short.",
        },
        "Collegiate Risk Board": {
            "stance": "neutral",
            "conviction": 0.72,
            "key_factors": ["Heat 1.5% ok"],
            "risk_veto": False,
            "rationale": "Clean.",
        },
        "Chief Investment Judge": {
            "stance": "bullish",
            "conviction": 0.76,
            "key_factors": ["1.50 R:R verified"],
            "risk_veto": False,
            "rationale": "Chair bullish.",
        },
    }

    async def _ic_gen_content(system_prompt: str = "", user_message: str = "", **_kw: Any) -> str:
        for marker, payload in ic_payloads.items():
            if marker in system_prompt or marker in user_message:
                return json.dumps(payload)
        return json.dumps(ic_payloads["Chief Investment Judge"])

    ic_client = MagicMock()
    ic_client.generate_content = AsyncMock(side_effect=_ic_gen_content)
    with patch("monika.application.graph.team_compiler.get_client_for_task", return_value=ic_client):
        ic_res = await TeamCompiler.execute_desk_swarm("investment_committee", "EURUSD", {"vix": 15.0}, {})
    assert ic_res["consensus_protocol"] == "judicial_arbitration"
    assert ic_res["consensus_passed"] is True
    assert ic_res["consensus_decision"] == "bullish"

    # 4. pm_lead_synthesis (macro_rates_fx_desk, threshold=0.60): fails if PM contradicted by strict majority (3 opposing)
    macro_payloads = {
        "Sovereign Yield Curve": {
            "stance": "bearish",
            "conviction": 0.80,
            "key_factors": ["2s10s inversion"],
            "risk_veto": False,
            "rationale": "Bearish.",
        },
        "Central Bank Policy": {
            "stance": "bearish",
            "conviction": 0.75,
            "key_factors": ["Hawkish Fed"],
            "risk_veto": False,
            "rationale": "Bearish.",
        },
        "FX Carry & Momentum": {
            "stance": "bearish",
            "conviction": 0.70,
            "key_factors": ["DXY breakout"],
            "risk_veto": False,
            "rationale": "Bearish.",
        },
        "Macro Portfolio Manager": {
            "stance": "bullish",
            "conviction": 0.75,
            "key_factors": ["Bounce attempt"],
            "risk_veto": False,
            "rationale": "Opposed PM.",
        },
    }

    async def _macro_gen_content(system_prompt: str = "", user_message: str = "", **_kw: Any) -> str:
        for marker, payload in macro_payloads.items():
            if marker in system_prompt or marker in user_message:
                return json.dumps(payload)
        return json.dumps(macro_payloads["Macro Portfolio Manager"])

    macro_client = MagicMock()
    macro_client.generate_content = AsyncMock(side_effect=_macro_gen_content)
    with patch("monika.application.graph.team_compiler.get_client_for_task", return_value=macro_client):
        macro_res = await TeamCompiler.execute_desk_swarm("macro_rates_fx_desk", "EURUSD", {"vix": 16.0}, {})
    assert macro_res["consensus_protocol"] == "pm_lead_synthesis"
    assert macro_res["bear_count"] == 3
    assert macro_res["consensus_passed"] is False
    assert macro_res["consensus_decision"] == "neutral"
    assert callable(_role_client)


@pytest.mark.asyncio
async def test_p3_team_compiler_multi_turn_tool_calling_and_fail_closed_client_none() -> None:
    """Verify DeskRole can execute scoped read tools inside UnifiedAgentLoop and fail closed when client is None."""
    role = DeskRole(
        role_id="funding_basis_analyst",
        name="Perpetual Funding & Basis Analyst",
        system_prompt="Analyze BTC perpetual funding rates.",
        required_tools=["get_funding_rate"],
    )

    with patch("monika.application.graph.team_compiler.get_client_for_task", return_value=None):
        closed = await TeamCompiler.execute_role_analysis(role, "BTCUSD", {}, {})
    assert closed["conviction"] == pytest.approx(0.0)
    assert closed["risk_veto"] is True
    assert closed["stance"] == "neutral"

    calls_seen: List[str] = []

    class _ToolCapableDeskClient:
        model_name = "claude-sonnet-4-5"
        provider_name = "anthropic"

        def __init__(self) -> None:
            self._step = 0

        async def generate_with_tools(self, *, messages: Any, tools: Any, system_prompt: Any, **_kw: Any) -> dict:
            self._step += 1
            if self._step == 1:
                tool_names = [t["function"]["name"] for t in tools]
                assert "get_funding_rate" in tool_names
                assert "place_order" not in tool_names
                return {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_fund_1",
                            "name": "get_funding_rate",
                            "input": {"symbol": "BTCUSD"},
                        }
                    ],
                    "stop_reason": "tool_calls",
                    "usage": {"input_tokens": 50, "output_tokens": 20},
                }
            return {
                "content": json.dumps(
                    {
                        "stance": "bullish",
                        "conviction": 0.84,
                        "key_factors": ["Funding 0.008%", "Positive basis"],
                        "risk_veto": False,
                        "rationale": "Funding neutral at 0.008% supporting bullish continuation.",
                    }
                ),
                "stop_reason": "stop",
                "usage": {"input_tokens": 80, "output_tokens": 45},
            }

    async def _fake_dispatch(name: str, args: Dict[str, Any], **_kw: Any) -> str:
        calls_seen.append(name)
        return json.dumps({"symbol": args.get("symbol", "BTCUSD"), "funding_rate": 0.00008})

    with (
        patch("monika.application.graph.team_compiler.get_client_for_task", return_value=_ToolCapableDeskClient()),
        patch("monika.application.graph.team_compiler.unified_tool_registry.dispatch", side_effect=_fake_dispatch),
    ):
        res = await TeamCompiler.execute_role_analysis(role, "BTCUSD", {"vix": 19.0}, {})

    assert calls_seen == ["get_funding_rate"]
    assert res["stance"] == "bullish"
    assert res["conviction"] == pytest.approx(0.84)
    assert res["risk_veto"] is False
