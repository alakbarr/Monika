"""Comprehensive coverage tests for chronicle, counterfactuals, decision log, layered memory, and lesson consolidator."""

from __future__ import annotations

import json
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import monika.application.analysis.memory.chronicle_writer as cw_mod
import monika.application.analysis.memory.layered_memory as lm_mod
import monika.application.analysis.memory.lesson_consolidator as lc_mod
import monika.application.analysis.memory.reflector as reflector_mod
import monika.core.primitives.clock as clock
from monika.application.analysis.memory.chronicle_curator import ChronicleCurator
from monika.application.analysis.memory.chronicle_writer import ChronicleWriter
from monika.application.analysis.memory.counterfactual_simulator import CounterfactualSimulator
from monika.application.analysis.memory.decision_log import DecisionLogger
from monika.application.analysis.memory.layered_memory import (
    LayeredMemoryManager,
    compute_ebbinghaus_retention,
)
from monika.application.analysis.memory.lesson_consolidator import (
    auto_promote_high_confidence_rules,
    cluster_lessons_semantically,
    consolidate_lessons_to_playbook,
    enforce_declarative_memory_rule,
    generalize_cross_symbol_lessons,
    promote_lesson_to_playbook,
    prune_playbook_rules,
    record_playbook_rule_outcome,
)
from monika.application.analysis.memory.playbook_ledger import PlaybookLedger, PlaybookState
from monika.application.analysis.memory.playbook_lifecycle import PlaybookLifecycleManager
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.domain.ports.analysis_repository import register_analysis_data_port_factory
from monika.domain.ports.macro_data_port import register_macro_data_port_factory
from monika.domain.ports.memory_store_port import register_memory_store_port_factory
from monika.domain.ports.runtime_ports import (
    register_db_session_scope_factory,
    register_embedding_fn,
    register_llm_client_factory,
)


def _restore_ports() -> None:
    ensure_infra_ports_registered({})


