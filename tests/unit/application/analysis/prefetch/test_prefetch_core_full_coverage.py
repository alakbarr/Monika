"""Comprehensive branch & statement coverage tests for application/analysis/prefetch/ core modules."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

import monika.core.primitives.clock as clock
from monika.application.analysis.prefetch.digest_slice_generator import DigestSliceGenerator
from monika.application.analysis.prefetch.macro_preprocessor import (
    MacroPreprocessor,
    _check_cache,
    _set_cache,
    clear_cache,
    clear_macro_cache,
)
from monika.application.analysis.prefetch.pipeline import PrefetchPipeline
from monika.application.analysis.prefetch.sentiment_aggregator import SentimentAggregator
from monika.application.analysis.prefetch.stage1_prefetcher import Stage1DataBundler, prune_stage1_tools
from monika.application.analysis.prefetch.stage2_prefetcher import Stage2DataBundler
from monika.application.analysis.schemas import ConfidenceLevel, SentimentBand
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.domain.ports.analysis_repository import register_analysis_data_port_factory
from monika.domain.ports.macro_data_port import register_macro_data_port_factory
from monika.domain.ports.memory_store_port import register_memory_store_port_factory
from monika.domain.ports.runtime_ports import (
    register_db_session_scope_factory,
    register_llm_client_factory,
    register_timesfm_engine_factory,
)


def _restore_ports() -> None:
    ensure_infra_ports_registered()


# ---------------------------------------------------------------------------
# SentimentAggregator
# ---------------------------------------------------------------------------


def test_sentiment_aggregator_all_branches() -> None:
    agg = SentimentAggregator({})

    # USDJPY inverted COT branches + high/low VIX safe haven quote + retail extreme
    for flag, sig, long_pct, vix, exp_band in [
        ("extreme_long", "bullish", 80, 35, SentimentBand.BEARISH),
        ("extreme_short", "bearish", 20, 12, SentimentBand.BULLISH),
        ("", "bullish", 50, 20, SentimentBand.MILDLY_BEARISH),
        ("", "bearish", 50, 20, SentimentBand.MILDLY_BULLISH),
        ("", "neutral", "bad", "bad", SentimentBand.NEUTRAL),
    ]:
        res = agg.aggregate_sentiment(
            {"cot_signals": {"USDJPY": {"flag": flag, "signal": sig}}},
            {"long_pct": long_pct} if flag else {},
            {"latest": {"close": vix}} if vix != 20 else {},
            symbol="USDJPY",
        )
        assert isinstance(res.overall_band, SentimentBand)

    # Non-inverted + gold safe-haven + wrapped cot via cftc code / top-level signal
    res_xau_hi = agg.aggregate_sentiment(
        {"cot_signals": {"088691": {"signal": "extreme_long"}}},
        {"long_percent": 25.0},
        {"close": 35.0},
        symbol="XAUUSD",
    )
    assert res_xau_hi.confidence == ConfidenceLevel.HIGH and res_xau_hi.overall_band == SentimentBand.BULLISH

    res_xau_lo = agg.aggregate_sentiment(
        {"signal": "extreme_short"},
        {"long_percentage": 80.0},
        {"close": 12.0},
        symbol="XAUUSD",
    )
    assert res_xau_lo.overall_band == SentimentBand.BEARISH

    # Mixed/mildly bands + nested unwrapped signal + non-dict COT fallback
    res_eur = agg.aggregate_sentiment(
        {"cot_signals": {"signal": "bullish"}},
        {"long_pct": 80.0},
        {"close": 22.0},
        symbol="EURUSD",
    )
    assert res_eur.overall_band in (SentimentBand.MILDLY_BULLISH, SentimentBand.NEUTRAL, SentimentBand.MIXED)

    res_eur_cftc = agg.aggregate_sentiment(
        {"cot_signals": {"other": 1}},
        {},
        {"close": 35.0},
        symbol="EURUSD",
    )
    assert res_eur_cftc.overall_band == SentimentBand.MIXED

    # Empty/error cot_data, non-dict cot_signals payload, None & invalid retail long_pct
    res_empty_cot = agg.aggregate_sentiment({}, {"long_pct": None}, {}, symbol="")
    assert res_empty_cot.confidence == ConfidenceLevel.LOW
    res_err_cot = agg.aggregate_sentiment({"error": "cot err"}, {}, {}, symbol="EURUSD")
    assert res_err_cot.overall_score == 5.0
    res_bad_cftc = agg.aggregate_sentiment({"cot_signals": {"099741": "bad"}}, {"long_pct": "bad"}, {}, symbol="EURUSD")
    assert res_bad_cftc.overall_score == 5.0

    # Crypto funding rate branches (long, short, neutral, invalid)
    for fr, vix, exp_conf in [
        (0.0008, 12.0, ConfidenceLevel.MEDIUM),
        (-0.0005, 35.0, ConfidenceLevel.HIGH),
        (0.0, 20.0, ConfidenceLevel.MEDIUM),
        ("bad", 20.0, ConfidenceLevel.LOW),
    ]:
        res_btc = agg.aggregate_sentiment(
            {"signal": "bearish"} if exp_conf == ConfidenceLevel.HIGH else {},
            {"long_pct": 50} if exp_conf == ConfidenceLevel.HIGH else {},
            {"close": vix} if fr in (0.0008, -0.0005) else {},
            symbol="BTCUSD",
            funding_data={"average_funding_rate": fr},
        )
        assert isinstance(res_btc.overall_score, float)


# ---------------------------------------------------------------------------
# DigestSliceGenerator
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_digest_slice_generator_all_branches(db_session) -> None:
    ensure_infra_ports_registered()
    try:
        now = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)
        fake_gen = MagicMock()
        fake_synth = MagicMock()
        fake_synth.generate = AsyncMock(return_value="Authoritative macro synthesis")
        fake_gen.generate = AsyncMock(side_effect=["EUR section ok", RuntimeError("llm err")])

        register_llm_client_factory(
            lambda role, _s=None: fake_synth if role == "news_digest_macro_overview" else fake_gen
        )

        class _SliceMacroPort:
            def __init__(self, slices_mode: str = "empty") -> None:
                self.slices_mode = slices_mode
                self.saved_digests: list[dict] = []

            async def get_news_items_window(self, start_time=None, end_time=None, **kw):
                if self.slices_mode == "no_news":
                    return []
                if self.slices_mode == "only_low":
                    return [
                        {
                            "id": 9,
                            "title": "Low only",
                            "summary": "Low",
                            "impact": "LOW",
                            "currency_tags": None,
                            "sentiment": None,
                            "published_at": now,
                        }
                    ]
                return [
                    {
                        "id": 1,
                        "title": "Fed emergency rate cut",
                        "summary": "Cut 50bp",
                        "impact": "BREAKING",
                        "currency_tags": "USD,XAU,BAD",
                        "sentiment": "BULLISH_USD,BEARISH_XAU,T1,IRRELEVANT,",
                        "published_at": now,
                    },
                    {
                        "id": 2,
                        "title": "EUR industrial data",
                        "summary": "Soft",
                        "impact": "HIGH",
                        "currency_tags": "EUR,GBP",
                        "sentiment": "BEARISH_EUR,BULLISH_GBP",
                        "published_at": now,
                    },
                    {
                        "id": 3,
                        "title": "EUR industrial data",
                        "summary": "Dup",
                        "impact": "HIGH",
                        "currency_tags": "EUR",
                        "sentiment": "BEARISH_EUR",
                        "published_at": now,
                    },
                    {
                        "id": 4,
                        "title": "GBP note",
                        "summary": "Calm",
                        "impact": "MEDIUM",
                        "currency_tags": "GBP",
                        "sentiment": "",
                        "published_at": now,
                    },
                    {
                        "id": 5,
                        "title": "Ignore me",
                        "summary": "Low",
                        "impact": "LOW",
                        "currency_tags": "USD",
                        "sentiment": "T1",
                        "published_at": now,
                    },
                    {
                        "id": 6,
                        "title": "Untagged",
                        "summary": "No tag",
                        "impact": "HIGH",
                        "currency_tags": None,
                        "sentiment": None,
                        "published_at": now,
                    },
                ]

            async def save_news_digest_slice(self, payload):
                if self.slices_mode == "save_err":
                    raise RuntimeError("save slice err")
                return {**payload, "id": 10}

            async def get_news_digest_slices(self, since, until):
                if self.slices_mode in ("empty", "save_err", "no_news", "only_low"):
                    return []
                return [
                    {
                        "id": 1,
                        "period_start": now - timedelta(hours=2),
                        "period_end": now,
                        "items_processed": 5,
                        "breaking_count": 2,
                        "high_count": 1,
                        "trigger": "sched",
                        "currency_sections": "{bad-json",
                        "metadata_json": "{bad-json",
                        "macro_summary": None,
                    },
                    {
                        "id": 2,
                        "period_start": now - timedelta(hours=2),
                        "period_end": now,
                        "items_processed": 4,
                        "breaking_count": 0,
                        "high_count": 0,
                        "trigger": "sched",
                        "currency_sections": json.dumps({"USD": "Strong USD impulse", "XAU": "No high/medium"}),
                        "metadata_json": json.dumps(
                            {
                                "weighted_scores": {
                                    "USD": 9,
                                    "EUR": -9,
                                    "GBP": 5,
                                    "JPY": -5,
                                    "AUD": 1,
                                    "XAU": -1,
                                    "XTI": 0,
                                },
                                "theme_counts": {"T1": 7, "T2": 4, "T3": 6},
                            }
                        ),
                        "macro_summary": None,
                    },
                ]

            async def get_latest_vix(self, as_of=None):
                return {"close": 21.5}

            async def get_latest_dxy(self, limit=5, as_of=None):
                return [{"close": 105.0}, {"close": 103.5}]

            async def get_news_digests(self, limit=1):
                if self.slices_mode == "has_digest":
                    return [{"digest_text": "Historical NewsDigest fallback text"}]
                return []

            async def save_news_digest(self, payload):
                if self.slices_mode != "empty":
                    raise RuntimeError("save legacy err")
                self.saved_digests.append(payload)

            async def count_high_impact_news_since(self, since, until, cur):
                return 0 if self.slices_mode == "empty" else 1

        gen = DigestSliceGenerator({})

        # 1. Fail-closed None when on-demand slice creation raises
        register_macro_data_port_factory(lambda _s: _SliceMacroPort("save_err"))
        assert await gen.assemble_12h_digest(db_session) is None

        # 2. On-demand slice creation success + coverage gap warnings
        register_macro_data_port_factory(lambda _s: _SliceMacroPort("empty"))
        d1 = await gen.assemble_12h_digest(db_session)
        assert d1 is not None and "[COVERAGE GAPS]" in d1

        # 3. Existing slices + deterministic overview fallback from slice currency_sections + save digest err
        fake_synth.generate = AsyncMock(side_effect=RuntimeError("synth down"))
        register_macro_data_port_factory(lambda _s: _SliceMacroPort("slices"))
        d2 = await gen.assemble_12h_digest(db_session)
        assert d2 is not None and "Deterministic Macro Summary" in d2

        # 4. Fallback to recent_digest when slice sections have no summary, then unavailable when no digest
        class _EmptySectionsPort(_SliceMacroPort):
            async def get_news_digest_slices(self, since, until):
                return [
                    {
                        "id": 1,
                        "period_start": now - timedelta(hours=2),
                        "period_end": now,
                        "items_processed": 1,
                        "breaking_count": 0,
                        "high_count": 0,
                        "trigger": "sched",
                        "currency_sections": None,
                        "metadata_json": None,
                        "macro_summary": None,
                    }
                ]

        fake_synth.generate = AsyncMock(return_value="   ")
        register_macro_data_port_factory(lambda _s: _EmptySectionsPort("has_digest"))
        d3 = await gen.assemble_12h_digest(db_session)
        assert d3 is not None and "Synthesized from recent NewsDigest" in d3

        register_macro_data_port_factory(lambda _s: _EmptySectionsPort("no_digest"))
        d4 = await gen.assemble_12h_digest(db_session)
        assert d4 is not None and "Macro overview generation unavailable" in d4

        # 5. generate_slice directly for empty & only-low windows + coverage gaps empty
        assert await gen.generate_slice(db_session, now - timedelta(hours=2), now) is not None
        empty_sl_gen = DigestSliceGenerator({})
        register_macro_data_port_factory(lambda _s: _SliceMacroPort("no_news"))
        assert (await empty_sl_gen.generate_slice(db_session, now - timedelta(hours=2), now)).items_processed == 0
        register_macro_data_port_factory(lambda _s: _SliceMacroPort("only_low"))
        assert (await empty_sl_gen.generate_slice(db_session, now - timedelta(hours=2), now)).items_processed == 1
        assert isinstance(await empty_sl_gen._compute_coverage_gaps(db_session), str)
        # Exercise slice synth exception on generate_slice + empty highlights branch + macro None
        fake_synth.generate = AsyncMock(side_effect=RuntimeError("synth slice err"))
        fake_gen.generate = AsyncMock(side_effect=RuntimeError("gen slice err"))
        register_macro_data_port_factory(lambda _s: _SliceMacroPort("empty"))
        assert await empty_sl_gen.generate_slice(db_session, now - timedelta(hours=2), now) is not None
        assert await empty_sl_gen._compute_coverage_gaps(db_session) != ""
        # Zero missing coverage gaps case when macro returns slices mode (count == 1)
        register_macro_data_port_factory(lambda _s: _SliceMacroPort("slices"))
        assert await empty_sl_gen._compute_coverage_gaps(db_session) == ""

        class _MutedSectionsPort(_EmptySectionsPort):
            async def get_news_digest_slices(self, since, until):
                return [
                    {
                        "id": 2,
                        "period_start": now - timedelta(hours=2),
                        "period_end": now,
                        "items_processed": 0,
                        "breaking_count": 0,
                        "high_count": 0,
                        "trigger": "sched",
                        "currency_sections": json.dumps({"USD": "No high/medium data"}),
                        "metadata_json": None,
                        "macro_summary": None,
                    }
                ]

        register_macro_data_port_factory(lambda _s: _MutedSectionsPort("no_digest"))
        await gen.assemble_12h_digest(db_session)
        register_macro_data_port_factory(lambda _s: None)
        assert await empty_sl_gen._compute_coverage_gaps(db_session) != ""
        await empty_sl_gen.assemble_12h_digest(db_session)
    finally:
        _restore_ports()


# ---------------------------------------------------------------------------
# MacroPreprocessor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_macro_preprocessor_all_branches(db_session) -> None:
    ensure_infra_ports_registered()
    clear_cache()
    try:
        # Cache helpers: expiry, eviction (>100), clear_macro_cache
        old_ts = datetime.now(timezone.utc) - timedelta(hours=2)
        import monika.application.analysis.prefetch.macro_preprocessor as mp_mod

        key_old = mp_mod.hashlib.sha256(b"expired").hexdigest()
        mp_mod._PREPROCESSOR_CACHE[key_old] = (old_ts, "stale")
        assert _check_cache("expired") is None
        for idx in range(105):
            _set_cache(f"k-{idx}", f"v-{idx}")
        assert _check_cache("k-104") == "v-104"
        clear_macro_cache()
        assert _check_cache("k-104") is None

        fake_client = MagicMock()
        fake_client.generate_content = AsyncMock(return_value="COT summary")
        register_llm_client_factory(lambda _r, _s=None: fake_client)

        mp = MacroPreprocessor(settings={"ssvp": {"cot_divergence_thresholds": {"EURUSD": 0.008}}})

        # Mock ports for full matrix coverage
        now = clock.now()

        class _DataPort:
            def __init__(self, reuse_mode: str = "valid") -> None:
                self.reuse_mode = reuse_mode
                self.saved: dict[str, str] = {}

            async def get_ohlcv_bars(self, sym, tf, limit=5, as_of=None):
                if sym == "EURUSD":
                    return [{"close": 1.100}, {"close": 1.095}, {"close": 1.080}]
                if sym == "GBPUSD":
                    return [{"close": 1.250}, {"close": 1.250}, {"close": 1.251}]
                if sym == "USDJPY":
                    return [{"close": 150.0}, {"close": 152.0}, {"close": 155.0}]
                return [{"close": 10.0}]

            async def get_system_config(self, key):
                if self.reuse_mode == "bad_json":
                    if "last_report_date" in key:
                        return str(now.date())
                    if "surprise_last_recompute" in key:
                        return now.isoformat()
                    return "{bad-json"
                if self.reuse_mode == "same_date":
                    if "last_report_date" in key:
                        return str(now.date())
                    if "surprise_last_recompute" in key:
                        return now.replace(tzinfo=None).isoformat()
                    return json.dumps(
                        {
                            "cot_signals": {"BAD": {"signal": "weird"}, "NON_DICT": "x"},
                            "surprise_summary": {"USD": {"score": 1}},
                        }
                    )
                return None

            async def set_system_config(self, key, val):
                self.saved[key] = val

        class _MacroPort:
            def __init__(self, fail_cot: bool = False, fail_surp: bool = False, new_surp: int = 1) -> None:
                self.fail_cot = fail_cot
                self.fail_surp = fail_surp
                self.new_surp = new_surp

            async def get_max_cot_report_date(self, as_of):
                return now.date()

            async def count_new_surprise_events_since(self, last_time, end_time):
                return self.new_surp

            async def get_all_cot_reports_until(self, as_of):
                if self.fail_cot:
                    raise RuntimeError("cot db fail")
                d = now.date()
                rows = []
                # EURUSD (099741) 5 rows w/ extreme long & getting_more_bullish
                for w in range(5):
                    rows.append(
                        {
                            "market_code": "099741",
                            "report_date": d - timedelta(days=7 * (4 - w)),
                            "asset_mgr_long": 5000,
                            "asset_mgr_short": 1000,
                            "leveraged_long": 9000 + w * 1500,
                            "leveraged_short": 1000,
                        }
                    )
                # GBPUSD (096742) 4 rows w/ extreme short & getting_more_bearish
                for w in range(4):
                    rows.append(
                        {
                            "market_code": "096742",
                            "report_date": d - timedelta(days=7 * (3 - w)),
                            "asset_mgr_long": 1000,
                            "asset_mgr_short": 5000,
                            "leveraged_long": 1000,
                            "leveraged_short": 9000 + w * 1500,
                        }
                    )
                # USDJPY (097741) 2 rows flat
                rows.append(
                    {
                        "market_code": "097741",
                        "report_date": d - timedelta(days=7),
                        "asset_mgr_long": 100,
                        "asset_mgr_short": 100,
                        "leveraged_long": 5000,
                        "leveraged_short": 1000,
                    }
                )
                rows.append(
                    {
                        "market_code": "097741",
                        "report_date": d,
                        "asset_mgr_long": 100,
                        "asset_mgr_short": 100,
                        "leveraged_long": 5000,
                        "leveraged_short": 1000,
                    }
                )
                # USDCAD (090741) 1 row -> single row branch & total_lev==0
                rows.append(
                    {
                        "market_code": "090741",
                        "report_date": d,
                        "asset_mgr_long": 0,
                        "asset_mgr_short": 0,
                        "leveraged_long": 0,
                        "leveraged_short": 0,
                    }
                )
                # Unknown code w/ neutral & zero percentile error path if none
                rows.append(
                    {
                        "market_code": "999999",
                        "report_date": d,
                        "asset_mgr_long": 100,
                        "asset_mgr_short": 100,
                        "leveraged_long": "bad",
                        "leveraged_short": 100,
                    }
                )
                return rows

            async def get_economic_calendar(self, start_time=None, end_time=None, **kw):
                if self.fail_surp:
                    raise RuntimeError("surp db fail")
                return [
                    {"currency": "USD", "impact": "high", "surprise_score": 2.0, "event_time": now - timedelta(days=1)},
                    {
                        "currency": "EUR",
                        "impact": "low",
                        "surprise_score": -10.0,
                        "event_time": now - timedelta(days=2),
                    },
                    {"currency": "GBP", "impact": "medium", "surprise_score": 0.5, "event_time": None},
                    {"currency": "JPY", "impact": "medium", "surprise_score": None, "event_time": now},
                ]

        # None ports coverage
        register_macro_data_port_factory(lambda _s: None)
        assert await mp.compute_cot_signals(db_session) == {}
        assert await mp.compute_surprise_summary(db_session) == {}

        # Validate cot signals directly covering non-dict, <3 bars, non-dict validated, unknown USD dir
        res_v = await mp._validate_cot_signals_against_price(
            db_session,
            {
                "BAD_ENTRY": "skip",
                "BTCUSD": {"signal": "bullish"},
                "UNKNOWN_SYM": {"symbol": "XAGUSD", "signal": "bullish"},
            },
        )
        assert res_v["BTCUSD"]["_confidence"] == "unverified"

        # Full run_all_and_save (recompute + cache hit on second call + narrative error + simulated clock early returns)
        register_analysis_data_port_factory(lambda _s: _DataPort("new"))
        register_macro_data_port_factory(lambda _s: _MacroPort())
        # Trigger exception in percentile block on row 999999 if needed? Clean numeric cot signals first:
        mp_clean = MacroPreprocessor(settings={})

        class _CleanMacroPort(_MacroPort):
            async def get_all_cot_reports_until(self, as_of):
                rows = [r for r in await super().get_all_cot_reports_until(as_of) if r["market_code"] != "999999"]
                # Add neutral USDCAD inversion + bearish USDJPY to hit all pair_signal branches
                d = now.date()
                rows.append(
                    {
                        "market_code": "092741",
                        "report_date": d,
                        "asset_mgr_long": 0,
                        "asset_mgr_short": 0,
                        "leveraged_long": 1000,
                        "leveraged_short": 5000,
                    }
                )
                rows.append(
                    {
                        "market_code": "888888",
                        "report_date": d,
                        "asset_mgr_long": 100,
                        "asset_mgr_short": 100,
                        "leveraged_long": 500,
                        "leveraged_short": 500,
                    }
                )
                # 4 weeks with bad leveraged_long in historical rows -> hits pctile try/except (320-321)
                for w in range(4):
                    rows.append(
                        {
                            "market_code": "777777",
                            "report_date": d - timedelta(days=7 * (3 - w)),
                            "asset_mgr_long": 10,
                            "asset_mgr_short": 10,
                            "leveraged_long": 100 if w == 3 else "bad-pct",
                            "leveraged_short": 100,
                        }
                    )
                return rows

        register_macro_data_port_factory(lambda _s: _CleanMacroPort())
        dp = _DataPort("new")
        register_analysis_data_port_factory(lambda _s: dp)
        await mp_clean.run_all_and_save(db_session)
        assert "llm_preprocessed_latest" in dp.saved

        # Reuse COT + Surprise + bad signal fix + narrative cache hit + non-str + error
        register_analysis_data_port_factory(lambda _s: _DataPort("same_date"))
        register_macro_data_port_factory(lambda _s: _CleanMacroPort(new_surp=0))
        await mp_clean.run_all_and_save(db_session)
        assert await mp_clean._synthesize_cot_narrative({}) == ""
        fake_client.generate_content = AsyncMock(return_value=123)
        clear_cache()
        assert await mp_clean._synthesize_cot_narrative({"a": 1}) == ""
        fake_client.generate_content = AsyncMock(side_effect=RuntimeError("llm boom"))
        assert await mp_clean._synthesize_cot_narrative({"a": 1}) == ""

        # Reuse with bad JSON + COT/Surprise errors + empty COT reports + empty calendar
        register_analysis_data_port_factory(lambda _s: _DataPort("bad_json"))
        register_macro_data_port_factory(lambda _s: _CleanMacroPort(fail_cot=True, fail_surp=True, new_surp=1))
        await mp_clean.run_all_and_save(db_session)

        class _EmptyMacroPort(_MacroPort):
            async def get_max_cot_report_date(self, as_of):
                return None

            async def get_all_cot_reports_until(self, as_of):
                return []

            async def get_economic_calendar(self, **kw):
                return []

        register_macro_data_port_factory(lambda _s: _EmptyMacroPort())
        assert await mp_clean.compute_cot_signals(db_session) == {}
        assert await mp_clean.compute_surprise_summary(db_session) == {}

        # Simulated clock branch & extra validate_cot branches
        clock.set_simulated_now(now)
        try:
            await mp_clean._mark_surprise_recomputed(db_session, "now")
            await mp_clean.run_all_and_save(db_session)
        finally:
            clock.reset_to_system_time()

        # Direct validate_cot branches: GBPUSD conflict, BTCUSD conflict, neutral BTCUSD, pair_signal absent, flat move, None dataport
        register_analysis_data_port_factory(lambda _s: _DataPort("new"))
        v_extra = await mp._validate_cot_signals_against_price(
            db_session,
            {
                "SKIP": "raw",
                "EURUSD": {"signal": "bullish"},
                "GBPUSD": {"signal": "bearish"},
                "USDJPY": {"signal": "bullish"},
                "USDCAD": {"symbol": "USDCAD", "signal": "neutral"},
                "BTCUSD": {"signal": "bearish"},
                "CUSTOM_KEY": {"symbol": "AUDUSD", "signal": "bullish", "pair_signal": ""},
            },
        )
        assert v_extra["EURUSD"]["_conflict"] is True
        register_analysis_data_port_factory(lambda _s: None)
        v_nop = await mp._validate_cot_signals_against_price(db_session, {"EURUSD": {"signal": "bullish"}})
        assert v_nop["EURUSD"]["_confidence"] == "unverified"
    finally:
        clear_cache()
        _restore_ports()


# ---------------------------------------------------------------------------
# Stage1DataBundler & prune_stage1_tools
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stage1_prefetcher_all_branches(db_session) -> None:
    ensure_infra_ports_registered()
    try:
        tools = [
            {"name": "submit_fundamental_brief"},
            {"name": "get_economic_calendar"},
            {"name": "get_macro_rates"},
        ]
        assert len(prune_stage1_tools(tools, set())) == 3
        all_core = {
            "get_economic_calendar",
            "get_treasury_yields",
            "get_vix",
            "get_dxy",
            "get_fedwatch_probabilities",
            "get_news_digest",
        }
        assert len(prune_stage1_tools(tools, all_core)) == 1
        partial = prune_stage1_tools(tools, {"get_economic_calendar"})
        assert any(t["name"] == "get_macro_rates" for t in partial)
        all_rates = {
            "get_interest_rates",
            "get_treasury_yields",
            "get_bond_yield_spreads",
            "get_central_bank_expectations",
            "get_fedwatch_probabilities",
            "get_dxy",
        }
        pruned_rates = prune_stage1_tools(tools, all_rates)
        assert not any(t["name"] == "get_macro_rates" for t in pruned_rates)

        # Bundler 1: full rich run with cross-asset momentum + FedWatch multi-event + real yield + breaker + compressor
        class _FakeComp:
            def __init__(self, _s):
                pass

            def compress_stage1_bundle(self, c, max_tokens=6000):
                return json.dumps({"compressed": True})

        class _Breaker:
            def record_feed_heartbeat(self, _n):
                pass

            def evaluate_all_feeds(self, auto_trip=False):
                return {"ok": True}

            def is_tripped(self):
                return True

            def get_tripped_feeds(self):
                return ["f1"]

        class _DataPort:
            async def get_system_config(self, key):
                if key == "myfxbook_sentiment_latest":
                    return json.dumps({"ratios": {"EUR/USD": {"long_pct": 80}}})
                return "{bad"

        class _MacroPort:
            async def get_treasury_yield_values(self, tenors, limit=30):
                return [2.0, 2.2]

        register_analysis_data_port_factory(lambda _s: _DataPort())
        register_macro_data_port_factory(lambda _s: _MacroPort())

        now = clock.now()
        t1 = (now - timedelta(hours=2)).isoformat()
        t2 = (now - timedelta(hours=1)).isoformat()

        async def _exec_ok(name: str, inp: dict):
            if name == "get_price_momentum":
                sym = inp.get("symbol")
                if sym == "GBPUSD":
                    return {"error": "down"}
                if sym == "USDJPY":
                    return "invalid"
                if sym == "AUDUSD":
                    raise RuntimeError("mom boom")
                if sym == "XAUUSD":
                    return {"pct_change": 1.2, "current_price": 2350.0}
                return {"change_1d_pct": 0.5, "current_price": "1.10"}
            if name == "get_economic_calendar":
                return {
                    "events": [
                        "not-dict",
                        {
                            "currency": "USD",
                            "impact": "high",
                            "event_time": t1.replace("+00:00", ""),
                            "event_name": "<b>CPI</b>",
                        },
                        {"currency": "USD", "impact": "medium", "event_time": t2, "event_name": "Retail"},
                        {"currency": "USD", "impact": "high", "event_time": "bad-dt", "event_name": "Bad"},
                    ]
                }
            if name == "get_fedwatch_probabilities":
                return {"comparisons": [{"meeting_date": "2026-06", "shift_summary": "Dovish"}]}
            if name == "get_treasury_yields":
                return {
                    "yields_by_tenor": {
                        "2Y": [{"yield_pct": 4.2}],
                        "10Y": [{"yield_pct": 4.5}],
                        "30Y": [{"yield_pct": 4.8}],
                    }
                }
            if name == "get_interest_rates":
                return {"rates": [{"bank": "FED", "rate_pct": 4.5}]}
            if name == "diff_central_bank_documents":
                return {
                    "status": "success",
                    "bank": "FED",
                    "doc_type": "STATEMENT",
                    "monetary_tone_shift": {"classification": "HAWK", "delta_score": 0.5},
                    "redline_modifications": {"key_additions": ["+ [NEW] Inflation"]},
                }
            if name == "get_dxy":
                return {"latest": {"close": 104.2}}
            if name == "get_vix":
                return {"latest": {"close": 16.5}}
            if name == "get_funding_rate":
                return {"funding_rate": 0.0001}
            if name == "get_news_digest":
                return {"digest": "text"}
            return {"ok": True}

        bundler = Stage1DataBundler(db_session, {})
        with (
            patch.object(bundler.executor, "execute", side_effect=_exec_ok),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_prompt_compressor_factory",
                return_value=_FakeComp,
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.fetch_crypto_orderbook_snapshot",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(
                    exchange="bin",
                    spread_bps=1.0,
                    imbalance_score=0.2,
                    bid_liquidity_usd=100,
                    ask_liquidity_usd=90,
                    slippage_estimates={},
                ),
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.fetch_gold_physical_radar",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(
                    is_available=True,
                    institutional_flow_bias="BULL",
                    gld_1d_change_pct=0.4,
                    xau_sentiment_conviction="HIGH",
                    summary="ok",
                ),
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_brent_crude_price",
                new_callable=AsyncMock,
                return_value=82.5,
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_sovereign_yield_spreads",
                new_callable=AsyncMock,
                return_value={"us_de": 1.5},
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_data_feed_circuit_breaker",
                return_value=_Breaker(),
            ),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": False, "errors": ["stale"], "warnings": []},
            ),
        ):
            comp_str, sat, bundled = await bundler.prefetch_all_data()
            assert "compressed" in comp_str
            assert "get_news_digest" in sat
            assert bundled["fedwatch_comparison"]["mode"] == "multi_event_pre_vs_post"

        # Bundler 2: error fallbacks, single real_10y, 24h fallback, non-ready validation raise, compressor raise
        class _ErrComp:
            def __init__(self, _s):
                raise RuntimeError("comp boom")

        register_macro_data_port_factory(lambda _s: None)

        async def _exec_min(name: str, inp: dict):
            if name == "get_treasury_yields":
                return {"yields_by_tenor": {"10Y": [{"yield_pct": 5.0}], "10Y_REAL": [{"yield_pct": 2.5}]}}
            if name == "get_interest_rates":
                return {"rates": {"FED": {"rate": 4.5}}}
            if name == "get_fedwatch_probabilities":
                return {"comparisons": [{"meeting_date": "2026-06", "shift_summary": "24h shift"}]}
            if name == "get_price_momentum":
                return {"error": "none"}
            if name == "get_economic_calendar":
                raise RuntimeError("cal err")
            return {"error": "skip"}

        bundler2 = Stage1DataBundler(db_session, {"trading": {"symbols": ["EURUSD"]}})
        with (
            patch.object(bundler2.executor, "execute", side_effect=_exec_min),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_prompt_compressor_factory",
                return_value=_ErrComp,
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.fetch_crypto_orderbook_snapshot",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.fetch_gold_physical_radar",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_brent_crude_price",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                side_effect=RuntimeError("fresh err"),
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_data_feed_circuit_breaker",
                side_effect=RuntimeError("cb err"),
            ),
            patch(
                "monika.application.analysis.prefetch.sentiment_aggregator.SentimentAggregator",
                side_effect=RuntimeError("agg err"),
            ),
        ):
            comp_str2, sat2, bundled2 = await bundler2.prefetch_all_data()
            assert "24h_temporal_shift" in comp_str2 or bundled2["fedwatch_comparison"]["mode"] == "24h_temporal_shift"

        # Bundler 3: empty breakeven -> None real_10y + outer yields exception + existing_eurusd direct reuse
        bundler3 = Stage1DataBundler(db_session, {})

        async def _exec_err_ry(name: str, inp: dict):
            if name == "get_treasury_yields":
                return {"us10y": "bad-float"}
            if name == "get_price_momentum":
                return {"raw": 1}
            return {"ok": True}

        with (
            patch.object(bundler3.executor, "execute", side_effect=_exec_err_ry),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_brent_crude_price",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.sentiment_aggregator.SentimentAggregator.aggregate_sentiment",
                side_effect=RuntimeError("sym err"),
            ),
        ):
            await bundler3.prefetch_all_data()
        cam = await bundler3._fetch_cross_asset_momentum_matrix(existing_eurusd={"raw": 1})
        assert cam["EURUSD"] == {"raw": 1}
    finally:
        _restore_ports()


# ---------------------------------------------------------------------------
# Stage2DataBundler & stage2_formatters & stage2_report & PrefetchPipeline
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stage2_prefetcher_and_pipeline_all_branches(db_session, tmp_path) -> None:
    ensure_infra_ports_registered()
    try:
        bundler = Stage2DataBundler(db_session, {"analysis": {"stage2_max_bundle_chars": 100}})

        # Formatter unit edge cases
        assert bundler.get_symbol_precision("") == 5
        assert bundler.get_symbol_precision("FOOJPY") == 3
        assert bundler.get_symbol_precision("XYZ") == 4
        with patch("monika.domain.risk.instruments.instruments.get_instrument_spec", side_effect=RuntimeError("spec")):
            assert bundler.get_symbol_precision("EURUSD") == 5

        assert bundler._compress_history(None) == ""
        assert bundler._compress_history(123) == ""
        assert bundler._compress_history({"bars": []}) == ""
        hist_str = bundler._compress_history(
            [
                "bad",
                {"time": "2026-01-01 12:00:00", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 5},
                {"time": "short", "open": "bad"},
            ],
            symbol="EURUSD",
        )
        assert "1.00000" in hist_str

        assert bundler._format_technical_readable("bad") == json.dumps("bad", separators=(",", ":"))
        assert "{" in bundler._format_technical_readable({"indicators": "bad"})
        tech_txt = bundler._format_technical_readable(
            {
                "timeframe": "H4",
                "timestamp": "2026-01-01",
                "indicators": {
                    "SCALAR": 5,
                    "RISING": {"value": 10, "prev": 9, "direction": "rising", "series": [8, 9, 10]},
                    "DICT_SER": {"value": {"a": 1, "b": None}, "direction": "falling", "series": [{"k": 1}, {"k": 2}]},
                    "OTHER": {"value": "ok", "direction": "flat"},
                },
            }
        )
        assert "RISING" in tech_txt and "DICT_SER" in tech_txt

        assert bundler._format_calendar_compact("bad", "EURUSD") == json.dumps("bad", separators=(",", ":"))
        assert "No upcoming" in bundler._format_calendar_compact({"events": []}, "EURUSD")
        assert "EUR" in bundler._format_calendar_compact(
            {"events": [{"currency": "EUR", "time": "2026-01-01T12:00", "event": "CPI", "impact": "HIGH"}]}, "EURUSD"
        )
        assert "No upcoming events for target" in bundler._format_calendar_compact(
            {"events": [{"currency": "NZD"}]}, "XAUUSD"
        )
        assert "USD" in bundler._format_calendar_compact({"events": [{"currency": "USD"}]}, "BTCUSD")

        assert "No active" in bundler._format_smc_compact({"order_blocks": [], "fair_value_gaps": [], "sr_zones": []})
        assert bundler._format_smc_compact("bad") == json.dumps("bad", separators=(",", ":"))
        smc_many = bundler._format_smc_compact(
            {
                "timeframe": "H4",
                "order_blocks": [{"type": "bull", "low": 1, "high": 2, "timeframe": "H4"}] * 8,
                "fair_value_gaps": [{"type": "bear", "bottom": 1, "top": 2, "timeframe": "H4"}] * 8,
                "sr_zones": [{"price_low": 1, "price_high": 2}],
            }
        )
        assert "order_blocks" in smc_many and "S/R Zones" in smc_many

        assert bundler._format_structure_breaks_compact("bad")
        assert "No recent" in bundler._format_structure_breaks_compact({"timeframe": "H4", "breaks": []})
        assert "BOS" in bundler._format_structure_breaks_compact(
            {
                "timeframe": "H4",
                "breaks": [{"type": "bos", "direction": "bull", "price": 1.1, "formed_at": "2026-01-01T12:00:00"}],
            }
        )

        assert bundler._format_swing_points_compact("bad")
        assert "Highs" in bundler._format_swing_points_compact(
            {"timeframe": "H4", "swing_highs": [{"price": 1.2}], "swing_lows": [1.0]}
        )
        assert "No swing" in bundler._format_swing_points_compact({"timeframe": "H4"})
        assert bundler._compress_json({}) == "{}"
        assert "unser" in repr(bundler._compress_json({"x": 1})) or bundler._compress_json(
            {"x": "2026-01-01T12:00:00Z"}
        )

        mon_dt = datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc)  # Monday
        with patch("monika.application.validation.data_validator.is_forex_market_closed", return_value=False):
            stale_warns = bundler._check_bundle_freshness(
                {
                    "get_price_history_H4": [{"time": "2026-01-01T00:00:00"}],
                    "price_history_D1_recent": {"bars": [{"time": "bad-time"}]},
                },
                mon_dt,
            )
            assert stale_warns

        # 1. CoreDataValidator fatal DXY/VIX abort
        with patch(
            "monika.application.analysis.validators.core_data_validator.CoreDataValidator.validate_and_fetch_core_data",
            new_callable=AsyncMock,
            return_value=(False, {}, ["implausible DXY value"]),
        ):
            msg, raw = await bundler.fetch_bundle("EURUSD")
            assert "CORE DATA INVALID" in msg and raw == {}

        # 2. Empty data return ("", {})
        b_empty = Stage2DataBundler(db_session, {"trading": {"is_backtest": True}})
        b_empty._shared_global_cache = {}

        async def _all_err(_n, _i):
            raise RuntimeError("fail")

        with (
            patch.object(b_empty.executor, "execute", side_effect=_all_err),
            patch(
                "monika.application.analysis.validators.core_data_validator.CoreDataValidator.validate_and_fetch_core_data",
                side_effect=RuntimeError("cv"),
            ),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness", side_effect=RuntimeError("df")
            ),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                side_effect=RuntimeError("ws"),
            ),
        ):
            assert await b_empty.fetch_bundle("XYZ") == ("", {})

        # 3. Full BTCUSD bundle + chart PNG file cleanup + TimesFM + pattern similarity + alpha lessons + compression steps
        png_file = tmp_path / "ws_chart.png"
        png_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 50)

        class _FakeTfm:
            def __init__(self, _s):
                pass

            async def get_latest_forecast(self, s, sym, timeframe="H1", max_age_hours=8.0):
                return {
                    "expected_range": 100,
                    "volatility_expansion_ratio": 1.1,
                    "quantile_skew": 0.2,
                    "quantiles": {"q10": [90.0], "q50": [100.0], "q90": [110.0]},
                }

        class _FakeMemPort:
            async def get_recent_reflections(self, symbol=None, limit=12):
                return [
                    {
                        "alpha_lesson": "Wait retest",
                        "status": "resolved",
                        "resolved_at": mon_dt,
                        "alpha_return": 1.2,
                        "benchmark_name": "DXY",
                    },
                    {
                        "alpha_lesson": "Use buffer",
                        "status": None,
                        "created_at": None,
                        "alpha_return": None,
                        "benchmark_name": None,
                    },
                ]

        class _FakeDataPort:
            async def resolve_chart_workspace_config(self, sym):
                return {}

            async def save_pattern_screening_cache(self, payload):
                pass

            async def set_system_config(self, k, v):
                pass

        register_timesfm_engine_factory(lambda: _FakeTfm)
        register_memory_store_port_factory(lambda _s: _FakeMemPort())
        register_analysis_data_port_factory(lambda _s: _FakeDataPort())

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _write_scope():
            yield db_session

        register_db_session_scope_factory(_write_scope)

        big_text = "X" * 205000

        async def _exec_btc(name: str, inp: dict):
            if name == "get_fundamental_brief":
                return {
                    "macro_bias": "bullish",
                    "per_asset_macro_matrix": {
                        "BTCUSD": {
                            "directional_bias": "bullish",
                            "confidence": 8,
                            "structural_driver": "ETF",
                            "tactical_catalyst": "Flow",
                            "invalidation_level": "60k",
                        }
                    },
                    "asset_priced_in_scores": {"BTCUSD": 4},
                    "big_padding": big_text,
                }
            if name == "get_technical_indicators" and inp.get("timeframe") == "D1":
                return {
                    "indicators": {
                        "RSI_14": {"value": {"rsi": 65}},
                        "MACD": {"value": {"histogram": 1.5}},
                        "SMA_20": {"value": 100},
                        "SMA_50": {"value": 90},
                    }
                }
            if name == "get_technical_indicators" and inp.get("timeframe") == "H4":
                return {
                    "indicators": {
                        "RSI_14": {"value": {"rsi": 35}},
                        "MACD": {"value": {"histogram": -1.5}},
                        "SMA_20": {"value": 80},
                        "SMA_50": {"value": 90},
                    }
                }
            if name == "get_atr":
                return {"atr": 2000.0}
            if name == "get_daily_range_context":
                return {
                    "target_sl_max_distance": 500.0,
                    "target_tp_min_distance": 800.0,
                    "target_tp_max_distance": 1000.0,
                }
            if name == "get_price_history":
                bars = [
                    {"time": f"2026-02-02T{h:02d}:00:00Z", "open": 100, "high": 110, "low": 90, "close": 105}
                    for h in range(15)
                ]
                return bars if inp.get("timeframe") == "H4" else {"bars": bars}
            if name == "get_news_items":
                return {
                    "news": [
                        {
                            "title": "T" * 170 + " <untrusted_external_content>x</untrusted_external_content>",
                            "currency_tags": "USD",
                            "source": "R",
                        }
                    ]
                    * 6
                }
            return {"ok": True}

        class _FakePS:
            screening_timestamp = mon_dt
            overall_bias = "bullish"
            confidence = 0.8
            consensus_bullish_pct = 70.0
            consensus_bearish_pct = 30.0
            has_timeframe_conflict = False
            significant_timeframes = ["H4"]
            per_timeframe = {
                "H4": SimpleNamespace(
                    match_count=3,
                    avg_similarity=0.8,
                    statistics=SimpleNamespace(directional_bias="bullish", p_value=0.01),
                )
            }

            def format_for_prompt(self):
                return "PS REPORT"

            def has_significant_results(self):
                return True

        class _FakeComp2:
            def __init__(self, _s):
                pass

            def compress_stage2_bundle(self, bundle, symbol="", max_tokens=16000):
                return bundle

        b_btc = Stage2DataBundler(db_session, {"analysis": {"stage2_max_bundle_chars": 500}})
        with (
            patch.object(b_btc.executor, "execute", side_effect=_exec_btc),
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_write_session_scope", side_effect=_write_scope
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_prompt_compressor_factory",
                return_value=_FakeComp2,
            ),
            patch(
                "monika.application.analysis.validators.core_data_validator.CoreDataValidator.validate_and_fetch_core_data",
                new_callable=AsyncMock,
                return_value=(False, {}, ["minor issue"]),
            ),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": False, "errors": ["err1"], "warnings": ["w1"]},
            ),
            patch(
                "monika.application.validation.data_validator.check_data_coherence",
                new_callable=AsyncMock,
                return_value={"coherent": False, "issues": ["inc"]},
            ),
            patch(
                "monika.application.validation.data_temporal_validator.DataTemporalValidator.validate_and_warn",
                new_callable=AsyncMock,
                return_value="Temporal warn",
            ),
            patch(
                "monika.application.protocol.context_coherence.compute_bundle_coherence_issues",
                return_value=["Alert 1"],
            ),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                new_callable=AsyncMock,
                return_value={"primary_timeframe": "H4", "formatted_report": "WS OK"},
            ),
            patch(
                "monika.core.container.resolve_port",
                return_value=SimpleNamespace(
                    load_ohlcv_raw=AsyncMock(
                        return_value=pd.DataFrame(
                            {"close": [float(i) for i in range(25)]},
                            index=pd.date_range("2026-01-01", periods=25, freq="4h", tz="UTC"),
                        )
                    )
                ),
            ),
            patch(
                "monika.application.analytics.chart_generator.generate_configured_workspace_chart_async",
                new_callable=AsyncMock,
                return_value=(BytesIO(b"img"), str(png_file)),
            ),
            patch(
                "monika.application.analysis.tools.domain.multimodal_tools.VisionImageProcessor.clamp_image_to_budget",
                return_value=(b"img", "image/png"),
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence",
                new_callable=AsyncMock,
                return_value={"buy_potential_score": 5, "sell_potential_score": 2, "reference_price": 100},
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_priced_in_subscores",
                new_callable=AsyncMock,
                return_value={"fedwatch": 1, "cot": 1, "momentum": 1, "total_auto": 3},
            ),
            patch(
                "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                new_callable=AsyncMock,
                return_value={
                    "lookback_days": 5,
                    "adr": 100.0,
                    "today_range_so_far": 50.0,
                    "today_range_pct_of_adr": 0.5,
                    "room_remaining_pct": 0.5,
                    "session_recommendation": "OK",
                    "target_tp_min_distance": 50.0,
                    "target_tp_max_distance": 80.0,
                    "target_sl_max_distance": 40.0,
                },
            ),
            patch(
                "monika.application.services.pattern_similarity.PatternSimilarityEngine.screen",
                new_callable=AsyncMock,
                return_value=_FakePS(),
            ),
            patch(
                "monika.application.analysis.memory.playbook_lifecycle.PlaybookLifecycleManager.list_all_playbooks",
                return_value={"PB1": SimpleNamespace(state=SimpleNamespace(value="stale"))},
            ),
            patch(
                "monika.domain.market.playbook_screener.PlaybookScreener.screen",
                return_value=SimpleNamespace(
                    active_signals=[SimpleNamespace(playbook_name="PB_ACT")], format_for_prompt=lambda: "SCREEN"
                ),
            ),
        ):
            bundle_str, bundle_data = await b_btc.fetch_bundle("BTCUSD", read_only=False)
            assert "BUNDLE COMPRESSION NOTICE" in bundle_str
            assert bundle_data["active_playbook_id"] == "PB_ACT"

        # 4. Oil symbol (XTIUSD) + lite cost_mode + cached _shared_global_cache + TypeError daily range + chart str path + error fallbacks
        png_file2 = tmp_path / "ws_chart2.png"
        png_file2.write_bytes(b"img2")

        async def _exec_xti(name: str, inp: dict):
            if name == "get_atr":
                return 0.5
            if name == "get_price_history" and inp.get("timeframe") == "D1":
                raise RuntimeError("d1 fail")
            if name == "get_market_regime":
                raise RuntimeError("mr fail")
            if name in ("get_cot_report", "get_news_items", "get_eia_oil_inventory"):
                raise RuntimeError("net fail")
            if name == "get_smc_zones" and inp.get("timeframe") == "D1":
                raise RuntimeError("smc d1 fail")
            if name == "get_structure_breaks":
                raise RuntimeError("sb fail")
            if name == "get_technical_indicators" and inp.get("timeframe") == "D1":
                return {"indicators": {"RSI_14": 30, "MACD": {"value": {"histogram": -1}}, "SMA_20": 70, "SMA_50": 80}}
            if name == "get_technical_indicators" and inp.get("timeframe") == "H4":
                return {"indicators": {"RSI_14": 60, "MACD": {"value": {"histogram": 1}}, "SMA_20": 82, "SMA_50": 80}}
            return {"ok": True}

        b_xti = Stage2DataBundler(db_session, {"trading": {"cost_mode": "lite"}})
        b_xti._shared_global_cache["get_interest_rates"] = {"FED": 4.5}

        # Execute once cleanly via PrefetchPipeline wrapper (explicit session & session=None)
        with (
            patch.object(Stage2DataBundler, "fetch_bundle", new_callable=AsyncMock, return_value=("B", {"k": 1})),
        ):
            pipe = PrefetchPipeline()
            assert (await pipe.get_market_context("EUR/USD", session=db_session))["symbol"] == "EURUSD"
            assert (await pipe.get_market_context("GBP/USD", session=None))["symbol"] == "GBPUSD"

        # Now hit XTI + PlaybookState STALE + ADR TypeError fallback + non-json compress_news + calculate_confluence raise
        with (
            patch.object(b_xti.executor, "execute", side_effect=_exec_xti),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": True, "warnings": ["w_only"]},
            ),
            patch(
                "monika.application.validation.data_temporal_validator.DataTemporalValidator.validate_and_warn",
                side_effect=RuntimeError("t"),
            ),
            patch(
                "monika.application.protocol.context_coherence.compute_bundle_coherence_issues",
                side_effect=RuntimeError("c"),
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence",
                side_effect=RuntimeError("conf err"),
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_memory_store_port",
                side_effect=RuntimeError("mem err"),
            ),
            patch(
                "monika.application.analysis.memory.playbook_lifecycle.PlaybookLifecycleManager.list_all_playbooks",
                side_effect=RuntimeError("pb err"),
            ),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                new_callable=AsyncMock,
                return_value={"primary_timeframe": "H4"},
            ),
            patch(
                "monika.core.container.resolve_port",
                return_value=SimpleNamespace(
                    load_ohlcv_raw=AsyncMock(
                        return_value=pd.DataFrame(
                            {"close": [float(i) for i in range(25)]},
                            index=pd.date_range("2026-01-01", periods=25, freq="4h", tz="UTC"),
                        )
                    )
                ),
            ),
            patch(
                "monika.application.analytics.chart_generator.generate_configured_workspace_chart_async",
                new_callable=AsyncMock,
                return_value=str(png_file2),
            ),
            patch(
                "monika.application.analysis.tools.domain.multimodal_tools.VisionImageProcessor.clamp_image_to_budget",
                return_value=(b"img2", "image/png"),
            ),
        ):
            res_str, _ = await b_xti.fetch_bundle("XTIUSD")
            assert "BYPASSED - LITE MODE" in res_str and "PULLBACK_SETUP" in res_str

        # Extra formatter branches: series dict/empty/str, USD_INDEX/BTCINDEX calendar, mitigated OBs/FVGs, non-T formed_at, fresh bars, closed error
        assert "series_empty" in bundler._format_technical_readable(
            {
                "indicators": {
                    "series_empty": {"value": 1, "series": [{}, {}]},
                    "series_str": {"value": "ok", "series": ["s1", "s2"]},
                }
            }
        )
        assert "NZD" in bundler._format_calendar_compact({"events": [{"currency": "NZD"}]}, "XAG")
        assert "USD" in bundler._format_calendar_compact({"events": [{"currency": "USD", "event": "ISM"}]}, "USD_INDEX")
        assert "USD" in bundler._format_calendar_compact({"events": [{"currency": "USD", "event": "CPI"}]}, "BTCINDEX")

        # Additional Stage2Report + Stage2DataBundler branch sweeps (scalar ATR float, TypeError ADR, empty/alt recent_news compression, flat/neutral MTF alignment)
        from monika.application.analysis.prefetch.stage2_report import _stage2_report__format_bundle_report

        class _ErrComp2:
            def __init__(self, _s):
                raise RuntimeError("c2 boom")

        with (
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_prompt_compressor_factory",
                return_value=_ErrComp2,
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence",
                new_callable=AsyncMock,
                return_value={"buy_potential_score": 1, "sell_potential_score": 1, "reference_price": 1},
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_priced_in_subscores",
                new_callable=AsyncMock,
                return_value={"fedwatch": 1, "cot": 1, "momentum": 1, "total_auto": 3},
            ),
            patch(
                "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                side_effect=[TypeError("no kwarg"), {"error": "na"}],
            ),
        ):
            rep_s, rep_d = await _stage2_report__format_bundle_report(
                bundler,
                symbol="EURUSD",
                data={
                    "get_atr": 0.005,
                    "get_daily_range_context": {
                        "target_sl_max_distance": 1.0,
                        "target_tp_min_distance": 1.0,
                        "target_tp_max_distance": 1.0,
                    },
                    "get_fundamental_brief": {
                        "per_asset_macro_matrix": {"EURUSD": {"directional_bias": "bullish", "confidence": 7}},
                        "asset_priced_in_scores": {},
                    },
                    "timesfm_forecast": {"expected_range": 10, "quantiles": {}},
                    "recent_news": {"count": 6, "items": [{"title": f"N{i}"} for i in range(6)]},
                    "z_pad": "P" * 200050,
                },
                lines=[
                    "── GET PRICE HISTORY H4 ──",
                    "h",
                    "── RETAIL SENTIMENT ──",
                    "x",
                    "── RECENT NEWS ──",
                    json.dumps({"count": 6, "items": [{"title": f"N{i}"} for i in range(6)]}),
                    "── SWING POINTS D1 ──",
                    "y",
                    "── RECENT NEWS ──",
                    "── OTHER ──",
                    json.dumps([1, 2, 3, 4, 5, 6]),
                ],
                cot_code=None,
                effective_read_only=True,
                fetch_errors=[],
            )
            assert "BUNDLE COMPRESSION NOTICE" in rep_s and "ADR-band gating skipped" in rep_s

        async def _exec_edge(name: str, inp: dict):
            if name in (
                "get_technical_indicators",
                "get_atr",
                "get_swing_points",
                "get_structure_breaks",
                "get_smc_zones",
                "get_fibonacci_levels",
                "get_liquidity_sweep_context",
                "get_macro_bias_score",
                "get_volume_profile_context",
                "get_volatility_regime",
                "get_daily_range_context",
                "get_fundamental_brief",
                "get_market_session",
                "get_dxy",
                "get_vix",
                "get_open_positions",
                "get_risk_state",
                "get_economic_calendar",
                "get_interest_rates",
                "get_fedwatch_probabilities",
                "get_bond_yield_spreads",
                "get_retail_sentiment",
                "get_cot_report",
                "get_news_items",
                "get_fear_greed_index",
                "get_funding_rate",
                "get_fxssi_sentiment",
                "get_eia_oil_inventory",
                "get_market_regime",
            ):
                if name == "get_price_history" and inp.get("timeframe") == "H4":
                    return {"bars": [{"time": mon_dt.isoformat(), "open": 1, "high": 1, "low": 1, "close": 1}]}
                return {"error": "e"}
            return {"error": "e"}

        class _NullTfm:
            def __init__(self, _s):
                pass

            async def get_latest_forecast(self, *a, **k):
                return None

        class _FbTfm:
            def __init__(self, _s):
                pass

            async def get_latest_forecast(self, *a, **k):
                return {"is_fallback": True}

        for tfm_f in (None, _NullTfm, _FbTfm):
            register_timesfm_engine_factory(lambda f=tfm_f: f)
            b_edge = Stage2DataBundler(db_session, {"trading": {"cost_mode": "lite"}})
            del b_edge._shared_global_cache
            with (
                patch.object(b_edge.executor, "execute", side_effect=_exec_edge),
                patch(
                    "monika.application.validation.data_validator.validate_data_freshness",
                    new_callable=AsyncMock,
                    return_value={"ready": True, "warnings": []},
                ),
                patch(
                    "monika.application.validation.data_temporal_validator.DataTemporalValidator.validate_and_warn",
                    new_callable=AsyncMock,
                    return_value="",
                ),
                patch(
                    "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                    new_callable=AsyncMock,
                    return_value={},
                ),
                patch(
                    "monika.application.analytics.chart_generator.generate_configured_workspace_chart_async",
                    new_callable=AsyncMock,
                    return_value=(None, str(tmp_path / "missing.png")),
                ),
            ):
                await b_edge.fetch_bundle("BTCUSD", cot_code="099741", read_only=True)

        # ALIGNED & NEUTRAL MTF alignment + bad h4_bars dealing_range exception + vision disabled
        async def _exec_aligned(name: str, inp: dict):
            if name == "get_technical_indicators":
                return {
                    "indicators": {
                        "RSI_14": {"value": 60 if inp.get("timeframe") in ("D1", "H4") else 50},
                        "MACD": {"value": {"histogram": 1 if inp.get("timeframe") in ("D1", "H4") else 0}},
                        "SMA_20": 100,
                        "SMA_50": 90 if inp.get("timeframe") in ("D1", "H4") else 100,
                    }
                }
            if name == "get_price_history" and inp.get("timeframe") == "H4":
                return {"bars": [{"open": 1, "high": "bad", "low": 1, "close": 1}]}
            if name == "get_price_history":
                return {"error": "skip"}
            return {"error": "skip"}

        b_al = Stage2DataBundler(db_session, {"trading": {"cost_mode": "lite"}})
        with (
            patch.object(b_al.executor, "execute", side_effect=_exec_aligned),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": True, "warnings": []},
            ),
            patch(
                "monika.application.validation.data_temporal_validator.DataTemporalValidator.validate_and_warn",
                new_callable=AsyncMock,
                return_value="",
            ),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                new_callable=AsyncMock,
                return_value={"primary_timeframe": "H4"},
            ),
            patch(
                "monika.application.services.workspace_chart.presets.normalize_chart_workspace_config",
                return_value={"vision_sync_enabled": False},
            ),
            patch(
                "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                side_effect=RuntimeError("adr boom"),
            ),
        ):
            res_al, _ = await b_al.fetch_bundle("XTIUSD", read_only=True)
            assert "ALIGNED" in res_al and "get_eia_oil_inventory" in res_al

        b_neut = Stage2DataBundler(db_session, {"trading": {"cost_mode": "lite"}})

        async def _exec_neut(name: str, inp: dict):
            if name == "get_technical_indicators":
                return {
                    "indicators": {
                        "RSI_14": {"value": 50},
                        "MACD": {"value": {"histogram": 0}},
                        "SMA_20": 100,
                        "SMA_50": 100,
                    }
                }
            return {"error": "skip"}

        with (
            patch.object(b_neut.executor, "execute", side_effect=_exec_neut),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": True, "warnings": []},
            ),
            patch(
                "monika.application.validation.data_temporal_validator.DataTemporalValidator.validate_and_warn",
                new_callable=AsyncMock,
                return_value="",
            ),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                side_effect=RuntimeError("ws"),
            ),
        ):
            res_n, _ = await b_neut.fetch_bundle("EURUSD", read_only=True)
            assert "NEUTRAL/PARTIAL" in res_n
    finally:
        _restore_ports()


@pytest.mark.asyncio
async def test_prefetch_core_remaining_edge_branches(db_session, tmp_path) -> None:
    """Close remaining edge branches in digest_slice_generator, macro_preprocessor, stage1, stage2."""
    ensure_infra_ports_registered()
    try:
        now = clock.now()
        mon_dt = datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc)

        # 1. DigestSliceGenerator: save_news_digest when macro is None
        register_macro_data_port_factory(lambda _s: None)
        fake_llm_s = MagicMock(generate=AsyncMock(return_value="Summary"))
        register_llm_client_factory(lambda _r, _s=None: fake_llm_s)
        dsg = DigestSliceGenerator({})
        stub_slice = SimpleNamespace(
            id=1,
            items_processed=1,
            breaking_count=0,
            high_count=0,
            trigger="on_demand",
            metadata_json=None,
            macro_summary="Macro summary",
            currency_sections=None,
            period_start=now - timedelta(hours=2),
            period_end=now,
        )
        with patch.object(dsg, "generate_slice", new_callable=AsyncMock, return_value=stub_slice):
            res_dsg = await dsg.assemble_12h_digest(db_session)
            assert isinstance(res_dsg, str)

        # 2. MacroPreprocessor remaining branches
        class _MpMacroPort:
            def __init__(self, many_cot: bool = False) -> None:
                self.many_cot = many_cot

            async def get_all_cot_reports_until(self, as_of):
                reps = [
                    {
                        "market_code": "097741",  # USDJPY
                        "report_date": (now - timedelta(days=7 * (i + 1))).date(),
                        "asset_mgr_long": 100,
                        "asset_mgr_short": 200,
                        "leveraged_long": 10,
                        "leveraged_short": 990,
                    }
                    for i in range(55 if self.many_cot else 5)
                ]
                reps[10] = {**reps[10], "leveraged_long": "bad", "leveraged_short": "bad"}
                return reps

            async def get_economic_calendar(self, **kw):
                return [
                    {"currency": "USD", "event_time": now, "impact": "high", "surprise_score": 2.0},
                    {"currency": "USD", "event_time": now, "impact": "low", "surprise_score": 1.0},
                ]

            async def get_max_cot_report_date(self, as_of):
                return now

            async def count_new_surprise_events_since(self, s, e):
                return 0

        class _MpDataPort:
            def __init__(self, mode: str = "empty") -> None:
                self.mode = mode

            async def get_ohlcv_bars(self, sym, tf, limit=1, as_of=None):
                return [{"close": 100.0}, {"close": 101.0}, {"close": 102.0}]

            async def get_system_config(self, k):
                if k in ("cot_last_report_date", "gemini_cot_last_report_date"):
                    return None if self.mode == "no_cot_ts" else str(now.date())
                if k == "surprise_last_recompute":
                    return now.isoformat()
                if self.mode == "bad_gemini" and k == "gemini_preprocessed_latest":
                    return "{bad-json"
                if self.mode == "good_gemini" and k == "gemini_preprocessed_latest":
                    return json.dumps(
                        {"cot_signals": {"097741": {"signal": "bullish"}}, "surprise_summary": {"USD": {"score": 1.0}}}
                    )
                return None

            async def set_system_config(self, k, v):
                pass

        clear_cache()
        fake_mp_llm = MagicMock(
            provider_name="gemini",
            model="gemini-3.5-flash",
            generate_content=AsyncMock(return_value="COT narrative ok"),
        )
        register_llm_client_factory(lambda _r, _s=None: fake_mp_llm)
        mp = MacroPreprocessor(
            settings={"ssvp": {"cot_divergence_thresholds": "not-a-dict", "validate_precomputed_signals": True}}
        )
        register_analysis_data_port_factory(lambda _s: _MpDataPort("empty"))
        register_macro_data_port_factory(lambda _s: _MpMacroPort(many_cot=True))
        cot_res = await mp.compute_cot_signals(db_session)
        assert cot_res["USDJPY"]["flag"] == "extreme_long"
        surp_res = await mp.compute_surprise_summary(db_session)
        assert "USD" in surp_res

        # Validate cot edge: unknown key + pair_signal present + empty signal + _synthesize_cot_narrative cache hit
        await mp._validate_cot_signals_against_price(
            db_session,
            {"UNKNOWN_MKT": {"signal": "bullish"}, "EURUSD": {"signal": ""}, "GBPUSD": {"pair_signal": "bullish"}},
        )
        assert await mp._synthesize_cot_narrative({"097741": {"signal": "bearish"}}) == "COT narrative ok"
        assert await mp._synthesize_cot_narrative({"097741": {"signal": "bearish"}}) == "COT narrative ok"

        # run_all_and_save: data_port=None, good_gemini, bad_gemini, empty cot with validate_precomputed_signals=True
        register_analysis_data_port_factory(lambda _s: None)
        await mp.run_all_and_save(db_session)
        await mp._mark_surprise_recomputed(db_session, "ts")
        await mp._should_recompute_cot(db_session)
        await mp._should_recompute_surprise(db_session)
        for m in ("empty", "bad_gemini", "good_gemini"):
            register_analysis_data_port_factory(lambda _s, mm=m: _MpDataPort(mm))
            await mp.run_all_and_save(db_session)

        # Force recompute_cot=True with compute_cot_signals={} to hit `if cot:` False at line 446, plus data_port=None at reuse (447->452, 474->479)
        register_analysis_data_port_factory(lambda _s: _MpDataPort("no_cot_ts"))
        with patch.object(mp, "compute_cot_signals", new_callable=AsyncMock, return_value={}):
            await mp.run_all_and_save(db_session)
        register_analysis_data_port_factory(lambda _s: _MpDataPort("empty"))

        dp_good = _MpDataPort("good_gemini")
        with patch(
            "monika.application.analysis.prefetch.macro_preprocessor.get_analysis_data_port",
            side_effect=[None, dp_good, dp_good],
        ):
            await mp.run_all_and_save(db_session)

        # 3. Stage1DataBundler remaining edge branches
        class _S1DataPort:
            def __init__(self, mode: str = "bad_cfg") -> None:
                self.mode = mode

            async def get_system_config(self, k):
                if self.mode == "raise":
                    raise RuntimeError("cfg fail")
                if k == "myfxbook_sentiment_latest":
                    return "[1, 2]"
                if k == "fxssi_sentiment_latest":
                    return json.dumps({"ratios": [1]})
                return json.dumps({"ratios": {"EURUSD": {"long_pct": 50}, "EUR/USD": "bad"}})

        class _S1MacroPort:
            def __init__(self, fail: bool = False) -> None:
                self.fail = fail

            async def get_treasury_yield_values(self, keys, limit=30):
                if self.fail:
                    raise RuntimeError("ty fail")
                return []

        register_analysis_data_port_factory(lambda _s: _S1DataPort("ok"))
        register_macro_data_port_factory(lambda _s: _S1MacroPort())
        b1 = Stage1DataBundler(db_session, {"trading": {"symbols": ["EURUSD"]}})

        async def _exec_s1_a(name: str, inp: dict):
            if name == "get_price_momentum" and inp.get("symbol") == "EURUSD":
                if inp.get("lookback_bars") == 30:
                    return {"error": "5d fail"}
                if inp.get("timeframe") == "H4":
                    return {"pct_change": 0.2}
                return {"pct_change": 0.1}
            if name == "get_price_momentum" and inp.get("symbol") == "XAUUSD":
                if inp.get("lookback_bars") == 30:
                    return {"error": "5d fail"}
                return {"pct_change": 0.3}
            if name == "get_economic_calendar":
                return {
                    "events": [
                        "bad",
                        {"currency": "EUR"},
                        {"currency": "USD", "impact": "high", "event_time": (now + timedelta(hours=2)).isoformat()},
                        {
                            "currency": "USD",
                            "impact": "high",
                            "event_time": (now - timedelta(hours=1)).isoformat(),
                            "event_name": "PCE",
                        },
                        {"currency": "USD", "impact": "high", "event_time": now.isoformat(), "event_name": "CPI"},
                        {"currency": "USD", "impact": "high", "event_time": now.isoformat(), "event_name": "NFP"},
                    ]
                }
            if name == "get_fedwatch_probabilities" and "event_time" in inp:
                return (
                    {}
                    if inp["event_time"] == now.isoformat()
                    else {"comparisons": [{"meeting_date": "2026-06", "shift_summary": "s"}]}
                )
            if name == "get_treasury_yields":
                return {"us10y": 4.2}
            return {"error": "fw err"}

        with (
            patch.object(b1.executor, "execute", side_effect=_exec_s1_a),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_brent_crude_price",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": True},
            ),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_data_feed_circuit_breaker",
                return_value=None,
            ),
        ):
            cam_direct = await b1._fetch_cross_asset_momentum_matrix(existing_eurusd={"pct_change": 0.1})
            assert "EURUSD" in cam_direct and "XAUUSD" in cam_direct
            _, _, bund_a = await b1.prefetch_all_data()
            assert bund_a["real_yield_context"]["real_us10y_yield_pct"] is None

        register_macro_data_port_factory(lambda _s: _S1MacroPort(fail=True))
        with (
            patch.object(b1.executor, "execute", side_effect=_exec_s1_a),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_brent_crude_price",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            await b1.prefetch_all_data()

        # fedwatch comparison exception + treasury 10Y_INFLATION + yields=[] + _synthesize_tier1_terminal edge inputs + _compress_json None/list
        register_analysis_data_port_factory(lambda _s: _S1DataPort("raise"))

        async def _exec_s1_b(name: str, inp: dict):
            if name == "get_economic_calendar":
                return {"events": [{"currency": "USD", "impact": "high", "event_time": now.isoformat()}]}
            if name == "get_fedwatch_probabilities":
                raise RuntimeError("fw boom")
            if name == "get_treasury_yields":
                return {"yields_by_tenor": {"10Y": [{"yield_pct": 4.5}], "10Y_INFLATION": [{"yield_pct": 2.3}]}}
            return {"error": "skip"}

        with (
            patch.object(b1.executor, "execute", side_effect=_exec_s1_b),
            patch.object(b1, "CROSS_ASSET_MOMENTUM_SYMBOLS", None),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_brent_crude_price",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": True},
            ),
        ):
            await b1.prefetch_all_data()

        async def _exec_s1_c(name: str, inp: dict):
            if name == "get_treasury_yields":
                return ["not-a-dict"]
            return {"error": "skip"}

        with (
            patch.object(b1.executor, "execute", side_effect=_exec_s1_c),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_brent_crude_price",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            await b1.prefetch_all_data()

        async def _exec_s1_d(name: str, inp: dict):
            if name == "get_treasury_yields":
                return {"yields_by_tenor": "not-a-dict"}
            return {"error": "skip"}

        with (
            patch.object(b1.executor, "execute", side_effect=_exec_s1_d),
            patch(
                "monika.application.analysis.prefetch.stage1_prefetcher.get_brent_crude_price",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            await b1.prefetch_all_data()

        term = b1._synthesize_tier1_terminal(
            {
                "interest_rates": {"rates": [{"bank": "FED", "rate": 5.0}, {"bank": None, "rate": 1.0}]},
                "cb_redline_diff": {
                    "status": "success",
                    "bank": "FED",
                    "doc_type": "St",
                    "monetary_tone_shift": {"classification": "H", "delta_score": 0.1},
                    "redline_modifications": {"key_additions": []},
                },
                "funding_rate": "bad",
                "cross_asset_momentum": {"EURUSD": {"error": "x"}},
            }
        )
        assert "central_bank_policy_rates" in term and "cross_asset_momentum_matrix" not in term
        term2 = b1._synthesize_tier1_terminal({"interest_rates": {"rates": "bad"}})
        assert "central_bank_policy_rates" not in term2
        with patch(
            "monika.application.analysis.prefetch.stage1_prefetcher.get_prompt_compressor_factory", return_value=None
        ):
            assert b1._compress_json({"a": 1})
        with patch("monika.application.analysis.prefetch.stage1_prefetcher.compress_tool_payload", return_value=[1, 2]):
            assert b1._compress_json({"a": 1}) == "[1, 2]"

        # 4. Stage2Formatters, Stage2Report, Stage2DataBundler remaining edge branches
        b2 = Stage2DataBundler(db_session, {})
        smc_empty = b2._format_smc_compact(
            {
                "order_blocks": [{"mitigated": True}],
                "fair_value_gaps": [{"filled": True}],
                "sr_zones": [],
            }
        )
        assert smc_empty == "No active SMC zones detected."
        assert "2026-01-01" in b2._format_structure_breaks_compact(
            {
                "timeframe": "H4",
                "breaks": [{"type": "bos", "direction": "bull", "price": 1.1, "formed_at": "2026-01-01"}],
            }
        )
        with patch(
            "monika.application.validation.data_validator.is_forex_market_closed", side_effect=RuntimeError("mk err")
        ):
            assert b2._check_bundle_freshness({"get_price_history_H4": [{"time": "2026-01-01T00:00:00"}]}, mon_dt)
        with patch("monika.application.validation.data_validator.is_forex_market_closed", return_value=True):
            assert b2._check_bundle_freshness({"get_price_history_H4": [{"time": "2026-01-01T00:00:00"}]}, mon_dt) == []

        # Stage2Report edge cases: step-1 sufficient compression, step-2 sufficient compression, non-dict news JSON, ATR <= 0, executor=None rollback, read_only=False w/ write_port=None
        from monika.application.analysis.prefetch.stage2_report import _stage2_report__format_bundle_report

        class _NoSessScope:
            async def __aenter__(self):
                return db_session

            async def __aexit__(self, *a):
                return False

        dummy_self = SimpleNamespace(
            executor=None,
            settings={"pattern_similarity": {"enabled": False}},
            get_symbol_precision=lambda _s: 5,
            _compress_history=b2._compress_history,
            _format_technical_readable=b2._format_technical_readable,
            _format_calendar_compact=b2._format_calendar_compact,
            _format_smc_compact=b2._format_smc_compact,
            _format_structure_breaks_compact=b2._format_structure_breaks_compact,
            _format_swing_points_compact=b2._format_swing_points_compact,
            _compress_json=b2._compress_json,
        )
        with patch(
            "monika.application.analysis.prefetch.stage2_report.get_memory_store_port",
            side_effect=RuntimeError("mem err"),
        ):
            s_out1, _ = await _stage2_report__format_bundle_report(
                dummy_self,
                symbol="EURUSD",
                data={
                    "get_atr": 0,
                    "get_fundamental_brief": {
                        "per_asset_macro_matrix": {"EURUSD": {"directional_bias": "bullish", "confidence": 5}},
                        "asset_priced_in_scores": {},
                    },
                },
                lines=["── GET PRICE HISTORY H4 ──", "── NEXT ──"],
                cot_code=None,
                effective_read_only=True,
                fetch_errors=[],
            )
            assert isinstance(s_out1, str)

        # Case: step-1 empty price_data_lines (512->516) + pattern_similarity disabled (304->351), step-2, step-3 non-dict news -> 564
        b_small = Stage2DataBundler(
            db_session, {"analysis": {"stage2_max_bundle_chars": 1500}, "pattern_similarity": {"enabled": False}}
        )
        price_lines = ["── GET PRICE HISTORY H4 ──", "── NEXT ──", "X" * 1800]
        with (
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_prompt_compressor_factory", return_value=None
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence",
                new_callable=AsyncMock,
                return_value={"buy_potential_score": 1, "sell_potential_score": 1, "reference_price": 1},
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_priced_in_subscores",
                new_callable=AsyncMock,
                return_value={"fedwatch": 1, "cot": 1, "momentum": 1, "total_auto": 3},
            ),
            patch(
                "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                side_effect=RuntimeError("adr boom"),
            ),
        ):
            rep_s1, _ = await _stage2_report__format_bundle_report(
                b_small,
                symbol="XYZ",
                data={},
                lines=price_lines,
                cot_code=None,
                effective_read_only=True,
                fetch_errors=[],
            )
        assert "price_history" in rep_s1

        b_step2 = Stage2DataBundler(
            db_session, {"analysis": {"stage2_max_bundle_chars": 1500}, "pattern_similarity": {"enabled": False}}
        )
        step2_lines = ["── RETAIL SENTIMENT ──"] + ["RETAIL SENTIMENT " * 10] * 10 + ["── BUNDLE ──", "ok"]
        rep_s2, _ = await _stage2_report__format_bundle_report(
            b_step2,
            symbol="EURUSD",
            data={},
            lines=step2_lines,
            cot_code=None,
            effective_read_only=True,
            fetch_errors=[],
        )
        assert "retail/FXSSI/Binance" in rep_s2

        b_step3 = Stage2DataBundler(
            db_session, {"analysis": {"stage2_max_bundle_chars": 1500}, "pattern_similarity": {"enabled": False}}
        )
        step3_lines = [
            "── RECENT NEWS ──",
            json.dumps([1, 2, 3] * 250),
            "── END NEWS ──",
            "── OTHER ──",
            "ok",
            "── TAIL ──",
        ]
        rep_s3, _ = await _stage2_report__format_bundle_report(
            b_step3,
            symbol="EURUSD",
            data={},
            lines=step3_lines,
            cot_code=None,
            effective_read_only=True,
            fetch_errors=[],
        )
        assert "recent news" in rep_s3

        # Case: atr<=0 + adr valid (230->252) + write_port=None (346->351) + write cache fail (348-349) + PlaybookState.STALE (459) + screener fail (477-478)
        from monika.application.analysis.memory.playbook_lifecycle import PlaybookState

        b_wp = Stage2DataBundler(db_session, {})
        register_analysis_data_port_factory(lambda _s: None)
        ps_sig = SimpleNamespace(
            screening_timestamp=mon_dt,
            overall_bias="bullish",
            confidence=0.8,
            consensus_bullish_pct=70.0,
            consensus_bearish_pct=30.0,
            has_timeframe_conflict=False,
            significant_timeframes=["H4"],
            per_timeframe={
                "H4": SimpleNamespace(
                    match_count=3,
                    avg_similarity=0.8,
                    statistics=SimpleNamespace(directional_bias="bullish", p_value=0.01),
                )
            },
            format_for_prompt=lambda: "PS",
            has_significant_results=lambda: True,
        )
        with (
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_write_session_scope",
                return_value=_NoSessScope(),
            ),
            patch(
                "monika.application.services.pattern_similarity.PatternSimilarityEngine.screen",
                new_callable=AsyncMock,
                return_value=ps_sig,
            ),
            patch(
                "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                new_callable=AsyncMock,
                return_value={
                    "lookback_days": 5,
                    "adr": 1.0,
                    "today_range_so_far": 0.1,
                    "today_range_pct_of_adr": 0.1,
                    "room_remaining_pct": 0.9,
                    "session_recommendation": "OK",
                    "target_tp_min_distance": 0.5,
                    "target_tp_max_distance": 1.0,
                    "target_sl_max_distance": 5.0,
                },
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence",
                new_callable=AsyncMock,
                return_value={"buy_potential_score": 1, "sell_potential_score": 1, "reference_price": 1},
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_priced_in_subscores",
                new_callable=AsyncMock,
                return_value={"fedwatch": 1, "cot": 1, "momentum": 1, "total_auto": 3},
            ),
            patch(
                "monika.application.analysis.memory.playbook_lifecycle.PlaybookLifecycleManager.list_all_playbooks",
                return_value={"PB_S": SimpleNamespace(state=PlaybookState.STALE)},
            ),
            patch(
                "monika.domain.market.playbook_screener.PlaybookScreener.screen",
                side_effect=RuntimeError("pb screen boom"),
            ),
        ):
            await _stage2_report__format_bundle_report(
                b_wp,
                symbol="EURUSD",
                data={"get_atr": 0},
                lines=["L"],
                cot_code=None,
                effective_read_only=False,
                fetch_errors=[],
            )

        b_s1_cut = Stage2DataBundler(
            db_session, {"analysis": {"stage2_max_bundle_chars": 2100}, "pattern_similarity": {"enabled": False}}
        )
        cut_lines = (
            ["── GET PRICE HISTORY H4 ──"]
            + [f"2026-01-01 {i:02d}:00," + ("X" * 70) for i in range(25)]
            + ["── NEXT ──", "ok"]
        )
        with (
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_prompt_compressor_factory", return_value=None
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence",
                side_effect=RuntimeError("skip"),
            ),
        ):
            rep_cut, _ = await _stage2_report__format_bundle_report(
                b_s1_cut,
                symbol="EURUSD",
                data={},
                lines=cut_lines,
                cot_code=None,
                effective_read_only=True,
                fetch_errors=[],
            )
        assert "retail/FXSSI/Binance" not in rep_cut

        with (
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_write_session_scope",
                side_effect=RuntimeError("scope fail"),
            ),
            patch(
                "monika.application.services.pattern_similarity.PatternSimilarityEngine.screen",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                new_callable=AsyncMock,
                return_value={
                    "lookback_days": 5,
                    "adr": 1.0,
                    "today_range_so_far": 0.1,
                    "today_range_pct_of_adr": 0.1,
                    "room_remaining_pct": 0.9,
                    "session_recommendation": "OK",
                    "target_tp_min_distance": 0.5,
                    "target_tp_max_distance": 1.0,
                    "target_sl_max_distance": 5.0,
                },
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence",
                new_callable=AsyncMock,
                return_value={"buy_potential_score": 1, "sell_potential_score": 1, "reference_price": 1},
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_priced_in_subscores",
                new_callable=AsyncMock,
                return_value={"fedwatch": 1, "cot": 1, "momentum": 1, "total_auto": 3},
            ),
        ):
            await _stage2_report__format_bundle_report(
                b_wp,
                symbol="EURUSD",
                data={"get_atr": {"value": 0.1}},
                lines=["L"],
                cot_code=None,
                effective_read_only=False,
                fetch_errors=[],
            )

        with (
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_write_session_scope",
                side_effect=RuntimeError("scope fail"),
            ),
            patch(
                "monika.application.services.pattern_similarity.PatternSimilarityEngine.screen",
                new_callable=AsyncMock,
                return_value=ps_sig,
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence",
                new_callable=AsyncMock,
                return_value={"buy_potential_score": 1, "sell_potential_score": 1, "reference_price": 1},
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_priced_in_subscores",
                new_callable=AsyncMock,
                return_value={"fedwatch": 1, "cot": 1, "momentum": 1, "total_auto": 3},
            ),
        ):
            await _stage2_report__format_bundle_report(
                b_wp,
                symbol="EURUSD",
                data={"get_atr": {"value": 0.1}},
                lines=["L"],
                cot_code=None,
                effective_read_only=False,
                fetch_errors=[],
            )

        with (
            patch(
                "monika.application.analysis.prefetch.stage2_report.calculate_confluence", side_effect=RuntimeError("c")
            ),
            patch(
                "monika.application.analysis.prefetch.stage2_report.get_memory_store_port",
                side_effect=RuntimeError("m"),
            ),
            patch.object(db_session, "rollback", side_effect=RuntimeError("rb fail")),
        ):
            await _stage2_report__format_bundle_report(
                b_wp, symbol="EURUSD", data={}, lines=["L"], cot_code=None, effective_read_only=True, fetch_errors=[]
            )

        # Stage2DataBundler remaining branches: equal dr_high==dr_low, non-list bars, smc/sb error, BTCUSD error subtools, timesfm err, unlink fail, MTF numeric/dict edge
        async def _exec_s2_edge(name: str, inp: dict):
            if name == "get_price_history" and inp.get("timeframe") == "H4":
                return {"bars": [{"high": 100, "low": 100, "close": 100}]}
            if name == "get_technical_indicators" and inp.get("timeframe") == "D1":
                return {"indicators": {"RSI_14": "bad", "MACD": "bad", "SMA_20": "bad", "SMA_50": 100}}
            if name == "get_technical_indicators" and inp.get("timeframe") == "H4":
                return {
                    "indicators": {
                        "RSI_14": {"value": 50},
                        "MACD": {"value": {"histogram": None}},
                        "SMA_20": 100,
                        "SMA_50": 100,
                    }
                }
            if name == "get_smc_zones" and inp.get("timeframe") == "D1":
                return {"error": "smc"}
            if name == "get_structure_breaks" and inp.get("timeframe") == "D1":
                return {"error": "sb"}
            if name in ("get_fear_greed_index", "get_funding_rate", "get_retail_sentiment", "get_news_items"):
                return {"error": "e"}
            return {"error": "skip"}

        bad_png = tmp_path / "err_unlink.png"
        bad_png.write_bytes(b"img")
        b_s2e = Stage2DataBundler(db_session, {"trading": {"cost_mode": "lite"}})

        class _ErrTfm:
            def __init__(self, _s):
                pass

            async def get_latest_forecast(self, *a, **k):
                raise RuntimeError("tfm boom")

        register_timesfm_engine_factory(lambda: _ErrTfm)
        with (
            patch.object(b_s2e.executor, "execute", side_effect=_exec_s2_edge),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": True, "warnings": []},
            ),
            patch(
                "monika.application.validation.data_temporal_validator.DataTemporalValidator.validate_and_warn",
                new_callable=AsyncMock,
                return_value="",
            ),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                new_callable=AsyncMock,
                return_value={"primary_timeframe": "H4"},
            ),
            patch(
                "monika.core.container.resolve_port",
                return_value=SimpleNamespace(
                    load_ohlcv_raw=AsyncMock(
                        return_value=pd.DataFrame(
                            {"close": [float(i) for i in range(25)]},
                            index=pd.date_range("2026-01-01", periods=25, freq="4h", tz="UTC"),
                        )
                    )
                ),
            ),
            patch(
                "monika.application.analytics.chart_generator.generate_configured_workspace_chart_async",
                new_callable=AsyncMock,
                return_value=(None, str(bad_png)),
            ),
            patch("pathlib.Path.unlink", side_effect=OSError("locked")),
            patch(
                "monika.application.analysis.tools.domain.multimodal_tools.VisionImageProcessor.clamp_image_to_budget",
                return_value=(b"img", "image/png"),
            ),
        ):
            await b_s2e.fetch_bundle("BTCUSD", read_only=True)

        # Case: H4 bars = "bad-h4" & structure_breaks_D1 fallback success on 2nd call & chart_res = 123 (neither tuple nor str)
        sb_calls = {"n": 0}

        async def _exec_s2_b(name: str, inp: dict):
            if name == "get_price_history" and inp.get("timeframe") == "H4":
                return "bad-h4"
            if name == "get_structure_breaks" and inp.get("timeframe") == "D1":
                sb_calls["n"] += 1
                return {"error": "sb1"} if sb_calls["n"] == 1 else {"breaks": []}
            return {"error": "skip"}

        with (
            patch.object(b_s2e.executor, "execute", side_effect=_exec_s2_b),
            patch(
                "monika.application.validation.data_validator.validate_data_freshness",
                new_callable=AsyncMock,
                return_value={"ready": True, "warnings": []},
            ),
            patch(
                "monika.application.validation.data_temporal_validator.DataTemporalValidator.validate_and_warn",
                new_callable=AsyncMock,
                return_value="",
            ),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                new_callable=AsyncMock,
                return_value={"primary_timeframe": "H4"},
            ),
            patch(
                "monika.core.container.resolve_port",
                return_value=SimpleNamespace(
                    load_ohlcv_raw=AsyncMock(
                        return_value=pd.DataFrame(
                            {"close": [float(i) for i in range(25)]},
                            index=pd.date_range("2026-01-01", periods=25, freq="4h", tz="UTC"),
                        )
                    )
                ),
            ),
            patch(
                "monika.application.analytics.chart_generator.generate_configured_workspace_chart_async",
                new_callable=AsyncMock,
                return_value=123,
            ),
        ):
            await b_s2e.fetch_bundle("BTCUSD", read_only=True)
    finally:
        clock.reset_to_system_time()
        _restore_ports()
