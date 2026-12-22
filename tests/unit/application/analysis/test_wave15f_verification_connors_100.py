"""Wave 15F tests closing exact residual gaps in verification_escalation.py and connors_rsi2_equity.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.prefetch.news_digest import verification_escalation as ve_mod
from monika.application.analysis.strategies import connors_rsi2_equity as cr_mod


@pytest.mark.asyncio
async def test_verification_escalation_native_decision_non_dict_and_demote_low(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers verification_escalation.py: 356 (native decision dict mapped),
    # 402 (non-dict item skipped), 422 (verdict == DEMOTE_TO_LOW)
    monkeypatch.setattr(ve_mod, "commit_session", AsyncMock())
    monkeypatch.setattr(
        ve_mod.PromptCompiler,
        "compile_role_system_prompt",
        staticmethod(lambda sys_p, **_k: sys_p),
    )
    items = [
        SimpleNamespace(id=1, title="Headline A", summary="Sum A", impact="HIGH"),
        SimpleNamespace(id=2, title="Headline B", summary="Sum B", impact="HIGH"),
        SimpleNamespace(id=3, title="Headline C", summary="Sum C", impact="MEDIUM"),
    ]

    # Case 1: native decision model returns dict (356)
    class _NativeClient:
        supports_native_decisions = True

        async def classify_json(self, **_kw: object) -> dict[str, object]:
            return {
                "item_1_impact": "MEDIUM",
                "item_2_impact": "HIGH",
                "item_3_impact": "LOW",
            }

    esc1 = ve_mod._NewsClassificationEscalationComponent.__new__(ve_mod._NewsClassificationEscalationComponent)
    esc1.settings = {}
    esc1._classification_verifier = _NativeClient()
    esc1._resolve_news_call_timeout = lambda: 5.0
    await esc1._verify_high_medium_boundary(SimpleNamespace(), items)
    assert items[0].impact == "MEDIUM" and items[2].impact == "LOW"

    # Case 2: non-native list containing a non-dict (402) and legacy verdict DEMOTE_TO_LOW (422)
    items2 = [
        SimpleNamespace(id=11, title="H1", summary="S1", impact="HIGH"),
        SimpleNamespace(id=12, title="H2", summary="S2", impact="HIGH"),
        SimpleNamespace(id=13, title="H3", summary="S3", impact="MEDIUM"),
    ]

    class _LegacyClient:
        supports_native_decisions = False

        async def classify_json(self, **_kw: object) -> list[object]:
            return [
                "not-a-dict",
                {"index": 1, "verdict": "DEMOTE_TO_LOW", "reason": "noise"},
                {"index": 2, "verdict": "CONFIRM", "reason": "still high"},
            ]

    esc2 = ve_mod._NewsClassificationEscalationComponent.__new__(ve_mod._NewsClassificationEscalationComponent)
    esc2.settings = {}
    esc2._classification_verifier = _LegacyClient()
    esc2._resolve_news_call_timeout = lambda: 5.0
    await esc2._verify_high_medium_boundary(SimpleNamespace(), items2)
    assert items2[0].impact == "LOW"


@pytest.mark.asyncio
async def test_connors_rsi2_equity_snap_quote_future_spx_and_disabled_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers connors_rsi2_equity.py: 107-108 (snap ask/bid -> tick_info),
    # 237->233 (spx bar after et_now.date), 251->258 (spx_rsi2_max=None),
    # 259->276 (spx_max_open_gap_atr=None), 329->338 (min/max_open_gap_atr=None)
    from monika.application.services import market_snapshot_service as mss_mod

    monkeypatch.setattr(cr_mod.clock, "is_simulated", lambda: False)
    fake_mss = SimpleNamespace(
        get_snapshot=lambda _sym, _tf: {"close": 100.0, "ask": 100.2, "bid": 99.8, "indicators": {}}
    )
    monkeypatch.setattr(mss_mod.MarketSnapshotService, "get_instance", staticmethod(lambda: fake_mss))
    q, sp, gen = cr_mod._resolve_live_open_quote(
        "AAPL",
        eff_settings={},
        trading_cfg={},
        today_bar=None,
        prev_close=100.0,
        direction="buy",
    )
    assert q == 100.2 and gen is True and sp >= 0.0

    # Exception in MarketSnapshotService hits 107-108
    monkeypatch.setattr(
        mss_mod.MarketSnapshotService,
        "get_instance",
        staticmethod(lambda: SimpleNamespace(get_snapshot=lambda _s, _t: (_ for _ in ()).throw(RuntimeError("boom")))),
    )
    q2, _sp2, gen2 = cr_mod._resolve_live_open_quote(
        "AAPL.US",
        eff_settings={},
        trading_cfg={},
        today_bar=None,
        prev_close=100.0,
        direction="buy",
    )
    assert q2 == 100.0 and gen2 is False

    # 2026-08-10 is Monday; 13:35 UTC = 09:35 ET (inside 09:30-09:40 ET window)
    as_of = datetime(2026, 8, 10, 13, 35, tzinfo=timezone.utc)
    # Build 160 closed equity bars dipping on final 3 bars (close > SMA150, RSI2 <= 20, ATR/close ~ 4.7%)
    eq_bars = [
        cr_mod.CandleDict(
            timestamp=as_of - timedelta(days=165 - i),
            open=100.0 + i * 0.2,
            high=103.0 + i * 0.2,
            low=97.0 + i * 0.2,
            close=(100.0 + i * 0.2) - (5.0 if i == 157 else (7.0 if i == 158 else (9.0 if i == 159 else 0.0))),
            volume=1000.0,
        )
        for i in range(160)
    ]
    # Add today's forming bar so open quote is genuine and gap <= 1.8 * ATR14
    eq_bars.append(
        cr_mod.CandleDict(
            timestamp=as_of,
            open=122.8,
            high=124.0,
            low=121.0,
            close=123.0,
            volume=1000.0,
        )
    )
    spx_bars = [
        cr_mod.CandleDict(
            timestamp=as_of - timedelta(days=60 - i),
            open=5000.0 + i,
            high=5010.0 + i,
            low=4990.0 + i,
            close=5000.0 + i,
            volume=1000.0,
        )
        for i in range(55)
    ]
    # Add a future-dated bar (date > et_now.date()) to hit 237->233
    spx_bars.append(
        cr_mod.CandleDict(
            timestamp=as_of + timedelta(days=2),
            open=5100.0,
            high=5110.0,
            low=5090.0,
            close=5100.0,
            volume=1000.0,
        )
    )

    monkeypatch.setattr(cr_mod, "evaluate_macro_intermarket_gate", AsyncMock(return_value=(True, "ok", {})))
    strat = cr_mod.ConnorsRsi2EquityStrategy(settings={})
    strat.cfg = {
        "spx_rsi2_max": None,
        "spx_max_open_gap_atr": None,
        "min_open_gap_atr": None,
        "max_open_gap_atr": None,
    }

    async def _fake_hist(_sess: object, sym: str, *_a: object, **_k: object) -> list[SimpleNamespace]:
        return spx_bars if sym == "US500" else eq_bars

    strat.get_historical_candles = _fake_hist
    sig = await strat.evaluate(SimpleNamespace(), "AAPL.US", as_of=as_of)
    assert sig is not None