@pytest.mark.asyncio
async def test_chronicle_curator_all_llm_and_fallback_branches(db_session) -> None:
    monday = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(monday)
    try:
        # Constructor exception handled cleanly (90-92)
        def _boom_client(_r: str, _s: Any = None) -> Any:
            raise RuntimeError("no curator client")

        register_llm_client_factory(_boom_client)
        cur_none = ChronicleCurator({})
        assert cur_none._client is None

        ev_old = monday - timedelta(days=40)

        class _CuratorMemPort:
            async def get_chronicle_curation_inputs(self, cutoff: Any) -> dict[str, list[dict[str, Any]]]:
                return {
                    "tactical": [
                        {
                            "id": 10,
                            "event_date": ev_old,
                            "category": "policy_change",
                            "headline": "Tariff shock escalated across EU imports",
                            "narrative": "Full narrative text for policy change",
                            "currencies_affected": "EUR,USD",
                            "severity": "critical",
                        }
                    ],
                    "permanent": [
                        {
                            "id": 1,
                            "event_date": ev_old - timedelta(days=20),
                            "category": "other",
                            "headline": "Resolved regime",
                            "narrative": "Resolved",
                            "currencies_affected": "USD",
                            "severity": "high",
                            "is_ongoing": False,
                        },
                        {
                            "id": 2,
                            "event_date": ev_old - timedelta(days=10),
                            "category": "policy_change",
                            "headline": "Active Tariff Regime",
                            "narrative": "Baseline narrative",
                            "currencies_affected": "USD",
                            "severity": "high",
                            "is_ongoing": True,
                        },
                    ],
                }

            async def apply_chronicle_curation(self, **kw: Any) -> dict[str, int]:
                return {
                    "merged": len(kw["merges"]),
                    "created": len(kw["creates"]),
                    "retired": len(kw["retire_ids"]),
                }

        register_memory_store_port_factory(lambda _s: _CuratorMemPort())

        # Markdown-fenced valid JSON covering CREATE_NEW with 'Z' & invalid date + RETIRE
        llm_payload = json.dumps(
            {
                "proposals": [
                    {
                        "action": "create_new",
                        "target_existing_chronicle_id": None,
                        "event_date": "2026-04-01T12:00:00Z",
                        "category": "policy_change",
                        "headline": "Milestone Z",
                        "narrative": "Milestone with Z suffix.",
                        "currencies_affected": "USD",
                        "severity": "high",
                        "is_ongoing": False,
                        "rationale": "r1",
                    },
                    {
                        "action": "create_new",
                        "target_existing_chronicle_id": None,
                        "event_date": "not-a-valid-iso-date",
                        "category": "geopolitical",
                        "headline": "Milestone fallback date",
                        "narrative": "Bad ISO string triggers fallback date.",
                        "currencies_affected": "XAUUSD",
                        "severity": "high",
                        "is_ongoing": True,
                        "rationale": "r2",
                    },
                    {
                        "action": "retire",
                        "target_existing_chronicle_id": None,
                        "event_date": "2026-04-01T00:00:00Z",
                        "category": "policy_change",
                        "headline": "Retire noise",
                        "narrative": "Transient.",
                        "currencies_affected": "MACRO",
                        "severity": "high",
                        "is_ongoing": False,
                        "rationale": "r3",
                    },
                ],
                "processed_tactical_ids": [10],
                "synthesis_summary": "ok",
            }
        )
        fenced_client = MagicMock(generate=AsyncMock(return_value=SimpleNamespace(text=f"```json\n{llm_payload}\n```")))
        register_llm_client_factory(lambda _r, _s=None: fenced_client)
        cur_ok = ChronicleCurator({})
        res_llm = await cur_ok.consolidate_matured_tactical_events(db_session, force=True)
        assert res_llm["status"] == "success" and res_llm["stats"]["created"] == 2

        # Opening fence without closing ``` (204->206 False branch)
        unclosed_client = MagicMock(
            generate=AsyncMock(
                return_value=SimpleNamespace(
                    text='```json\n{"proposals": [], "processed_tactical_ids": [], "synthesis_summary": "ok"}'
                )
            )
        )
        register_llm_client_factory(lambda _r, _s=None: unclosed_client)
        assert (await ChronicleCurator({}).consolidate_matured_tactical_events(db_session, force=True))[
            "status"
        ] == "success"

        # Bad fenced JSON triggers parse failure -> deterministic fallback matching active permanent regime (237-247)
        bad_client = MagicMock(generate=AsyncMock(return_value=SimpleNamespace(text="```json\n{bad json\n```")))
        register_llm_client_factory(lambda _r, _s=None: bad_client)
        cur_fb = ChronicleCurator({})
        res_fb = await cur_fb.consolidate_matured_tactical_events(db_session, force=True)
        assert res_fb["status"] == "success" and res_fb["stats"]["merged"] == 1
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_chronicle_writer_full_edge_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_session) -> None:
    now = datetime(2026, 6, 8, 9, 0, tzinfo=timezone.utc)  # Monday
    clock.set_simulated_now(now)
    writer = ChronicleWriter({})
    try:
        # 1. maybe_record_news_event guards, None port, and similarity dedup
        assert (
            await writer.maybe_record_news_event(db_session, SimpleNamespace(impact="LOW", title="Low", summary="x"))
            is None
        )
        assert (
            await writer.maybe_record_news_event(
                db_session, SimpleNamespace(impact="HIGH", title="Retail store", summary="Local coupon")
            )
            is None
        )
        register_memory_store_port_factory(lambda _s: None)
        assert (
            await writer.maybe_record_news_event(
                db_session,
                SimpleNamespace(
                    id=1,
                    impact="BREAKING",
                    title="Tariff shock",
                    summary="S",
                    published_at=now,
                    fetched_at=now,
                    currency_tags="USD",
                ),
            )
            is None
        )

        class _DedupPort:
            def __init__(self, headlines: list[dict[str, Any]] | None = None) -> None:
                self._headlines = headlines or [{"id": 7, "headline": "US announces major tariff shock"}]

            async def list_chronicles(self, **kw: Any) -> list[dict[str, Any]]:
                return self._headlines

            async def create_chronicle_entry(self, payload: dict[str, Any]) -> dict[str, Any]:
                return {**payload, "id": 88}

        register_memory_store_port_factory(lambda _s: _DedupPort())
        dup = await writer.maybe_record_news_event(
            db_session,
            SimpleNamespace(
                id=2,
                impact="BREAKING",
                title="US announces major tariff shock",
                summary="Tariff escalation",
                published_at=now,
                fetched_at=now,
                currency_tags="USD",
            ),
        )
        assert dup is not None and dup.id == 7

        register_memory_store_port_factory(
            lambda _s: _DedupPort([{"id": 9, "headline": "Completely unrelated gold headline"}])
        )
        created_nw = await writer.maybe_record_news_event(
            db_session,
            SimpleNamespace(
                id=3,
                impact="BREAKING",
                title="Tariff shock",
                summary="New tariff",
                published_at=now,
                fetched_at=now,
                currency_tags="USD",
            ),
        )
        assert created_nw is not None and created_nw.id == 88

        # 2. maybe_record_regime_shift missing brief, same regime, duplicate, and port errors
        assert await writer.maybe_record_regime_shift(db_session, None, None) is None
        assert (
            await writer.maybe_record_regime_shift(
                db_session,
                SimpleNamespace(macro_regime="RISK_OFF", risk_sentiment="NEG"),
                SimpleNamespace(macro_regime="RISK_OFF"),
            )
            is None
        )

        class _ShiftPort:
            def __init__(self, same_head: str | None, fail_resolve: bool = False) -> None:
                self.same_head = same_head
                self.fail_resolve = fail_resolve

            async def auto_resolve_tactical_chronicles(self, **kw: Any) -> None:
                if self.fail_resolve:
                    raise RuntimeError("auto resolve fail")

            async def get_recent_regime_shift_headline(self, since: Any) -> str | None:
                if self.fail_resolve:
                    raise RuntimeError("headline fail")
                return self.same_head

            async def create_chronicle_entry(self, payload: dict[str, Any]) -> dict[str, Any]:
                return payload

        register_memory_store_port_factory(lambda _s: _ShiftPort("Macro Regime Shift: BULL -> BEAR", fail_resolve=True))
        assert (
            await writer.maybe_record_regime_shift(
                db_session,
                SimpleNamespace(id=2, macro_regime="BEAR", risk_sentiment="NEG", generated_at=now, confidence=0.8),
                SimpleNamespace(macro_regime="BULL"),
            )
            is not None
        )
        register_memory_store_port_factory(
            lambda _s: _ShiftPort("Macro Regime Shift: BULL -> BEAR", fail_resolve=False)
        )
        assert (
            await writer.maybe_record_regime_shift(
                db_session,
                SimpleNamespace(id=2, macro_regime="BEAR", risk_sentiment="NEG", generated_at=now, confidence=0.8),
                SimpleNamespace(macro_regime="BULL"),
            )
            is None
        )

        # 3. sync_macro_reality_from_file, seed_historical_macro_milestones, seed_bootstrap_chronicles_if_empty
        custom_macro = tmp_path / "MACRO_REALITY.md"
        custom_macro.write_text("Kevin Warsh", encoding="utf-8")
        register_memory_store_port_factory(lambda _s: None)
        assert (
            await writer.maybe_record_regime_shift(
                db_session,
                SimpleNamespace(id=3, macro_regime="BEAR", risk_sentiment="NEG", generated_at=now, confidence=0.8),
                SimpleNamespace(macro_regime="BULL"),
            )
            is None
        )
        assert await writer.sync_macro_reality_from_file(db_session, file_path=str(custom_macro)) == 0
        assert await writer.seed_bootstrap_chronicles_if_empty(db_session) == 0
        monkeypatch.setattr(cw_mod, "resolve_config_path", lambda _name: tmp_path / "missing.json")
        assert await writer.seed_historical_macro_milestones(db_session) == 0

        dir_mile = tmp_path / "mile_dir"
        dir_mile.mkdir()
        monkeypatch.setattr(cw_mod, "resolve_config_path", lambda _name: dir_mile)
        assert await writer.seed_historical_macro_milestones(db_session) == 0

        good_mile = tmp_path / "milestones.json"
        good_mile.write_text('[{"headline":"m"}]', encoding="utf-8")
        monkeypatch.setattr(cw_mod, "resolve_config_path", lambda _name: good_mile)

        class _ZeroSeedPort:
            async def seed_historical_chronicles(self, milestones: Any, now: Any) -> int:
                return 0

            async def upsert_verified_regimes(self, regimes: Any, now: Any) -> int:
                raise RuntimeError("upsert err")

        register_memory_store_port_factory(lambda _s: _ZeroSeedPort())
        assert await writer.seed_historical_macro_milestones(db_session) == 0
        assert await writer.sync_macro_reality_from_file(db_session, file_path=str(custom_macro)) == 0
        assert await writer.seed_bootstrap_chronicles_if_empty(db_session) == 0

        # Error in count_chronicles (360-362)
        class _BoomCountPort:
            async def count_chronicles(self) -> int:
                raise RuntimeError("count err")

        register_memory_store_port_factory(lambda _s: _BoomCountPort())
        assert await writer.seed_bootstrap_chronicles_if_empty(db_session) == 0

        # 4. get_chronicle_context, get_chronicle_for_symbol, get_condensed_chronicle_bullets, get_macro_state_summary
        class _EmptyChronPort:
            async def list_chronicles(self, **kw: Any) -> list[dict[str, Any]]:
                return []

            async def count_chronicles(self) -> int:
                return 0

            async def upsert_verified_regimes(self, regimes: Any, now: Any) -> int:
                return 0

            async def seed_historical_chronicles(self, m: Any, now: Any) -> int:
                return 0

        register_memory_store_port_factory(lambda _s: _EmptyChronPort())
        assert "No extraordinary structural" in await writer.get_chronicle_context(db_session)
        assert "No specific macro chronicle" in await writer.get_chronicle_for_symbol(db_session, "EURUSD")
        assert await writer.get_condensed_chronicle_bullets(db_session, symbol="EURUSD") == ""
        assert await writer.get_macro_state_summary(db_session) == ""

        class _RichChronPort:
            async def list_chronicles(self, **kw: Any) -> list[dict[str, Any]]:
                return [
                    {
                        "event_date": now,
                        "category": "geopolitical",
                        "headline": "Event 0 CHF unrelated",
                        "narrative": "",
                        "currencies_affected": "CHF",
                        "severity": "medium",
                        "is_ongoing": False,
                    },
                    {
                        "event_date": now,
                        "category": "geopolitical",
                        "headline": "Event 1 EUR",
                        "narrative": "Short",
                        "currencies_affected": "EUR,USD",
                        "severity": "high",
                        "is_ongoing": True,
                    },
                    {
                        "event_date": now,
                        "category": "policy_change",
                        "headline": "Event 2 JPY only",
                        "narrative": "",
                        "currencies_affected": "USD",
                        "severity": "critical",
                        "is_ongoing": False,
                    },
                    {
                        "event_date": now,
                        "category": "policy_change",
                        "headline": "Event 3 EUR long",
                        "narrative": "Very detailed long macro narrative extending well beyond twenty chars.",
                        "currencies_affected": "EUR,USD",
                        "severity": "high",
                        "is_ongoing": True,
                    },
                ]

        register_memory_store_port_factory(lambda _s: _RichChronPort())
        ctx_rich = await writer.get_chronicle_context(db_session)
        assert "Event 1 EUR" in ctx_rich
        sym_rich = await writer.get_chronicle_for_symbol(db_session, "EURUSD", limit=1)
        assert "Event 1 EUR" in sym_rich
        sym_all = await writer.get_chronicle_for_symbol(db_session, "EURUSD", limit=10)
        assert "Event 3 EUR long" in sym_all
        assert "Event 1 EUR" in await writer.get_condensed_chronicle_bullets(db_session, symbol="XAGAUD")

        class _NoMatchBulletPort:
            async def list_chronicles(self, **kw: Any) -> list[dict[str, Any]]:
                return [
                    {
                        "event_date": now,
                        "category": "macro",
                        "headline": "ZZZ mismatch item",
                        "currencies_affected": "ZZZ",
                        "is_ongoing": True,
                    }
                ]

        register_memory_store_port_factory(lambda _s: _NoMatchBulletPort())
        assert "ZZZ mismatch item" in await writer.get_condensed_chronicle_bullets(db_session, symbol="CHFJPY")
        register_memory_store_port_factory(lambda _s: _RichChronPort())
        assert "GEOPOLITICAL" in await writer.get_macro_state_summary(db_session)

        import monika.application.protocol.context_coherence as cc_mod

        monkeypatch.setattr(cc_mod, "get_base_quote_tags", lambda _s: (_ for _ in ()).throw(RuntimeError("tags err")))
        assert await writer.get_condensed_chronicle_bullets(db_session, symbol="EURUSD") != ""
        monkeypatch.undo()

        # Exception in get_macro_state_summary (492-493) + maintain_weekly/lifecycle
        def _boom_mem(_s: Any) -> Any:
            raise RuntimeError("chron boom")

        register_memory_store_port_factory(_boom_mem)
        assert await writer.get_macro_state_summary(db_session) == ""
        res_err = await writer.maintain_weekly_chronicle_consolidation(db_session, force=True, as_of=now)
        assert res_err["status"] == "error"

        register_memory_store_port_factory(lambda _s: _ShiftPort(None, fail_resolve=True))
        await writer.maintain_chronicle_lifecycle(db_session, as_of=now - timedelta(days=1))
        register_memory_store_port_factory(lambda _s: None)
        await writer.maintain_chronicle_lifecycle(db_session, as_of=now - timedelta(days=1))
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_counterfactual_simulator_full_replay_branches(tmp_path: Path, db_session) -> None:
    lm = PlaybookLifecycleManager(str(tmp_path / "cf_pb"))
    ledger = PlaybookLedger(str(tmp_path / "cf_pb"))
    sim = CounterfactualSimulator({}, lifecycle_manager=lm, ledger=ledger)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)

    try:
        # 1. simulate_candidate: 0 reflections & <5 trades reflection fallback
        class _EmptyPorts:
            async def get_paper_trades(self, **kw: Any) -> list[dict[str, Any]]:
                return []

            async def get_recent_reflections(self, **kw: Any) -> list[dict[str, Any]]:
                return []

        register_analysis_data_port_factory(lambda _s: _EmptyPorts())
        register_memory_store_port_factory(lambda _s: _EmptyPorts())
        r0 = await sim.simulate_candidate(db_session, "pb0", "EURUSD")
        assert r0["sample_size"] == 0 and r0["promoted"] is False

        class _ReflFallbackPorts:
            async def get_paper_trades(self, **kw: Any) -> list[dict[str, Any]]:
                return []

            async def get_recent_reflections(self, **kw: Any) -> list[dict[str, Any]]:
                return [{"outcome_pnl_usd": 120.0}, {"outcome_pnl_usd": 80.0}]

        register_analysis_data_port_factory(lambda _s: _ReflFallbackPorts())
        register_memory_store_port_factory(lambda _s: _ReflFallbackPorts())
        r_fb = await sim.simulate_candidate(db_session, "pb_fb", "EURUSD")
        assert r_fb["sample_size"] == 2 and r_fb["promoted"] is True

        # 2. simulate_single_trade_counterfactual: missing, no bars, trailing stop BUY & SELL, fixed SL/TP BUY & SELL
        class _TradeReplayPort:
            def __init__(self, scenario: str) -> None:
                self.scenario = scenario

            async def get_trade_or_position_for_counterfactual(self, trade_id: int) -> dict[str, Any]:
                if self.scenario == "missing":
                    return {}
                if self.scenario == "pos_sell":
                    return {
                        "trade": None,
                        "position": {
                            "symbol": "UNKNOWN",
                            "direction": "SELL",
                            "entry_price": 1.1000,
                            "sl": 1.1050,
                            "tp": 1.0900,
                            "exit_price": 1.1040,
                            "volume": 0.1,
                            "pnl": -40.0,
                            "opened_at": now - timedelta(hours=5),
                            "closed_at": now,
                        },
                    }
                return {
                    "trade": {
                        "symbol": "XYZJPY",
                        "direction": "BUY",
                        "entry_price": 150.0,
                        "stop_loss": 149.5,
                        "take_profit": 151.0,
                        "exit_price": 149.5,
                        "lot_size": 0.1,
                        "exit_reason": "sl",
                        "opened_at": now - timedelta(hours=5),
                        "closed_at": now,
                    },
                    "position": None,
                }

            async def get_ohlcv_bars_window(self, *a: Any, **kw: Any) -> list[dict[str, Any]]:
                if self.scenario == "buy_no_bars":
                    return []
                if self.scenario == "buy_trail_hit":
                    return [
                        {"high": 150.5, "low": 149.9, "close": 150.2},
                        {"high": 150.6, "low": 149.0, "close": 149.2},
                    ]
                if self.scenario == "pos_sell":
                    return [
                        {"high": 1.1010, "low": 1.0950, "close": 1.0960},
                        {"high": 1.1055, "low": 1.0980, "close": 1.1045},
                    ]
                if self.scenario == "buy_sl_saved_tp":
                    return [
                        {"high": 150.2, "low": 149.4, "close": 149.6},
                        {"high": 151.3, "low": 149.6, "close": 151.1},
                    ]
                if self.scenario == "buy_sl_saved_open":
                    return [{"high": 150.2, "low": 149.4, "close": 149.8}]
                if self.scenario == "buy_still_sl":
                    return [{"high": 150.0, "low": 148.5, "close": 148.6}]
                if self.scenario == "buy_same_outcome":
                    return [{"high": 150.2, "low": 149.8, "close": 150.0}]
                return []

            async def get_closed_positions(self, limit: int = 50) -> list[dict[str, Any]]:
                return [{"pnl_usd": 100.0}, {"pnl_pct": -1.5}, {}, {"pnl_usd": 50.0}]

        for scen, kwargs in (
            ("missing", {}),
            ("buy_no_bars", {}),
            ("buy_trail_hit", {"trailing_stop_atr_mult": 0.5}),
            ("pos_sell", {"trailing_stop_atr_mult": 0.5}),
            ("pos_sell", {"sl_pips_delta": 20.0, "tp_pips_delta": 10.0}),
            ("buy_sl_saved_tp", {"sl_pips_delta": 20.0, "tp_pips_delta": 10.0}),
            ("buy_sl_saved_open", {"sl_pips_delta": 20.0, "tp_pips_delta": 50.0}),
            ("buy_still_sl", {"sl_pips_delta": 10.0}),
            ("buy_same_outcome", {"sl_pips_delta": 10.0}),
        ):
            register_analysis_data_port_factory(lambda _s, sc=scen: _TradeReplayPort(sc))
            res_t = await sim.simulate_single_trade_counterfactual(db_session, 1, **kwargs)
            assert res_t["status"] in ("error", "success")

        # Missing opened_at + held trailing stops on BUY and SELL without new high/low update
        class _NoTimePort(_TradeReplayPort):
            async def get_trade_or_position_for_counterfactual(self, trade_id: int) -> dict[str, Any]:
                return {
                    "trade": {
                        "symbol": "XYZJPY",
                        "direction": "BUY",
                        "entry_price": 150.0,
                        "stop_loss": 149.5,
                        "take_profit": 151.0,
                        "exit_price": 150.0,
                        "lot_size": 0.1,
                        "exit_reason": "unknown",
                        "opened_at": None,
                        "closed_at": None,
                    },
                    "position": None,
                }

        register_analysis_data_port_factory(lambda _s: _NoTimePort("missing"))
        assert (await sim.simulate_single_trade_counterfactual(db_session, 1))["counterfactual"][
            "outcome"
        ] == "unchanged"

        class _BuyFlatPort(_TradeReplayPort):
            async def get_ohlcv_bars_window(self, *a: Any, **kw: Any) -> list[dict[str, Any]]:
                return [{"high": 149.9, "low": 149.5, "close": 149.7}]

        register_analysis_data_port_factory(lambda _s: _BuyFlatPort("buy_same_outcome"))
        assert (await sim.simulate_single_trade_counterfactual(db_session, 1, trailing_stop_atr_mult=5.0))[
            "counterfactual"
        ]["outcome"] == "TRAILING_STOP_HELD"

        class _SellHeldPort(_TradeReplayPort):
            async def get_ohlcv_bars_window(self, *a: Any, **kw: Any) -> list[dict[str, Any]]:
                return [{"high": 1.1005, "low": 1.1001, "close": 1.1003}]

        register_analysis_data_port_factory(lambda _s: _SellHeldPort("pos_sell"))
        assert (await sim.simulate_single_trade_counterfactual(db_session, 2, trailing_stop_atr_mult=5.0))[
            "counterfactual"
        ]["outcome"] == "TRAILING_STOP_HELD"

        # Explicit SELL SL hit & SELL TP hit via position
        class _SellFixedPort(_TradeReplayPort):
            def __init__(self, bars: list[dict[str, Any]]) -> None:
                super().__init__("pos_sell")
                self._bars = bars

            async def get_ohlcv_bars_window(self, *a: Any, **kw: Any) -> list[dict[str, Any]]:
                return self._bars

        register_analysis_data_port_factory(
            lambda _s: _SellFixedPort(
                [{"high": 1.1060, "low": 1.0950, "close": 1.1050}, {"high": 1.1080, "low": 1.0990, "close": 1.1070}]
            )
        )
        assert (await sim.simulate_single_trade_counterfactual(db_session, 2, sl_pips_delta=10.0))["counterfactual"][
            "outcome"
        ] == "STILL_HIT_SL"
        register_analysis_data_port_factory(
            lambda _s: _SellFixedPort([{"high": 1.1055, "low": 1.0880, "close": 1.0890}])
        )
        assert (await sim.simulate_single_trade_counterfactual(db_session, 2, sl_pips_delta=20.0, tp_pips_delta=0.0))[
            "counterfactual"
        ]["outcome"] == "SL_SAVED_AND_TP_HIT"

        # 3. replay_portfolio_sizing
        register_analysis_data_port_factory(lambda _s: _TradeReplayPort("missing"))
        rep_port = await sim.replay_portfolio_sizing(db_session, target_risk_pct=0.5)
        assert rep_port["trades_replayed"] == 4
    finally:
        _restore_ports()


