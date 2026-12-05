from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.chat._interactive_prompt_blocks import (
    AUTONOMOUS_MISSION_DIRECTIVE,
    build_interactive_chat_role_directive,
)
from monika.application.agent.chat.prompt_builder import PromptBuilderComponent
from monika.application.agent.chat_intent_fusion import fuse_intent_and_semantic_tools
from monika.application.agent.chat_tool_policy import ChatToolPolicy
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.stall_guard import (
    COMPUTATION_EXPERIMENT_TOOLS,
    READ_ONLY_TOOLS,
    StallGuard,
)
from monika.application.agent.harness.summary_compactor import (
    EXPERIMENT_RESEARCH_SECTIONS,
    TRADING_SUMMARY_SECTIONS,
    SummaryCompactor,
    extract_experiment_research_facts,
)
from monika.application.analysis.tools.domain.delegate_tool import (
    SANDBOXED_QUANT_SUBAGENT_TOOLS,
    DelegateTaskInput,
    handle_delegate_task,
)


def _make_tool_catalog() -> list[dict]:
    names = sorted(
        {
            *ChatToolPolicy.DOMAIN_BASELINES["trading"],
            *ChatToolPolicy.PACK_MISSIONS,
            *ChatToolPolicy.PACK_STRATEGY_LAB,
            *ChatToolPolicy.PACK_MT5_TOOLKIT,
            *ChatToolPolicy.PACK_TRADING_PROPOSAL,
            "get_trade_history",
            "get_risk_state",
            "get_economic_calendar",
            "trigger_market_scan",
            "get_technical_indicators",
            "get_smc_zones",
            "get_asset_analysis",
        }
    )
    return [
        {
            "name": name,
            "description": f"Tool {name.replace('_', ' ')}",
            "input_schema": {"type": "object", "properties": {}},
        }
        for name in names
    ]


class TestStallGuardHardening:
    def test_computation_tools_excluded_from_read_only(self) -> None:
        assert "execute_analysis_code" not in READ_ONLY_TOOLS
        assert "execute_analysis_code" in COMPUTATION_EXPERIMENT_TOOLS
        assert "run_strategy_backtest" in COMPUTATION_EXPERIMENT_TOOLS
        guard = StallGuard()
        for tool_name in COMPUTATION_EXPERIMENT_TOOLS:
            assert guard.is_read_only(tool_name) is False
        assert guard.is_read_only("get_market_quote") is True
        assert guard.is_read_only("propose_action") is False

    def test_computation_new_signature_resets_stall_and_identical_catches_loop(self) -> None:
        guard = StallGuard(warning_threshold=2, force_terminate_threshold=4)
        guard.record_call("get_market_quote", {"bid": 2800}, turn_idx=1, tool_args={"symbol": "XAUUSD"})
        guard.record_call("get_technical_indicators", {"rsi": 55}, turn_idx=2, tool_args={"symbol": "XAUUSD"})
        is_warn, is_term, _ = guard.check_stall()
        assert is_warn is True
        assert is_term is False

        # New experiment signature resets consecutive_read_count and warning state
        guard.record_call(
            "run_strategy_backtest",
            {"pf": 1.4},
            turn_idx=3,
            tool_args={"strategy": "ema_v1"},
        )
        assert guard.consecutive_read_count == 0
        assert guard.warning_issued is False
        assert guard.warning_turns_count == 0

        # Different experiment signature also counts as progress (with turn_idx=None)
        guard.record_call(
            "run_strategy_backtest",
            {"pf": 1.6},
            turn_idx=None,
            tool_args={"strategy": "ema_v2"},
        )
        assert guard.consecutive_read_count == 0

        # Repeating identical signature increments redundant_read_count and triggers warning/terminate
        for idx in range(4, 10):
            guard.record_call(
                "run_strategy_backtest",
                {"pf": 1.4},
                turn_idx=idx,
                tool_args={"strategy": "ema_v1"},
            )
        is_warn, is_term, msg = guard.check_stall()
        assert is_term is True
        assert "[STALL GUARD CRITICAL]" in (msg or "")

    def test_passive_read_only_branches_and_unserializable_result(self) -> None:
        guard = StallGuard(warning_threshold=2, force_terminate_threshold=10)
        # Same turn_idx does not double-increment consecutive_read_count
        guard.record_call("get_market_quote", {"bid": 1}, turn_idx=1, tool_args={"s": "EU"})
        guard.record_call("get_market_quote", {"bid": 2}, turn_idx=1, tool_args={"s": "GU"})
        assert guard.consecutive_read_count == 1

        # Trigger warning with turn_idx=None and advance warning_turns_count to 4
        guard.record_call("get_atr", {"atr": 0.1}, turn_idx=None, tool_args={"s": "EU"})
        assert guard.check_stall()[0] is True
        for i in range(4):
            guard.record_call("get_atr", {"atr": i}, turn_idx=None, tool_args={"s": f"P{i}"})
        assert guard.check_stall()[1] is True

        # Unserializable result object with broken __str__ hits suppressed except branch
        class _BadStr:
            def __str__(self) -> str:
                raise RuntimeError("boom")

        guard.reset()
        assert guard.check_stall() == (False, False, None)
        guard.record_call("get_market_quote", _BadStr(), turn_idx=1)
        assert guard.consecutive_read_count == 1
        # Redundant read-only call with turn_idx=None and warning_issued=False
        guard.record_call("get_market_quote", None, turn_idx=None, tool_args={"s": "EU"})
        guard.record_call("get_market_quote", None, turn_idx=None, tool_args={"s": "EU"})
        assert guard.redundant_read_count == 1
        # Non-read-only tool resets guard
        guard.record_call("propose_action", {"ok": True})
        assert guard.consecutive_read_count == 0


