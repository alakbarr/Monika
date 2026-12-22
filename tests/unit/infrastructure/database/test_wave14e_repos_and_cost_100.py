"""Wave 14E tests closing exact residual gaps in cost_tracker, orchestration_repository, delivery_ledger_repo, and analytics_query_repository."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from monika.infrastructure.database import cost_tracker as ct_mod
from monika.infrastructure.database.repositories import analytics_query_repository as aqr_mod
from monika.infrastructure.database.repositories import delivery_ledger_repo as dlr_mod
from monika.infrastructure.database.repositories import orchestration_repository as or_mod


def _make_exec_result(*, scalar: object = None, all_rows: list[object] | None = None, rowcount: int = 0) -> object:
    class _Scalars:
        def all(self) -> list[object]:
            return list(all_rows or [])

    return SimpleNamespace(
        scalar_one_or_none=lambda: scalar,
        scalar_one=lambda: scalar,
        scalars=lambda: _Scalars(),
        all=lambda: list(all_rows or []),
        rowcount=rowcount,
    )


class _NullCtx:
    async def __aenter__(self) -> object:
        return True

    async def __aexit__(self, *_a: object) -> None:
        return None


@pytest.mark.asyncio
async def test_cost_tracker_json_list_and_integrity_error_race(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers cost_tracker.py:322 (non-list JSON parsed -> []) and 494-500 (IntegrityError race updates raced row)
    from monika.infrastructure.database import db as db_mod

    monkeypatch.setattr(db_mod, "transactional_advisory_lock", lambda *_a, **_k: _NullCtx())
    monkeypatch.setattr(ct_mod, "isolated_savepoint", lambda _s: _NullCtx())

    raced_row = SimpleNamespace(key="budget_pause_trading", value="old")
    raced_legacy = SimpleNamespace(key="budget_pause", value="old")
    exec_seq = iter(
        [
            RuntimeError("ssot down"),  # 1. TokenUsageLog query fails -> triggers fallback JSON
            _make_exec_result(scalar=SimpleNamespace(value='{"not": "a list"}')),  # 2. non-list JSON -> 322
            _make_exec_result(scalar=None),  # 3. auto-clear check budget_pause_trading
            _make_exec_result(scalar=None),  # 4. auto-clear check budget_pause
            RuntimeError("ssot down"),  # 5. second call SSOT fails -> uses history=[5.0]
            _make_exec_result(scalar=None),  # 6. budget_pause_trading absent -> insert -> IntegrityError
            _make_exec_result(scalar=raced_row),  # 7. raced re-read -> 494-500
            _make_exec_result(scalar=raced_legacy),  # 8. legacy budget_pause present
        ]
    )

    class _RaceSess:
        def get_bind(self) -> object:
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def begin_nested(self) -> _NullCtx:
            return _NullCtx()

        def add(self, _obj: object) -> None:
            return None

        async def flush(self) -> None:
            raise IntegrityError("stmt", {}, RuntimeError("dup"))

        async def commit(self) -> None:
            return None

        async def execute(self, *_a: object, **_k: object) -> object:
            item = next(exec_seq)
            if isinstance(item, Exception):
                raise item
            return item

    settings_b = {
        "cost_tracking": {
            "enforce_budget": True,
            "daily_budget_usd": 1.0,
            "weekly_budget_usd": 1.0,
            "monthly_budget_usd": 1.0,
        }
    }
    res_json = await ct_mod.CostTracker.check_and_update_budget_status(
        _RaceSess(), settings=settings_b, history=None, latest_cost=0.0, bucket="trading", notify=False
    )
    assert res_json["is_paused"] is False

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    res = await ct_mod.CostTracker.check_and_update_budget_status(
        _RaceSess(),
        settings=settings_b,
        history=[{"cycle_date": today_str, "total_cost_usd": 5.0}],
        latest_cost=5.0,
        bucket="trading",
        notify=False,
    )
    assert res["is_paused"] is True
    assert raced_row.value == "true"


@pytest.mark.asyncio
async def test_orchestration_repo_pg_for_update_and_cas_races() -> None:
    # Covers orchestration_repository.py:140 (PG with_for_update), 192-196 (same-owner renew race), 230 (holder vanished)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    existing_same = SimpleNamespace(
        lease_key="k1",
        owner_id="node-a",
        fencing_token=3,
        acquired_at=now,
        heartbeat_at=now,
        expires_at=now + timedelta(minutes=5),
        metadata_json=None,
    )
    existing_other = SimpleNamespace(
        lease_key="k1",
        owner_id="node-b",
        fencing_token=3,
        acquired_at=now,
        heartbeat_at=now,
        expires_at=now - timedelta(minutes=1),
        metadata_json=None,
    )
    seq = iter(
        [
            _make_exec_result(scalar=existing_same),  # initial select (PG)
            _make_exec_result(rowcount=0),  # renew UPDATE lost race
            _make_exec_result(scalar=existing_other),  # raced re-read
            _make_exec_result(scalar=existing_other),  # second call initial select
            _make_exec_result(rowcount=0),  # CAS takeover lost race
            _make_exec_result(scalar=None),  # holder vanished (230)
        ]
    )

    class _Sess:
        def get_bind(self) -> object:
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, *_a: object, **_k: object) -> object:
            return next(seq)

        async def rollback(self) -> None:
            return None

        async def commit(self) -> None:
            return None

        async def refresh(self, _obj: object) -> None:
            return None

    class _Tx:
        async def __aenter__(self) -> object:
            return _Sess()

        async def __aexit__(self, *_a: object) -> None:
            return None

    repo = or_mod.SqlAlchemyOrchestrationRepository()
    ok1, tok1, _ = await repo.acquire_or_renew_lease(
        lease_key="k1", owner_id="node-a", ttl_seconds=60, tx_opener=lambda: _Tx()
    )
    assert ok1 is False and tok1 == 3

    ok2, tok2, _ = await repo.acquire_or_renew_lease(
        lease_key="k1", owner_id="node-a", ttl_seconds=60, tx_opener=lambda: _Tx()
    )
    assert ok2 is False and tok2 == 0


@pytest.mark.asyncio
async def test_delivery_ledger_repo_integrity_error_race() -> None:
    # Covers delivery_ledger_repo.py:113-119 (IntegrityError rollback + raced re-read)
    import time as time_mod

    now_ts = time_mod.time()
    raced = SimpleNamespace(
        idempotency_key="dl-1",
        platform="telegram",
        recipient_id="123",
        payload_hash="abc",
        status=dlr_mod.DeliveryStatus.PENDING.value,
        attempts=1,
        max_attempts=3,
        last_error=None,
        delivered_at=None,
        error_message=None,
        created_at=now_ts,
        updated_at=now_ts,
        payload_json="{}",
        flood_not_before=0.0,
    )

    class _Sess:
        def __init__(self) -> None:
            self._gets = 0

        def add(self, _obj: object) -> None:
            return None

        async def get(self, _cls: object, _key: str) -> object:
            self._gets += 1
            return None if self._gets == 1 else raced

        async def commit(self) -> None:
            raise IntegrityError("stmt", {}, RuntimeError("dup"))

        async def rollback(self) -> None:
            return None

    class _Tx:
        def __init__(self) -> None:
            self._s = _Sess()

        async def __aenter__(self) -> object:
            return self._s

        async def __aexit__(self, *_a: object) -> None:
            return None

    repo = dlr_mod.SqlAlchemyDeliveryLedgerRepository(session_factory=lambda: _Tx())
    should_send, entry = await repo.register_intent("dl-1", "telegram", "123", {"msg": "hi"})
    assert should_send is True and entry is not None and entry.idempotency_key == "dl-1"

    # When raced row is None, IntegrityError is re-raised (line 117)
    class _NoneSess(_Sess):
        async def get(self, _cls: object, _key: str) -> object:
            return None

    class _NoneTx:
        async def __aenter__(self) -> object:
            return _NoneSess()

        async def __aexit__(self, *_a: object) -> None:
            return None

    repo_none = dlr_mod.SqlAlchemyDeliveryLedgerRepository(session_factory=lambda: _NoneTx())
    with pytest.raises(IntegrityError):
        await repo_none.register_intent("dl-2", "telegram", "123", {"msg": "hi"})


@pytest.mark.asyncio
async def test_analytics_query_repo_news_outcomes_tuple_and_bad_json() -> None:
    # Covers analytics_query_repository.py:531, 539-540, 541->548, 543->545, 546->548
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    rec1 = SimpleNamespace(
        id=1,
        symbol_checked="EURUSD",
        classified_impact="high",
        classified_at=now,
        price_at_classification=1.1,
        checked_at=None,
    )
    rec2 = SimpleNamespace(
        id=2,
        symbol_checked="GBPUSD",
        classified_impact="low",
        classified_at=now,
        price_at_classification=1.25,
        checked_at=None,
    )
    rows = [
        (rec1, "{bad-json"),
        (rec2, '{"decision_confidence": "not-num", "decision_model": "   "}'),
    ]

    class _Sess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return _make_exec_result(all_rows=rows)

    repo = aqr_mod.SqlAlchemyAnalyticsQueryRepository()
    out = await repo.list_pending_news_outcomes(classified_before=now, tx=_Sess())
    assert len(out) == 2 and out[0].confidence is None and out[1].model_name is None
