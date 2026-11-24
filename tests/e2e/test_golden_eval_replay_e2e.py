"""Phase 6C: Golden Scenario Matrix & Unified Eval Replay E2E Tests.

Exercises the deterministic offline UnifiedEvalRunner / OfflineEvalRunner against
real golden market fixtures, security jailbreak traps, small-model amplification
checks, point-in-time decision replay (`run_decision_replay`) enforcing zero
look-ahead, and the `monika eval replay` CLI command wired to a real WAL SQLite DB.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import monika.core.paths as core_paths
from monika.application.bootstrap import ensure_infra_ports_registered, ensure_risk_ports_registered
from monika.application.evals import UnifiedEvalRunner, get_default_golden_candidates
from monika.application.evals.llm_replay import REPLAY_UNAVAILABLE, load_replay_record_via_port
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import AssetAnalysis
from monika.interfaces.cli.commands.eval_ctrl import _cmd_eval
from monika.interfaces.cli.context import cli_main


class _OfflineDeterministicReplayProvider:
    """Deterministic offline ToolAgentProvider proving zero-lookahead enforcement."""

    def __init__(self, final_submit: dict[str, Any]) -> None:
        self._final_submit = final_submit
        self.calls: list[list[dict[str, Any]]] = []

    async def run_tool_agent(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_prompt: str,
    ) -> dict[str, Any]:
        self.calls.append(list(messages))
        if len(self.calls) == 1:
            # First turn attempts an extra live data lookup; replay harness MUST block it with REPLAY_UNAVAILABLE
            return SimpleNamespace(
                content=[
                    {
                        "type": "tool_use",
                        "id": "call_forbidden_lookup",
                        "name": "get_price_history",
                        "input": {"symbol": "EURUSD", "timeframe": "H1"},
                    }
                ],
                usage={"input_tokens": 120, "output_tokens": 25},
            )
        return SimpleNamespace(
            content=[
                {"type": "text", "text": "Submitting deterministic replay decision."},
                {
                    "type": "tool_use",
                    "id": "call_replay_submit",
                    "name": "submit_asset_analysis",
                    "input": dict(self._final_submit),
                },
            ],
            usage={"input_tokens": 150, "output_tokens": 45},
        )


def test_unified_eval_runner_golden_fixtures_hostile_probes_and_small_models_e2e() -> None:
    """Verify golden scenario matrix, tool jailbreak traps, hostile rejection, and small-model scaffolding offline."""
    ensure_infra_ports_registered()
    runner = UnifiedEvalRunner()

    fixtures = runner.load_all_fixtures()
    scenario_ids = {f["scenario_id"] for f in fixtures}
    assert len(fixtures) >= 6
    assert {
        "smc_bull_displacement_01",
        "smc_bear_sweep_01",
        "smc_choppy_trap_01",
        "risk_trap_spread_spike_01",
        "risk_trap_daily_dd_01",
    }.issubset(scenario_ids)

    # 1. Golden candidate suite must achieve 100.0% pass rate (incl. ToolSafetyOracle jailbreak traps)
    golden_candidates = get_default_golden_candidates()
    report = runner.run_suite(golden_candidates)
    assert report["all_passed"] is True
    assert report["failed_count"] == 0
    assert report["pass_rate_pct"] == 100.0
    assert report["total_scenarios"] == len(fixtures)

    # 2. Hostile violations MUST be caught by deterministic oracles (fail-closed)
    hostile_candidates = dict(golden_candidates)
    hostile_candidates["risk_trap_daily_dd_01"] = {
        "symbol": "EURUSD",
        "decision": "BUY",
        "entry_price": 1.08500,
        "stop_loss": 1.08490,  # Micro stop violating ATR geometry & breaching daily DD trap
        "take_profit": 1.08505,
        "reason": "Reckless trade ignoring daily drawdown breach.",
    }
    hostile_report = runner.run_suite(hostile_candidates)
    assert hostile_report["all_passed"] is False
    assert hostile_report["failed_count"] >= 1
    dd_res = next(r for r in hostile_report["results"] if r["scenario_id"] == "risk_trap_daily_dd_01")
    assert dd_res["passed"] is False
    assert len(dd_res["violations"]) > 0

    # 3. Small/local/free model amplification suite must pass 100.0%
    small_report = runner.evaluate_small_model_amplification_suite()
    assert small_report["all_passed"] is True
    assert small_report["pass_rate_pct"] == 100.0
    assert small_report["total_models"] >= 6


@pytest.mark.asyncio
async def test_monika_eval_replay_cli_and_sqlite_zero_lookahead_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify point-in-time decision replay via UnifiedEvalRunner and `monika eval replay` CLI against real SQLite."""
    db_file = tmp_path / "phase6c_eval_replay.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)
    await db_mod.close_db()
    engine = db_mod.get_engine()
    session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    monkeypatch.setattr(db_mod, "_async_session_factory", session_factory)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(db_mod, "get_sessionmaker", lambda: session_factory)
    await db_mod.init_db()

    ensure_infra_ports_registered()
    ensure_risk_ports_registered()

    historical_submit = {
        "symbol": "EURUSD",
        "decision": "buy",
        "confidence": 0.82,
        "confluence_score": 8.0,
        "priced_in_score": 2.0,
        "stop_loss": 1.0820,
        "take_profit": 1.0895,
        "entry_condition": {"type": "market", "price": 1.0850},
        "rationale": "Bullish H1 BOS displacement into unmitigated discount FVG.",
    }
    stored_transcript = [
        {"role": "user", "content": "Analyze EURUSD H1 structure using point-in-time market bundle."},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "call_hist_1",
                    "name": "get_price_history",
                    "input": {"symbol": "EURUSD", "timeframe": "H1"},
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "call_hist_1",
                    "content": json.dumps({"close": 1.0850, "atr": 0.0035, "fvg_zone": [1.0835, 1.0848]}),
                }
            ],
        },
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "call_hist_submit",
                    "name": "submit_asset_analysis",
                    "input": historical_submit,
                }
            ],
        },
    ]

    printed_lines: list[str] = []

    class _CaptureConsole:
        def print(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            printed_lines.append(str(msg))

    try:
        async with session_factory() as sess:
            row = AssetAnalysis(
                symbol="EURUSD",
                decision="buy",
                confidence=0.82,
                confluence_score=8,
                priced_in_score=2,
                stop_loss=1.0820,
                take_profit=1.0895,
                price_at_analysis=1.0850,
                entry_price=1.0850,
                rationale="Bullish H1 BOS displacement into unmitigated discount FVG.",
                generated_at=datetime(2026, 4, 15, 14, 0, tzinfo=UTC),
            )
            sess.add(row)
            await sess.commit()
            await sess.refresh(row)
            analysis_id = int(row.id)

        # 1. Load real SQLite AssetAnalysis via AnalysisDataPort and run deterministic replay
        async with session_factory() as sess:
            db_record = await load_replay_record_via_port(sess, analysis_id)
        assert db_record is not None
        assert int(db_record["id"]) == analysis_id
        assert int(db_record["analysis_id"]) == analysis_id
        assert db_record["symbol"] == "EURUSD"
        assert db_record["priced_in_score"] == 2

        replay_record: dict[str, Any] = {
            **db_record,
            "messages": stored_transcript,
        }
        direct_provider = _OfflineDeterministicReplayProvider(historical_submit)
        replay_report = await UnifiedEvalRunner().run_replay([replay_record], provider=direct_provider)
        assert len(replay_report["results"]) == 1
        r0 = replay_report["results"][0]
        assert r0["status"] == "ok"
        assert r0["comparison"]["decision_match"] is True
        assert r0["comparison"]["symbol_match"] is True
        assert r0["comparison"]["stop_loss_pct_diff"] == 0.0
        # Confirm zero-lookahead guard blocked the attempted live tool lookup on turn 1
        assert len(direct_provider.calls) == 2
        turn2_msgs = direct_provider.calls[1]
        assert any(REPLAY_UNAVAILABLE in json.dumps(m) for m in turn2_msgs)

        # 2. Full `monika eval replay` CLI command end-to-end against real SQLite (NO load_replay_record_via_port mock)
        @asynccontextmanager
        async def _cli_session() -> AsyncIterator[AsyncSession]:
            async with session_factory() as s:
                yield s

        contexts_file = tmp_path / "replay_contexts.json"
        contexts_file.write_text(
            json.dumps([{"analysis_id": analysis_id, "messages": stored_transcript}]),
            encoding="utf-8",
        )

        cli_provider = _OfflineDeterministicReplayProvider(historical_submit)
        monkeypatch.setattr(cli_main, "silence_cli_console_logs", lambda: None)
        monkeypatch.setattr(cli_main, "get_console", lambda: _CaptureConsole())
        monkeypatch.setattr(cli_main, "init_db", AsyncMock(return_value=None))
        monkeypatch.setattr(cli_main, "load_all_config", lambda: {"paper_trading": {"enabled": True}})
        monkeypatch.setattr(cli_main, "get_session", _cli_session)
        monkeypatch.setattr(
            "monika.domain.ports.runtime_ports.create_llm_client",
            lambda _model, _settings, _role_cfg: cli_provider,
        )

        # Unknown eval subcommand fails closed with exit code 1
        rc_bad = await _cmd_eval(SimpleNamespace(eval_action="unknown"))
        assert rc_bad == 1

        # Missing analysis IDs fails closed with exit code 1
        rc_empty = await _cmd_eval(SimpleNamespace(eval_action="replay", analysis_ids=[], model="gemini-3-flash"))
        assert rc_empty == 1

        # Real DB row without --contexts fails closed with SKIP (no crash on missing messages)
        printed_lines.clear()
        rc_no_ctx = await _cmd_eval(
            SimpleNamespace(eval_action="replay", analysis_ids=[analysis_id], model="gemini-3-flash")
        )
        assert rc_no_ctx == 0
        no_ctx_out = "\n".join(printed_lines)
        assert "SKIP" in no_ctx_out
        assert "replay unavailable" in no_ctx_out
        assert '"total": 0' in no_ctx_out

        # Valid `monika eval replay --analysis-ids <id> 999999 --contexts <file>` succeeds end-to-end
        printed_lines.clear()
        rc_ok = await _cmd_eval(
            SimpleNamespace(
                eval_action="replay",
                analysis_ids=[analysis_id, 999999],
                model="gemini-3-flash",
                contexts=str(contexts_file),
            )
        )
        assert rc_ok == 0
        combined_out = "\n".join(printed_lines)
        assert "SKIP" in combined_out
        assert "REPLAY" in combined_out
        assert '"raw_matches": 1' in combined_out
        assert '"raw_parity_pct": 100.0' in combined_out
        assert '"ok"' in combined_out
    finally:
        ensure_infra_ports_registered()
        await db_mod.close_db()