class TestSummaryCompactorExperimentExtraction:
    def test_experiment_sections_and_extraction(self) -> None:
        assert EXPERIMENT_RESEARCH_SECTIONS == (
            "mission_acceptance_criteria",
            "tried_hypotheses_and_params",
            "best_oos_frontier",
            "rejected_overfit_reasons",
            "next_search_directions",
        )
        assert "active_user_request_symbols" in TRADING_SUMMARY_SECTIONS

        text_sample = (
            "mission_id=m_123 target=PF>=1.6\n"
            "strategy_id=ema_mr_v3 hypothesis=EMA20+RSI14\n"
            "OOS PF=1.72 DSR=0.81 PBO=0.12 trades/wk=4.5\n"
            "rejected due to PBO>0.5 on variant v2\n"
            "next search direction: test London session filter\n"
        )
        extracted = extract_experiment_research_facts(text_sample)
        assert any("m_123" in x for x in extracted["mission_acceptance_criteria"])
        assert any("ema_mr_v3" in x for x in extracted["tried_hypotheses_and_params"])
        assert any("1.72" in x for x in extracted["best_oos_frontier"])
        assert any("rejected" in x.lower() for x in extracted["rejected_overfit_reasons"])
        assert any("London" in x for x in extracted["next_search_directions"])

    def test_extract_experiment_facts_from_messages_and_dedup(self) -> None:
        msgs = [
            {"role": "user", "content": ""},
            {"role": "assistant", "content": [{"type": "text", "text": "No signal here"}]},
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "function": {
                            "name": "run_strategy_backtest",
                            "arguments": json.dumps({"strategy_id": "s1", "symbol": "XAUUSD"}),
                        }
                    }
                ],
                "content": "strategy_id=s1 OOS PF=1.55\nstrategy_id=s1 OOS PF=1.55",
            },
            "   ",
        ]
        extracted = extract_experiment_research_facts(msgs)
        assert len(extracted["tried_hypotheses_and_params"]) == 2
        assert len(extracted["best_oos_frontier"]) == 1

    @pytest.mark.asyncio
    async def test_compactor_preserves_experiment_sections_in_fallback_and_llm(self) -> None:
        compactor = SummaryCompactor(domain_profile="trading")
        msgs = [
            {"role": "user", "content": "mission_id=m_99 target=PF>=1.5 XAUUSD verified quote"},
            {
                "role": "assistant",
                "content": (
                    "XAUUSD verified quote\n"
                    "strategy_id=strat_a hypothesis=breakout\n"
                    "OOS PF=1.65 trades/wk=3.2\n"
                    "rejected overfit on strat_b\n"
                    "next search direction: add ATR stop"
                ),
            },
        ]
        # Deterministic fallback
        fallback_summary = await compactor.summarize_middle(msgs)
        assert "<mission_acceptance_criteria>" in fallback_summary
        assert "<best_oos_frontier>" in fallback_summary
        assert "<rejected_overfit_reasons>" in fallback_summary

        # Deterministic facts includes experiment facts and respects 25-item cap
        facts = compactor.extract_deterministic_facts(msgs)
        assert any("mission_id=m_99" in f for f in facts)
        many_exp_msgs = [
            {
                "role": "assistant",
                "content": "\n".join([f"strategy_id=s_{i} hypothesis=h_{i} OOS PF=1.{i}" for i in range(15)]),
            }
        ]
        capped_facts = compactor.extract_deterministic_facts(many_exp_msgs)
        assert len(capped_facts) == 25

        # LLM path appends <experiment-research>
        mock_aux = MagicMock()
        mock_aux.generate = AsyncMock(return_value="Summary of prior turns with enough characters to pass.")
        compactor_llm = SummaryCompactor(aux_client=mock_aux, domain_profile="trading")
        llm_summary = await compactor_llm.summarize_middle(msgs)
        assert "<experiment-research>" in llm_summary

        # Replay prefix path
        mock_replay = MagicMock()
        mock_replay.generate_from_messages = AsyncMock(
            return_value=SimpleNamespace(content="Replay summary with sufficient length for validation.")
        )
        replay_summary = await compactor_llm.summarize_with_replay_prefix(msgs[:1], msgs[1:], client=mock_replay)
        assert "<experiment-research>" in replay_summary


