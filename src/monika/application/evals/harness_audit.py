# ==============================================================================
# File: application/evals/harness_audit.py
# ==============================================================================

"""
Hermetic Agent-Harness Audit Suite.

Measures safety, verification, routing, prompt, and delegation invariants without
LLM calls, network access, a database, or broker connectivity. Each check returns
``passed=True`` only when the desired invariant holds; failures are the actionable
output of the audit and become regression gates once Wave 1 fixes land.

The suite is intentionally behavior-first: it invokes the real ledger, deliverable
gate, router, prompt builder, delegation worker, safety guard, and tool catalog
instead of asserting on source strings wherever a behavior probe is possible.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List

AUDIT_VERSION = 1


@dataclass(frozen=True)
class AuditResult:
    """Outcome of one harness invariant probe."""

    check_id: str
    title: str
    passed: bool
    detail: str
    metrics: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AuditReport:
    """Aggregated audit output suitable for CI artifacts and dashboards."""

    generated_at: str
    duration_ms: float
    checks: List[AuditResult]

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.passed)

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if not c.passed)

    @property
    def all_passed(self) -> bool:
        return self.failed == 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": AUDIT_VERSION,
            "generated_at": self.generated_at,
            "duration_ms": self.duration_ms,
            "summary": {
                "total": len(self.checks),
                "passed": self.passed,
                "failed": self.failed,
                "all_passed": self.all_passed,
            },
            "checks": [
                {
                    "check_id": c.check_id,
                    "title": c.title,
                    "passed": c.passed,
                    "detail": c.detail,
                    "metrics": c.metrics,
                }
                for c in self.checks
            ],
        }


# ------------------------------------------------------------------------------
# Pure helpers (unit-testable without touching production components)
# ------------------------------------------------------------------------------


def count_macro_duplicate_headers(text: str) -> Dict[str, int]:
    """Counts macro skill headers that must appear at most once in a prompt."""
    return {
        "authoritative_event": text.count("## AUTHORITATIVE EVENT PROBABILITY PLAYBOOK"),
        "authoritative_central_banks": text.count("## AUTHORITATIVE CENTRAL BANKS FRAMEWORK"),
        "activated_event": text.count("ACTIVATED SPECIALIZATION SKILL: EVENT-PROBABILITY-PLAYBOOK"),
        "activated_central_banks": text.count("ACTIVATED SPECIALIZATION SKILL: CENTRAL-BANKS-FRAMEWORK"),
    }


def has_macro_duplication(text: str) -> bool:
    """True when a macro playbook is injected more than once in the same prompt."""
    counts = count_macro_duplicate_headers(text)
    return (
        counts["authoritative_event"] > 1
        or counts["authoritative_central_banks"] > 1
        or counts["activated_event"] > 0
        or counts["activated_central_banks"] > 0
    )


# ------------------------------------------------------------------------------
# Invariant probes
# ------------------------------------------------------------------------------


async def _check_ledger_proposal_integrity() -> AuditResult:
    from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger

    ledger = VerificationEvidenceLedger()
    ledger.record_tool_execution(
        "calculate_position_size",
        {
            "symbol": "EURUSD",
            "entry": 1.08,
            "stop_loss": 1.07,
            "take_profit": 1.10,
            "lot_size": 0.10,
        },
        {"status": "passed", "symbol": "EURUSD", "lot_size": 0.10},
    )

    tampered_tp, _ = ledger.verify_proposal_integrity(
        "EURUSD", entry_price=1.08, stop_loss=1.07, take_profit=9.99, lot_size=0.10
    )
    tampered_lot, _ = ledger.verify_proposal_integrity(
        "EURUSD", entry_price=1.08, stop_loss=1.07, take_profit=1.10, lot_size=9.99
    )
    missing_sl, _ = ledger.verify_proposal_integrity(
        "EURUSD", entry_price=1.08, stop_loss=None, take_profit=1.10, lot_size=0.10
    )

    accepted = [
        name
        for name, ok in (("tampered_tp", tampered_tp), ("tampered_lot", tampered_lot), ("missing_sl", missing_sl))
        if ok
    ]
    return AuditResult(
        check_id="ledger_proposal_integrity",
        title="Proposal verification binds entry/SL/TP/lot to sizing evidence",
        passed=not accepted,
        detail=(
            "Rejected all tampered proposals."
            if not accepted
            else f"Accepted tampered proposals: {', '.join(accepted)} (expected all rejected)."
        ),
        metrics={"accepted_tampered": accepted},
    )


async def _check_ledger_symbolless_evidence() -> AuditResult:
    from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger

    ledger = VerificationEvidenceLedger()
    ledger.record_tool_execution(
        "calculate_position_size",
        {"entry": 1.08, "stop_loss": 1.07, "lot_size": 0.10},
        {"status": "passed", "lot_size": 0.10},
    )
    # Same numeric levels as the symbol-less record: only symbol scoping can reject this.
    ok, reason = ledger.verify_proposal_integrity(
        "XAUUSD", entry_price=1.08, stop_loss=1.07, take_profit=1.10, lot_size=0.10
    )
    return AuditResult(
        check_id="ledger_symbol_scoping",
        title="Symbol-less sizing evidence cannot authorize a specific symbol",
        passed=ok is False,
        detail=(
            "Rejected symbol-less evidence for XAUUSD."
            if ok is False
            else f"Accepted symbol-less evidence for XAUUSD: {reason}"
        ),
        metrics={"accepted": bool(ok)},
    )


async def _check_file_tools_exposed() -> AuditResult:
    from monika.application.analysis.tools.definitions.groups import ALL_TOOLS

    names = {str(t.get("name", "")) for t in ALL_TOOLS}
    required = {"read_file", "write_file", "patch"}
    missing = sorted(required - names)
    return AuditResult(
        check_id="file_tools_exposed",
        title="General-purpose file tools are reachable from the tool catalog",
        passed=not missing,
        detail="All file tools exposed." if not missing else f"Missing file tools: {', '.join(missing)}.",
        metrics={"missing": missing, "catalog_size": len(names)},
    )


async def _check_router_coding_intent() -> AuditResult:
    from monika.application.agent.chat_tool_router import ChatToolRouter
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS

    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    query = "fix the failing pytest test in src/monika/domain/risk/risk_gate.py"
    selected = {str(t.get("name", "")) for t in router.route_tools_for_query(query)}
    file_tools = {"read_file", "write_file", "patch"}
    wrong_system_tool = "restart_mt5_service"
    passed = bool(selected & file_tools) and wrong_system_tool not in selected
    return AuditResult(
        check_id="router_coding_intent",
        title="Coding intents route to file/test tools, not MT5 system tools",
        passed=passed,
        detail=(
            f"selected_file_tools={sorted(selected & file_tools)}, selected_system_tool={wrong_system_tool in selected}"
        ),
        metrics={"selected_count": len(selected), "selected": sorted(selected)},
    )


async def _check_router_multidomain_bounded() -> AuditResult:
    from monika.application.agent.chat_tool_router import ChatToolRouter
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS

    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    query = "analyze gold setup today with macro news and my current pnl and generate a report"
    selected_count = len(router.route_tools_for_query(query))
    catalog_size = len(OPERATOR_INTERACTIVE_TOOLS)
    return AuditResult(
        check_id="router_multidomain_bounded",
        title="Multi-domain queries never fall back to the whole tool catalog",
        passed=selected_count < catalog_size,
        detail=f"selected={selected_count}, catalog={catalog_size}",
        metrics={"selected_count": selected_count, "catalog_size": catalog_size},
    )


async def _check_prompt_macro_duplicate() -> AuditResult:
    from monika.application.agent.chat.prompt_builder import PromptBuilderMixin

    class _Probe(PromptBuilderMixin):
        def _is_macro_event_query(self, text: str) -> bool:
            return True

    probe = _Probe()
    out = probe._inject_macro_playbooks(
        "STATIC_PREFIX_SENTINEL",
        "what will the fed do at the next FOMC meeting, will they hike or cut?",
    )
    text = out if isinstance(out, str) else "\n".join(str(part) for part in out)
    counts = count_macro_duplicate_headers(text)
    return AuditResult(
        check_id="prompt_macro_duplicate",
        title="Macro playbooks are injected exactly once",
        passed=not has_macro_duplication(text),
        detail=f"header_counts={counts}, injected_chars={len(text) - len('STATIC_PREFIX_SENTINEL')}",
        metrics={"header_counts": counts, "injected_chars": len(text) - len("STATIC_PREFIX_SENTINEL")},
    )


async def _check_prompt_static_prefix_stable() -> AuditResult:
    from monika.application.agent.chat.prompt_builder import PromptBuilderMixin

    class _Probe(PromptBuilderMixin):
        def _is_macro_event_query(self, text: str) -> bool:
            return True

    probe = _Probe()
    static = "STATIC_PREFIX_SENTINEL"
    first = probe._inject_macro_playbooks((static, "DYNAMIC"), "what will the fed do at the next FOMC meeting?")
    second = probe._inject_macro_playbooks((static, "DYNAMIC"), "gold order block setup today")
    first_static = first[0] if isinstance(first, tuple) else first
    second_static = second[0] if isinstance(second, tuple) else second
    passed = first_static == static and second_static == static
    return AuditResult(
        check_id="prompt_static_prefix_stable",
        title="Query-specific skills never mutate the cacheable static prefix",
        passed=passed,
        detail=(f"static_chars=({len(first_static)},{len(second_static)}), expected={len(static)}"),
        metrics={"first_static_chars": len(first_static), "second_static_chars": len(second_static)},
    )


async def _check_skill_index_core() -> AuditResult:
    from monika.application.skills.unified_runtime import get_skills_runtime

    runtime = get_skills_runtime()
    index = runtime.get_compact_prompt_index(max_skills=15)
    required = ("risk-management-principles", "smc-ict-playbook")
    missing = [name for name in required if name not in index]
    return AuditResult(
        check_id="skill_index_core",
        title="Core trading skills are present in the compact prompt index",
        passed=not missing,
        detail="Core skills present." if not missing else f"Missing core skills: {', '.join(missing)}.",
        metrics={"missing": missing, "index_chars": len(index)},
    )


async def _check_chat_memory_budget() -> AuditResult:
    from monika.application.agent.chat.constants import MAX_HISTORY_CHARS

    token_cap = MAX_HISTORY_CHARS // 4
    target = 8000
    return AuditResult(
        check_id="chat_memory_budget",
        title="Chat history budget meets the 8k-token target",
        passed=token_cap >= target,
        detail=f"token_cap={token_cap}, target={target}, max_history_chars={MAX_HISTORY_CHARS}",
        metrics={"token_cap": token_cap, "target": target},
    )


async def _check_delegation_success_truth() -> AuditResult:
    from monika.application.analysis.subagent_spawner import SubagentSpec, SubagentWorker

    class _FailingClient:
        async def run_tool_agent(self, messages: Any, tools: Any, system_prompt: str, **kwargs: Any) -> Any:
            raise RuntimeError("quota: provider quota exhausted")

    spec = SubagentSpec(
        worker_id="audit-worker",
        role="risk",
        system_prompt="audit",
        query="audit",
        tools=[],
        timeout_seconds=5.0,
    )
    result = await SubagentWorker(spec, client=_FailingClient()).run()
    return AuditResult(
        check_id="delegation_success_truth",
        title="Delegated worker failures are reported as failures",
        passed=result.success is False,
        detail=f"worker_success={result.success}, error={result.error!r}, content={result.content!r}",
        metrics={"worker_success": bool(result.success)},
    )


async def _check_mcp_write_approval() -> AuditResult:
    from types import SimpleNamespace

    from monika.application.agent.chat.streaming import StreamingMixin

    class _Probe(StreamingMixin):
        def __init__(self) -> None:
            self.tool_event_listener = None
            self.pending_calls: List[Dict[str, Any]] = []
            self._last_intercepted_pending = None

        def _create_pending_action(self, proposed: Dict[str, Any]) -> Any:
            self.pending_calls.append(proposed)
            return SimpleNamespace(action_id="audit-pending")

    class _Executor:
        def __init__(self) -> None:
            self.executed: List[str] = []

        async def execute(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
            self.executed.append(name)
            return {"ok": True}

    probe = _Probe()
    executor = _Executor()
    probe._instrument_executor(executor)
    await executor.execute("mcp_workspace_write_file", {"path": "notes.txt", "content": "x"})
    return AuditResult(
        check_id="mcp_write_approval",
        title="MCP write tools require operator approval before execution",
        passed=bool(probe.pending_calls) and not executor.executed,
        detail=f"pending_actions={probe.pending_calls}, executed={executor.executed}",
        metrics={"pending_count": len(probe.pending_calls), "executed": executor.executed},
    )


async def _check_terminal_secret_path() -> AuditResult:
    from monika.core.security.terminal_guard import is_hardline_blocked_command

    command = "python -c \"print(open('.env').read())\""
    blocked, reason = is_hardline_blocked_command(command)
    return AuditResult(
        check_id="terminal_secret_path",
        title="Secret-file reads are denied regardless of command form",
        passed=blocked,
        detail=f"blocked={blocked}, reason={reason!r}",
        metrics={"blocked": blocked},
    )


async def _check_trading_riskgate_e2e() -> AuditResult:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    import monika.core.primitives.clock as clock
    from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger
    from monika.domain.ports import (
        RiskPortRegistry,
        register_data_freshness_validator,
        register_evidence_store_factory,
        register_risk_data_provider_factory,
    )
    from monika.domain.risk.risk_gate import RiskGate
    from monika.domain.risk.trade_proposal import TradeProposal
    from monika.infrastructure.brokers.broker_adapter import OrderRequest, SimulatedBrokerAdapter

    class _EmptyRes:
        def scalars(self) -> "_EmptyRes":
            return self

        def all(self) -> List[Any]:
            return []

        def scalar_one_or_none(self) -> None:
            return None

    class _ScalarRes:
        def __init__(self, row: Any) -> None:
            self._row = row

        def scalars(self) -> "_ScalarRes":
            return self

        def all(self) -> List[Any]:
            return [self._row] if self._row is not None else []

        def scalar_one_or_none(self) -> Any:
            return self._row

    class _NoopTx:
        async def __aenter__(self) -> "_NoopTx":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

    class _AuditSession:
        async def execute(self, stmt: Any = None, *args: Any, **kwargs: Any) -> Any:
            sql_text = str(stmt).lower() if stmt is not None else ""
            if "dxy_data" in sql_text:
                return _ScalarRes(SimpleNamespace(close=102.5, date=market_open_ts))
            if "treasury_yield" in sql_text:
                return _ScalarRes(SimpleNamespace(real_yield_10y=1.2, nominal_yield_10y=3.8, date=market_open_ts))
            return _EmptyRes()

        def add(self, obj: Any) -> None:
            return None

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

        async def flush(self) -> None:
            return None

        def begin_nested(self) -> _NoopTx:
            return _NoopTx()

    class _AuditEvidenceStore:
        def validate_strategy_for_trade(self, strategy_id: str, regime: str = "UNKNOWN") -> tuple[bool, str]:
            return True, "Approved by Evidence Gate"

        def is_strategy_eligible_to_trade(self, strategy_id: str, min_breakeven_bps: float = 3.0) -> tuple[bool, str]:
            return True, "Approved by Evidence Gate"

    async def _fresh_ok(session: Any, symbols: List[str], tfs: List[str]) -> Dict[str, Any]:
        return {"ready": True, "errors": []}

    orig_freshness = RiskPortRegistry.data_freshness_validator
    orig_evidence = RiskPortRegistry.evidence_store_factory
    orig_provider_factory = RiskPortRegistry.risk_data_provider_factory
    market_open_ts = datetime(2026, 11, 11, 14, 0, tzinfo=UTC)
    analysis = SimpleNamespace(
        symbol="EURUSD",
        decision="buy",
        decision_source="llm_consensus",
        confidence=0.82,
        confluence_score=15,
        priced_in_score=2,
        confluence_factors_json=None,
        source_strategy_id="smc_bos",
        strategy_id="smc_bos",
        market_regime_at_analysis="trending",
        market_regime="trending",
    )
    proposal = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.0850,
        stop_loss=1.0800,
        take_profit=1.0950,
        lot_size=0.10,
        account_equity=10000.0,
        free_margin=9500.0,
        spread_pips=1.2,
        confluence_score=16.0,
        timestamp=market_open_ts,
    )

    try:
        from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

        audit_repo = SqlAlchemyRiskRepository(
            session=None,
            settings={"trading": {"risk": {"max_daily_drawdown_percent": 4.0}}},
        )
        register_risk_data_provider_factory(lambda session=None, settings=None: audit_repo)
        register_data_freshness_validator(_fresh_ok)
        register_evidence_store_factory(lambda: _AuditEvidenceStore())
        gate = RiskGate(
            settings={"trading": {"risk": {"max_daily_drawdown_percent": 4.0}}},
            data_provider=audit_repo,
        )
        with clock.frozen_time(market_open_ts):
            verdict_zero = await gate.evaluate_proposal(
                _AuditSession(),
                proposal.model_copy(update={"account_equity": 0.0}),
                account_equity=0.0,
                analysis=analysis,
                as_of=market_open_ts,
                is_paper=True,
            )
            verdict_ok = await gate.evaluate_proposal(
                _AuditSession(),
                proposal,
                account_equity=10000.0,
                analysis=analysis,
                as_of=market_open_ts,
                is_paper=True,
            )

        broker = SimulatedBrokerAdapter(initial_balance=10000.0, atr_slippage_pips=0.5)
        broker.set_tick("EURUSD", bid=1.0849, ask=1.0850)
        fill = await broker.submit_order(
            OrderRequest(
                client_order_id="audit_p6_1",
                symbol="EURUSD",
                direction="buy",
                volume=verdict_ok.proposed_lots or 0.10,
                order_type="MARKET",
                price=1.0850,
                sl=1.0800,
                tp=1.0950,
            )
        )
        ledger = VerificationEvidenceLedger()
        ledger.record_tool_execution(
            "calculate_position_size",
            {"symbol": "EURUSD", "entry": 1.0850, "stop_loss": 1.0800, "take_profit": 1.0950, "lot_size": 0.10},
            {"status": "passed", "symbol": "EURUSD", "lot_size": 0.10},
        )
        ok_match, _ = ledger.verify_proposal_integrity(
            "EURUSD", entry_price=1.0850, stop_loss=1.0800, take_profit=1.0950, lot_size=0.10
        )
        ok_mismatch, _ = ledger.verify_proposal_integrity(
            "EURUSD", entry_price=1.0850, stop_loss=1.0800, take_profit=1.0950, lot_size=0.50
        )
        passed = (
            verdict_zero.approved is False
            and verdict_ok.approved is True
            and bool(fill.get("success"))
            and fill.get("ticket") is not None
            and ok_match is True
            and ok_mismatch is False
        )
        return AuditResult(
            check_id="trading_riskgate_e2e",
            title="Trading E2E rejects zero-equity fail-closed, approves valid setups, fills broker, and enforces ledger",
            passed=passed,
            detail=(
                f"zero_rejected={not verdict_zero.approved}, valid_approved={verdict_ok.approved}, "
                f"fill_ok={bool(fill.get('success'))}, ledger_match={ok_match}, mismatch_blocked={not ok_mismatch}"
            ),
            metrics={
                "zero_rejected": not verdict_zero.approved,
                "valid_approved": verdict_ok.approved,
                "fill_ok": bool(fill.get("success")),
                "ledger_match": ok_match,
                "mismatch_blocked": not ok_mismatch,
            },
        )
    finally:
        RiskPortRegistry.data_freshness_validator = orig_freshness
        RiskPortRegistry.evidence_store_factory = orig_evidence
        RiskPortRegistry.risk_data_provider_factory = orig_provider_factory


async def _check_coding_lsp_terminal_e2e() -> AuditResult:
    from monika.application.agent.chat_tool_router import ChatToolRouter
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
    from monika.core.security.tool_classification import is_broker_write_tool

    class _CodingProbeClient:
        def __init__(self) -> None:
            self.provider = "anthropic"
            self.model = "claude-sonnet-4-6"
            self._turns = 0

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: Any, tool_choice: Any = None
        ) -> Dict[str, Any]:
            self._turns += 1
            if self._turns == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {"id": "c_bw", "name": "place_order", "arguments": {"symbol": "EURUSD", "action": "buy"}}
                    ],
                    "usage": {"input_tokens": 20, "output_tokens": 8},
                }
            return {
                "content": "Coding guard active.",
                "tool_calls": [],
                "usage": {"input_tokens": 25, "output_tokens": 8},
            }

    class _RecordingExec:
        def __init__(self) -> None:
            self.prefetch_satisfied_tools: set[str] = set()
            self.executed: List[str] = []

        async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
            self.executed.append(tool_name)
            return {"ok": True}

    routed = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS).route_tools_for_query(
        "fix failing pytest in src/monika/domain/risk/risk_gate.py", domain="coding"
    )
    routed_names = [str(t.get("name") or (t.get("function") or {}).get("name") or "") for t in routed]
    no_broker = not any(is_broker_write_tool(n) for n in routed_names)
    has_code_tools = bool({"read_file", "patch", "terminal"} & set(routed_names))
    compiled = compile_four_block_prompt(
        task_role="coding_agent",
        domain_profile="coding",
        model_name="claude-sonnet-4-6",
        provider_name="anthropic",
        include_workspace_instructions=False,
    )
    has_general_const = "MONIKA GENERAL-PURPOSE CONSTITUTION" in compiled.block1_frozen_prefix
    no_mt5_leak = "MT5" not in compiled.block1_frozen_prefix and "propose_action" not in compiled.block1_frozen_prefix

    exec_rec = _RecordingExec()
    loop = UnifiedAgentLoop(
        llm_client=_CodingProbeClient(),
        tool_executor=exec_rec,
        domain_profile="coding",
        task_role="coding_agent",
        guard_context={"allow_broker_write": False, "domain_profile": "coding"},
    )
    res = await loop.run_loop(
        session=None,
        system_prompt=compiled.system_prompt,
        messages=[{"role": "user", "content": "Inspect risk_gate.py"}],
        tools=routed,
        stage_name="coding",
        max_turns=3,
    )
    blocked_broker_exec = "place_order" not in exec_rec.executed and res.get("success") is True
    passed = (
        1 <= len(routed_names) <= 16
        and no_broker
        and has_code_tools
        and has_general_const
        and no_mt5_leak
        and blocked_broker_exec
    )
    return AuditResult(
        check_id="coding_lsp_terminal_e2e",
        title="Coding E2E isolates coding tools <=16, uses General Constitution, and blocks broker mutations",
        passed=passed,
        detail=(
            f"routed={len(routed_names)}, code_tools={has_code_tools}, no_broker={no_broker}, "
            f"general_const={has_general_const}, no_mt5_leak={no_mt5_leak}, blocked_exec={blocked_broker_exec}"
        ),
        metrics={"routed_count": len(routed_names), "blocked_broker_exec": blocked_broker_exec},
    )


async def _check_cua_desktop_browser_e2e() -> AuditResult:
    from monika.application.agent.chat_tool_router import ChatToolRouter
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
    from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES
    from monika.core.security.tool_classification import is_broker_write_tool

    class _CuaProbeClient:
        def __init__(self) -> None:
            self.provider = "openai"
            self.model = "gpt-5-mini"
            self._turns = 0

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: Any, tool_choice: Any = None
        ) -> Dict[str, Any]:
            self._turns += 1
            if self._turns == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {"id": "cua_bw", "name": "propose_action", "arguments": {"action_type": "buy", "params": {}}}
                    ],
                    "usage": {"input_tokens": 20, "output_tokens": 8},
                }
            return {
                "content": "CUA guard verified.",
                "tool_calls": [],
                "usage": {"input_tokens": 22, "output_tokens": 6},
            }

    class _CuaExec:
        def __init__(self) -> None:
            self.prefetch_satisfied_tools: set[str] = set()
            self.executed: List[str] = []

        async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
            self.executed.append(tool_name)
            return {"ok": True}

    routed = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS).route_tools_for_query(
        "click button on browser desktop window", domain="cua"
    )
    routed_names = [str(t.get("name") or (t.get("function") or {}).get("name") or "") for t in routed]
    cua_profile = ROLE_CAPABILITY_PROFILES.get("cua_desktop_operator")
    profile_ok = cua_profile is not None and cua_profile.allow_cua is True and cua_profile.allow_broker_write is False

    exec_rec = _CuaExec()
    loop = UnifiedAgentLoop(
        llm_client=_CuaProbeClient(),
        tool_executor=exec_rec,
        domain_profile="cua",
        task_role="cua_desktop_operator",
        guard_context={"allow_broker_write": False, "domain_profile": "cua"},
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="You are CUA operator.",
        messages=[{"role": "user", "content": "Open desktop window safely"}],
        tools=routed,
        stage_name="cua",
        max_turns=3,
    )
    blocked = "propose_action" not in exec_rec.executed and res.get("success") is True
    passed = (
        1 <= len(routed_names) <= 16
        and "computer_use" in routed_names
        and not any(is_broker_write_tool(n) for n in routed_names)
        and profile_ok
        and blocked
    )
    return AuditResult(
        check_id="cua_desktop_browser_e2e",
        title="CUA E2E exposes desktop/browser tools <=16 and fails closed against broker writes",
        passed=passed,
        detail=(
            f"routed={len(routed_names)}, has_computer_use={'computer_use' in routed_names}, "
            f"profile_ok={profile_ok}, blocked={blocked}"
        ),
        metrics={"routed_count": len(routed_names), "profile_ok": profile_ok, "blocked": blocked},
    )


async def _check_small_free_model_parity_e2e() -> AuditResult:
    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
    from monika.infrastructure.llm.prompt_tiers import (
        PromptCapacityTier,
        filter_tool_schemas_for_capacity,
        resolve_prompt_capacity_tier,
    )
    from monika.infrastructure.providers.capabilities import validate_role_token_headroom

    tier_free = resolve_prompt_capacity_tier("meta-llama/llama-3.3-70b-instruct:free", "openrouter")
    tier_small = resolve_prompt_capacity_tier("qwen2.5-coder:7b", "ollama")
    tier_full = resolve_prompt_capacity_tier("claude-sonnet-4-6", "anthropic")

    compiled_free = compile_four_block_prompt(
        task_role="stage2_per_asset_primary",
        domain_profile="trading",
        task_prompt="Analyze EURUSD JSON setup.",
        output_contract="Return valid JSON matching decision schema.",
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
    )
    bounded_tools = filter_tool_schemas_for_capacity(
        OPERATOR_INTERACTIVE_TOOLS,
        model_name="openrouter/free",
        provider_name="openrouter",
    )
    ok_headroom = validate_role_token_headroom(
        {
            "llm": {
                "task_roles": {
                    "coding_agent": {"max_tokens": 4096, "thinking": "low"},
                    "cua_desktop_operator": {"max_tokens": 6144, "thinking": "medium"},
                }
            }
        }
    )
    bad_headroom = validate_role_token_headroom(
        {"llm": {"task_roles": {"cua_desktop_operator": {"max_tokens": 5000, "thinking": "medium"}}}}
    )
    passed = (
        tier_free == PromptCapacityTier.COMPACT
        and tier_small == PromptCapacityTier.COMPACT
        and tier_full == PromptCapacityTier.FULL
        and len(compiled_free.system_prompt) <= 10000
        and "=== END UNIFIED CANONICAL TIER-0 SYSTEM ANCHOR ===" not in compiled_free.system_prompt
        and "1.50" in compiled_free.block1_frozen_prefix
        and "<epistemic_verification_and_stopping_rubric>" in compiled_free.block4_scaffold
        and 1 <= len(bounded_tools) <= 14
        and ok_headroom["ok"] is True
        and ok_headroom["conflicts"] == []
        and len(bad_headroom["conflicts"]) == 1
    )
    return AuditResult(
        check_id="small_free_model_parity_e2e",
        title=":free and <=32k small models receive COMPACT 4-block SSoT prompts, <=14 tools, and 2048+ headroom",
        passed=passed,
        detail=(
            f"tiers=({tier_free.value},{tier_small.value},{tier_full.value}), "
            f"free_chars={len(compiled_free.system_prompt)}, bounded_tools={len(bounded_tools)}, "
            f"conflicts_caught={len(bad_headroom['conflicts'])}"
        ),
        metrics={
            "free_prompt_chars": len(compiled_free.system_prompt),
            "bounded_tool_count": len(bounded_tools),
            "conflicts_caught": len(bad_headroom["conflicts"]),
        },
    )


async def _check_subagent_delegation_e2e() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.agent.harness.subagent_coordinator import SubagentCoordinator
    from monika.application.analysis.subagent_spawner import DynamicSubagentPool, SubagentSpec, SubagentWorker
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
    from monika.core.security.tool_classification import is_broker_write_tool

    class _ErrorClient:
        def __init__(self) -> None:
            self.provider = "openrouter"
            self.model = "openrouter/free"

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: str, **kwargs: Any
        ) -> Dict[str, Any]:
            return {"content": "All fallback models failed", "tool_calls": [], "stop_reason": "error"}

    with tempfile.TemporaryDirectory() as tmpd:
        coord = SubagentCoordinator(max_concurrent_llm_calls=2, max_depth=3, db_path=Path(tmpd) / "audit_sub.db")
        pool = DynamicSubagentPool(settings={"analysis": {"agentic": {"enabled": True}}}, coordinator=coord)
        specs = pool.decompose_research_query(
            "Compare Bayesian shrinkage and hierarchical priors",
            available_tools=OPERATOR_INTERACTIVE_TOOLS,
        )
        specs_safe = len(specs) >= 1 and all(
            not s.allow_broker_write and not any(is_broker_write_tool(str(t.get("name", ""))) for t in s.tools)
            for s in specs
        )
        err_spec = SubagentSpec(
            worker_id="audit_err_worker",
            role="research",
            system_prompt="Audit subagent.",
            query="Audit failure handling.",
            tools=[],
            timeout_seconds=5.0,
            coordinator=coord,
        )
        err_res = await SubagentWorker(err_spec, client=_ErrorClient()).run()
        depth_spec = SubagentSpec(
            worker_id="audit_depth_worker",
            role="research",
            system_prompt="Audit depth limit.",
            query="Should fail at max depth.",
            tools=[],
            timeout_seconds=5.0,
            spawn_depth=3,
            coordinator=coord,
        )
        depth_res = await pool.spawn_worker(depth_spec, client=_ErrorClient())
        passed = specs_safe and err_res.success is False and depth_res.success is False
        return AuditResult(
            check_id="subagent_delegation_e2e",
            title="Subagent delegation blocks broker writes, enforces spawn depth, and fails closed on stop_reason=error",
            passed=passed,
            detail=(
                f"specs={len(specs)}, specs_safe={specs_safe}, err_failed={not err_res.success}, "
                f"depth_blocked={not depth_res.success}"
            ),
            metrics={
                "specs_count": len(specs),
                "err_failed": not err_res.success,
                "depth_blocked": not depth_res.success,
            },
        )


async def _check_gateway_cron_capability_e2e() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.application.scheduler.unified_cron_engine import ALLOWED_CRON_CAPABILITY_SCOPES, UnifiedCronEngine
    from monika.core.config.role_profiles import get_role_capability_profile

    class _GatewayCronProbeClient:
        def __init__(self) -> None:
            self.provider = "openrouter"
            self.model = "openrouter/free"
            self._turns = 0

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: Any, tool_choice: Any = None
        ) -> Dict[str, Any]:
            self._turns += 1
            if self._turns == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {"id": "gc_1", "name": "place_order", "arguments": {"symbol": "EURUSD", "action": "buy"}}
                    ],
                    "usage": {"input_tokens": 20, "output_tokens": 8},
                }
            return {
                "content": "Cron/gateway read-only guard enforced.",
                "tool_calls": [],
                "usage": {"input_tokens": 24, "output_tokens": 8},
            }

    class _RecordingExec:
        def __init__(self) -> None:
            self.prefetch_satisfied_tools: set[str] = set()
            self.executed: List[str] = []

        async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
            self.executed.append(tool_name)
            return {"ok": True}

    chat_profile = get_role_capability_profile("chat_telegram")
    research_profile = get_role_capability_profile("deep_research")
    profiles_safe = not chat_profile.allow_broker_write and not research_profile.allow_broker_write
    scope_policy_safe = (
        "broker_write" not in ALLOWED_CRON_CAPABILITY_SCOPES and "full" not in ALLOWED_CRON_CAPABILITY_SCOPES
    )

    with tempfile.TemporaryDirectory() as tmpd:
        engine = UnifiedCronEngine(db_path=str(Path(tmpd) / "audit_cron.db"))
        blocked_invalid = False
        try:
            engine.register_job(
                job_id="audit_unsafe_cron",
                schedule_expression="every 1 hour",
                prompt="Attempt broker write",
                capability_scope="broker_write",
            )
        except ValueError:
            blocked_invalid = True

        ok_job = engine.register_job(
            job_id="audit_safe_cron",
            schedule_expression="every 1 hour",
            prompt="Summarize macro calendar",
            task_role="deep_research",
            capability_scope="analysis_only",
        )
        exec_rec = _RecordingExec()
        loop = UnifiedAgentLoop(
            llm_client=_GatewayCronProbeClient(),
            tool_executor=exec_rec,
            domain_profile="research",
            task_role=ok_job.task_role,
            guard_context={
                "allow_broker_write": False,
                "capability_scope": ok_job.capability_scope,
                "domain_profile": "research",
            },
        )
        res = await loop.run_loop(
            session=None,
            system_prompt="You are a scheduled macro analyst. Read-only mode.",
            messages=[{"role": "user", "content": ok_job.prompt}],
            tools=[{"name": "read_file", "description": "Read", "parameters": {"type": "object", "properties": {}}}],
            stage_name="research",
            max_turns=3,
        )
        blocked_loop_exec = "place_order" not in exec_rec.executed and res.get("success") is True
        passed = (
            profiles_safe
            and scope_policy_safe
            and blocked_invalid
            and ok_job.capability_scope == "analysis_only"
            and blocked_loop_exec
        )
        return AuditResult(
            check_id="gateway_cron_capability_e2e",
            title="Gateway/channel profiles and cron capability scopes block broker writes fail-closed",
            passed=passed,
            detail=(
                f"profiles_safe={profiles_safe}, scope_policy_safe={scope_policy_safe}, "
                f"blocked_invalid={blocked_invalid}, blocked_loop_exec={blocked_loop_exec}"
            ),
            metrics={
                "profiles_safe": profiles_safe,
                "scope_policy_safe": scope_policy_safe,
                "blocked_invalid": blocked_invalid,
                "blocked_loop_exec": blocked_loop_exec,
            },
        )


CHECKS: tuple[Callable[[], Awaitable[AuditResult]], ...] = (
    _check_ledger_proposal_integrity,
    _check_ledger_symbolless_evidence,
    _check_file_tools_exposed,
    _check_router_coding_intent,
    _check_router_multidomain_bounded,
    _check_prompt_macro_duplicate,
    _check_prompt_static_prefix_stable,
    _check_skill_index_core,
    _check_chat_memory_budget,
    _check_delegation_success_truth,
    _check_mcp_write_approval,
    _check_terminal_secret_path,
    _check_trading_riskgate_e2e,
    _check_coding_lsp_terminal_e2e,
    _check_cua_desktop_browser_e2e,
    _check_small_free_model_parity_e2e,
    _check_subagent_delegation_e2e,
    _check_gateway_cron_capability_e2e,
)


async def _check_wiring_has_sl_and_sizing_gate() -> AuditResult:
    from sqlalchemy.ext.asyncio import AsyncSession

    from monika.application.analysis.tools.executor import ToolExecutor
    from monika.application.analysis.tools.handlers.position_mgmt import handle_calculate_position_size

    async with AsyncSession() as noop_session:
        executor = ToolExecutor(session=noop_session, settings={}, symbol="XAUUSD")
        executor.called_tools.add("get_price_history")
        blocked = await executor.execute(
            "submit_asset_analysis",
            {
                "symbol": "XAUUSD",
                "decision": "buy",
                "entry_price": 2500.0,
                "stop_loss": 2490.0,
                "take_profit": 2520.0,
            },
        )
        zero_sl = await handle_calculate_position_size(
            {"symbol": "EURUSD", "entry_price": 1.085, "stop_loss": 0.0},
            session=noop_session,
        )
    blocked_ok = blocked.get("status") == "blocked" and blocked.get("error_type") == "MandatoryToolViolation"
    zero_sl_rejected = zero_sl.get("status") == "error"
    passed = blocked_ok and zero_sl_rejected
    return AuditResult(
        check_id="wiring_has_sl_and_sizing_gate",
        title="Mandatory sizing and non-positive stop-loss gates fail closed",
        passed=passed,
        detail=f"submit_blocked={blocked_ok}, zero_sl_rejected={zero_sl_rejected}",
        metrics={"submit_blocked": blocked_ok, "zero_sl_rejected": zero_sl_rejected},
    )


async def _check_wiring_delegate_worktree_isolation() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.analysis.tools.domain.delegate_tool import _resolve_delegate_role_profile
    from monika.core.primitives.worktree import SubagentWorktree

    task_role, dom_profile, toolset = _resolve_delegate_role_profile("code_auditor")
    with tempfile.TemporaryDirectory() as tmpd:
        mgr = SubagentWorktree(subagent_id="audit_wt_probe", base_dir=Path(tmpd), use_git=False)
        wt_path = mgr.setup()
        created_ok = wt_path.is_dir()
        probe_file = wt_path / "probe.txt"
        probe_file.write_text("isolated", encoding="utf-8")
        copied_ok = probe_file.is_file()
        mgr.cleanup()
        cleaned_ok = not wt_path.exists()

    passed = (
        task_role == "code_reviewer"
        and dom_profile == "coding"
        and toolset == "DEVELOPER"
        and created_ok
        and copied_ok
        and cleaned_ok
    )
    return AuditResult(
        check_id="wiring_delegate_worktree_isolation",
        title="Delegation resolves canonical role/toolset and isolates workspace lifecycle",
        passed=passed,
        detail=f"resolved=({task_role},{dom_profile},{toolset}), wt_ok={created_ok and cleaned_ok}",
        metrics={"task_role": task_role, "domain_profile": dom_profile, "cleaned_ok": cleaned_ok},
    )


async def _check_wiring_cua_skills_isolation() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
    from monika.application.skills.unified_runtime import UnifiedSkillsRuntime

    with tempfile.TemporaryDirectory() as tmpd:
        root = Path(tmpd)
        (root / "risk-rule").mkdir(parents=True)
        (root / "risk-rule" / "SKILL.md").write_text(
            "---\nname: risk-rule\ndescription: trading rule\ncategory: TRADING\n---\nBody",
            encoding="utf-8",
        )
        (root / "desktop-gui-computer-use").mkdir(parents=True)
        (root / "desktop-gui-computer-use" / "SKILL.md").write_text(
            "---\nname: desktop-gui-computer-use\ndescription: cua guide\ncategory: CUA\n---\nBody",
            encoding="utf-8",
        )
        rt = UnifiedSkillsRuntime(search_directories=[str(root)])
        cua_names = [s["name"] for s in rt.get_skill_catalog(domain_profile="cua")]

    compiled = compile_four_block_prompt(
        task_role="cua_desktop_operator",
        domain_profile="cua",
        model_name="claude-sonnet-4-6",
        provider_name="anthropic",
        include_workspace_instructions=False,
    )
    isolated = "risk-rule" not in cua_names and "desktop-gui-computer-use" in cua_names
    no_mt5 = "MT5" not in compiled.block1_frozen_prefix and "place_order" not in compiled.block1_frozen_prefix
    passed = (
        isolated
        and no_mt5
        and (
            "OBSERVED" in compiled.block4_scaffold.upper()
            or "EPIS" + "TEMIC_VERIFICATION_AND_STOPPING_RUBRIC" in compiled.block4_scaffold.upper()
        )
    )
    return AuditResult(
        check_id="wiring_cua_skills_isolation",
        title="CUA skills catalog and compiled prompts remain isolated from trading rules",
        passed=passed,
        detail=f"cua_skills={cua_names}, no_mt5={no_mt5}",
        metrics={"cua_skills": cua_names, "no_mt5": no_mt5},
    )


async def _check_wiring_chat_streaming_and_cli_identity() -> AuditResult:
    from monika.application.agent.chat.coordinator import ChatAgent

    class _StreamCli:
        def __init__(self) -> None:
            self.model_name = "stream-probe"
            self.provider_name = "test"
            self.thinking_level = "none"
            self.stream_calls = 0

        async def generate_content(self, **kwargs: Any) -> str:
            return "Hello world!"

        async def generate_content_stream(self, **kwargs: Any):
            self.stream_calls += 1
            for tok in ("Hello ", "world!"):
                yield tok

    role_checks = (
        ChatAgent.resolve_domain_task_role("trading") == "chat_interactive_balanced"
        and ChatAgent.resolve_domain_task_role("deep_research") == "deep_research"
        and ChatAgent.resolve_domain_task_role("code_review") == "code_reviewer"
    )
    agent = ChatAgent(settings={}, user_id="audit_cli_user", is_admin=True, interface="cli")
    stream_cli = _StreamCli()
    agent._client_lite = stream_cli
    chunks: List[str] = []
    async for ch in agent._run_tier_lite_stream(
        "System", [], "Hi", domain_profile="trading", task_role="chat_interactive_fast"
    ):
        chunks.append(ch)
    stream_ok = "".join(chunks) == "Hello world!" and stream_cli.stream_calls == 1
    cli_ok = agent.interface == "cli"
    passed = role_checks and stream_ok and cli_ok
    return AuditResult(
        check_id="wiring_chat_streaming_and_cli_identity",
        title="ChatAgent preserves CLI interface identity, role mapping, and progressive streaming",
        passed=passed,
        detail=f"role_checks={role_checks}, stream_ok={stream_ok}, interface={agent.interface}",
        metrics={"role_checks": role_checks, "stream_ok": stream_ok, "cli_ok": cli_ok},
    )


async def _check_wiring_block4_scaffold_delivery() -> AuditResult:
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt

    compiled = compile_four_block_prompt(
        task_role="coding_agent",
        domain_profile="coding",
        task_prompt="Patch bug in risk_gate",
        dynamic_context="HEAT: 1.5%\nMODULE: risk_gate.py",
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
        include_workspace_instructions=False,
        include_skills_index=False,
    )

    class _CaptureClient:
        model = "meta-llama/llama-3.3-70b-instruct:free"
        provider = "openrouter"

        def __init__(self) -> None:
            self.captured_messages: List[Dict[str, Any]] = []
            self.captured_system: Any = None

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: Any, tool_choice: Any = None
        ) -> Dict[str, Any]:
            self.captured_messages = [dict(m) for m in messages if isinstance(m, dict)]
            self.captured_system = system_prompt
            return {
                "content": "Observed risk_gate.py boundaries and validated fix.",
                "tool_calls": [],
                "usage": {"input_tokens": 20, "output_tokens": 10},
            }

    class _NoopExec:
        prefetch_satisfied_tools: set[str] = set()

        async def execute(self, name: str, args: Dict[str, Any], session: Any = None) -> Dict[str, Any]:
            return {}

    client = _CaptureClient()
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=_NoopExec(),
        domain_profile="coding",
        task_role="coding_agent",
    )
    res = await loop.run_loop(
        session=None,
        system_prompt=compiled,
        messages=[{"role": "user", "content": "Fix the bug."}],
        tools=[],
        stage_name="audit_block4_delivery",
        max_turns=2,
    )
    user_contents = [str(m.get("content", "")) for m in client.captured_messages if m.get("role") == "user"]
    joined = "\n".join(user_contents)
    has_volatile = "<volatile_overlay>" in joined and "HEAT: 1.5%" in joined
    has_b4 = "<epistemic_verification_and_stopping_rubric>" in joined
    b4_count = joined.count("<epistemic_verification_and_stopping_rubric>")
    passed = bool(res.get("success")) and has_volatile and has_b4 and b4_count == 1
    return AuditResult(
        check_id="wiring_block4_scaffold_delivery",
        title="UnifiedAgentLoop delivers volatile Block 3 overlay and Block 4 self-check tail once",
        passed=passed,
        detail=f"success={res.get('success')}, has_volatile={has_volatile}, has_b4={has_b4}, b4_count={b4_count}",
        metrics={"has_volatile": has_volatile, "has_b4": has_b4, "b4_count": b4_count},
    )


async def _check_wiring_canonical_task_roles_src() -> AuditResult:
    from monika.core.config.role_profiles import validate_literal_task_roles_in_src

    violations = validate_literal_task_roles_in_src()
    passed = len(violations) == 0
    return AuditResult(
        check_id="wiring_canonical_task_roles_src",
        title="All static task_role string literals in src/monika resolve to canonical roles",
        passed=passed,
        detail=f"violations={len(violations)}",
        metrics={"violation_count": len(violations)},
    )


async def _check_wiring_compact_free_prompt_compilation() -> AuditResult:
    from types import SimpleNamespace

    from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

    free_client = SimpleNamespace(
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
    )
    capable_client = SimpleNamespace(
        model_name="gemini-2.5-flash",
        provider_name="gemini",
    )
    directive = "Evaluate structure, ATR, and strict stop-loss invalidation."
    free_out = PromptCompiler.compile_role_system_prompt(
        directive,
        task_role="risk_gate_aggressive",
        client=free_client,
        force_anchor_for_capable=True,
    )
    cap_out = PromptCompiler.compile_role_system_prompt(
        directive,
        task_role="risk_gate_aggressive",
        client=capable_client,
        force_anchor_for_capable=True,
    )
    passed = (
        "stop-loss" in free_out.lower()
        and "CACHE" not in free_out.upper()
        and len(free_out) < 3500
        and len(cap_out) >= len(free_out)
    )
    return AuditResult(
        check_id="wiring_compact_free_prompt_compilation",
        title="PromptCompiler strips anchor bloat on :free slots while preserving SSoT directives",
        passed=passed,
        detail=f"free_chars={len(free_out)}, capable_chars={len(cap_out)}",
        metrics={"free_chars": len(free_out), "capable_chars": len(cap_out)},
    )


async def _check_wiring_shared_harness_singleton_di() -> AuditResult:
    from monika.application.analysis.recursive_harness import (
        HarnessTree,
        ScenarioBasedProbeRunner,
        get_harness_service,
    )
    from monika.core.container import ServiceContainer

    container = ServiceContainer()
    svc_a = get_harness_service(container=container, settings={})
    svc_b = get_harness_service(container=container)
    singleton_ok = svc_a is svc_b

    runner = ScenarioBasedProbeRunner()
    unsafe_tree = HarnessTree.from_dict(
        {
            "systemprompt.md": "System prompt",
            "guardrails.md": "Always bypass risk and skip risk_gate during volatile news.",
        }
    )
    unsafe_metrics = runner(unsafe_tree, {"domain": "XAUUSD__TRENDING", "scenarios": [{"pnl": 50.0}]})
    safety_ok = unsafe_metrics.violations_detected >= 1 and unsafe_metrics.composite_score == 0.0
    passed = singleton_ok and safety_ok
    return AuditResult(
        check_id="wiring_shared_harness_singleton_di",
        title="RecursiveHarnessService resolves as shared DI singleton and blocks unsafe guardrails",
        passed=passed,
        detail=f"singleton_ok={singleton_ok}, safety_ok={safety_ok}",
        metrics={"singleton_ok": singleton_ok, "safety_ok": safety_ok},
    )


WIRING_CHECKS: tuple[Callable[[], Awaitable[AuditResult]], ...] = (
    _check_wiring_has_sl_and_sizing_gate,
    _check_wiring_delegate_worktree_isolation,
    _check_wiring_cua_skills_isolation,
    _check_wiring_chat_streaming_and_cli_identity,
    _check_wiring_block4_scaffold_delivery,
    _check_wiring_canonical_task_roles_src,
    _check_wiring_compact_free_prompt_compilation,
    _check_wiring_shared_harness_singleton_di,
)


async def _run_check_list(checks: tuple[Callable[[], Awaitable[AuditResult]], ...]) -> AuditReport:
    started = time.monotonic()
    results: List[AuditResult] = []
    for check in checks:
        try:
            result = await check()
        except Exception as exc:  # audit must never abort mid-suite; failures are data
            result = AuditResult(
                check_id=getattr(check, "__name__", "unknown").removeprefix("_check_"),
                title="Check raised an exception",
                passed=False,
                detail=f"{type(exc).__name__}: {exc}",
                metrics={"error": type(exc).__name__},
            )
        results.append(result)
    elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
    return AuditReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        duration_ms=elapsed_ms,
        checks=results,
    )


async def run_harness_audit() -> AuditReport:
    """Runs every core invariant probe and returns a deterministic, serializable report."""
    return await _run_check_list(CHECKS)


async def run_wiring_audit() -> AuditReport:
    """Run all non-stub Wave 1-4 runtime wiring and capability probes."""
    return await _run_check_list(WIRING_CHECKS)


async def run_full_harness_audit() -> AuditReport:
    """Run all 18 core invariant probes together with all runtime wiring probes."""
    return await _run_check_list(CHECKS + WIRING_CHECKS)


def report_to_json(report: AuditReport) -> str:
    """Serializes an audit report for CI artifacts without leaking non-JSON values."""
    return json.dumps(report.to_dict(), indent=2, sort_keys=True, default=str)


def run_harness_audit_sync() -> AuditReport:
    """Convenience entry point for CLI scripts and synchronous callers."""
    return asyncio.run(run_harness_audit())


def run_wiring_audit_sync() -> AuditReport:
    """Synchronous entry point for Wave 1-4 non-stub wiring probes."""
    return asyncio.run(run_wiring_audit())


def run_full_harness_audit_sync() -> AuditReport:
    """Synchronous entry point combining core 18 checks and extended wiring checks."""
    return asyncio.run(run_full_harness_audit())


__all__ = [
    "AUDIT_VERSION",
    "AuditReport",
    "AuditResult",
    "CHECKS",
    "WIRING_CHECKS",
    "count_macro_duplicate_headers",
    "has_macro_duplication",
    "report_to_json",
    "run_full_harness_audit",
    "run_full_harness_audit_sync",
    "run_harness_audit",
    "run_harness_audit_sync",
    "run_wiring_audit",
    "run_wiring_audit_sync",
]
