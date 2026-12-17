"""PR R1.4 fail-closed and financial/security regression suite."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.core.analytics.pricing import is_paid_model
from monika.core.primitives import clock
from monika.infrastructure.auth.oauth_store import is_token_expiring
from monika.infrastructure.brokers.broker_adapter import Order
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
from monika.infrastructure.brokers.mt5.market_data import MT5MarketDataMixin
from monika.infrastructure.credentials.credential_pool import CredentialPool
from monika.infrastructure.credentials.taxonomy.classifier import ErrorClassifier
from monika.infrastructure.credentials.taxonomy.reasons import FailoverReason
from monika.infrastructure.data_ingestion.sources.bond_yields_fetcher import BondYieldFetcher
from monika.infrastructure.data_ingestion.sources.dxy_yfinance import DXYFetcher
from monika.infrastructure.data_ingestion.sources.fear_greed import FearGreedFetcher
from monika.infrastructure.database.models import Base, Position, VIXData
from monika.infrastructure.database.repair_ledger import RepairLedger
from monika.infrastructure.database.repositories.position_repository import PositionRepository
from monika.infrastructure.database.session_db_wal import SessionDbWal
from monika.infrastructure.llm.instruction_budgeter import InstructionBudgeter
from monika.infrastructure.llm.prompt_compressor import lfsp_condense_ohlcv
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.llm.rate_limiting.streaming import StreamConfig, StreamResult, consume_sse_stream
from monika.infrastructure.llm.spill_subsystem import PostgresSpillSubsystem
from monika.infrastructure.providers.failover.slot_selector import resolve_slot_provider_if_usable
from monika.infrastructure.providers.typesafe_provider import TypeSafeProvider
from monika.infrastructure.storage.journal_helper import format_dataview_journal, record_trade_to_workspace
from monika.infrastructure.storage.pending_action import PendingActionManager, PendingActionStatus
from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository


@pytest.mark.asyncio
async def test_simulated_broker_partial_fill_quantizes_volume_down() -> None:
    adapter = SimulatedBrokerAdapter(initial_balance=10000.0)
    adapter.set_tick("EURUSD", bid=1.1000, ask=1.1002)
    order = Order(
        client_order_id="ord-r14-qdown",
        symbol="EURUSD",
        direction="buy",
        requested_volume=0.15,
    )
    res = await adapter.submit_order(order, partial_fill_ratio=0.5)
    assert res["success"] is True
    # 0.15 * 0.5 = 0.075 MUST round DOWN to 0.07 (never up to 0.08)
    assert res["executed_volume"] == pytest.approx(0.07)
    assert res["status"] == "partially_filled"


@pytest.mark.asyncio
async def test_idempotency_guard_rejects_fuzzy_timestamp_match_without_nonce(
    db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    guard = IdempotencyGuard()
    ok, _ = await guard.acquire_lock("k-fuzzy-no-nonce", "EURUSD", "BUY", ttl_seconds=60.0)
    assert ok is True
    matched = await guard.reconcile_with_broker(
        [{"symbol": "EURUSD", "direction": "BUY", "ticket": 4242, "time": 9999999999.0}]
    )
    assert matched == 0

    ok2, _ = await guard.acquire_lock(
        "k-exact-nonce",
        "EURUSD",
        "BUY",
        ttl_seconds=60.0,
        metadata={"nonce": "abcd1234ef567890"},
    )
    assert ok2 is True
    matched2 = await guard.reconcile_with_broker(
        [{"symbol": "EURUSD", "direction": "BUY", "ticket": 4243, "comment": "EA m:abcd1234ef567890"}]
    )
    assert matched2 == 1


def test_ea_mql5_partial_close_and_chart_export_isolation() -> None:
    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    ea_path = repo_root / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.mq5"
    src = ea_path.read_text(encoding="utf-8")
    on_timer = src.split("void OnTimer()")[1].split("void OnChartEvent")[0]
    assert "ExportActiveChartObjects()" not in on_timer
    assert "void OnChartEvent(" in src
    guardian = src.split("void EnforceSLOnAIPositions()")[1].split("int EmergencyCloseAllClaudePositions")[0]
    assert "else if(res.retcode == 10010)" in guardian


@pytest.mark.asyncio
async def test_db_read_session_uses_deferred_and_write_uses_immediate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import monika.infrastructure.database.db as db_mod

    db_file = tmp_path / "r14_db_isolation.sqlite"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await db_mod.close_db()
    eng = db_mod.get_engine()
    real_sm = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "get_sessionmaker", lambda: real_sm)
    sql_trace: list[str] = []

    @event.listens_for(eng.sync_engine, "before_cursor_execute")
    def _track_sql(conn, cursor, statement, parameters, context, executemany):
        stmt_u = statement.strip().upper()
        if stmt_u.startswith("BEGIN"):
            sql_trace.append(stmt_u)

    try:
        async with db_mod.get_session() as s_read:
            await s_read.execute(text("SELECT 1"))
        async with db_mod.get_write_session() as s_write:
            await s_write.execute(text("SELECT 1"))
        assert "BEGIN DEFERRED" in sql_trace
        assert "BEGIN IMMEDIATE" in sql_trace
        assert sql_trace.index("BEGIN DEFERRED") < sql_trace.index("BEGIN IMMEDIATE")
    finally:
        await db_mod.close_db()


def test_repair_ledger_inserts_synthetic_tool_immediately_after_orphan(tmp_path: Path) -> None:
    wal = SessionDbWal(db_path=tmp_path / "repair_order.sqlite", enable_read_pool=False)
    try:
        sid = "sess-orphan-order"
        wal.append_message(sid, "user", "First question", turn_ordinal=1)
        wal.append_message(sid, "assistant", "{'id': 'call_abc_1'}", turn_ordinal=1)
        wal.append_message(sid, "user", "Follow up later", turn_ordinal=2)

        ledger = RepairLedger(wal)
        repaired = ledger.detect_and_repair_orphaned_tool_calls(session_id=sid)
        assert repaired == 1

        msgs = wal.get_messages(sid, active_only=True)
        roles = [m["role"] for m in msgs]
        assert roles == ["user", "assistant", "tool", "user"]
        assert "call_abc_1" in msgs[2]["content"]
    finally:
        wal.close()


@pytest.mark.asyncio
async def test_market_data_equity_cfd_margin_fails_closed_without_config() -> None:
    dummy = type(
        "DummyMD",
        (MT5MarketDataMixin,),
        {
            "settings": {},
            "ensure_connected": AsyncMock(return_value=False),
        },
    )()
    res = await dummy.calc_margin("#AAPL", 0.5, action="buy", price=200.0)
    assert res["required_margin_usd"] is None
    assert "unavailable" in str(res.get("error", "")).lower()


def test_pending_action_corrupt_json_fails_closed(tmp_path: Path) -> None:
    mgr = PendingActionManager(base_dir=tmp_path)
    (tmp_path / "pending_action_corrupt_99.json").write_text("{bad json", encoding="utf-8")
    unconfirmed = mgr.get_unconfirmed_actions()
    assert len(unconfirmed) == 1
    assert unconfirmed[0].status == PendingActionStatus.AMBIGUOUS_RECONCILE_REQUIRED
    assert mgr.has_ambiguous_actions() is True


def test_journal_helper_safe_yaml_confidence_none_and_traversal(tmp_path: Path) -> None:
    md = format_dataview_journal(
        {
            "symbol": "EURUSD\nadmin: true",
            "confidence": None,
            "ticket": 123,
            "setup_type": 'hack: "\nfoo: bar',
        }
    )
    header = md.split("---")[1]
    parsed = yaml.safe_load(header)
    assert "admin" not in parsed
    assert "**Confidence**: `N/A`" in md

    res_escape = record_trade_to_workspace(
        {"workspace": {"obsidian": {"vault_path": str(tmp_path), "journal_folder": "../../escape"}}},
        {"symbol": "EURUSD", "action": "BUY", "ticket": 1},
    )
    assert res_escape["obsidian_saved"] is False
    assert "escapes vault_path" in str(res_escape["error"])


@pytest.mark.asyncio
async def test_position_repository_syncs_numeric_mirrors() -> None:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(eng, expire_on_commit=False)
    try:
        async with sm() as sess:
            repo = PositionRepository(sess)
            ent = await repo.create_position(
                symbol="EURUSD",
                direction="buy",
                volume=0.2,
                entry_price=1.1000,
                sl=1.0950,
                tp=1.1100,
                mt5_ticket=555111,
            )
            await repo.update_volume(555111, 0.1)
            await repo.update_sl_tp(555111, sl=1.0975, tp=1.1150)
            await repo.close_position(555111, pnl=42.5)
            await sess.commit()

            row = await sess.get(Position, ent.id)
            assert row is not None
            assert row.volume_num == Decimal("0.1000")
            assert row.sl_num == Decimal("1.09750000")
            assert row.tp_num == Decimal("1.11500000")
            assert row.pnl_num == Decimal("42.5000")
    finally:
        await eng.dispose()


def test_playbook_repo_and_alembic_no_relative_sqlite_fallback() -> None:
    repo = PlaybookCatalogRepository()
    pdir = repo.get_playbooks_dir()
    assert pdir.is_absolute()
    assert pdir.parts[-3:] == ("skills", "trading", "playbooks")
    root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    ini_text = (root / "alembic.ini").read_text(encoding="utf-8")
    assert "sqlite+aiosqlite:///data/monika.db" not in ini_text


def test_pricing_slot_selector_and_oauth_fail_closed() -> None:
    assert is_token_expiring({"access_token": "opaque_no_exp"}) is True
    assert is_paid_model("gemini-2.5-pro", provider="gemini") is True
    assert is_paid_model("gemini-2.5-flash", provider="gemini") is False

    wrapper = SimpleNamespace(
        task_role="test_role",
        role_config={"provider": "openai"},
        factory=SimpleNamespace(
            _resolve_provider=lambda *_a, **_kw: "openai",
            is_model_paid=lambda *a, **kw: True,
        ),
        _slot_cooldowns={},
        max_cost_per_call=0.001,
        max_tokens=4096,
        _identity_for_slot=lambda p, m: f"{p}:{m}",
        _candidate_skipper=SimpleNamespace(should_skip=lambda _i: (False, "")),
    )
    # Baseline cost exceeds $0.001 even if below 1.5x ($0.0015) -> must block strictly
    with patch("monika.core.analytics.pricing.get_price", return_value=SimpleNamespace(input=0.60, output=0.20)):
        prov, msg = resolve_slot_provider_if_usable(
            wrapper,
            "primary",
            "test-expensive-model",
            "generate",
            (),
            {},
            False,
        )
        assert prov is None
        assert msg is not None and "exceeds max_cost_per_call" in msg


def test_error_taxonomy_no_collisions_boundary_413_and_redaction() -> None:
    vals = [m.value for m in FailoverReason.__members__.values()]
    assert len(vals) == len(set(vals))

    cls_price = ErrorClassifier.classify(RuntimeError("Execution rejected at price 1.4130 on EURUSD"))
    assert cls_price.reason != FailoverReason.CONTEXT_OVERFLOW

    cls_secret = ErrorClassifier.classify(RuntimeError("Unexpected fault with key sk-ant-api03-SECRETTOKENVALUE9999"))
    assert "SECRETTOKENVALUE9999" not in cls_secret.message


def test_credential_pool_fail_closed_and_sole_clamp() -> None:
    pool = CredentialPool(base_cooldown_seconds=60.0, max_cooldown_seconds=14400.0, auto_init_env=False)
    assert pool.is_model_available("gpt-4o", provider="openai") is False
    assert pool.validate_entitlement("sk-unknown-key") is False

    pool.add_key("gemini", "AIzaSySingleClampTestKey12345")
    assert pool.validate_entitlement("AIzaSySingleClampTestKey12345", max_age_days=1) is True
    cd1 = pool.report_rate_limit("gemini", "AIzaSySingleClampTestKey12345")
    cd2 = pool.report_rate_limit("gemini", "AIzaSySingleClampTestKey12345")
    assert cd1 == 60.0
    assert cd2 == 60.0


@pytest.mark.asyncio
async def test_gemini_rate_limiter_no_double_sum() -> None:
    GeminiRateLimiter._daily_counts.clear()
    GeminiRateLimiter._rpm_windows.clear()
    limiter = GeminiRateLimiter()
    assert await limiter.try_acquire("gemini-2.5-flash", api_key="k1") is True
    assert await limiter.try_acquire("gemini-2.5-flash", api_key="k2") is True
    usage = await limiter.get_usage("flash")
    assert usage["used"] == 2
    exact_usage = await limiter.get_usage("gemini-2.5-flash")
    assert exact_usage["used"] == 2


@pytest.mark.asyncio
async def test_fear_greed_marks_synthetic_and_typesafe_rejects_empty_key() -> None:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(eng, expire_on_commit=False)
    clock.set_simulated_now(datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc))
    try:
        async with sm() as sess:
            sess.add(VIXData(date=datetime(2026, 5, 31, tzinfo=timezone.utc), close=20.0))
            await sess.commit()
            fg = await FearGreedFetcher(sess).fetch()
            assert fg["is_synthetic"] is True
            assert fg["source"] == "synthetic_vix_proxy"
    finally:
        clock.reset_to_system_time()
        await eng.dispose()

    ts_prov = TypeSafeProvider(model="test-model", api_key="   ")
    with pytest.raises(ValueError, match="missing API key"):
        await ts_prov._call_openrouter_decisions(state={}, questions={"q": "Is it up?"})


def test_instruction_budgeter_and_prompt_compressor_limits() -> None:
    sample = "Line one 🚀 unicode text\n" * 40
    out_zero, tr0 = InstructionBudgeter.truncate_to_byte_budget_utf8(sample, 0)
    assert out_zero == "" and tr0 is True

    out_small, tr1 = InstructionBudgeter.truncate_to_byte_budget_utf8(sample, 120)
    assert tr1 is True
    assert len(out_small.encode("utf-8")) <= 120

    bars = [{"high": float("nan"), "low": 1.0, "open": "1.01", "close": 1.02} for _ in range(15)]
    condensed = lfsp_condense_ohlcv(bars, symbol="EURUSD")
    assert condensed is not None
    parsed = json.loads(condensed)
    assert parsed["period_extrema"]["open"] == pytest.approx(1.01)


@pytest.mark.asyncio
async def test_streaming_crlf_eof_flush_and_spill_reuses_caller_session() -> None:
    class _EofNoTrailingBlankResp:
        status = 200
        headers: dict = {}

        def __init__(self) -> None:
            self._chunks = [b'data: {"text": "tail"}\r\n']
            self.content = SimpleNamespace(read=self._read)

        async def _read(self, _n: int = -1) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

    def _parser(obj: dict, res: StreamResult) -> bool:
        res.text += str(obj.get("text", ""))
        return False

    res = await consume_sse_stream(
        _EofNoTrailingBlankResp(),
        StreamConfig(idle_timeout=2.0, safety_timeout=5.0, first_chunk_timeout=2.0),
        _parser,
        model_name="test-sse",
    )
    assert res.text == "tail"

    mock_session = MagicMock()
    mock_session.add = MagicMock()
    mock_session.flush = AsyncMock()
    sub = PostgresSpillSubsystem(settings={"context_compaction": {"spill_threshold_tokens": 1}})
    out = await sub.maybe_spill(mock_session, "fetch_tool", "x" * 200, cycle_id="c-1")
    assert "Observation Receipt" in out
    mock_session.add.assert_called_once()
    mock_session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_bond_yield_per_instance_cache_and_dxy_db_fail_closed() -> None:
    f1 = BondYieldFetcher(MagicMock())
    f2 = BondYieldFetcher(MagicMock())
    csv_ecb_1 = "TIME_PERIOD,OBS_VALUE,DATA_TYPE_FM\n2026-06-01,2.5,SR_10Y\n2026-06-01,2.2,SR_2Y\n"
    f1.session.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    f1.session.commit = AsyncMock()
    f2.session.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    f2.session.commit = AsyncMock()
    with (
        patch(
            "monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.fetch_with_retry",
            new_callable=AsyncMock,
            return_value=csv_ecb_1,
        ) as m_http_1,
        patch(
            "monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher.fetch_sovereign_yields",
            new_callable=AsyncMock,
            return_value={},
        ),
    ):
        await f1.fetch(cache_ttl_sec=3600.0)
        assert m_http_1.await_count >= 1
    with (
        patch(
            "monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.fetch_with_retry",
            new_callable=AsyncMock,
            return_value=csv_ecb_1,
        ) as m_http_2,
        patch(
            "monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher.fetch_sovereign_yields",
            new_callable=AsyncMock,
            return_value={},
        ),
    ):
        await f2.fetch(cache_ttl_sec=3600.0)
        # Separate instance does not reuse f1's private cache
        assert m_http_2.await_count >= 1

    failing_session = MagicMock()
    failing_session.execute = AsyncMock(side_effect=RuntimeError("DB read outage"))
    dxy = DXYFetcher(failing_session)
    import pandas as pd

    df = pd.DataFrame({"Close": [103.5]}, index=[pd.Timestamp("2026-06-01", tz="UTC")])
    with pytest.raises(RuntimeError, match="DB read outage"):
        await dxy._save(df)