class TestDelegateQuantSubagent:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("role_name", ["strategy_research", "quant_research"])
    async def test_quant_subagent_allows_sandboxed_tools_and_blocks_holdout_and_writes(
        self, role_name: str, tmp_path
    ) -> None:
        tool_defs = [
            {"type": "function", "function": {"name": name}}
            for name in (
                *SANDBOXED_QUANT_SUBAGENT_TOOLS,
                "audit_candidate_on_sealed_holdout",
                "place_order",
                "terminal",
                "computer_use",
                "write_file",
                "apply_file_patch",
                "execute_code",
                "execute_analysis_code",
                "get_market_quote",
            )
        ]

        captured_tools: list[str] = []

        class _FakeWorker:
            def __init__(self, spec) -> None:
                captured_tools.extend(str((t.get("function") or {}).get("name", t.get("name", ""))) for t in spec.tools)

            async def run(self):
                return SimpleNamespace(success=True, content="ok", error=None)

        with (
            patch(
                "monika.application.analysis.tools.domain.delegate_tool.unified_tool_registry.get_toolset",
                return_value=tool_defs,
            ),
            patch("monika.application.analysis.tools.domain.delegate_tool.SubagentWorker", _FakeWorker),
        ):
            params = DelegateTaskInput(
                action="spawn",
                role=role_name,
                task="Research XAUUSD strategy",
                isolated_worktree=False,
            )
            res = await handle_delegate_task(params, context={"interactive_chat": True, "workspace_cwd": str(tmp_path)})
            assert "ok" in res

        for allowed in SANDBOXED_QUANT_SUBAGENT_TOOLS:
            assert allowed in captured_tools
        for blocked in (
            "audit_candidate_on_sealed_holdout",
            "place_order",
            "terminal",
            "computer_use",
            "write_file",
            "apply_file_patch",
            "execute_code",
            "execute_analysis_code",
        ):
            assert blocked not in captured_tools


