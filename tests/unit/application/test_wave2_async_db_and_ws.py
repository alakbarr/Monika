"""Wave 2 verification tests: SafeORJSONResponse, concurrent WS broadcast, batched repo updates, and scheduler timeouts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from fastapi.responses import JSONResponse
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.scheduler import trailing_stop_manager as tsm_mod
from monika.application.scheduler.position_supervisor import PositionSupervisor
from monika.core.streaming import live_event_hub
from monika.infrastructure.database.models import (
    AssetAnalysis,
    Base,
    PaperTradeRecord,
    Position,
    TradePlan,
    TradePlanLeg,
)
from monika.infrastructure.database.repositories.paper_tracker_repository import SqlAlchemyPaperTrackerRepository
from monika.interfaces.dashboard.api import SafeORJSONResponse, app


def test_safe_orjson_response_nan_decimal_and_default_class() -> None:
    assert app.router.default_response_class is SafeORJSONResponse or app.default_response_class is SafeORJSONResponse
    resp = SafeORJSONResponse(
        content={
            "price": Decimal("1.0850"),
            "nan_val": float("nan"),
            "inf_val": float("inf"),
            "ts": datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        }
    )
    assert isinstance(resp, JSONResponse)
    body = resp.body.decode("utf-8")
    assert '"nan_val":null' in body
    assert '"inf_val":null' in body
    assert '"price":"1.0850"' in body


@pytest.mark.asyncio
async def test_live_event_hub_single_serialize_concurrent_and_queue_only(monkeypatch: pytest.MonkeyPatch) -> None:
    live_event_hub.StreamSequenceManager.reset()
    live_event_hub._active_websockets.clear()
    live_event_hub._client_queues.clear()
    try:
        # 1. Queued clients only (direct_clients empty branch)
        class QueuedWs:
            async def close(self) -> None:
                pass

        q_ws = QueuedWs()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=4)
        live_event_hub._active_websockets.add(q_ws)
        live_event_hub._client_queues[q_ws] = q
        await live_event_hub.broadcast_live_event("status", {"ok": True})
        assert not q.empty()
        live_event_hub._active_websockets.clear()
        live_event_hub._client_queues.clear()

        # 2. Class with BOTH send_text & send_json (like FastAPI WebSocket) prefers pre-serialized send_text
        class DualMethodWs:
            def __init__(self) -> None:
                self.texts: list[str] = []
                self.jsons: list[Any] = []

            async def send_text(self, text: str) -> None:
                self.texts.append(text)

            async def send_json(self, data: Any) -> None:
                self.jsons.append(data)

            async def close(self) -> None:
                pass

        # Slow websocket pruned by asyncio.timeout without stalling DualMethodWs
        ev_hang = asyncio.Event()

        class HungWs:
            def __init__(self) -> None:
                self.closed = False

            async def send_text(self, _text: str) -> None:
                await ev_hang.wait()

            async def close(self) -> None:
                self.closed = True

        orig_timeout = asyncio.timeout
        monkeypatch.setattr(asyncio, "timeout", lambda _secs: orig_timeout(0.02))

        dual_ws = DualMethodWs()
        hung_ws = HungWs()
        live_event_hub._active_websockets.update({dual_ws, hung_ws})
        await live_event_hub.broadcast_live_event("alert", {"k": 1})
        assert len(dual_ws.texts) == 1
        assert len(dual_ws.jsons) == 0
        assert hung_ws not in live_event_hub._active_websockets
        assert hung_ws.closed is True
        ev_hang.set()
    finally:
        live_event_hub._active_websockets.clear()
        live_event_hub._client_queues.clear()
        live_event_hub.StreamSequenceManager.reset()


@pytest.mark.asyncio
async def test_trailing_stop_manager_prefetched_mt5_and_error_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 8, 19, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now)

    seen_prices: list[float | None] = []

    class FakeStore:
        def open_tx(self, *, read_only: bool = False):
            class _Ctx:
                async def __aenter__(self_inner):
                    return object()

                async def __aexit__(self_inner, *_a):
                    return False

            return _Ctx()

        async def list_kill_switch_values(self, *, tx=None):
            return []

        async def list_positions_by_status(self, *, statuses, is_paper, tx=None):
            return [
                SimpleNamespace(
                    symbol="EURUSD",
                    is_paper=True,
                    mt5_ticket=101,
                    entry_price=1.08,
                    sl=1.07,
                    pair_group_id=None,
                )
            ]

        async def get_latest_atr_indicator(self, *, symbols, timeframes, tx=None):
            return 0.005

    class FakeEmulator:
        async def sync_positions(self, *_a, **_kw) -> None:
            return None

    class FakeCache:
        def update_snapshot(self, **_kw) -> None:
            return None

    monkeypatch.setattr(tsm_mod, "_trade_store", lambda: FakeStore())

    async def boom_positions() -> list[dict[str, Any]]:
        raise RuntimeError("mt5 timeout")

    exec_svc = SimpleNamespace(
        dry_run=False,
        mt5=SimpleNamespace(get_open_positions=boom_positions),
    )
    tsm = tsm_mod.TrailingStopManager(
        settings={"paper_trading": {"enabled": True}, "trading": {"trailing_stop": {"enabled": True}}},
        execution_service=exec_svc,
        state_cache=FakeCache(),
    )
    tsm.order_emulator = FakeEmulator()

    async def capture_check(_session: Any, _pos: Any, current_price_override: float | None = None) -> dict[str, Any]:
        seen_prices.append(current_price_override)
        return {}

    monkeypatch.setattr(tsm, "_check_position", capture_check)

    # 1. prefetched_mt5_positions supplied (mixes valid ticket & malformed entry -> covers loop filter)
    res_pref = await tsm.run_once(
        prefetched_mt5_positions=[{"ticket": 101, "price_current": 1.0912}, {"bad_item": True}]
    )
    assert res_pref["positions_checked"] == 1
    assert seen_prices == [1.0912]

    # 2. prefetched_mt5_positions omitted & MT5 raises -> logs debug and passes None price override cleanly
    res_err = await tsm.run_once()
    assert res_err["positions_checked"] == 1
    assert seen_prices == [1.0912, None]


@pytest.mark.asyncio
async def test_position_supervisor_evaluator_timeout_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _is_conn() -> bool:
        return True

    async def _get_pos() -> list[dict[str, Any]]:
        return [{"ticket": 1, "symbol": "EURUSD"}]

    async def _get_acct() -> dict[str, Any]:
        return {"equity": 10000.0}

    client = SimpleNamespace(is_connected=_is_conn, get_open_positions=_get_pos, get_account_info=_get_acct)
    sup = PositionSupervisor(mt5_client=client, poll_interval_seconds=1.0)
    ok_ran = False
    ev_hang = asyncio.Event()

    async def fast_eval(_pos: list[dict[str, Any]], _acct: dict[str, Any] | None) -> None:
        nonlocal ok_ran
        ok_ran = True

    async def slow_eval(_pos: list[dict[str, Any]], _acct: dict[str, Any] | None) -> None:
        await ev_hang.wait()

    sup.register_evaluator("fast", fast_eval)
    sup.register_evaluator("slow", slow_eval)
    orig_timeout = asyncio.timeout
    monkeypatch.setattr(asyncio, "timeout", lambda secs: orig_timeout(min(secs, 0.02)))
    await sup.poll_once()
    ev_hang.set()
    assert ok_ran is True


@pytest.mark.asyncio
async def test_paper_tracker_batched_trade_plan_leg_updates() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    repo = SqlAlchemyPaperTrackerRepository()
    now = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)

    async with session_factory() as sess:
        a1 = AssetAnalysis(symbol="EURUSD", decision="buy", confidence=0.8)
        a2 = AssetAnalysis(symbol="GBPUSD", decision="buy", confidence=0.8)
        sess.add_all([a1, a2])
        await sess.flush()

        pt_no_plan = PaperTradeRecord(
            symbol="GBPUSD",
            direction="buy",
            entry_price=1.25,
            stop_loss=1.24,
            take_profit=1.27,
            requested_lot=0.1,
            status="pending_fill",
            analysis_id=a2.id,
        )
        sess.add(pt_no_plan)
        await sess.flush()
        # sync_pending_fill when NO TradePlan exists (covers empty plans branch)
        await repo.sync_pending_fill(trade=pt_no_plan, fill_time=now, fill_price=1.251, tx=sess)
        created_pos = (await sess.execute(select(Position).where(Position.analysis_id == a2.id))).scalar_one_or_none()
        assert created_pos is not None
        assert created_pos.status == "open"

        # Multi-plan + multi-leg batch update in sync_pending_fill & close_linked_position_and_plans
        plan_a = TradePlan(
            analysis_id=a1.id, symbol="EURUSD", direction="buy", entry_price=1.08, stop_loss=1.07, status="PENDING"
        )
        plan_b = TradePlan(
            analysis_id=a1.id, symbol="EURUSD", direction="buy", entry_price=1.08, stop_loss=1.07, status="CLOSED"
        )
        sess.add_all([plan_a, plan_b])
        await sess.flush()
        leg_probe = TradePlanLeg(
            plan_id=plan_a.id, leg_type="probe", volume=0.1, target_entry=1.08, stop_loss=1.07, status="pending"
        )
        leg_scale = TradePlanLeg(
            plan_id=plan_a.id, leg_type="runner", volume=0.1, target_entry=1.08, stop_loss=1.07, status="pending"
        )
        sess.add_all([leg_probe, leg_scale])
        await sess.flush()

        pt_with_plan = PaperTradeRecord(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.08,
            stop_loss=1.07,
            take_profit=1.10,
            requested_lot=0.1,
            status="pending_fill",
            analysis_id=a1.id,
        )
        sess.add(pt_with_plan)
        await sess.flush()
        await repo.sync_pending_fill(trade=pt_with_plan, fill_time=now, fill_price=1.0805, tx=sess)
        await sess.refresh(leg_probe)
        await sess.refresh(leg_scale)
        assert leg_probe.status == "filled"
        assert leg_scale.status == "pending"

        await repo.close_linked_position_and_plans(
            analysis_id=a1.id, closed_at=now + timedelta(hours=1), pnl_usd=25.0, stop_loss=1.075, tx=sess
        )
        await sess.refresh(leg_probe)
        await sess.refresh(leg_scale)
        assert leg_probe.status == "closed"
        assert leg_scale.status == "closed"

    await engine.dispose()
