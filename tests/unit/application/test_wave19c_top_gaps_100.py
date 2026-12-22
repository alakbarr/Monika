"""Wave 19C tests closing top remaining tot=2..3 gaps from CI 51025902375."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from monika.application.agent.harness import dynamic_tool_loader as dtl_mod
from monika.application.agent.harness import turn_tool_guards as ttg_mod
from monika.application.scheduler import _trailing_stop_exit_helpers as tseh_mod
from monika.core.native import rust_bridge
from monika.infrastructure.data_ingestion.scrapers.macro import bank_indonesia as bi_mod
from monika.infrastructure.database.repositories import cron_repository as cr_mod
from monika.infrastructure.database.repositories import device_pairing_repository as dpr_mod


def test_dynamic_tool_loader_spilled_context_all_protected_no_evict(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers dynamic_tool_loader.py: 293->306 (eviction loop finishes with evicted=False), 301 (skip protected)
    monkeypatch.setattr(dtl_mod.DynamicToolLoader, "resolve_compact_tool_cap", classmethod(lambda _c, _s, _st: 2))
    monkeypatch.setattr(dtl_mod, "PROTECTED_DYNAMIC_EVICTION_TOOLS", frozenset({"submit_a", "submit_b"}))
    active = [{"function": {"name": "submit_a"}}, {"function": {"name": "submit_b"}}]
    active_set = {"submit_a", "submit_b"}
    lru = deque(["submit_a", "submit_b"])
    cands = [{"function": {"name": "retrieve_spilled_context"}}]
    promoted = dtl_mod.DynamicToolLoader.promote_dynamic_tools_with_lru(
        SimpleNamespace(), {}, active, active_set, cands, lru
    )
    assert len(promoted) == 1 and "retrieve_spilled_context" in active_set


def test_turn_tool_guards_doom_loop_without_surface() -> None:
    # Covers turn_tool_guards.py: 746->752 (deferred_user_events=None and active_surface=None)
    gc = SimpleNamespace(record_error_signature=lambda *_a, **_k: (3, "pivot now"))
    harness = SimpleNamespace(guardrail_controller=gc)
    cnt = ttg_mod.record_doom_loop_outcome_and_pivot(
        harness,
        "terminal",
        {"command": "pytest"},
        "Error: boom",
        is_error=True,
        active_surface=None,
        deferred_user_events=None,
    )
    assert cnt == 3


@pytest.mark.asyncio
async def test_trailing_stop_exit_helpers_d1_atr_no_tighten_and_tdays_under() -> None:
    # Covers _trailing_stop_exit_helpers.py: 457->464 (tdays < max_tdays),
    # 496->502 (buy cand_sl <= cur_sl), 498->502 (sell cand_sl >= cur_sl)
    now = datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc)
    opened = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    bars = [
        SimpleNamespace(
            timestamp=now - timedelta(days=i + 1),
            open=100.0,
            high=102.0,
            low=98.0,
            close=100.0,
        )
        for i in range(20)
    ]
    store = SimpleNamespace(list_recent_ohlcv_bars=AsyncMock(return_value=bars))
    mgr = SimpleNamespace(_close_position_with_paper_sync=AsyncMock(return_value=True))
    pos_buy = SimpleNamespace(
        symbol="AAPL.US", direction="buy", entry_price=100.0, sl=99.0, tp=120.0, opened_at=opened, mt5_ticket=1
    )
    out_buy = await tseh_mod.eval_d1_atr_trail(
        mgr,
        SimpleNamespace(),
        store,
        pos_buy,
        ["AAPL.US"],
        {"max_hold_trading_days": 30, "trail_mult": 2.2},
        100.0,
        100.0,
        99.0,
        4.0,
        now,
    )
    assert out_buy[0] is True and out_buy[1] is None

    pos_sell = SimpleNamespace(
        symbol="AAPL.US", direction="sell", entry_price=100.0, sl=101.0, tp=80.0, opened_at=opened, mt5_ticket=2
    )
    out_sell = await tseh_mod.eval_d1_atr_trail(
        mgr,
        SimpleNamespace(),
        store,
        pos_sell,
        ["AAPL.US"],
        {"max_hold_trading_days": 30, "trail_mult": 2.2},
        100.0,
        100.0,
        101.0,
        4.0,
        now,
    )
    assert out_sell[0] is True and out_sell[1] is None

    pos_hold = SimpleNamespace(
        symbol="AAPL.US", direction="hold", entry_price=100.0, sl=100.0, tp=100.0, opened_at=opened, mt5_ticket=3
    )
    out_hold = await tseh_mod.eval_d1_atr_trail(
        mgr,
        SimpleNamespace(),
        store,
        pos_hold,
        ["AAPL.US"],
        {"max_hold_trading_days": 30, "trail_mult": 2.2},
        100.0,
        100.0,
        100.0,
        4.0,
        now,
    )
    assert out_hold[0] is True and out_hold[1] is None


def test_bank_indonesia_html_parser_error_regex_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers bank_indonesia.py: 35-36 (lxml exception -> doc=None), 38->62 (skips DOM branches)
    monkeypatch.setattr(bi_mod.lxml_html, "fromstring", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad")))
    assert bi_mod._extract_bi_rate_from_html("<p>BI-Rate saat ini 6.00%</p>") == 6.0


def test_cron_repository_deactivates_misfired_oneshot(tmp_path) -> None:
    # Covers cron_repository.py: 246-247 (overdue > misfire_grace_seconds and next_ts <= now_ts)
    from monika.domain.ports.runtime_stores_port import CronJobDTO

    repo = cr_mod.SqlAlchemyCronRepository()
    db_file = tmp_path / "cron.db"
    repo.ensure_store(db_file)
    repo.upsert_job(
        CronJobDTO(
            job_id="one1",
            name="one",
            schedule_expression="@once",
            prompt="hi",
            next_run_at=100.0,
        ),
        db_path=db_file,
    )
    due, deact = repo.claim_due_jobs(
        now_ts=500.0,
        compute_next_run=lambda _expr, _now, _tz: 400.0,
        db_path=db_file,
        misfire_grace_seconds=10.0,
    )
    assert due == [] and deact == []


@pytest.mark.asyncio
async def test_device_pairing_acquire_lease_integrity_error_returns_holder() -> None:
    # Covers device_pairing_repository.py: 446-452 (IntegrityError race -> query & return holder)
    holder_row = SimpleNamespace(
        account_key="acc1",
        holder_node_id="n2",
        holder_node_tag="TAG2",
        holder_label="node2",
        holder_mode="paper",
        acquired_at=datetime.now(timezone.utc),
        heartbeat_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=60),
    )
    exec_res = iter(
        [
            SimpleNamespace(rowcount=0),
            SimpleNamespace(scalar_one_or_none=lambda: None),
            SimpleNamespace(scalar_one_or_none=lambda: holder_row),
        ]
    )

    class _Nested:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_a: object) -> bool:
            return False

    class _Sess:
        async def __aenter__(self) -> _Sess:
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

        async def execute(self, *_a: object, **_k: object) -> object:
            return next(exec_res)

        def begin_nested(self) -> _Nested:
            return _Nested()

        def add(self, _obj: object) -> None:
            return None

        async def flush(self) -> None:
            raise IntegrityError("stmt", {}, Exception("dup"))

        async def commit(self) -> None:
            return None

    repo = dpr_mod.SqlAlchemyAccountLeaseRepository(tx_opener=lambda: _Sess())
    ok, dto = await repo.acquire_lease(
        account_key="acc1",
        holder_node_id="n1",
        holder_node_tag="TAG1",
        holder_label="node1",
        holder_mode="paper",
    )
    assert ok is False and dto is not None and dto.holder_node_id == "n2"


def test_scraper_main_win32_branch_guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers cftc_cot.py:389, fred_treasury_yield.py:534, vix_yfinance.py:472
    calls: list[dict[str, object]] = []

    def _fake_run(coro: object, **kwargs: object) -> None:
        if hasattr(coro, "close"):
            coro.close()
        calls.append(kwargs)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(asyncio, "run", _fake_run)
    monkeypatch.setattr(asyncio, "SelectorEventLoop", object, raising=False)
    for rel in (
        "src/monika/infrastructure/data_ingestion/sources/cftc_cot.py",
        "src/monika/infrastructure/data_ingestion/sources/fred_treasury_yield.py",
        "src/monika/infrastructure/data_ingestion/sources/vix_yfinance.py",
    ):
        runpy.run_path(rel, run_name="__main__")
    assert len(calls) == 3 and all("loop_factory" in c for c in calls)


@pytest.mark.asyncio
async def test_web_search_wikipedia_strip_html_python_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers web_search.py: 591-593 (BeautifulSoup fallback when Rust returns None)
    import json
    from monika.infrastructure.data_ingestion.sources import web_search as ws_mod

    monkeypatch.setattr(rust_bridge, "strip_html_utf8", lambda *_a, **_k: None)
    monkeypatch.setattr(
        ws_mod, "async_validate_request_url", AsyncMock(return_value="https://en.wikipedia.org/w/api.php")
    )
    payload = json.dumps(
        {"query": {"search": [{"title": "Gold", "snippet": "<b>Gold</b> metal", "timestamp": "2026"}]}}
    )

    class _Resp:
        status = 200

        async def __aenter__(self) -> _Resp:
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

    fake_sess = SimpleNamespace(get=lambda *_a, **_k: _Resp())
    fake_factory = SimpleNamespace(get_public_session=AsyncMock(return_value=fake_sess))
    monkeypatch.setattr(ws_mod.HttpClientFactory, "get_instance", classmethod(lambda _c: fake_factory))
    monkeypatch.setattr(ws_mod, "_read_bounded_text", AsyncMock(return_value=payload))
    svc = ws_mod.WebSearchService.__new__(ws_mod.WebSearchService)
    res = await svc._search_wikipedia("gold", max_results=1)
    assert res is not None and res["results"][0]["content"] == "Gold metal"
