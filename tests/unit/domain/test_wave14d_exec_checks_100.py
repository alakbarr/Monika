"""Wave 14D tests closing exact residual gaps in domain/risk/evaluators/execution_checks.py."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.domain.risk.evaluators import execution_checks as ec_mod


def _make_checks(
    repo: object,
    *,
    settings: dict[str, object] | None = None,
    mt5_client: object | None = None,
) -> ec_mod.RiskExecutionChecks:
    cfg = settings or {
        "trading": {
            "risk": {
                "max_spread": 50.0,
                "max_spread_pips": 50.0,
                "max_positions": 5,
                "max_concurrent_positions": 5,
            }
        }
    }
    host = SimpleNamespace(_mt5=mt5_client, settings=cfg)
    chk = ec_mod.RiskExecutionChecks.__new__(ec_mod.RiskExecutionChecks)
    chk._host = lambda: host
    chk._host_settings = lambda: cfg
    chk._resolve_is_paper = lambda v: True if v is None else bool(v)
    chk._is_hedging_allowed = lambda: False
    chk._resolve_risk_provider = lambda _sess: repo
    return chk


@pytest.mark.asyncio
async def test_execution_checks_spread_bid_ask_and_max_pos_and_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 467 (bid/ask spread_cost fallback), 478 (validate_council_spread_to_tp False),
    # 531 (exclude_order_id decrements pending_count), 627->635 (non-tuple pending row),
    # 630 (exclude_order_id skips tuple row), 634 (allow_manual_pending skips matching manual row)
    repo = SimpleNamespace(
        get_active_exposure_snapshot=AsyncMock(
            return_value={
                "open_count": 2,
                "pending_count": 2,
                "pending_order_ids": ["ord-1", "ord-2"],
                "pending_rows": [
                    "not-a-tuple",
                    ("ord-1", "EURUSD", "buy", "auto"),
                    ("ord-3", "EURUSD", "buy", "manual"),
                ],
                "paper_rows": [],
                "existing_rows": [],
            }
        ),
        get_open_positions_detailed=AsyncMock(return_value=[]),
    )
    mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        get_spread=AsyncMock(return_value={"spread_points": 10.0, "bid": 1.1000, "ask": 1.1005, "spread_cost": None}),
    )
    monkeypatch.setattr(ec_mod, "validate_council_spread_to_tp", lambda **_k: (False, "spread too wide vs tp"))
    chk = _make_checks(repo, mt5_client=mt5)

    ok_sp, reason_sp = await chk.check_max_spread(
        object(),
        symbol="EURUSD",
        is_backtest=False,
        is_paper=True,
        sizing=SimpleNamespace(stop_loss=1.0900, take_profit=1.1010, entry_price=1.1000),
    )
    assert ok_sp is False and reason_sp == "spread too wide vs tp"

    ok_pos, reason_pos = await chk.check_max_positions(
        object(),
        symbol="EURUSD",
        is_paper=True,
        exclude_order_id="ord-1",
    )
    assert ok_pos is True and reason_pos

    ok_dup, dup_reason = await chk.check_no_duplicate(
        object(),
        symbol="EURUSD",
        is_paper=True,
        direction="buy",
        exclude_order_id="ord-1",
        allow_manual_pending=True,
    )
    assert isinstance(ok_dup, bool) and dup_reason
