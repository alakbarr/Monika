"""Wave 14G tests closing exact residual gaps in _vix_term_structure_query and service_benchmark_store_repository."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from monika.infrastructure.database.repositories import _vix_term_structure_query as vix_mod
from monika.infrastructure.database.repositories import service_benchmark_store_repository as sbs_mod


def _res(scalar: object) -> object:
    return SimpleNamespace(scalar_one_or_none=lambda: scalar)


@pytest.mark.asyncio
async def test_vix_term_structure_query_fail_closed_branches() -> None:
    # Covers 57 (None close/value), 61 (non-finite/<=0), 66 (None/unparseable date)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    seq = iter(
        [
            _res(SimpleNamespace(close=None, date=now)),
            _res(SimpleNamespace(value=15.0, record_date=now)),
            _res(SimpleNamespace(close=float("nan"), date=now)),
            _res(SimpleNamespace(value=15.0, record_date=now)),
            _res(SimpleNamespace(close=18.0, date=None)),
            _res(SimpleNamespace(value=15.0, record_date=now)),
        ]
    )

    class _Sess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return next(seq)

    assert await vix_mod.query_vix_term_structure(_Sess(), as_of=now) == (None, None, None)
    assert await vix_mod.query_vix_term_structure(_Sess(), as_of=now) == (None, None, None)
    assert await vix_mod.query_vix_term_structure(_Sess(), as_of=now) == (None, None, None)


@pytest.mark.asyncio
async def test_service_benchmark_repo_delete_and_validation_compiled_code() -> None:
    # Covers 553-555, 557 (delete missing & delete found), 575 (compiled_code set)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id="cs-1",
        name="s1",
        description="d",
        mode="python",
        symbol="EURUSD",
        timeframe="H1",
        visual_rules_json=None,
        python_code="",
        compiled_code="old",
        last_validation_status="ok",
        last_validation_error=None,
        last_backtest_run_id=None,
        created_by="op",
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    deleted: list[object] = []

    class _Sess:
        def __init__(self, item: object) -> None:
            self._item = item

        async def get(self, _cls: object, _id: str) -> object:
            return self._item

        async def delete(self, obj: object) -> None:
            deleted.append(obj)

        async def commit(self) -> None:
            return None

        async def refresh(self, _obj: object) -> None:
            return None

    class _Tx:
        def __init__(self, item: object) -> None:
            self._item = item

        async def __aenter__(self) -> object:
            return _Sess(self._item)

        async def __aexit__(self, *_a: object) -> None:
            return None

    repo = sbs_mod.SqlAlchemyServiceBenchmarkStoreRepository()
    assert await repo.delete_custom_strategy("missing", tx_opener=lambda: _Tx(None)) is False
    assert await repo.delete_custom_strategy("cs-1", tx_opener=lambda: _Tx(row)) is True
    assert deleted == [row]

    updated = await repo.update_custom_strategy_validation(
        "cs-1", status="valid", error=None, compiled_code="new_code", tx_opener=lambda: _Tx(row)
    )
    assert updated is not None and row.compiled_code == "new_code"