class TestChatToolPolicyAndRouting25Prompts:
    @pytest.mark.parametrize(
        ("query", "expected_tool"),
        [
            ("pantau XAUUSD minggu ini, kabari aku kalau harga menyentuh 2850", "create_price_alert"),
            ("kabari aku kalau RSI H4 EURUSD tembus di bawah 30", "create_indicator_alert"),
            ("harga XAUUSD sekarang berapa?", "get_market_quote"),
            ("jangan berhenti sampai ketemu strategi XAUUSD terbaik dengan PF >= 1.5", "start_autonomous_mission"),
            ("iterasi riset & backtest EURUSD H1 secara otonom", "start_autonomous_mission"),
            ("audit menyeluruh + DOCX/Excel untuk sistem trading kita", "start_autonomous_mission"),
            ("cek status misi riset otonom sekarang", "get_autonomous_mission_status"),
            ("pause misi yang sedang berjalan", "control_autonomous_mission"),
            ("buat strategi kustom mean reversion baru untuk GBPUSD", "create_or_update_custom_strategy"),
            ("jalankan backtest strategi kustom EMA crossover", "run_custom_strategy_backtest"),
            ("tampilkan daftar strategi kustom yang tersedia", "list_custom_strategies"),
            ("list strategy profiles yang aktif", "list_strategy_profiles"),
            ("list strategy indicators yang didukung", "list_strategy_indicators"),
            ("evaluasi portofolio strategi multi-pair", "evaluate_strategy_portfolio"),
            ("audit kandidat di sealed holdout", "audit_candidate_on_sealed_holdout"),
            ("jalankan walk-forward validation untuk strategi gold", "run_walk_forward_validation"),
            ("cek cakupan data historis backtest untuk XAUUSD", "inspect_historical_data_coverage"),
            ("rollback strategy profile ke versi sebelumnya", "rollback_strategy_profile"),
            ("pasang buy stop EURUSD di 1.0950", "place_pending_order"),
            ("batalkan pending order yang aktif", "cancel_pending_order"),
            ("karantina pair GBPJPY sementara", "quarantine_symbol"),
            ("audit eksekusi MT5 dan slippage bulan ini", "audit_mt5_execution_quality"),
            ("cek audit disiplin trading dan revenge trading saya", "run_behavioral_discipline_audit"),
            ("evaluasi kesiapan akun untuk prop firm FTMO", "evaluate_prop_firm_readiness"),
            ("scan watchlist setups terbaik hari ini", "scan_watchlist_setups"),
            ("aktifkan pre-news shield sebelum rilis NFP", "arm_pre_news_shield"),
        ],
    )
    def test_routing_within_16_and_8_caps(self, query: str, expected_tool: str) -> None:
        router = ChatToolRouter(_make_tool_catalog())

        tools_16 = fuse_intent_and_semantic_tools(
            router,
            query,
            intent_signals={"intent": "opportunity_analysis"},
            max_tools=16,
        )
        assert tools_16 is not None
        names_16 = [t["name"] for t in tools_16]
        assert len(names_16) <= 16
        assert expected_tool in names_16, f"{expected_tool} missing from <=16 for {query!r}: {names_16}"

        tools_8 = fuse_intent_and_semantic_tools(
            router,
            query,
            intent_signals={"intent": "opportunity_analysis"},
            max_tools=8,
        )
        assert tools_8 is not None
        names_8 = [t["name"] for t in tools_8]
        assert len(names_8) <= 8
        assert expected_tool in names_8, f"{expected_tool} missing from <=8 for {query!r}: {names_8}"

    def test_intent_fusion_with_signals_and_no_wave3_in_domain_baselines(self) -> None:
        router = ChatToolRouter(_make_tool_catalog())
        fused = fuse_intent_and_semantic_tools(
            router,
            "audit eksekusi MT5 dan slippage bulan ini",
            intent_signals={"intent": "mt5_toolkit", "cap_mt5_toolkit": "YES"},
            max_tools=8,
        )
        assert fused is not None
        assert "audit_mt5_execution_quality" in [t["name"] for t in fused]

        for wave3_tool in ("start_autonomous_mission", "audit_mt5_execution_quality", "evaluate_strategy_portfolio"):
            assert wave3_tool not in ChatToolPolicy.DOMAIN_BASELINES["trading"]


class TestPromptBuilderMissionDirectives:
    def test_static_prompt_blocks_include_autonomous_mission_directive(self) -> None:
        directive = build_interactive_chat_role_directive(
            platform_info={"os_name": "Windows", "shell_name": "PowerShell"},
        )
        assert "start_autonomous_mission" in directive
        assert AUTONOMOUS_MISSION_DIRECTIVE in directive

        builder = PromptBuilderComponent()
        lean = builder._build_lean_system_prompt()
        assert "start_autonomous_mission" in lean
