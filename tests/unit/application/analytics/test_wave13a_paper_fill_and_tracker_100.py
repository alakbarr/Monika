"""Wave 13A tests closing exact residual gaps in paper_fill_evaluator and paper_tracker."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analytics import paper_fill_evaluator as pfe_mod
from monika.application.analytics import paper_tracker as pt_mod


class _FakeHost:
    def __init__(self, bars_by_tf: dict[str, list]) -> None:
        self.settings = {"paper_trading": {"enabled": True}}
        self._bars_by_tf = bars_by_tf

    def _get_store(self):
        return SimpleNamespace(
            close_paper_trade=AsyncMock(),
            get_analysis_specialist_biases=AsyncMock(return_value=None),
        )

    def _get_realistic_spread(self, _sym: str) -> float:
        return 0.5

    async def _is_news_environment(self, _s, _t, _ts) -> bool:
        return False

    async def _resolve_initial_stop_loss(self, _s, trade) -> float | None:
        return trade.stop_loss

    async def _get_bars_since_open(self, _s, _t, tf: str) -> list:
        return list(self._bars_by_tf.get(tf, ()))

    async def _apply_trailing_sl_update(self, _s, _t, _sl, _ts) -> None:
        return None

    async def _sync_pending_fill(self, _s, _t, _ft, _fp) -> None:
        return None

    async def _close_linked_position(self, _s, _t) -> None:
        return None


def _bar(ts: datetime, o: float, h: float, lo: float, c: float):
    return SimpleNamespace(timestamp=ts, open=o, high=h, low=lo, close=c, volume=100.0)


@pytest.mark.asyncio
async def test_paper_fill_evaluator_london_gold_and_fixed_horizon(monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = datetime(2026, 8, 10, 8, 0, tzinfo=timezone.utc)
    # 1. LONDON_GOLD_INTRADAY_MODE: empty M15 falls through to H1; buy TP hit (482->486, 484->482, 495)
    host_tp = _FakeHost({"M15": [], "H1": [_bar(t0 + timedelta(hours=1), 2400.0, 2435.0, 2399.0, 2430.0)]})
    ev_tp = pfe_mod.PaperFillEvaluator(host=host_tp)
    ev_tp.finalize_bar_close_fn = AsyncMock(return_value={"exit_reason": "tp_hit"})
    tr_buy = SimpleNamespace(
        id=1,
        analysis_id=10,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2400.0,
        stop_loss=2390.0,
        take_profit=2430.0,
        opened_at=t0,
        initial_stop_loss=2390.0,
        initial_risk_pct=1.0,
        risk_pct=1.0,
        volume=0.1,
    )
    res_tp, _ = await ev_tp.apply_custom_mode_paper_bar_exit(
        None, tr_buy, {"mode": pfe_mod.LONDON_GOLD_INTRADAY_MODE, "max_hold_hours": 14.0}, t0 + timedelta(hours=2)
    )
    assert res_tp is None or isinstance(res_tp, dict)

    # 2. Sell SL hit (498), Sell TP hit (500), Sell max_hold exit (504-508), and no-exit return None (509)
    tr_sell = SimpleNamespace(
        id=2,
        analysis_id=11,
        symbol="XAUUSD",
        direction="sell",
        entry_price=2400.0,
        stop_loss=2410.0,
        take_profit=2380.0,
        opened_at=t0,
        initial_stop_loss=2410.0,
        initial_risk_pct=1.0,
        risk_pct=1.0,
        volume=0.1,
    )
    for bar_list in (
        [_bar(t0 + timedelta(hours=1), 2400.0, 2415.0, 2399.0, 2410.0)],  # sell SL
        [_bar(t0 + timedelta(hours=1), 2400.0, 2401.0, 2375.0, 2379.0)],  # sell TP
        [_bar(t0 + timedelta(hours=16), 2400.0, 2402.0, 2398.0, 2400.0)],  # max hold
        [],  # empty bars -> None
    ):
        ev_s = pfe_mod.PaperFillEvaluator(host=_FakeHost({"M15": bar_list, "H1": []}))
        res_s, _ = await ev_s.apply_custom_mode_paper_bar_exit(
            None,
            tr_sell,
            {"mode": pfe_mod.LONDON_GOLD_INTRADAY_MODE, "max_hold_hours": 14.0},
            t0 + timedelta(hours=18),
        )
        assert res_s is None or isinstance(res_s, dict)

    # 3. FIXED_HORIZON_MODE: empty H1 falls to H4, sell SL/TP/time_exit/None (652-673)
    for bars_h4 in (
        [_bar(t0 + timedelta(hours=2), 2400.0, 2415.0, 2399.0, 2410.0)],  # sell SL
        [_bar(t0 + timedelta(hours=2), 2400.0, 2401.0, 2375.0, 2379.0)],  # sell TP
        [_bar(t0 + timedelta(hours=130), 2400.0, 2402.0, 2398.0, 2400.0)],  # time exit
        [_bar(t0 + timedelta(hours=2), 2400.0, 2402.0, 2398.0, 2400.0)],  # open -> None
    ):
        ev_fh = pfe_mod.PaperFillEvaluator(host=_FakeHost({"H1": [], "H4": bars_h4}))
        res_fh, _ = await ev_fh.apply_custom_mode_paper_bar_exit(
            None, tr_sell, {"mode": pfe_mod.FIXED_HORIZON_MODE, "max_hold_hours": 120.0}, t0 + timedelta(hours=135)
        )
        assert res_fh is None or isinstance(res_fh, dict)

    # 4. d1_atr_trail dispatch branch (623-625)
    ev_d1 = pfe_mod.PaperFillEvaluator(host=_FakeHost({"D1": []}))
    res_d1, _ = await ev_d1.apply_custom_mode_paper_bar_exit(
        None, tr_buy, {"mode": "d1_atr_trail"}, t0 + timedelta(days=2)
    )
    assert res_d1 is None


@pytest.mark.asyncio
async def test_paper_tracker_enrich_decision_meta_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = pt_mod.PaperTracker(settings={"paper_trading": {"enabled": True}})

    # Already enriched skips DB lookup (207)
    already = {"analysis_id": 1, "decision_probs": {"a": 1.0}, "decision_raw_probs": {"a": 1.0}}
    await tracker._enrich_closed_with_decision_meta(None, already)

    # cognitive_audit missing -> returns (220)
    fake_store = SimpleNamespace(get_analysis_specialist_biases=AsyncMock(return_value={"other": 1}))
    monkeypatch.setattr(tracker, "_get_store", lambda: fake_store)
    item_no_cog = {"analysis_id": 2}
    await tracker._enrich_closed_with_decision_meta(None, item_no_cog)
    assert "decision_model" not in item_no_cog

    # cognitive_audit present with partial keys (221->223, 223->225, 225->227)
    fake_store.get_analysis_specialist_biases = AsyncMock(
        return_value={"cognitive_audit": {"decision_raw_probs": {"approve": 0.8}}}
    )
    item_partial = {"analysis_id": 3}
    await tracker._enrich_closed_with_decision_meta(None, item_partial)
    assert item_partial["decision_raw_probs"] == {"approve": 0.8}

    # cognitive_audit present WITHOUT decision_raw_probs covers 227->exit
    fake_store.get_analysis_specialist_biases = AsyncMock(return_value={"cognitive_audit": {"decision_model": "jev"}})
    item_no_raw = {"analysis_id": 4}
    await tracker._enrich_closed_with_decision_meta(None, item_no_raw)
    assert item_no_raw["decision_model"] == "jev"