@pytest.mark.asyncio
async def test_decision_log_and_layered_memory_and_lesson_consolidator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_session
) -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        # --- DecisionLogger ---
        rollback_mock = AsyncMock()
        fake_session = SimpleNamespace(rollback=rollback_mock)
        register_memory_store_port_factory(lambda _s: None)
        register_analysis_data_port_factory(lambda _s: None)
        assert await DecisionLogger.log_decision(fake_session, 1, "EURUSD", "BUY", 0.8, 9, "ok") is None
        assert await DecisionLogger.log_paper_whatif(fake_session, 1, "EURUSD", "WAIT", 0.5, 6, "r", "x" * 60) is None
        assert await DecisionLogger.get_global_lessons(fake_session, "EURUSD") == []
        assert await DecisionLogger.get_recent_lessons(fake_session, "EURUSD") == {
            "real_trades": [],
            "paper_whatifs": [],
        }

        class _DLMemPort:
            def __init__(self, new_id: int | None = 55) -> None:
                self._new_id = new_id

            async def create_decision_reflection(self, p: dict[str, Any]) -> int | None:
                return self._new_id

            async def index_reflection_fts(self, rid: int, custom_text: Any = None) -> bool:
                raise RuntimeError("fts err")

            async def get_recent_reflections(self, **kw: Any) -> list[dict[str, Any]]:
                return [
                    {
                        "symbol": "EURUSD",
                        "lesson_tags": '["sl_too_tight"]',
                        "decision": "BUY",
                        "confidence": 0.8,
                        "was_profitable": False,
                        "process_was_sound": True,
                        "outcome_process_classification": "good_process_bad_outcome",
                        "reflection_text": "bad",
                        "next_trade_adjustment": "adj",
                    },
                    {
                        "symbol": "EURUSD",
                        "lesson_tags": '["sl_too_tight"]',
                        "is_paper_whatif": True,
                        "decision": "WAIT",
                        "whatif_reason": "w",
                    },
                    {"symbol": "GBPUSD", "lesson_tags": "{bad-json", "specific_lesson": "bad"},
                    {"symbol": "XAUUSD", "lesson_tags": '["sl_too_tight"]', "specific_lesson": "widen stop"},
                    {"symbol": "USDJPY", "lesson_tags": '["late_entry"]', "specific_lesson": "wait pullback"},
                ]

        register_memory_store_port_factory(lambda _s: _DLMemPort(new_id=None))
        assert await DecisionLogger.log_decision(fake_session, 1, "EURUSD", "BUY", 0.8, 9, "ok") is None
        register_memory_store_port_factory(lambda _s: _DLMemPort(new_id=55))
        assert await DecisionLogger.log_decision(fake_session, 1, "EURUSD", "BUY", 0.8, 9, "ok") == 55
        rec_dl = await DecisionLogger.get_recent_lessons(fake_session, "EURUSD")
        assert len(rec_dl["real_trades"]) == 3 and len(rec_dl["paper_whatifs"]) == 1
        assert (
            await DecisionLogger.log_paper_whatif(fake_session, 1, "EURUSD", "WAIT", 0.5, 6, "r", "short reason") == 55
        )
        gl = await DecisionLogger.get_global_lessons(fake_session, "EURUSD", limit=1)
        assert len(gl) == 1 and gl[0]["symbol"] == "XAUUSD"

        def _err_mem(_s: Any) -> Any:
            raise RuntimeError("dl boom")

        register_memory_store_port_factory(_err_mem)
        assert await DecisionLogger.log_decision(fake_session, 1, "EURUSD", "BUY", 0.8, 9, "ok") is None
        assert await DecisionLogger.log_paper_whatif(fake_session, 1, "EURUSD", "WAIT", 0.5, 6, "r", "why") is None
        res_gl_err = await DecisionLogger.get_recent_lessons(fake_session, "EURUSD")
        assert res_gl_err == {"real_trades": [], "paper_whatifs": []}
        assert rollback_mock.await_count >= 2

        # --- LayeredMemoryManager + Ebbinghaus ---
        assert compute_ebbinghaus_retention(None) == 0.50
        assert (
            compute_ebbinghaus_retention(
                datetime(2026, 5, 31, 0, 0), stability_days=-5.0, now_dt=datetime(2026, 6, 1, 0, 0)
            )
            > 0.0
        )

        LayeredMemoryManager.reset_identity_cache()
        mgr = LayeredMemoryManager({})
        monkeypatch.setattr(lm_mod, "resolve_config_path", lambda _n: tmp_path / "no_soul.md")
        assert mgr.get_identity() == ""
        LayeredMemoryManager.reset_identity_cache()
        bad_soul = tmp_path / "dir_soul.md"
        bad_soul.mkdir()
        monkeypatch.setattr(lm_mod, "resolve_config_path", lambda _n: bad_soul)
        assert mgr.get_identity() == ""
        LayeredMemoryManager.reset_identity_cache()
        good_soul = tmp_path / "TRADING_SOUL.md"
        good_soul.write_text("SOUL CONTENT", encoding="utf-8")
        monkeypatch.setattr(lm_mod, "resolve_config_path", lambda _n: good_soul)
        assert "SOUL" in mgr.get_identity()
        assert "SOUL" in mgr.get_identity()  # cached _SOUL_CACHE hit (94->105)

        # get_symbol_memory: session_search fallback non-list/async, reflections empty vs empty-text, trades/neg/playbook errs
        class _FakeSearch:
            async def get_symbol_precedents_hybrid(self, *a: Any, **kw: Any):
                return []

            async def get_symbol_precedents(self, *a: Any, **kw: Any):
                return "not-a-list"

        setattr(mgr, "session_search", _FakeSearch())
        assert isinstance(await mgr.get_symbol_memory(None, "EURUSD", regime=None), str)

        # Sync get_symbol_precedents (hasattr hybrid False) & error path (203-204)
        setattr(mgr, "session_search", SimpleNamespace(get_symbol_precedents=lambda *_a, **_kw: []))
        assert isinstance(await mgr.get_symbol_memory(None, "EURUSD", regime=None), str)

        class _ErrHybridSearch:
            async def get_symbol_precedents_hybrid(self, *a: Any, **kw: Any):
                raise RuntimeError("hybrid fail")

        setattr(mgr, "session_search", _ErrHybridSearch())
        assert isinstance(await mgr.get_symbol_memory(None, "EURUSD", regime=None), str)

        # Sync get_symbol_precedents returning dict with pnl=None + get_macro_regime_memory
        class _FakeSearch2:
            async def get_symbol_precedents_hybrid(self, *a: Any, **kw: Any):
                return [
                    {
                        "timestamp": "2026-06-01T00:00:00",
                        "stage": "whatif",
                        "decision": "BUY",
                        "confidence": 0.7,
                        "pnl": None,
                        "pnl_unit": "USD",
                        "content": "no pnl precedent",
                    }
                ]

        setattr(mgr, "session_search", _FakeSearch2())
        sym_none_pnl = await mgr.get_symbol_memory(None, "EURUSD")
        assert "no pnl precedent" in sym_none_pnl
        assert "MACRO_REGIME" in await mgr.get_macro_regime_memory(None)

        # Session memory errors + _detect_regime USD_STRENGTHENING & VIX_CRISIS & MACRO_REALITY file fallback
        class _LayeredAnaPort:
            async def get_paper_trades(self, **kw: Any):
                raise RuntimeError("trades err")

            async def get_latest_pattern_screening(self, sym: str):
                return {"confidence": "low"}

            async def get_latest_fundamental_brief(self):
                return {"macro_regime": "RISK_ON", "risk_sentiment": "BULL"}

            async def get_open_positions(self):
                raise RuntimeError("open pos err")

        class _LayeredMacroPort:
            async def get_latest_dxy(self, limit: int = 5):
                return [{"close": 105.0}, {"close": 103.0}, {"close": 100.0}]

            async def get_latest_vix(self):
                return {"close": 35.0}

        class _LayeredMemPort:
            async def get_recent_reflections(self, **kw: Any):
                return [
                    {
                        "specific_lesson": "",
                        "alpha_lesson": "",
                        "reflection_text": "",
                        "next_trade_adjustment": "widen SL",
                    },
                    {
                        "specific_lesson": None,
                        "alpha_lesson": None,
                        "reflection_text": "",
                        "next_trade_adjustment": None,
                    },
                ]

            async def list_chronicles(self, **kw: Any):
                return []

            async def count_chronicles(self) -> int:
                return 0

            async def upsert_verified_regimes(self, r: Any, n: Any) -> int:
                return 0

            async def seed_historical_chronicles(self, m: Any, n: Any) -> int:
                return 0

            async def get_candidate_lessons(self, **kw: Any):
                raise RuntimeError("lessons err")

        register_analysis_data_port_factory(lambda _s: _LayeredAnaPort())
        register_macro_data_port_factory(lambda _s: _LayeredMacroPort())
        register_memory_store_port_factory(lambda _s: _LayeredMemPort())
        with monkeypatch.context() as mp:
            mp.setattr(lm_mod, "resolve_config_path", lambda _n: tmp_path / "missing_macro.md")
            assert "REGIME:" in await mgr.get_stable_core_memory(db_session)
            mp.setattr(lm_mod, "resolve_config_path", lambda _n: bad_soul)
            assert "REGIME:" in await mgr.get_stable_core_memory(db_session)
        assert await mgr.get_volatile_portfolio_memory(None) == "PORTFOLIO_HEAT: 0 open positions"
        stable_core = await mgr.get_stable_core_memory(db_session)
        assert "USD_STRENGTHENING" in stable_core and "VIX_CRISIS" in stable_core
        assert "0 open positions" in await mgr.get_volatile_portfolio_memory(db_session)
        assert "REGIME:" in await mgr.get_core_memory(db_session)
        assert "widen SL" in await mgr.get_symbol_memory(db_session, "EURUSD")

        # Empty reflections, positive win rate, high pattern screening, domain lessons, negative constraints, open positions
        class _RichSymAnaPort:
            async def get_paper_trades(self, **kw: Any):
                return [{"pnl_pct": 1.5}, {"pnl_pct": -0.5}] if kw.get("status") == "closed" else [{"symbol": "XAUUSD"}]

            async def get_latest_pattern_screening(self, sym: str):
                return {"confidence": "high", "overall_bias": "bullish"}

            async def get_latest_fundamental_brief(self):
                return {"macro_regime": "RISK_ON", "risk_sentiment": "BULL"}

            async def get_open_positions(self):
                return [{"symbol": "EURUSD"}]

        class _RichSymMemPort:
            async def get_recent_reflections(self, **kw: Any):
                return []

            async def list_chronicles(self, **kw: Any):
                raise RuntimeError("geo fail")

            async def get_candidate_lessons(self, **kw: Any):
                return [
                    {"lesson_text": "", "symbol": "EURUSD", "promoted_at": now},
                    {"lesson_text": "Repeated", "symbol": "ALL", "promoted_at": now},
                    {"lesson_text": "Repeated", "symbol": "EURUSD", "promoted_at": now},
                    {"lesson_text": "Decayed", "symbol": "EURUSD", "promoted_at": now - timedelta(days=500)},
                ]

        import monika.application.analysis.memory.negative_constraint_generator as ncg_lm_mod
        import monika.application.analysis.recursive_harness.service as hs_lm_mod

        register_analysis_data_port_factory(lambda _s: _RichSymAnaPort())
        register_memory_store_port_factory(lambda _s: _RichSymMemPort())
        with monkeypatch.context() as mp:
            mp.setattr(
                hs_lm_mod,
                "get_harness_service",
                lambda **_kw: SimpleNamespace(
                    library=SimpleNamespace(
                        format_domain_lessons_for_prompt_async=AsyncMock(return_value="Domain lessons")
                    )
                ),
            )
            mp.setattr(
                ncg_lm_mod.NegativeConstraintGenerator,
                "generate_negative_constraints_from_losses",
                AsyncMock(return_value=["- [DO NOT] chase extended bars"]),
            )
            rich_mem = await mgr.get_symbol_memory(db_session, "EURUSD")
            assert "Win rate: 50%" in rich_mem and "Pattern Consensus: BULLISH" in rich_mem
            mp.setattr(
                hs_lm_mod,
                "get_harness_service",
                lambda **_kw: SimpleNamespace(
                    library=SimpleNamespace(
                        format_domain_lessons_for_prompt_async=AsyncMock(side_effect=RuntimeError("exp boom"))
                    )
                ),
            )
            mp.setattr(
                ncg_lm_mod.NegativeConstraintGenerator,
                "generate_negative_constraints_from_losses",
                AsyncMock(return_value=[]),
            )
            assert isinstance(await mgr.get_symbol_memory(db_session, "EURUSD"), str)
            mp.setattr(
                ncg_lm_mod.NegativeConstraintGenerator,
                "generate_negative_constraints_from_losses",
                AsyncMock(side_effect=RuntimeError("ncg boom")),
            )
            assert isinstance(await mgr.get_symbol_memory(db_session, "EURUSD"), str)
        assert "2 open: EURUSD, XAUUSD" in await mgr.get_volatile_portfolio_memory(db_session)
        assert "REGIME:" in await mgr.get_stable_core_memory(db_session)

        # get_symbol_memory outer exception on port lookup with STALE playbook so pb_mem is empty (320->325)
        monkeypatch.setenv("MONIKA_RUNTIME_DATA_DIR", str(tmp_path / "rt_lm"))
        fsm_lm = PlaybookLifecycleManager()
        fsm_lm.register_playbook("eurusd", state=PlaybookState.STALE)
        assert await mgr.get_playbook_memory("EURUSD") == ""
        with monkeypatch.context() as mp:
            import monika.application.analysis.memory.progressive_loader as pl_ldr_mod

            mp.setattr(pl_ldr_mod.ProgressiveMemoryLoader, "get_level1_playbook", lambda _self, _sym: "")
            assert await mgr.get_playbook_memory("ZZZZZZ") == ""
        assert isinstance(await mgr.get_symbol_memory(db_session, "EURUSD"), str)

        import monika.application.analysis.memory.chronicle_writer as cw_lm_mod

        with monkeypatch.context() as mp:
            mp.setattr(
                cw_lm_mod.ChronicleWriter, "get_macro_state_summary", AsyncMock(side_effect=RuntimeError("cw boom"))
            )
            assert isinstance(await mgr._detect_regime(db_session), str)

        def _boom_all(_s: Any) -> Any:
            raise RuntimeError("outer err")

        register_memory_store_port_factory(_boom_all)
        register_macro_data_port_factory(_boom_all)
        setattr(mgr, "session_search", SimpleNamespace(get_symbol_precedents=lambda *_a, **_kw: []))
        assert await mgr.get_symbol_memory(db_session, "EURUSD", regime="TREND") == ""
        with monkeypatch.context() as mp:
            mp.setattr(mgr, "get_playbook_memory", AsyncMock(return_value="<pb>rule</pb>"))
            assert "<pb>rule</pb>" in await mgr.get_symbol_memory(db_session, "EURUSD", regime="TREND")
        assert await mgr._detect_regime(db_session) == "USD_NEUTRAL"

        with monkeypatch.context() as mp:
            import monika.application.analysis.memory.playbook_lifecycle as pl_lm_mod

            mp.setattr(
                pl_lm_mod, "PlaybookLifecycleFSM", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("pb err"))
            )
            assert await mgr.get_playbook_memory("EURUSD") == ""

        # _get_top_lessons with duplicate/already-in-txt/adj-appended/decayed reflections + _get_model_biases error
        fresh_now = datetime.now(timezone.utc)

        class _TopLessonsPort:
            async def get_candidate_lessons(self, **kw: Any):
                return [
                    {"lesson_text": "Valid promoted", "symbol": "EURUSD", "promoted_at": fresh_now},
                    {"lesson_text": "Repeated", "symbol": "ALL", "promoted_at": fresh_now},
                    {"lesson_text": "Repeated", "symbol": "EURUSD", "promoted_at": fresh_now},
                    {
                        "lesson_text": "Decayed promoted",
                        "symbol": "GBPUSD",
                        "promoted_at": fresh_now - timedelta(days=500),
                    },
                ]

            async def get_recent_reflections(self, **kw: Any):
                return [
                    {
                        "specific_lesson": "Check HTF FVG Use limit",
                        "alpha_lesson": None,
                        "next_trade_adjustment": "Use limit",
                        "resolved_at": fresh_now,
                    },
                    {
                        "specific_lesson": "Wait M15 sweep",
                        "alpha_lesson": None,
                        "next_trade_adjustment": "Use limit",
                        "resolved_at": fresh_now,
                    },
                    {
                        "specific_lesson": "Wait M15 sweep -> Use limit",
                        "alpha_lesson": None,
                        "next_trade_adjustment": None,
                        "resolved_at": fresh_now,
                    },
                    {
                        "specific_lesson": "",
                        "alpha_lesson": None,
                        "next_trade_adjustment": None,
                        "resolved_at": fresh_now,
                    },
                    {
                        "specific_lesson": "Decayed refl",
                        "alpha_lesson": None,
                        "next_trade_adjustment": None,
                        "resolved_at": fresh_now - timedelta(days=500),
                    },
                ]

        register_memory_store_port_factory(lambda _s: _TopLessonsPort())
        top_l = await mgr._get_top_lessons(db_session, n=4)
        assert len(top_l) == 4
        register_memory_store_port_factory(_boom_all)
        assert len(await mgr._get_top_lessons(db_session, n=4)) == 2

        class _NoAccRuntime:
            def load_skill_content(self, name: str) -> str:
                return "no matching keyword here"

        class _ErrRuntime:
            def load_skill_content(self, name: str) -> str:
                raise RuntimeError("skill err")

        import monika.application.skills.unified_runtime as ur_mod

        with monkeypatch.context() as mp:
            mp.setattr(ur_mod, "get_skills_runtime", lambda: _NoAccRuntime())
            assert await mgr._get_model_biases() == "Baseline active"
            mp.setattr(ur_mod, "get_skills_runtime", lambda: _ErrRuntime())
            assert await mgr._get_model_biases() == "Baseline active"

        # --- lesson_consolidator ---
        assert lc_mod._overlap_similarity(set(), {"a"}) == 0.0
        assert cluster_lessons_semantically([]) == []
        assert cluster_lessons_semantically(["a b c", "d e f"]) == []  # stopword-only empty tokens
        cl_res = cluster_lessons_semantically(
            ["liquidity sweep orderblock", "random isolated alpha omega", "z", "q"], min_cluster_size=2
        )
        assert cl_res == []
        assert enforce_declarative_memory_rule("") == ""
        assert prune_playbook_rules("# Head\n- r1\n- r2\n- r3", max_rules=2).count("\n") == 2

        register_memory_store_port_factory(lambda _s: None)
        assert await consolidate_lessons_to_playbook(db_session, {}) is None
        assert await generalize_cross_symbol_lessons(db_session) == []
        assert await record_playbook_rule_outcome(db_session, "rule", "EURUSD", True) is None

        # consolidate_lessons_to_playbook full flow (empty LLM resp vs valid resp, promote_lesson_to_playbook)
        monkeypatch.setenv("MONIKA_RUNTIME_DATA_DIR", str(tmp_path / "rt_lc"))
        refs_30 = [
            {
                "id": (1 if i == 1 else i + 1),
                "symbol": "EURUSD" if i < 20 else ("GBPUSD" if i < 31 else "USDCHF"),
                "specific_lesson": "Unique single unclustered rule xyzzy"
                if i == 31
                else "Liquidity sweep mitigation confirmation",
                "next_trade_adjustment": "Wait close",
                "resolved_at": now,
                "is_paper_whatif": i == 0,
                "was_profitable": True if i % 2 == 0 else False,
                "process_was_sound": False,
            }
            for i in range(32)
        ]

        class _LCMemPort:
            def __init__(self) -> None:
                self.updated: list[Any] = []

            async def get_recent_reflections(self, **kw: Any):
                if kw.get("symbol"):
                    return [r for r in refs_30 if r["symbol"] == kw["symbol"]]
                return refs_30 + [
                    {
                        "id": 991,
                        "symbol": "AUDJPY",
                        "specific_lesson": "alpha bravo",
                        "next_trade_adjustment": "india",
                        "resolved_at": None,
                        "is_paper_whatif": True,
                        "was_profitable": None,
                        "process_was_sound": False,
                    },
                    {
                        "id": 992,
                        "symbol": "AUDJPY",
                        "specific_lesson": "charlie delta",
                        "next_trade_adjustment": "juliet",
                        "resolved_at": now - timedelta(days=10),
                        "is_paper_whatif": False,
                        "was_profitable": True,
                        "process_was_sound": False,
                    },
                    {
                        "id": 993,
                        "symbol": "AUDJPY",
                        "specific_lesson": "echo foxtrot",
                        "next_trade_adjustment": "kilo",
                        "resolved_at": now - timedelta(days=20),
                        "is_paper_whatif": False,
                        "was_profitable": False,
                        "process_was_sound": False,
                    },
                    {
                        "id": 994,
                        "symbol": "AUDJPY",
                        "specific_lesson": "golf hotel",
                        "next_trade_adjustment": "lima",
                        "resolved_at": now - timedelta(days=30),
                        "is_paper_whatif": False,
                        "was_profitable": None,
                        "process_was_sound": False,
                    },
                ]

            async def save_candidate_lesson(self, p: dict[str, Any]) -> None:
                self.updated.append(p)

            async def get_candidate_lessons(self, **kw: Any):
                return [
                    {
                        "id": 1,
                        "symbol": "UNIVERSAL",
                        "lesson_text": "ignored",
                        "evaluated_trades_count": 0,
                        "win_rate_delta": 0.0,
                        "sharpe_delta": 0.0,
                        "promoted_at": now,
                    },
                    {
                        "id": 2,
                        "symbol": "EURUSD",
                        "lesson_text": "- Always check liquidity sweep",
                        "evaluated_trades_count": 4,
                        "win_rate_delta": 0.1,
                        "sharpe_delta": 0.2,
                        "promoted_at": now,
                    },
                    {
                        "id": 3,
                        "symbol": "GBPUSD",
                        "lesson_text": "- Never trade liquidity sweep",
                        "evaluated_trades_count": 2,
                        "win_rate_delta": 0.0,
                        "sharpe_delta": 0.0,
                        "promoted_at": now,
                    },
                    {
                        "id": 4,
                        "symbol": "XAUUSD",
                        "lesson_text": "liquidity sweep factor [Corroborated by 4 trades]",
                        "evaluated_trades_count": 6,
                        "win_rate_delta": 0.0,
                        "sharpe_delta": 0.0,
                        "promoted_at": now,
                    },
                    {
                        "id": 5,
                        "symbol": "USDJPY",
                        "lesson_text": "bad delta reject",
                        "evaluated_trades_count": 6,
                        "win_rate_delta": -0.2,
                        "sharpe_delta": 0.0,
                        "promoted_at": now,
                    },
                    {
                        "id": None,
                        "symbol": "NZDUSD",
                        "lesson_text": "high perf no id",
                        "evaluated_trades_count": 6,
                        "win_rate_delta": 0.1,
                        "sharpe_delta": 0.0,
                        "promoted_at": now,
                    },
                    {
                        "id": None,
                        "symbol": "USDCAD",
                        "lesson_text": "low perf no id",
                        "evaluated_trades_count": 6,
                        "win_rate_delta": -0.2,
                        "sharpe_delta": 0.0,
                        "promoted_at": now,
                    },
                ]

            async def update_candidate_lesson(self, cid: int, data: dict[str, Any]) -> None:
                self.updated.append((cid, data))

        class _ShortLCMemPort:
            async def get_recent_reflections(self, **kw: Any):
                return refs_30[:2]

        register_memory_store_port_factory(lambda _s: _ShortLCMemPort())
        assert await consolidate_lessons_to_playbook(db_session, {"trading": {"asset_universe": ["EURUSD"]}}) is None

        lc_port = _LCMemPort()
        register_memory_store_port_factory(lambda _s: lc_port)
        register_llm_client_factory(lambda _r, _s=None: MagicMock(generate=AsyncMock(return_value="")))
        assert (
            await consolidate_lessons_to_playbook(
                db_session, {"trading": {"asset_universe": ["EURUSD", "GBPUSD", "USDCHF"]}}
            )
            is None
        )

        register_llm_client_factory(
            lambda _r, _s=None: MagicMock(
                generate=AsyncMock(return_value="## EURUSD\n- Always check H4 liquidity sweep before entry")
            )
        )
        out_lc = await consolidate_lessons_to_playbook(
            db_session,
            {"trading": {"asset_universe": ["EURUSD", "GBPUSD", "USDCHF"]}},
            auto_propose_only=False,
        )
        assert out_lc is not None and "Empirical observation" in out_lc

        univ = await generalize_cross_symbol_lessons(db_session, min_symbols=3)
        assert len(univ) >= 1
        promoted = await auto_promote_high_confidence_rules(db_session, {})
        assert 2 in promoted and 4 in promoted

        # Cover promote_lesson_to_playbook empty_base, static_skill, target_skill overwrite, legacy_skill, blank content, append w/o ### symbol, invalidate_cache err
        with monkeypatch.context() as mp:
            rt_e = tmp_path / "rt_lc_empty"
            st_e = tmp_path / "stat_lc_empty"
            mp.setenv("MONIKA_RUNTIME_DATA_DIR", str(rt_e))
            mp.setattr(lc_mod, "get_static_skills_dir", lambda: st_e)
            await promote_lesson_to_playbook("### AUDUSD\n- Fresh empty base rule.")

        rt_p = tmp_path / "rt_lc_promo"
        st_p = tmp_path / "stat_lc_promo"
        (st_p / "trading" / "lessons-learned").mkdir(parents=True)
        (st_p / "trading" / "lessons-learned" / "SKILL.md").write_text("# Base\n", encoding="utf-8")
        with monkeypatch.context() as mp:
            mp.setenv("MONIKA_RUNTIME_DATA_DIR", str(rt_p))
            mp.setattr(lc_mod, "get_static_skills_dir", lambda: st_p)
            await promote_lesson_to_playbook("### EURUSD\n- Static base rule.")
            await promote_lesson_to_playbook("### EURUSD\n- Replaced EURUSD rule.")
            await promote_lesson_to_playbook("- Plain bullet without symbol heading.")
            await promote_lesson_to_playbook("   ")
            # Legacy lessons_learned.md path when static SKILL.md and runtime SKILL.md absent
            rt_p2 = tmp_path / "rt_lc_promo2"
            st_p2 = tmp_path / "stat_lc_promo2"
            (st_p2 / "trading").mkdir(parents=True)
            (st_p2 / "trading" / "lessons_learned.md").write_text("# Legacy Base\n", encoding="utf-8")
            mp.setenv("MONIKA_RUNTIME_DATA_DIR", str(rt_p2))
            mp.setattr(lc_mod, "get_static_skills_dir", lambda: st_p2)
            import monika.application.skills.loader as sk_ld_mod

            mp.setattr(sk_ld_mod, "invalidate_cache", lambda: (_ for _ in ()).throw(RuntimeError("cache err")))
            await promote_lesson_to_playbook("### XAUUSD\n- Legacy rule.")
    finally:
        clock.reset_to_system_time()
        _restore_ports()
