"""Wave 20F tests closing final tot=1/tot=2 branch gaps across domain, core, orchestrator, and infra."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent import chat_intent_fusion as cif_mod
from monika.core.config import _schemas_trading as st_mod
from monika.core.primitives import workspace_snapshot as ws_mod
from monika.infrastructure.brokers import idempotency_guard as ig_mod
from monika.infrastructure.browser import playwright_controller as pwc_mod
from monika.infrastructure.database import cost_tracker as ct_mod


@pytest.mark.asyncio
async def test_playwright_controller_close_unlocked_self_reaper(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers playwright_controller.py: 639->642 (reaper is current task -> skip cancel_and_await_task)
    ctrl = pwc_mod.PlaywrightBrowserController.__new__(pwc_mod.PlaywrightBrowserController)
    ctrl._reaper_task = asyncio.current_task()
    ctrl._pages = {}
    ctrl._proxy = None
    ctrl._reset_browser_unlocked = AsyncMock(return_value=None)
    called: list[str] = []
    monkeypatch.setattr(pwc_mod, "cancel_and_await_task", AsyncMock(side_effect=lambda *_a, **_k: called.append("x")))
    await ctrl._close_unlocked()
    assert called == [] and ctrl._reaper_task is None


@pytest.mark.asyncio
async def test_idempotency_guard_expired_in_flight_reclaimed() -> None:
    # Covers idempotency_guard.py: 148->151 (existing non-ambiguous expired record reclaimed)
    guard = ig_mod.IdempotencyGuard()
    rec = ig_mod.IdempotencyRecord(
        key="k-exp",
        symbol="EURUSD",
        direction="BUY",
        state=ig_mod.IdempotencyState.IN_FLIGHT,
        created_at=1.0,
        expires_at=2.0,
    )
    guard._records["k-exp"] = rec
    guard._cleanup_expired = lambda _now: None
    ok, _msg = await guard.acquire_lock(
        key="k-exp",
        symbol="EURUSD",
        direction="BUY",
        require_durable=False,
    )
    assert ok is True


def test_schemas_trading_valid_strategy_min_rr_override(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _schemas_trading.py: 236->228 (valid override loops cleanly)
    from monika.core.risk import ev_rr_policy as erp_mod

    monkeypatch.setattr(erp_mod, "EV_RR_ALLOWED_STRATEGIES", frozenset({"connors_rsi2_equity"}))
    cfg = st_mod.RiskConfig(strategy_min_rr_overrides={"connors_rsi2_equity": 1.2})
    assert cfg.strategy_min_rr_overrides == {"connors_rsi2_equity": 1.2}


def test_workspace_snapshot_skips_outside_added_line(tmp_path: Path) -> None:
    # Covers workspace_snapshot.py: 221->216 (added path outside workspace root skipped)
    snap = ws_mod.WorkspaceSnapshot(workspace_root=tmp_path)
    snap._is_valid_commit = lambda _cid: True
    snap._stage_workspace = lambda: True

    def _fake_git(*args: str, cwd: Path | None = None):
        if args[0] == "diff":
            return SimpleNamespace(returncode=0, stdout="../outside.py\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    snap._run_git = _fake_git
    assert snap.revert_to("abc123") is True


def test_chat_intent_fusion_dedup_model_catalog_anchor(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers chat_intent_fusion.py: 356->355 (t_cat already in anchors skipped)
    monkeypatch.setattr(cif_mod.ChatToolPolicy, "MODEL_CATALOG_PATTERNS", SimpleNamespace(search=lambda _q: True))
    monkeypatch.setattr(
        cif_mod,
        "_build_model_catalog_anchor_list",
        lambda _q: ["dup_anchor", "dup_anchor"],
    )
    anchors = cif_mod._extract_mission_strategy_mt5_anchors("jalankan backtest strategi dan model catalog")
    assert anchors.count("dup_anchor") == 1


@pytest.mark.asyncio
async def test_cost_tracker_integrity_error_raced_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers cost_tracker.py: 496->498, 499->exit (IntegrityError + PG + raced is None)
    from sqlalchemy.exc import IntegrityError

    class _FakeNested:
        async def __aenter__(self):
            raise IntegrityError("stmt", {}, Exception("dup"))

        async def __aexit__(self, *_a):
            return False

    class _FakeRes:
        def scalar_one(self):
            return 10.0

        def scalar_one_or_none(self):
            return None

    nest_calls = {"n": 0}

    class _PassNested:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    class _FakeSess:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, _stmt):
            return _FakeRes()

        def begin_nested(self):
            nest_calls["n"] += 1
            if nest_calls["n"] == 1:
                return _PassNested()
            return _FakeNested()

        def add(self, _obj):
            return None

        async def flush(self):
            return None

        async def commit(self):
            return None

    from monika.infrastructure.database import db as db_mod

    monkeypatch.setattr(db_mod, "transactional_advisory_lock", lambda *_a: _NullAsyncCtx())
    monkeypatch.setattr(ct_mod, "get_default_notifier", lambda: None)
    res_pg = await ct_mod.CostTracker.check_and_update_budget_status(
        _FakeSess(),
        settings={
            "cost_tracking": {
                "enforce_budget": True,
                "daily_budget_usd": 0.01,
                "weekly_budget_usd": 100.0,
                "monthly_budget_usd": 100.0,
            }
        },
        bucket="trading",
        notify=False,
    )

    # Also cover SQLite dialect branch (cost_tracker.py: 496->498)
    class _SqliteSess(_FakeSess):
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    nest_calls["n"] = 0
    res_sq = await ct_mod.CostTracker.check_and_update_budget_status(
        _SqliteSess(),
        settings={
            "cost_tracking": {
                "enforce_budget": True,
                "daily_budget_usd": 0.01,
                "weekly_budget_usd": 100.0,
                "monthly_budget_usd": 100.0,
            }
        },
        bucket="trading",
        notify=False,
    )
    assert res_pg.get("is_paused") is True and res_sq.get("is_paused") is True


class _NullAsyncCtx:
    async def __aenter__(self):
        return True

    async def __aexit__(self, *_a):
        return False
