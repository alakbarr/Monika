"""100% statement and branch coverage tests for src/monika/application/protocol."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional, Sequence
from unittest.mock import AsyncMock

import pytest

import monika.application.protocol.brief_contamination_guard as bcg_mod
import monika.application.protocol.cross_agent_sync as cas_mod
import monika.application.protocol.enhanced_cds as ecds_mod
import monika.core.primitives.clock as clock_mod
from monika.application.protocol.brief_contamination_guard import (
    BriefContaminationGuard,
    _build_contextmerge_prompt,
    _build_warning_context,
    func_abs,
)
from monika.application.protocol.coherence_flag_tracker import compute_coherence_override_impact
from monika.application.protocol.context_coherence import (
    compute_brief_price_divergence,
    compute_bundle_coherence_issues,
    compute_cross_pair_contradictions,
    get_base_quote_tags,
)
from monika.application.protocol.context_snapshot import (
    compute_context_snapshot_id,
    detect_context_version_split,
)
from monika.application.protocol.cross_agent_sync import CrossAgentSynchronizer
from monika.application.protocol.enhanced_cds import (
    compute_composite_cds,
    compute_spatial_cds,
    compute_task_cds,
    compute_temporal_cds,
    get_cds_thresholds,
    get_cds_thresholds_async,
    get_signal_threshold,
)
from monika.application.protocol.ssvp_coordinator import SSVPCoordinator
from monika.domain.ports.protocol_store_port import (
    BatchedTemporalTimestamps,
    ProtocolAnalysisDecision,
    ProtocolBarSample,
    ProtocolBriefRecord,
)


class _StubProtocolStore:
    """Typed in-memory stub implementing ProtocolStorePort for deterministic branch tests."""

    def __init__(self) -> None:
        self.h4_bars: list[ProtocolBarSample] = []
        self.h4_around: list[ProtocolBarSample] = []
        self.latest_h4: Optional[ProtocolBarSample] = None
        self.temporal: BatchedTemporalTimestamps = BatchedTemporalTimestamps()
        self.decisions: list[ProtocolAnalysisDecision] = []
        self.briefs: list[ProtocolBriefRecord] = []
        self.latest_brief: Optional[ProtocolBriefRecord] = None
        self.dxy_closes: list[float] = []
        self.vix_sample: Optional[tuple[float, Optional[object]]] = None
        self.snapshot_ids: list[str] = []
        self.configs: dict[str, Optional[str]] = {}
        self.override_trades: list[tuple[Optional[float], str]] = []
        self.errors: dict[str, Exception] = {}

    async def list_recent_h4_bars(self, symbol: str, *, limit: int = 20, tx: object) -> list[ProtocolBarSample]:
        if "h4" in self.errors:
            raise self.errors["h4"]
        return list(self.h4_bars[:limit])

    async def list_h4_bars_around_time(
        self, symbol: str, *, center_time: datetime, window_hours: int = 4, tx: object
    ) -> list[ProtocolBarSample]:
        return list(self.h4_around)

    async def get_latest_h4_bar(self, symbol: str, *, tx: object) -> Optional[ProtocolBarSample]:
        return self.latest_h4

    async def get_batched_temporal_timestamps(
        self,
        symbols: Sequence[str],
        *,
        now: datetime,
        eod_cutoff: Optional[datetime] = None,
        include_vix: bool = True,
        tx: object,
    ) -> BatchedTemporalTimestamps:
        if "temporal" in self.errors:
            raise self.errors["temporal"]
        return self.temporal

    async def list_recent_analysis_decisions(
        self, symbol: str, *, limit: int = 5, tx: object
    ) -> list[ProtocolAnalysisDecision]:
        if "decisions" in self.errors:
            raise self.errors["decisions"]
        return list(self.decisions[:limit])

    async def list_recent_briefs_since(
        self, *, cutoff: datetime, limit: int = 20, tx: object
    ) -> list[ProtocolBriefRecord]:
        if "briefs" in self.errors:
            raise self.errors["briefs"]
        return list(self.briefs[:limit])

    async def get_latest_brief(self, *, tx: object) -> Optional[ProtocolBriefRecord]:
        return self.latest_brief

    async def list_recent_dxy_closes(
        self, *, eod_cutoff: Optional[datetime] = None, limit: int = 5, tx: object
    ) -> list[float]:
        if "dxy" in self.errors:
            raise self.errors["dxy"]
        return list(self.dxy_closes[:limit])

    async def get_latest_vix_sample(
        self, *, eod_cutoff: Optional[datetime] = None, tx: object
    ) -> Optional[tuple[float, Optional[object]]]:
        if "vix" in self.errors:
            raise self.errors["vix"]
        return self.vix_sample

    async def list_analysis_snapshot_ids_since(self, *, cycle_start: datetime, tx: object) -> list[str]:
        return list(self.snapshot_ids)

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        if "cfg" in self.errors:
            raise self.errors["cfg"]
        return self.configs.get(key)

    async def list_coherence_override_trades(
        self, *, since: datetime, exit_reasons: Sequence[str], tx: object
    ) -> list[tuple[Optional[float], str]]:
        return list(self.override_trades)


@pytest.mark.asyncio
async def test_coherence_flag_tracker_and_context_snapshot() -> None:
    store = _StubProtocolStore()
    assert await compute_coherence_override_impact(None, store=store) == {"insufficient_data": True}

    store.override_trades = [
        (2.0, "clean macro aligned"),
        (-1.0, "clean trade"),
        (-3.0, "[SYSTEM COHERENCE FLAG active]"),
        (None, "SYSTEM COHERENCE FLAG empty"),
    ]
    res_under = await compute_coherence_override_impact(None, days_back=14, store=store)
    assert "UNDERPERFORM" in res_under["recommendation"]
    assert res_under["technical_override_macro"]["total"] == 2
    assert res_under["macro_aligned"]["win_rate"] == 50.0

    store.override_trades = [(1.5, "clean only")]
    res_clean = await compute_coherence_override_impact(None, store=store)
    assert res_clean["technical_override_macro"] == {"total": 0, "win_rate": 0.0}
    assert "Belum ada sinyal" in res_clean["recommendation"]

    store.override_trades = [(1.0, "SYSTEM COHERENCE FLAG win"), (-1.0, "clean loss")]
    res_eq = await compute_coherence_override_impact(None, store=store)
    assert "Belum ada sinyal" in res_eq["recommendation"]

    # context_snapshot
    store_snap = _StubProtocolStore()
    store_snap.dxy_closes = [100.0]
    sid_empty, comp_empty = await compute_context_snapshot_id(None, store=store_snap)
    assert len(sid_empty) == 16 and "vix_regime" not in comp_empty and "dxy_trend" not in comp_empty

    store_snap.latest_brief = ProtocolBriefRecord(1, None, None)
    await compute_context_snapshot_id(None, store=store_snap)

    store_snap.latest_brief = ProtocolBriefRecord(2, datetime(2026, 5, 1, tzinfo=timezone.utc), "{corrupt")
    store_snap.vix_sample = (12.0, date(2026, 5, 1))
    store_snap.dxy_closes = [102.0, 100.0]
    _, comp_low = await compute_context_snapshot_id(None, store=store_snap)
    assert comp_low["vix_regime"] == "low" and comp_low["vix_date"] == "2026-05-01" and comp_low["dxy_trend"] == "up"

    for vix_val, exp_regime in [(17.5, "moderate"), (24.0, "elevated"), (31.0, "high")]:
        store_snap.vix_sample = (vix_val, "bad-date-type")
        store_snap.dxy_closes = [99.0, 101.0]
        _, comp_v = await compute_context_snapshot_id(None, store=store_snap)
        assert comp_v["vix_regime"] == exp_regime and comp_v["vix_date"] is None and comp_v["dxy_trend"] == "down"

    now_dt = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)
    store_snap.snapshot_ids = ["id1"]
    assert await detect_context_version_split(None, now_dt, store=store_snap) is None
    store_snap.snapshot_ids = ["id1", "id1"]
    assert await detect_context_version_split(None, now_dt, store=store_snap) is None
    store_snap.snapshot_ids = ["id1", "id2"]
    assert "SPLIT" in (await detect_context_version_split(None, now_dt, store=store_snap) or "")


@pytest.mark.asyncio
async def test_context_coherence_and_cross_agent_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    assert get_base_quote_tags("EURUSD") == "EUR,USD"
    assert get_base_quote_tags("UNKNOWN") == "USD"

    store = _StubProtocolStore()
    assert await compute_brief_price_divergence(None, "UNKNOWN", {}, store=store) == (0.0, "")

    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    store.h4_bars = [ProtocolBarSample(t0, 1.10)] * 3
    assert await compute_brief_price_divergence(None, "EURUSD", {}, store=store) == (0.0, "")

    store.h4_bars = [ProtocolBarSample(t0 + timedelta(hours=i * 4), 0.0) for i in range(6)]
    assert await compute_brief_price_divergence(None, "EURUSD", {}, store=store) == (0.0, "")

    store.h4_bars = [ProtocolBarSample(t0 + timedelta(hours=i * 4), 1.1000) for i in range(5)] + [
        ProtocolBarSample(t0 + timedelta(hours=20), 1.1001)
    ]
    assert await compute_brief_price_divergence(None, "EURUSD", {"EUR": "bearish"}, store=store) == (0.0, "")

    store.h4_bars = [ProtocolBarSample(t0, 1.00), ProtocolBarSample(t0, 1.01)] * 3
    cds_div, note = await compute_brief_price_divergence(
        None, "EURUSD", {"EUR": "bearish", "USD": "bullish"}, store=store
    )
    assert cds_div == 1.0 and "CONTEXT COHERENCE WARNING" in note

    store.h4_bars = [ProtocolBarSample(t0, 1.10)] * 5 + [ProtocolBarSample(t0 + timedelta(hours=20), 1.05)]
    assert await compute_brief_price_divergence(None, "EURUSD", {"EUR": "bearish", "USD": "bullish"}, store=store) == (
        0.0,
        "",
    )

    assert (
        compute_bundle_coherence_issues(
            {"get_fundamental_brief": {"error": "bad"}, "get_vix": {"latest": {}}, "get_dxy": {"error": "bad"}}
        )
        == []
    )
    issues = compute_bundle_coherence_issues(
        {
            "get_fundamental_brief": {
                "risk_sentiment": "risk-off",
                "currency_bias": {"EUR": "bullish", "USD": "neutral", "JPY": "bearish", "XAU": "neutral"},
            },
            "get_vix": {"latest": {"close": 12.0}},
            "get_dxy": {"trend_5d": "strengthening"},
        }
    )
    assert len(issues) == 3

    issues_weak = compute_bundle_coherence_issues(
        {
            "get_fundamental_brief": {
                "risk_sentiment": "risk-on",
                "currency_bias": {"USD": "bullish", "EUR": "neutral", "XAU": "bullish", "JPY": "neutral"},
            },
            "get_vix": {"latest": {}},
            "get_dxy": {"trend_5d": "weakening"},
        }
    )
    assert len(issues_weak) == 2

    issues_risk_on_vix = compute_bundle_coherence_issues(
        {
            "get_fundamental_brief": {"risk_sentiment": "risk-on", "currency_bias": {}},
            "get_vix": {"latest": {"close": 31.0}},
        }
    )
    assert len(issues_risk_on_vix) == 1
    assert (
        compute_bundle_coherence_issues(
            {
                "get_fundamental_brief": {"risk_sentiment": "mixed", "currency_bias": {}},
                "get_vix": {"latest": {"close": 20.0}},
                "get_dxy": {"trend_5d": "neutral"},
            }
        )
        == []
    )

    # cross_pair_contradictions branches: wait decision, unmapped symbol, strong < weak
    contras = compute_cross_pair_contradictions(
        {
            "EURUSD": {"decision": "wait", "confidence": 0.9},
            "XTIUSD": {"decision": "buy", "confidence": 0.8},
            "GBPUSD": {"decision": "sell", "confidence": 0.5},
            "AUDUSD": {"decision": "buy", "confidence": 0.9},
        }
    )
    assert contras[0]["recommended_filter"] == "USD_WEAK"

    # CrossAgentSynchronizer uncovered branches (64, 71, 76->79, 86, 103, 146, 151-155, 159)
    sync = CrossAgentSynchronizer(contradiction_threshold=0.95)
    assert (
        sync.detect_contradictions(
            {
                "EURUSD": {"decision": "wait"},
                "GBPUSD": {"decision": "buy"},
                "AUDUSD": {"decision": "sell", "confidence": 0.8},
            }
        )
        == []
    )
    sync_low = CrossAgentSynchronizer(contradiction_threshold=0.5)
    c_both = sync_low.detect_contradictions(
        {
            "EURUSD": {"decision": "buy", "confidence": 0.8, "confluence_score": 10},
            "GBPUSD": {"decision": "sell", "confidence": 0.8, "confluence_score": 10},
        }
    )
    assert c_both[0]["suspect"] == "BOTH"
    updated_both, suppressed_both = sync_low.apply_selective_suppression(
        {
            "EURUSD": {"decision": "buy", "confidence": 0.8},
            "GBPUSD": {"decision": "sell", "confidence": 0.8},
        },
        c_both
        + [
            {
                "sym1": "EURUSD",
                "sym2": "GBPUSD",
                "expected_corr": 0.85,
                "impl1": "USD_WEAK",
                "impl2": "USD_STRONG",
                "suspect": "BOTH",
            }
        ],
    )
    assert set(suppressed_both) == {"EURUSD", "GBPUSD"} and updated_both["EURUSD"]["decision"] == "wait"

    # 150-155: trusted agent was already suppressed in an earlier contradiction item
    _, sup_skip = sync_low.apply_selective_suppression(
        {"EURUSD": {"decision": "buy"}, "GBPUSD": {"decision": "sell"}, "AUDUSD": {"decision": "sell"}},
        [
            {
                "sym1": "EURUSD",
                "sym2": "GBPUSD",
                "expected_corr": 0.85,
                "impl1": "USD_WEAK",
                "impl2": "USD_STRONG",
                "suspect": "EURUSD",
            },
            {
                "sym1": "EURUSD",
                "sym2": "AUDUSD",
                "expected_corr": 0.70,
                "impl1": "USD_WEAK",
                "impl2": "USD_STRONG",
                "suspect": "AUDUSD",
            },
        ],
    )
    assert sup_skip == ["EURUSD"]

    monkeypatch.setattr(cas_mod, "PAIR_CORRELATIONS", [("XTIUSD", "EURUSD", 0.75), ("EURUSD", "GBPUSD", 0.30)])
    assert (
        sync_low.detect_contradictions(
            {"XTIUSD": {"decision": "buy"}, "EURUSD": {"decision": "buy"}, "GBPUSD": {"decision": "sell"}}
        )
        == []
    )


@pytest.mark.asyncio
async def test_enhanced_cds_all_remaining_branches() -> None:
    assert get_signal_threshold("EURUSD") == 0.005
    assert get_cds_thresholds(None)["warning"] == 0.35

    store = _StubProtocolStore()
    assert await compute_spatial_cds(None, "UNMAPPED", {}, store=store) == 0.0

    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    store.h4_bars = [ProtocolBarSample(t0, 1.0)] * 5 + [ProtocolBarSample(t0, float("nan"))]
    assert await compute_spatial_cds(None, "EURUSD", {}, store=store) == 1.0

    store.h4_bars = [ProtocolBarSample(t0, 50000.0)] * 5 + [ProtocolBarSample(t0, 52000.0)]
    assert await compute_spatial_cds(None, "BTCUSD", {"BTC": "bearish"}, store=store) > 0.0

    store.h4_bars = [ProtocolBarSample(t0, 2500.0)] * 5 + [ProtocolBarSample(t0, 2550.0)]
    assert await compute_spatial_cds(None, "XAUUSD", {"XAU": "bearish"}, is_reversal=True, store=store) == 0.30

    store.h4_bars = [ProtocolBarSample(t0, 1.10)] * 5 + [ProtocolBarSample(t0, 1.12)]
    assert await compute_spatial_cds(None, "EURUSD", {"EUR": "neutral", "USD": "bullish"}, store=store) == 1.0
    assert await compute_spatial_cds(None, "EURUSD", {"EUR": "neutral", "USD": "bearish"}, store=store) == 0.0
    assert await compute_spatial_cds(None, "EURUSD", {"EUR": "neutral", "USD": "neutral"}, store=store) == 0.0

    # Temporal CDS: now=None, weekend FX vs crypto, settings override, spread > max_allowed, stale date vix, aware dt vix
    now_sat = datetime(2026, 5, 9, 12, 0, tzinfo=timezone.utc)
    t_pre = BatchedTemporalTimestamps(
        brief_ts=now_sat - timedelta(hours=40),
        vix_ts=date(2026, 5, 1),
        h4_ohlcv_by_symbol={"EURUSD": now_sat - timedelta(hours=1), "BTCUSD": now_sat - timedelta(hours=1)},
        indicators_by_symbol={"BTCUSD": now_sat - timedelta(hours=1)},
    )
    assert await compute_temporal_cds(None, "EURUSD", prefetched_temporal=t_pre, now=now_sat) == 0.0
    assert (
        await compute_temporal_cds(
            None,
            "BTCUSD",
            settings={"ssvp": {"temporal_cds_max_age_spread_hours": 1.0}},
            prefetched_temporal=t_pre,
            now=now_sat,
        )
        > 0.0
    )

    now_mon = datetime(2026, 5, 11, 10, 0, tzinfo=timezone.utc)
    t_wkday = BatchedTemporalTimestamps(
        brief_ts=now_mon - timedelta(hours=1),
        vix_ts=datetime(2026, 5, 8, 20, 0),
        h4_ohlcv_by_symbol={"EURUSD": now_mon - timedelta(hours=1)},
    )
    assert await compute_temporal_cds(None, "EURUSD", prefetched_temporal=t_wkday, now=now_mon) >= 0.0
    t_vix_fresh_date = BatchedTemporalTimestamps(
        vix_ts=now_mon.date(),
        h4_ohlcv_by_symbol={"EURUSD": now_mon},
    )
    assert await compute_temporal_cds(None, "EURUSD", prefetched_temporal=t_vix_fresh_date, now=now_mon) == 0.0
    await compute_temporal_cds(None, "EURUSD", is_weekend=False, store=store)

    # Task CDS branches: break on non-wait, opposite tradeable naive/aware < 4h and >= 4h
    now_utc = datetime.now(timezone.utc)
    store.decisions = [
        ProtocolAnalysisDecision("wait", now_utc),
        ProtocolAnalysisDecision("sell", now_utc.replace(tzinfo=None) - timedelta(hours=1)),
        ProtocolAnalysisDecision("wait", now_utc - timedelta(hours=2)),
    ]
    assert await compute_task_cds(None, "EURUSD", "buy", store=store) == 0.25

    store.decisions = [
        ProtocolAnalysisDecision("sell", now_utc - timedelta(hours=10)),
        ProtocolAnalysisDecision("sell", now_utc - timedelta(hours=12)),
        ProtocolAnalysisDecision("sell", now_utc - timedelta(hours=14)),
    ]
    assert await compute_task_cds(None, "EURUSD", "buy", store=store) == 0.0

    store.decisions = [ProtocolAnalysisDecision("hold", t0)] * 3
    assert await compute_task_cds(None, "EURUSD", "buy", store=store) == 0.0
    store.decisions = [ProtocolAnalysisDecision("buy", t0 - timedelta(hours=1))] * 3
    assert await compute_task_cds(None, "EURUSD", "buy", store=store) == 0.0

    store.errors["h4"] = RuntimeError("h4 fail")
    assert await compute_spatial_cds(None, "EURUSD", {}, store=store) == 1.0
    del store.errors["h4"]

    store.h4_bars = [ProtocolBarSample(t0, 1.10)] * 2
    assert await compute_spatial_cds(None, "EURUSD", {}, store=store) == 1.0

    store.errors["temporal"] = RuntimeError("temp fail")
    assert await compute_temporal_cds(None, "EURUSD", store=store) == 1.0
    del store.errors["temporal"]

    store.errors["decisions"] = RuntimeError("dec fail")
    assert await compute_task_cds(None, "EURUSD", "buy", store=store) == 1.0
    del store.errors["decisions"]

    # Composite CDS with brief_data empty, non-reversal summary, vs reversal keyword
    store.h4_bars = [ProtocolBarSample(t0, 1.10)] * 6
    await compute_composite_cds(None, "EURUSD", {}, store=store)
    await compute_composite_cds(None, "EURUSD", {"summary": "Steady consolidation"}, store=store)
    await compute_composite_cds(None, "EURUSD", {"summary": "Bottoming reversal"}, store=store)

    # get_cds_thresholds_async partial override + error
    store.configs["dynamic_cds_thresholds"] = json.dumps({"warning": 0.2})
    th_ok = await get_cds_thresholds_async(None, store=store)
    assert th_ok["warning"] == 0.2
    store.errors["cfg"] = RuntimeError("db err")
    th_err = await get_cds_thresholds_async(None, store=store)
    assert th_err["warning"] == 0.35


@pytest.mark.asyncio
async def test_brief_contamination_guard_and_ssvp_coordinator(monkeypatch: pytest.MonkeyPatch) -> None:
    assert func_abs(-4.5) == 4.5 and func_abs("text") == "text"
    assert "UNKNOWN" not in _build_warning_context("EURUSD", 0.4, {})
    prompt_fw = _build_contextmerge_prompt(
        "EURUSD", 0.7, {"spatial": 0.4, "temporal": 0.4, "task": 0.4}, force_wait=True
    )
    assert "WAIT submission required" in prompt_fw
    assert "WAIT submission required" not in _build_contextmerge_prompt("EURUSD", 0.55, {}, force_wait=False)

    store = _StubProtocolStore()
    now_clk = datetime(2026, 5, 11, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock_mod, "now", lambda: now_clk)
    monkeypatch.setattr(clock_mod, "get_eod_cutoff", lambda dt: dt - timedelta(days=1))

    # Sticky currencies: DB exception, short list, gap/None/corrupt JSON, valid sticky
    store.errors["briefs"] = RuntimeError("briefs fail")
    assert await BriefContaminationGuard.get_sticky_currencies(None, store=store) == {}
    del store.errors["briefs"]
    store.briefs = []
    assert await BriefContaminationGuard.get_sticky_currencies(None, store=store) == {}

    store.briefs = [
        ProtocolBriefRecord(1, now_clk, None, {"USD": "bullish", "EUR": "bullish"}),
        ProtocolBriefRecord(2, now_clk - timedelta(seconds=100), None, {"USD": "bullish"}),  # too close -> skipped
        ProtocolBriefRecord(3, None, json.dumps({"currency_bias": {"USD": "bullish"}})),  # generated_at=None -> skipped
        ProtocolBriefRecord(4, now_clk - timedelta(hours=1), "{corrupt"),
        ProtocolBriefRecord(5, now_clk - timedelta(hours=2), json.dumps({"currency_bias": {"USD": "bullish"}})),
        ProtocolBriefRecord(
            6, now_clk - timedelta(hours=3), json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}})
        ),
        ProtocolBriefRecord(7, now_clk - timedelta(hours=4), "[]"),
        ProtocolBriefRecord(8, now_clk - timedelta(hours=5), None, None),
    ]
    # Test < min_consecutive distinct cycle briefs & < min_consecutive parsed_biases
    assert await BriefContaminationGuard.get_sticky_currencies(None, min_consecutive_cycles=6, store=store) == {}
    assert await BriefContaminationGuard.get_sticky_currencies(None, min_consecutive_cycles=5, store=store) == {}
    assert await BriefContaminationGuard.get_sticky_currencies(None, min_consecutive_cycles=4, store=store) == {}

    store.briefs = [
        ProtocolBriefRecord(1, now_clk - timedelta(hours=i), None, {"USD": "bullish", "JPY": "neutral"})
        for i in range(4)
    ]
    assert await BriefContaminationGuard.get_sticky_currencies(None, min_consecutive_cycles=4, store=store) == {
        "USD": "bullish"
    }

    # validate_brief_integrity: JPY/XAU risk-on/off, DXY conflicts + reversals + error, VIX conflicts + error, low conf
    store.dxy_closes = [105.0, 104.0, 100.0]
    store.vix_sample = (35.0, date(2026, 5, 10))
    safe1, iss1, risk1 = await BriefContaminationGuard.validate_brief_integrity(
        None,
        {
            "currency_bias": {"JPY": "bullish", "XAU": "bullish", "USD": "bearish"},
            "risk_sentiment": "risk-on",
            "confidence": 0.30,
            "macro_narrative": "",
        },
        store=store,
    )
    assert safe1 is False and risk1 == 1.0 and len(iss1) >= 5

    # Justified JPY/XAU risk-on + DXY justified 1d reversal (both strengthening & weakening) + VIX < 13 risk-off
    store.dxy_closes = [101.0, 102.0, 100.0]  # strengthening 5d (101>100) yet 1d down (101<102)
    store.vix_sample = (11.0, date(2026, 5, 10))
    safe2, iss2, _ = await BriefContaminationGuard.validate_brief_integrity(
        None,
        {
            "currency_bias": {"JPY": "bullish", "XAU": "bullish", "USD": "bearish"},
            "risk_sentiment": "risk-on",
            "confidence": 0.80,
            "macro_narrative": "BOJ intervention and middle east gold demand plus fed cut reversal",
        },
        store=store,
    )
    assert isinstance(iss2, list)

    store.dxy_closes = [99.0, 98.0, 100.0]  # weakening 5d (99<100) yet 1d up (99>98) with catalyst
    await BriefContaminationGuard.validate_brief_integrity(
        None,
        {
            "currency_bias": {"USD": "bullish", "JPY": "bearish"},
            "risk_sentiment": "risk-off",
            "macro_narrative": "cpi beat hike",
        },
        store=store,
    )
    store.dxy_closes = [97.0, 98.0, 100.0]  # weakening conflict WITHOUT 1d up
    await BriefContaminationGuard.validate_brief_integrity(
        None,
        {"currency_bias": {"USD": "bullish"}, "risk_sentiment": "risk-off", "macro_narrative": ""},
        store=store,
    )
    await BriefContaminationGuard.validate_brief_integrity(
        None,
        {"currency_bias": {"USD": "neutral"}, "risk_sentiment": "risk-off", "macro_narrative": ""},
        store=store,
    )

    store.errors["dxy"] = RuntimeError("dxy err")
    store.errors["vix"] = RuntimeError("vix err")
    safe_err, iss_err, _ = await BriefContaminationGuard.validate_brief_integrity(None, {}, store=store)
    assert safe_err is False and len(iss_err) == 2
    del store.errors["dxy"]
    del store.errors["vix"]

    # compute_per_symbol_safety: symbols=[], batch error, safety level buckets, per-symbol exception
    assert await BriefContaminationGuard.compute_per_symbol_safety(None, {}, [], store=store) == {}
    store.errors["temporal"] = RuntimeError("batch err")
    monkeypatch.setattr(
        ecds_mod,
        "compute_composite_cds",
        AsyncMock(side_effect=[(0.10, {}), (0.40, {}), (0.55, {}), (0.70, {}), (0.85, {}), RuntimeError("sym boom")]),
    )
    safety_map = await BriefContaminationGuard.compute_per_symbol_safety(
        None, {}, ["S0", "S1", "S2", "S3", "S4", "S5"], store=store
    )
    assert [safety_map[k]["safety_level"] for k in ["S0", "S1", "S2", "S3", "S4", "S5"]] == [
        "safe",
        "warning",
        "sync_required",
        "block_buysell",
        "abort",
        "block_buysell",
    ]
    del store.errors["temporal"]

    # check_magnitude_based_staleness
    brief_naive = datetime(2026, 5, 11, 8, 0)
    assert await BriefContaminationGuard.check_magnitude_based_staleness(None, "EURUSD", brief_naive, store=store) == (
        False,
        "",
    )
    store.h4_around = [ProtocolBarSample(datetime(2026, 5, 11, 8, 0), 0.0)]
    store.latest_h4 = ProtocolBarSample(now_clk, 1.10)
    assert await BriefContaminationGuard.check_magnitude_based_staleness(
        None, "EURUSD", now_clk, settings={"ssvp": {"magnitude_staleness_thresholds": {"EURUSD": 0.5}}}, store=store
    ) == (False, "")
    store.h4_around = [ProtocolBarSample(datetime(2026, 5, 11, 8, 0, tzinfo=timezone.utc), 1.00)]
    store.latest_h4 = ProtocolBarSample(now_clk, 1.05)
    is_stale, msg_stale = await BriefContaminationGuard.check_magnitude_based_staleness(
        None, "EURUSD", now_clk, store=store
    )
    assert is_stale is True and "PRICE-STALE BRIEF" in msg_stale
    store.latest_h4 = ProtocolBarSample(now_clk, 1.001)
    assert await BriefContaminationGuard.check_magnitude_based_staleness(None, "EURUSD", now_clk, store=store) == (
        False,
        "",
    )

    # SSVPCoordinator full coverage
    coord = SSVPCoordinator(
        settings={"cost_tracking": {"daily_token_limit": 1000}, "ssvp": {"cross_agent_sync_enabled": True}}, store=store
    )
    store.latest_brief = None
    assert (await coord.check_pre_stage2_sync(None, {}))[0] is False

    store.latest_brief = ProtocolBriefRecord(1, now_clk, "{corrupt")
    assert (await coord.check_pre_stage2_sync(None, {}))[0] is False

    store.latest_brief = ProtocolBriefRecord(2, now_clk, json.dumps({"currency_bias": {}}))
    monkeypatch.setattr(
        BriefContaminationGuard, "validate_brief_integrity", AsyncMock(return_value=(False, ["bad"], 0.9))
    )
    assert (await coord.check_pre_stage2_sync(None, {"trading": {"asset_universe": ["EURUSD"]}}))[0] is False

    monkeypatch.setattr(BriefContaminationGuard, "validate_brief_integrity", AsyncMock(return_value=(True, [], 0.6)))
    monkeypatch.setattr(
        BriefContaminationGuard,
        "compute_per_symbol_safety",
        AsyncMock(
            return_value={
                "EURUSD": {"cds": 0.90, "safety_level": "abort", "context": "aborted"},
                "GBPUSD": {"cds": 0.10, "safety_level": "safe", "context": ""},
            }
        ),
    )
    store.configs["api_cost_tracking"] = json.dumps(
        [{"cycle_date": "2026-05-11", "stage1_tokens": 950, "stage2_tokens": 0}]
    )
    ok_low_budget, _, msg_warn = await coord.check_pre_stage2_sync(
        None, {"cost_tracking": {"daily_token_limit": 1000}, "trading": {"asset_universe": ["EURUSD", "GBPUSD"]}}
    )
    assert ok_low_budget is True and "BRIEF WARNING" in msg_warn

    store.configs["api_cost_tracking"] = "{bad"
    monkeypatch.setattr(
        BriefContaminationGuard,
        "compute_per_symbol_safety",
        AsyncMock(return_value={"EURUSD": {"cds": 0.90, "safety_level": "abort", "context": "aborted"}}),
    )
    ok_abort, _, msg_abort = await coord.check_pre_stage2_sync(None, {"trading": {"asset_universe": ["EURUSD"]}})
    assert ok_abort is False and "[SSVP ABORT]" in msg_abort

    store.configs["api_cost_tracking"] = json.dumps([{"cycle_date": "2026-05-11", "stage1_tokens": 10}])
    monkeypatch.setattr(
        BriefContaminationGuard,
        "compute_per_symbol_safety",
        AsyncMock(
            return_value={
                "EURUSD": {"cds": 0.40, "safety_level": "warning", "context": "ctx"},
                "GBPUSD": {"cds": 0.1, "safety_level": "safe", "context": ""},
            }
        ),
    )
    ok_zero_lim, _, _ = await coord.check_pre_stage2_sync(
        None, {"cost_tracking": {"daily_token_limit": 0}, "trading": {"asset_universe": ["EURUSD", "GBPUSD"]}}
    )
    assert ok_zero_lim is True

    # Non-list JSON history + USD budget remaining calculation when daily_token_limit=0
    store.configs["api_cost_tracking"] = json.dumps({"not": "a_list"})
    assert (
        await coord.check_pre_stage2_sync(
            None,
            {
                "cost_tracking": {"daily_token_limit": 0, "daily_budget_usd": 3.0},
                "trading": {"asset_universe": ["EURUSD"]},
            },
        )
    )[0] is True
    store.configs["api_cost_tracking"] = json.dumps([{"cycle_date": "2026-05-11T08:00:00Z", "total_cost_usd": 2.80}])
    ok_usd_low, _, _ = await coord.check_pre_stage2_sync(
        None,
        {
            "cost_tracking": {"daily_token_limit": 0, "trading": {"enforce": True, "daily_budget_usd": 3.0}},
            "trading": {"asset_universe": ["EURUSD", "GBPUSD"]},
        },
    )
    assert ok_usd_low is True

    del store.configs["api_cost_tracking"]
    monkeypatch.setattr(BriefContaminationGuard, "validate_brief_integrity", AsyncMock(return_value=(True, [], 0.1)))
    ok_no_cfg, _, _ = await coord.check_pre_stage2_sync(
        None, {"cost_tracking": {"daily_token_limit": 1000}, "trading": {"asset_universe": ["EURUSD", "GBPUSD"]}}
    )
    assert ok_no_cfg is True

    ctx_map = await coord.compute_per_symbol_contexts(None, {}, ["EURUSD", "GBPUSD"])
    assert ctx_map == {"EURUSD": "ctx", "GBPUSD": ""}

    assert await SSVPCoordinator({"ssvp": {"cross_agent_sync_enabled": False}}, store=store).compute_post_stage2_sync(
        None, {"EURUSD": {"decision": "buy"}}
    ) == ({"EURUSD": {"decision": "buy"}}, [])
    assert (await coord.compute_post_stage2_sync(None, {"EURUSD": {"decision": "buy"}, "GBPUSD": {"decision": "buy"}}))[
        1
    ] == []
    upd_sync, sup_sync = await coord.compute_post_stage2_sync(
        None, {"EURUSD": {"decision": "buy", "confidence": 0.2}, "GBPUSD": {"decision": "sell", "confidence": 0.9}}
    )
    assert sup_sync == ["EURUSD"] and upd_sync["EURUSD"]["decision"] == "wait"

    assert coord.build_reconciliation_context(None, 0.5) == ""
    assert "SSVP WARNING" in coord.build_reconciliation_context("EURUSD", 0.40, {"dominant_dimension": "spatial"})
    assert "SSVP CONTEXT MERGE" in coord.build_reconciliation_context("EURUSD", 0.55, {"spatial": 0.4})
    assert "WAIT submission required" in coord.build_reconciliation_context("EURUSD", 0.80, {"temporal": 0.5})
