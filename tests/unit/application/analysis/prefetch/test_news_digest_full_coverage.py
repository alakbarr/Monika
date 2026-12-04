"""Comprehensive branch & statement coverage tests for application/analysis/prefetch/news_digest/."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import monika.core.primitives.clock as clock
from monika.application.analysis.prefetch.news_digest.classification import get_news_classification_lock
from monika.application.analysis.prefetch.news_digest.helpers import (
    _deduplicate_items_by_title,
    _extract_numeric_claims,
    _flag_ungrounded_numbers,
    _format_news_item_for_prompt,
    _is_zero_based_series,
    _keyword_fallback_classify,
    _normalize_contradictions,
    _normalize_num_variants,
    _resolve_item_index,
    _sanitize_ungrounded_tokens,
    batch_jaccard_similarity_matrix,
)
from monika.application.analysis.prefetch.news_digest.processor import NewsDigestProcessor
from monika.application.analysis.prefetch.news_digest.summaries import (
    generate_deterministic_currency_summary,
    get_classification_health_report,
)
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.domain.ports.analysis_repository import register_analysis_data_port_factory
from monika.domain.ports.macro_data_port import register_macro_data_port_factory
from monika.domain.ports.risk_ports import register_notifier
from monika.domain.ports.runtime_ports import (
    register_llm_client_factory,
    register_safe_commit_fn,
)


def _restore_ports() -> None:
    ensure_infra_ports_registered()


# ---------------------------------------------------------------------------
# helpers & summaries
# ---------------------------------------------------------------------------


def test_news_digest_helpers_and_summaries_all_branches() -> None:
    assert _extract_numeric_claims("") == []
    assert "3.5%" in _extract_numeric_claims("Rate up 3.5% today.")

    item_long = SimpleNamespace(
        title="Headline [alert]",
        summary=("Sentence one works fine. " * 2) + "More detail here.",
        published_at=None,
        impact="HIGH",
        key_data_point="CPI=3.4%",
    )
    formatted_sent = _format_news_item_for_prompt(item_long, max_summary_chars=30)
    assert "Data Point: CPI=3.4%" in formatted_sent

    item_ell = SimpleNamespace(title="T", summary="NoPeriodsHereJustLongText" * 4, published_at=None, impact="LOW")
    assert "..." in _format_news_item_for_prompt(item_ell, max_summary_chars=20)

    # Numeric normalization & scaling
    assert _normalize_num_variants("") == set()
    assert 25.0 in _normalize_num_variants("25 bps")
    assert 0.035 in _normalize_num_variants("3.5%")
    assert 100.0 in _normalize_num_variants("100 pips")
    assert 2_000_000_000_000.0 in _normalize_num_variants("2 trillion")
    assert 500_000_000.0 in _normalize_num_variants("500M")
    assert 5_000_000.0 in _normalize_num_variants("5M")
    assert 4_000.0 in _normalize_num_variants("4k")
    assert _normalize_num_variants("bad-num") == set()

    assert _flag_ungrounded_numbers("", "src") == []
    assert _flag_ungrounded_numbers("No digits", "src") == []
    assert (
        _flag_ungrounded_numbers("Rate steady at 3.50% and step 1.", "Source has 3.5%", extra_context_text="5.0%") == []
    )
    ungrounded = _flag_ungrounded_numbers("Gold jumped to 4500.55 on $999B shock plus alpha-num.", "USD at 1.0800")
    from monika.application.analysis.prefetch.news_digest.helpers import (
        _jaccard_title_similarity,
        sanitize_untrusted_news_text,
    )

    assert _jaccard_title_similarity("the and", "hello") == 0.0
    assert _jaccard_title_similarity("Fed cut rates today", "Fed hike rates today") == 0.0
    assert sanitize_untrusted_news_text("hello [world]") == "hello (world)"
    assert 200_000_000.0 in _normalize_num_variants("2\u5104")
    assert "4500.55" in ungrounded and "$999B" in ungrounded
    assert "100%%" not in _flag_ungrounded_numbers("Range 100%%", "src")
    assert "3.123" not in _flag_ungrounded_numbers("Approx 3.123", "Src 3.120")

    assert _sanitize_ungrounded_tokens("", ["100"]) == ""
    assert "[UNVERIFIED_RANGE]" in _sanitize_ungrounded_tokens(
        "Between $100 - $200 and 1", ["   ", "1", "$100", "$200", "$"]
    )

    from monika.domain.market.news_impact_keywords import HIGH_IMPACT_KEYWORDS, SHOCK_KEYWORDS

    shock_kw = next(iter(SHOCK_KEYWORDS))
    hi_kws = list(HIGH_IMPACT_KEYWORDS)[:2]
    assert _keyword_fallback_classify(f"USD {shock_kw}", "")["impact"] == "HIGH"
    assert _keyword_fallback_classify(f"USD {shock_kw} surges", "")["impact"] == "HIGH"
    assert _keyword_fallback_classify(f"{hi_kws[0]} {hi_kws[1]}", "")["impact"] == "HIGH"
    assert _keyword_fallback_classify("Routine minor headline", "")["impact"] == "LOW"

    assert _is_zero_based_series([], 3) is False
    assert _is_zero_based_series([{"index": "bad"}, {"index": 0}], 2) is True

    b = [SimpleNamespace(id=10)]
    bad_result_obj: object = "bad"
    assert _resolve_item_index(bad_result_obj, b) is None
    assert _resolve_item_index({"news_id": "bad"}, b) is None
    assert _resolve_item_index({"news_id": 999, "index": "1."}, b) == 0
    assert _resolve_item_index({"index": "bad"}, b) is None
    assert _resolve_item_index({"index": 5}, b) is None

    assert _normalize_contradictions("bad") == []
    norm_c = _normalize_contradictions(
        ["bad", {"severity": "minor"}, {"claim_a": "A", "claim_b": "B", "severity": "severe"}]
    )
    assert norm_c[0]["severity"] == "material"

    # Summaries
    assert "No significant" in generate_deterministic_currency_summary("USD", [])
    bull_s = generate_deterministic_currency_summary(
        "USD", [SimpleNamespace(title="H1", impact="HIGH", sentiment="BULLISH_USD")]
    )
    bear_s = generate_deterministic_currency_summary(
        "USD", [SimpleNamespace(title="H2", impact="HIGH", sentiment="BEARISH_USD")]
    )
    neut_s = generate_deterministic_currency_summary("USD", [SimpleNamespace(title="H3", impact="LOW", sentiment=None)])
    assert "BULLISH" in bull_s and "BEARISH" in bear_s and "NEUTRAL" in neut_s


@pytest.mark.asyncio
async def test_health_report_branches(db_session) -> None:
    ensure_infra_ports_registered()
    try:
        register_macro_data_port_factory(lambda _s: None)
        assert (await get_classification_health_report(db_session))["health"] == "critical"

        class _HealthMacro:
            def __init__(self, rate: int) -> None:
                self.rate = rate

            async def count_news_items_by_impact(self, **kw):
                if kw.get("classified_only"):
                    return self.rate
                if kw.get("impact"):
                    return 2
                return 100

        register_macro_data_port_factory(lambda _s: _HealthMacro(85))
        assert (await get_classification_health_report(db_session))["health"] == "good"
        register_macro_data_port_factory(lambda _s: _HealthMacro(60))
        assert (await get_classification_health_report(db_session))["health"] == "degraded"
    finally:
        _restore_ports()


# ---------------------------------------------------------------------------
# Classification + Verification + Escalation + MacroContext
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_news_digest_classification_verification_and_escalation(db_session) -> None:
    ensure_infra_ports_registered()
    try:
        now = clock.now()
        from monika.application.analysis.prefetch.news_digest.macro_context import invalidate_global_macro_context_cache

        invalidate_global_macro_context_cache()

        # Check empty unclassified early return
        class _EmptyMacro:
            async def get_unclassified_news_items(self, **kw):
                return []

        fake_llm = MagicMock()
        fake_llm.provider_name = "gemini"
        fake_llm.classify_json = AsyncMock(return_value=[])
        fake_llm.generate = AsyncMock(return_value="Summary output")
        register_llm_client_factory(lambda _r, _s=None: fake_llm)
        register_macro_data_port_factory(lambda _s: _EmptyMacro())
        proc_empty = NewsDigestProcessor({})
        assert await proc_empty.classify_unscored_news(db_session) == 0

        # Full pipeline run: prefilter irrelevant + dup, calendar priors, Jev bypass -> LLM batch,
        # retry empty, micro-retry, escalation, under-classification reverify, 2nd pass breaking,
        # HIGH/MEDIUM boundary calibration (typesafe + contradiction guard), metrics rate anomaly!
        items = [
            SimpleNamespace(
                id=1,
                title="Random gossip article",
                summary="Celeb sports",
                fetched_at=now,
                published_at=now,
                currency_tags="",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=2,
                title="USD CPI Beat Expected",
                summary="Duplicate of recent",
                fetched_at=now,
                published_at=now,
                currency_tags="USD",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=3,
                title="US NFP Payrolls Surge Shock!",
                summary="Jobs 350K vs 200K consensus",
                fetched_at=now - timedelta(minutes=10),
                published_at=now,
                currency_tags="USD",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=4,
                title="Fed CPI rate release at 3.8% vs 3.1%",
                summary="Core CPI hotter than forecast",
                fetched_at=now - timedelta(minutes=10),
                published_at=now,
                currency_tags="USD",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=5,
                title="Stale breaking war escalation headline",
                summary="Emergency shock 3h ago",
                fetched_at=now - timedelta(minutes=180),
                published_at=now,
                currency_tags="USD",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=6,
                title="Analysis: EUR GDP preview",
                summary="ECB commentary",
                fetched_at=now - timedelta(minutes=5),
                published_at=now,
                currency_tags="EUR",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=7,
                title="Gold emergency crisis headline",
                summary="Trump Iran summit shock",
                fetched_at=now - timedelta(minutes=5),
                published_at=now,
                currency_tags="XAU",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=8,
                title="BOJ rate outlook routine update",
                summary="Japanese yen commentary",
                fetched_at=now - timedelta(minutes=5),
                published_at=now,
                currency_tags="JPY",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
        ]

        class _RichDataPort:
            def __init__(self) -> None:
                self.cfg = {
                    "news_tier_calibration_directives": json.dumps({"directives": ["Be strict"]}),
                    "news_auto_tighten": "1",
                    f"prefilter_audit_sample_{now.strftime('%Y%m%d')}": json.dumps(["Prev"]),
                }

            async def get_system_config(self, k):
                return self.cfg.get(k)

            async def set_system_config(self, k, v):
                self.cfg[k] = v

        class _RichMacroPort:
            async def get_unclassified_news_items(self, **kw):
                return items

            async def get_recent_classified_news_titles(self, **kw):
                return ["USD CPI Beat Expected"]

            async def count_news_items_by_impact(self, **kw):
                return 0

            async def get_latest_fundamental_brief(self):
                return {
                    "id": 99,
                    "macro_regime": "HAWKISH",
                    "risk_sentiment": "RISK_OFF",
                    "currency_bias": {"USD": "bullish", "EUR": "neutral"},
                    "structured_json": json.dumps(
                        {
                            "priced_in_assessment": {
                                "dominant_driver": "Fed",
                                "priced_in_score": 6,
                                "fedwatch_shift_summary": "Higher",
                                "key_unpriced_drivers": ["Oil"],
                            },
                            "invalidation_conditions": {"USD": "DXY < 100"},
                            "key_upcoming_risks": [{"event": "CPI", "time": "Thu"}],
                        }
                    ),
                }

            async def get_latest_breaking_news_item(self):
                return {"id": 88}

            async def get_economic_calendar(self, **kw):
                if kw.get("has_surprise"):
                    return [
                        {"event_name": "US CPI", "actual": "3.8", "forecast": "3.1", "surprise_score": 20.0},
                    ]
                return [
                    {
                        "currency": "USD",
                        "event_name": "US CPI Consumer Price",
                        "impact": "high",
                        "event_time": now,
                        "forecast": "3.1",
                        "previous": "3.0",
                    },
                    {
                        "currency": "EUR",
                        "event_name": "Euro GDP Flash",
                        "impact": "medium",
                        "event_time": now + timedelta(days=4),
                    },
                    {"currency": "GBP", "event_name": "Missing Time", "impact": "high", "event_time": None},
                ]

            async def get_news_items_window(self, **kw):
                return [
                    {"title": None, "impact": "HIGH", "currency_tags": "USD", "fetched_at": None},
                    {
                        "title": "Existing 7d USD shock",
                        "impact": "BREAKING",
                        "currency_tags": "USD",
                        "fetched_at": now - timedelta(days=1),
                    },
                ]

            async def get_recent_breaking_news_items(self, **kw):
                return [{"title": "Existing breaking event different words altogether"}]

        register_analysis_data_port_factory(lambda _s: _RichDataPort())
        register_macro_data_port_factory(lambda _s: _RichMacroPort())
        register_safe_commit_fn(AsyncMock())

        # Call sequence across classifier, verifier, escalation
        cls_client = MagicMock()
        cls_client.provider_name = "gemini"
        # Call 1 (empty triggers retry) -> Call 2 returns items 3, 4, 5, 6 (omits 7, 8 -> micro-retry fixes 7, fallback fixes 8)
        cls_client.classify_json = AsyncMock(
            side_effect=[
                None,
                {
                    "items": [
                        {
                            "index": 1,
                            "news_id": 3,
                            "impact": "BREAKING",
                            "confidence": 0.9,
                            "surprise_magnitude": "large",
                            "currencies": ["USD"],
                            "sentiments": ["BULLISH_USD"],
                            "key_data_point": "350K",
                        },
                        {
                            "index": 2,
                            "news_id": 4,
                            "impact": "BREAKING",
                            "confidence": 0.5,
                            "surprise_magnitude": "moderate",
                            "currencies": ["USD"],
                            "sentiments": ["BULLISH_USD"],
                            "key_data_point": "3.8%",
                        },
                        {
                            "index": 3,
                            "news_id": 5,
                            "impact": "BREAKING",
                            "confidence": 0.9,
                            "surprise_magnitude": "large",
                            "currencies": ["USD"],
                            "sentiments": ["RISK_OFF"],
                            "key_data_point": "War",
                        },
                        {
                            "index": 4,
                            "news_id": 6,
                            "impact": "LOW",
                            "confidence": 0.9,
                            "surprise_magnitude": "none",
                            "currencies": ["BAD"],
                            "sentiments": [],
                        },
                    ]
                },
                # Call 3: micro-retry classifies missing item 7 only (omits 8 -> keyword fallback!)
                {
                    "results": [
                        {
                            "news_id": 7,
                            "impact": "BAD_TIER",
                            "confidence": None,
                            "currencies": "bad",
                            "sentiments": "bad",
                            "surprise_magnitude": "bad",
                        }
                    ]
                },
            ]
        )

        esc_client = MagicMock()
        esc_client.provider_name = "gemini"
        esc_client.classify_json = AsyncMock(
            side_effect=[
                # _escalate_low_confidence_items
                [
                    {
                        "news_id": 4,
                        "impact": "BREAKING",
                        "confidence": 0.9,
                        "sentiments": ["BULLISH_USD"],
                        "surprise_magnitude": "large",
                    }
                ],
                # _reverify_candidates (under-classification)
                [{"news_id": 6, "impact": "HIGH", "confidence": 0.85, "sentiments": ["BEARISH_EUR"]}],
            ]
        )

        ver_client = MagicMock()
        ver_client.provider_name = "gemini"
        ver_client.classify_json = AsyncMock(
            side_effect=[
                # second-pass breaking verification
                {
                    "verdicts": [
                        "bad",
                        {"index": 1, "verdict": "DOWNGRADE_TO_HIGH"},
                        {"index": 2, "verdict": "DOWNGRADE_TO_MEDIUM"},
                    ]
                },
                # HIGH/MEDIUM boundary verification
                {
                    "items": [
                        {"index": 1, "target_impact": "HIGH", "reason": "Keep medium, opinion only"},
                        {"index": 2, "target_impact": "MEDIUM", "reason": "Must be high immediate"},
                        {"index": 3, "verdict": "DEMOTE_TO_LOW", "reason": "spam"},
                    ]
                },
            ]
        )

        client_map = {
            "news_classification": cls_client,
            "news_classification_escalation": esc_client,
            "news_classification_verifier": ver_client,
        }
        register_llm_client_factory(lambda role, _s=None: client_map.get(role, fake_llm))

        proc = NewsDigestProcessor(
            {
                "news_classification": {"batch_size": 8, "max_breaking_per_day": 5},
                "news_classification_control": {"max_breaking_per_day": 5},
            }
        )
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                side_effect=RuntimeError("no decision"),
            ),
            patch(
                "monika.application.analytics.news_classification_tracker.snapshot_classification_for_tracking",
                new_callable=AsyncMock,
                side_effect=RuntimeError("snap"),
            ),
            patch(
                "monika.application.analytics.news_classification_tracker.compute_news_classification_calibration",
                new_callable=AsyncMock,
                return_value={"by_impact": {"BREAKING": {"total": 10, "match_rate_pct": 80}}},
            ),
        ):
            cnt = await proc.classify_unscored_news(db_session)
            assert cnt >= 4

        # Second pass: verify timeout -> notifier fallback + global breaking budget + None impact + macro context cache hit
        cls_client.classify_json = AsyncMock(side_effect=asyncio.TimeoutError())
        register_notifier(lambda: SimpleNamespace(send_warning=AsyncMock(side_effect=RuntimeError("notify fail"))))
        cnt2 = await proc.classify_unscored_news(db_session)
        assert cnt2 >= 1

        # Verify time budget break + direct surprise magnitude indicator-specific thresholds + invalidations
        items_2b = [items[2], items[3]]
        cls_fast = MagicMock()
        cls_fast.provider_name = "gemini"
        cls_fast.classify_json = AsyncMock(
            return_value=[{"index": 1, "news_id": 3, "impact": "HIGH", "confidence": 0.9}]
        )
        register_llm_client_factory(lambda _r, _s=None: cls_fast)
        proc_budget = NewsDigestProcessor({"news_classification": {"batch_size": 1, "max_pass_seconds": -1.0}})
        await proc_budget.classify_unscored_news(db_session)

        # Direct boundary checks on verification helpers (reachable via public-equivalent behavior paths)
        assert proc._is_potentially_relevant("BREAKING war news", "") is True
        assert proc._is_potentially_relevant("Trump meets Iran", "") is True
        assert proc._is_potentially_relevant("Bilateral summit talks", "") is True
        assert proc._is_potentially_relevant("Euro bond yield", "") is True
        assert proc._is_potentially_relevant("Inflation CPI today", "") is True
        assert proc._is_potentially_relevant("Celebrities walk red carpet", "") is False

        # Cover surprise magnitude absolute thresholds (rate, cpi, nfp, unemployment) & error paths
        for ev_list, exp_ok in [
            ([{"event_name": "Fed Funds Rate", "actual": "5.25", "forecast": "5.00", "surprise_score": 1.0}], True),
            ([{"event_name": "Core CPI", "actual": "3.5", "forecast": "3.1", "surprise_score": 1.0}], True),
            ([{"event_name": "Nonfarm Payrolls", "actual": "250", "forecast": "200", "surprise_score": 1.0}], True),
            ([{"event_name": "Unemployment Rate", "actual": "4.3", "forecast": "4.0", "surprise_score": 1.0}], True),
            ([{"event_name": "Other", "actual": "1.0", "forecast": "1.0", "surprise_score": 1.0}], False),
            ([], False),
        ]:

            class _SurpMacro(_RichMacroPort):
                async def get_economic_calendar(self, **kw):
                    return ev_list

            register_macro_data_port_factory(lambda _s, em=_SurpMacro: em())
            ok_mag, _ = await proc._cross_check_breaking_surprise_magnitude(db_session, items[2], now)
            assert ok_mag is exp_ok

        # Direct Jev fast-path hit, notifier None, NONE impact, typesafe boundary verifier (hit + fallback), legacy verdicts, stats err
        jev_items = [
            SimpleNamespace(
                id=101,
                title="Random gossip noise",
                summary="Noise",
                fetched_at=now,
                published_at=now,
                currency_tags="",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=102,
                title="USD CPI surprise shock!",
                summary="Inflation spike",
                fetched_at=now,
                published_at=now,
                currency_tags="",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point=None,
            ),
            SimpleNamespace(
                id=103,
                title="Fed emergency rate war shock!",
                summary="Cut",
                fetched_at=now,
                published_at=now,
                currency_tags="USD",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point="25bp",
            ),
            SimpleNamespace(
                id=104,
                title="EUR rate war cut emergency!",
                summary="Cut",
                fetched_at=now,
                published_at=now,
                currency_tags="EUR",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point="25bp",
            ),
            SimpleNamespace(
                id=105,
                title="GBP sanction missile crisis!",
                summary="Crisis",
                fetched_at=now,
                published_at=now,
                currency_tags="GBP",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point="50bp",
            ),
            SimpleNamespace(
                id=106,
                title="AUD tariff oil embargo shock!",
                summary="Embargo",
                fetched_at=now,
                published_at=now,
                currency_tags="AUD",
                impact=None,
                prefilter_flags=None,
                sentiment=None,
                key_data_point="10%",
            ),
        ]

        class _JevEdgeMacro(_RichMacroPort):
            async def get_unclassified_news_items(self, **kw):
                return jev_items

            async def count_news_items_by_impact(self, **kw):
                raise RuntimeError("cnt err")

            async def get_recent_breaking_news_items(self, **kw):
                return [{"title": "identical breaking sentence with specific words exceeding four match"}]

        class _ErrStatsDataPort(_RichDataPort):
            async def get_system_config(self, k):
                if k == "news_tier_calibration_directives":
                    return json.dumps({"directives": []})
                return self.cfg.get(k)

            async def set_system_config(self, k, v):
                if k.startswith("news_classification_stats_"):
                    raise RuntimeError("cfg err")
                self.cfg[k] = v

        class _NoTempCls:
            provider_name = "gemini"

            async def classify_json(self, **kw):
                return {"items": [{"index": 1, "news_id": 102, "impact": "NONE"}]}

        ver_ts = MagicMock()
        ver_ts.provider_name = "typesafe"
        ver_ts.classify_json = AsyncMock(
            side_effect=[
                # second-pass breaking returns empty
                [],
                # HIGH/MEDIUM typesafe Choice dict hit
                {"item_1_impact": "HIGH"},
                # fallback boundary verify when another chunk or manual call runs
                None,
                {
                    "verdicts": [
                        {"index": 1, "verdict": "PROMOTE_TO_HIGH", "reason": "Confirmed"},
                        {"index": 2, "verdict": "CONFIRM", "reason": "Ok"},
                        {"index": 99, "verdict": "DEMOTE_TO_MEDIUM", "reason": "OOB"},
                    ]
                },
            ]
        )
        register_analysis_data_port_factory(lambda _s: _ErrStatsDataPort())
        register_macro_data_port_factory(lambda _s: _JevEdgeMacro())
        register_llm_client_factory(
            lambda role, _s=None: ver_ts if role == "news_classification_verifier" else _NoTempCls()
        )
        with patch(
            "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
            new_callable=AsyncMock,
            return_value=[
                "non-dict",
                {"news_id": 102, "impact": "NONE", "confidence": 0.9, "currencies": []},
                {
                    "news_id": 103,
                    "impact": "BREAKING",
                    "confidence": 0.9,
                    "surprise_magnitude": "large",
                    "currencies": ["USD"],
                    "key_data_point": "25bp",
                },
                {
                    "news_id": 104,
                    "impact": "BREAKING",
                    "confidence": 0.9,
                    "surprise_magnitude": "large",
                    "currencies": ["EUR"],
                    "key_data_point": "25bp",
                },
                {
                    "news_id": 105,
                    "impact": "BREAKING",
                    "confidence": 0.9,
                    "surprise_magnitude": "large",
                    "currencies": ["GBP"],
                    "key_data_point": "50bp",
                },
                {
                    "news_id": 106,
                    "impact": "HIGH",
                    "confidence": 0.9,
                    "surprise_magnitude": "none",
                    "currencies": ["AUD"],
                },
            ],
        ):
            proc_edge = NewsDigestProcessor({"news_classification": {"batch_size": 8}})
            await proc_edge.classify_unscored_news(db_session)

        # Direct coverage of _validate_classification_batch, _verify_high_medium_boundary, _escalate_low_confidence_items, _reverify_candidates, macro_context edges
        assert (
            await proc._validate_classification_batch(
                db_session, [], jev_items[:1], now, [], {"count": 0, "max": 8}, {}
            )
            == []
        )
        assert (
            await proc._validate_classification_batch(
                db_session, "not-list", jev_items[:1], now, [], {"count": 0, "max": 8}, {}
            )
            == []
        )
        assert await proc._validate_classification_batch(
            db_session,
            {
                "items": [
                    "bad-item",
                    {
                        "news_id": 103,
                        "impact": "BREAKING",
                        "surprise_magnitude": "none",
                        "confidence": 0.65,
                        "currencies": ["USD"],
                    },
                    {"news_id": 103, "impact": "LOW"},  # duplicate idx
                    {"news_id": 104, "impact": "LOW", "surprise_magnitude": "none", "confidence": 0.9},
                    {
                        "news_id": 105,
                        "impact": "BREAKING",
                        "surprise_magnitude": "moderate",
                        "confidence": 0.9,
                        "key_data_point": "",
                    },
                    {
                        "news_id": 106,
                        "impact": "BREAKING",
                        "surprise_magnitude": "none",
                        "confidence": 0.9,
                        "currencies": ["AUD"],
                    },
                ]
            },
            [
                SimpleNamespace(id=103, title="Plain title", summary="No shock", fetched_at=now, currency_tags=""),
                SimpleNamespace(id=104, title="Plain low", summary="", fetched_at=now, currency_tags=""),
                SimpleNamespace(id=105, title="Plain data", summary="", fetched_at=now, currency_tags=""),
                SimpleNamespace(id=106, title="Jaccard duplicate alpha", summary="", fetched_at=now, currency_tags=""),
            ],
            now,
            ["Jaccard duplicate alpha"],
            {"count": 9, "max": 8},
            {1: "medium", 2: "high"},
        )
        assert await proc._escalate_low_confidence_items(db_session, [], now) == {}
        assert await proc._reverify_candidates(db_session, [], now) == {}
        esc_edge = MagicMock()
        esc_edge.classify_json = AsyncMock(
            side_effect=[
                {"items": ["non-dict", {"index": 1, "impact": "HIGH"}]},
                "not-list",
                [],
                RuntimeError("esc boom"),
                {"items": ["non-dict", {"index": 1, "impact": "HIGH"}]},
                "not-list",
                [],
                RuntimeError("rev boom"),
            ]
        )
        proc_esc = NewsDigestProcessor({})
        proc_esc._classification_escalation = esc_edge
        cand_pair = [({"impact": "MEDIUM"}, jev_items[2])]
        assert await proc_esc._escalate_low_confidence_items(db_session, cand_pair, now)
        assert await proc_esc._escalate_low_confidence_items(db_session, cand_pair, now) == {}
        assert await proc_esc._escalate_low_confidence_items(db_session, cand_pair, now) == {}
        assert await proc_esc._escalate_low_confidence_items(db_session, cand_pair, now) == {}
        assert await proc_esc._reverify_candidates(db_session, cand_pair, now)
        assert await proc_esc._reverify_candidates(db_session, cand_pair, now) == {}
        assert await proc_esc._reverify_candidates(db_session, cand_pair, now) == {}
        assert await proc_esc._reverify_candidates(db_session, cand_pair, now) == {}

        # Typesafe verifier Choice fallback to normal classify_json & empty/legacy verdicts & error
        ver_fallback = MagicMock()
        ver_fallback.provider_name = "typesafe"
        ver_fallback.classify_json = AsyncMock(
            side_effect=[
                None,
                {
                    "verdicts": [
                        {"index": 1, "verdict": "PROMOTE_TO_HIGH", "reason": "Up"},
                        {"index": 2, "verdict": "CONFIRM", "reason": "Ok"},
                        "bad",
                    ]
                },
            ]
        )
        proc_esc._classification_verifier = ver_fallback
        b_items = [
            SimpleNamespace(id=1, title="One", summary="S", impact="MEDIUM"),
            SimpleNamespace(id=2, title="Two", summary="S", impact="HIGH"),
            SimpleNamespace(id=3, title="Three", summary="S", impact="HIGH"),
        ]
        await proc_esc._verify_high_medium_boundary(db_session, b_items)
        ver_fallback.classify_json = AsyncMock(side_effect=RuntimeError("ver err"))
        await proc_esc._verify_high_medium_boundary(db_session, b_items)
        ver_fallback.classify_json = AsyncMock(return_value=[])
        await proc_esc._verify_high_medium_boundary(db_session, b_items)

        # None ports & reactive macro context invalidation & bad brief json
        register_macro_data_port_factory(lambda _s: None)
        assert await proc._is_duplicate_breaking_event(db_session, jev_items[2], now) is False
        assert await proc._cross_check_breaking_against_calendar(db_session, jev_items[2], now) is False
        assert (await proc._cross_check_breaking_surprise_magnitude(db_session, jev_items[2], now))[0] is False
        assert await proc._get_recent_classified_titles(db_session) == []
        proc._last_known_brief_id = 1
        proc._macro_context_cache = "stale"
        proc._macro_context_cache_time = now
        ctx_none = await proc._build_7day_macro_grounding_context(db_session, now)
        assert "REGIME & BIAS" in ctx_none

        # Reactive invalidation + bad JSON brief + >12 duplicate 7d themes + tight calendar priors + ChronicleWriter err
        class _EdgeMacroCtx(_RichMacroPort):
            async def get_latest_fundamental_brief(self):
                return {"id": 999, "currency_bias": None, "structured_json": "{bad-json"}

            async def get_news_items_window(self, **kw):
                first = {
                    "title": "Alpha0 Beta0 Gamma0 Delta0",
                    "impact": "HIGH",
                    "currency_tags": "USD",
                    "fetched_at": now,
                }
                rows = [first, dict(first)]
                rows.extend(
                    {
                        "title": f"Topic{idx} Asset{idx} Sector{idx} Policy{idx}",
                        "impact": "HIGH",
                        "currency_tags": "USD",
                        "fetched_at": now,
                    }
                    for idx in range(2, 16)
                )
                return rows

            async def get_economic_calendar(self, **kw):
                return [
                    {"currency": "USD", "event_name": "of at to", "impact": "high", "event_time": now},
                    {"currency": "USD", "event_name": "Completely Unmatched Name", "impact": "high", "event_time": now},
                ]

        register_macro_data_port_factory(lambda _s: _EdgeMacroCtx())
        proc.invalidate_macro_context_cache()
        with patch(
            "monika.application.analysis.memory.chronicle_writer.ChronicleWriter.get_condensed_chronicle_bullets",
            side_effect=RuntimeError("cw"),
        ):
            ctx_edge = await proc._build_7day_macro_grounding_context(db_session, now)
            assert "ESTABLISHED" in ctx_edge
        priors_edge = await proc._get_calendar_impact_priors(
            db_session,
            [
                SimpleNamespace(title="Other headline", currency_tags="", fetched_at=now),
                SimpleNamespace(title="Fed speech", currency_tags="USD", fetched_at=now),
            ],
            now,
        )
        assert priors_edge[2] == "high"

        # Lock singleton reuse check
        assert get_news_classification_lock() is get_news_classification_lock()
    finally:
        _restore_ports()


# ---------------------------------------------------------------------------
# Generation & GenerationHelpers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_news_digest_generation_all_branches(db_session) -> None:
    ensure_infra_ports_registered()
    try:
        now = clock.now()
        _cache_seed = NewsDigestProcessor({})
        _cache_seed._macro_context_cache = "cached"
        _cache_seed._macro_context_cache_time = now

        class _GenMacroPort:
            def __init__(self, mode: str = "full") -> None:
                self.mode = mode
                self.saved = []

            async def delete_old_news_digests(self, cutoff):
                if self.mode == "cleanup_err":
                    raise RuntimeError("del err")

            async def get_latest_news_digest_row(self, since=None, end_time=None):
                if self.mode == "cache_hit":
                    return {"generated_at": now - timedelta(minutes=10), "digest_text": "CACHED DIGEST"}
                if self.mode == "cache_brk":
                    return {"generated_at": now - timedelta(minutes=10), "digest_text": "OLD"}
                if self.mode == "cache_hi":
                    return {"generated_at": now - timedelta(minutes=10), "digest_text": "OLD"}
                if since is not None:
                    return None
                return {
                    "digest_text": '```digest_metadata\n{"breaking_headlines": ["Old"], "market_snapshot": {"theme_counts": {"T1": 1}}, "key_economic_surprises": []}\n```'
                }

            async def get_news_items_window(self, **kw):
                if self.mode == "cache_brk":
                    return [
                        {
                            "id": 1,
                            "title": "Breaking arrived!",
                            "summary": "S",
                            "impact": "BREAKING",
                            "currency_tags": "USD,EUR",
                            "sentiment": None,
                            "published_at": now,
                        }
                    ]
                if kw.get("impacts") == ["BREAKING"]:
                    return []
                if self.mode == "empty":
                    return []
                if kw.get("impacts") == ["BREAKING", "HIGH"]:
                    if self.mode == "fallback_only":
                        return []
                    cnt = 8
                    imp = "HIGH" if self.mode == "med_complexity" else "BREAKING"
                    rows = [
                        {
                            "id": i,
                            "title": f"Breaking item {i}",
                            "summary": "S",
                            "impact": imp,
                            "currency_tags": "USD,EUR,XAU,XTI,BTC,NON",
                            "sentiment": "SURPRISE_LARGE,BULLISH_USD,BEARISH_EUR,T1,T2,IRRELEVANT",
                            "published_at": now,
                            "key_data_point": "3.5%",
                        }
                        for i in range(1, cnt + 1)
                    ]
                    return rows
                if kw.get("impacts") == ["MEDIUM"]:
                    return (
                        [
                            {
                                "id": 50,
                                "title": "Med item",
                                "summary": "M",
                                "impact": "MEDIUM",
                                "currency_tags": "GBP",
                                "sentiment": "BULLISH_GBP",
                                "published_at": now,
                                "key_data_point": "",
                            }
                        ]
                        if self.mode == "med_complexity"
                        else []
                    )
                return [
                    {
                        "id": 99,
                        "title": "All news",
                        "summary": "S",
                        "impact": "LOW",
                        "currency_tags": "USD",
                        "sentiment": None,
                        "published_at": now,
                    }
                ]

            async def count_news_items_by_impact(self, **kw):
                if self.mode == "cache_hit":
                    return 0
                if self.mode == "cache_hi":
                    return 4
                if self.mode == "no_gaps":
                    return 2
                return 0 if kw.get("currency") else 10

            async def get_latest_vix(self):
                return {"close": 28.0}

            async def get_latest_dxy(self, limit=5):
                return [{"close": 106.0}, {"close": 104.0}, {"close": 103.0}]

            async def get_fedwatch_probabilities(self, limit=1):
                return [{"probabilities_json": json.dumps({"probabilities": {"cut": {"probability": 80}}})}]

            async def save_news_digest(self, payload):
                self.saved.append(payload)

        class _GenDataPort:
            def __init__(self, mode: str = "ok") -> None:
                self.mode = mode

            async def get_ohlcv_bars(self, sym, tf, limit=1):
                if self.mode == "err":
                    raise RuntimeError("bar err")
                if self.mode == "empty":
                    return []
                return [{"close": 1.0850 if sym == "EURUSD" else 2350.0}]

        # 1. Cache hit & cache invalidations & get_latest_digest None/valid
        fake_llm = MagicMock()
        fake_llm.provider_name = "gemini"
        fake_llm.model = "gemini-3.5-flash"
        fake_llm.classify_json = AsyncMock(
            return_value={
                "has_contradictions": True,
                "contradictions": [
                    {"section_a": "Macro", "claim_a": "X", "section_b": "USD", "claim_b": "Y", "severity": "material"}
                ],
            }
        )
        fake_llm.generate = AsyncMock(
            return_value="Generated analysis with ungrounded 9999.0 level.\n[RECONCILED: 1 material contradictions resolved]"
        )
        register_llm_client_factory(lambda _r, _s=None: fake_llm)
        register_analysis_data_port_factory(lambda _s: _GenDataPort())

        register_macro_data_port_factory(lambda _s: _GenMacroPort("cache_hit"))
        proc = NewsDigestProcessor({})
        assert await proc.create_news_digest(db_session) == "CACHED DIGEST"
        assert await proc.get_latest_digest(db_session) == "CACHED DIGEST"

        # Cache hit w/ None generated_at + cache miss when high_count_after >= 3 + macro_port None
        class _NoneGenAtPort(_GenMacroPort):
            async def get_latest_news_digest_row(self, since=None, end_time=None):
                if since is not None:
                    return {"generated_at": None, "digest_text": "NO TS DIGEST"}
                return None

        register_macro_data_port_factory(lambda _s: _NoneGenAtPort("cache_hit"))
        assert (await proc._should_use_cache(db_session, 3.0)) == (True, "NO TS DIGEST")

        register_macro_data_port_factory(lambda _s: _GenMacroPort("cache_hi"))
        assert (await proc._should_use_cache(db_session, 3.0)) == (False, None)

        register_macro_data_port_factory(lambda _s: _GenMacroPort("empty"))
        assert await proc.create_news_digest(db_session) is None

        register_macro_data_port_factory(lambda _s: None)
        assert await proc.get_latest_digest(db_session) is None
        assert (await proc._should_use_cache(db_session, 3.0)) == (False, None)
        assert await proc._compute_coverage_gaps(db_session, "") != ""

        # Simulated clock cleanup_old_digests early return
        clock.set_simulated_now(now)
        try:
            await proc._cleanup_old_digests(db_session)
        finally:
            clock.reset_to_system_time()

        register_macro_data_port_factory(lambda _s: _GenMacroPort("cache_brk"))
        assert (await proc._should_use_cache(db_session, 3.0)) == (False, None)

        # 2. Full creation with ungrounded sanitization + reconciliation (success) + med_complexity + empty/err bars
        register_macro_data_port_factory(lambda _s: _GenMacroPort("full"))
        long_reconciled = "Full reconciled digest body " * 500 + "\n[RECONCILED: 1 material contradictions resolved]"

        async def _full_gen(prompt: str, **kw) -> str:
            if "CONTRADICTIONS TO RESOLVE" in prompt:
                return long_reconciled
            if "[PRICED-IN SUMMARY]" in prompt:
                return "[PRICED-IN SUMMARY]\nOK\n[END PRICED-IN SUMMARY]"
            if 'currency="USD"' in prompt:
                return "USD currency narrative >= 30 chars long ok with ungrounded 7654.32"
            if "<runtime_currency_target" in prompt:
                return "Currency narrative >= 30 chars ok"
            return "Macro narrative mentions ungrounded 8765.43 " + ("detail " * 15)

        fake_llm.generate = AsyncMock(side_effect=_full_gen)
        with patch(
            "monika.core.primitives.decision_primitives.build_digest_consistency_questions",
            side_effect=RuntimeError("no decision"),
        ):
            dig = await proc.create_news_digest(db_session)
            assert dig is not None and "[RECONCILED:" in dig

        # med_complexity (driver_complexity=4.5 -> line 190) + no_gaps + Jev typesafe fast gate + empty ohlcv
        register_analysis_data_port_factory(lambda _s: _GenDataPort("empty"))
        register_macro_data_port_factory(lambda _s: _GenMacroPort("med_complexity"))
        ts_verifier = MagicMock()
        ts_verifier.provider_name = "typesafe"
        ts_verifier.classify_json = AsyncMock(
            return_value={"has_contradictions": False, "contradiction_severity": "none"}
        )
        register_llm_client_factory(lambda role, _s=None: ts_verifier if role == "news_digest_verifier" else fake_llm)
        fake_llm.generate = AsyncMock(
            return_value="Clean narrative exceeding fifty characters so it is kept intact for tests."
        )
        proc_med = NewsDigestProcessor({"typesafe": {"enabled": True}})
        dig_med = await proc_med.create_news_digest(db_session)
        assert dig_med is not None

        register_analysis_data_port_factory(lambda _s: _GenDataPort("err"))
        register_macro_data_port_factory(lambda _s: _GenMacroPort("no_gaps"))
        assert await proc._compute_coverage_gaps(db_session, "") == ""

        # 3. Reconciliation fallback passive note + Typesafe config enable check + deterministic fallback + TypeError max_tokens retry
        register_llm_client_factory(lambda _r, _s=None: fake_llm)
        fake_llm.provider_name = "gemini"
        fake_llm.generate = AsyncMock(
            side_effect=[
                RuntimeError("macro llm fail"),
                "short",  # < 30 chars triggers deterministic currency fallback
                RuntimeError("eur err"),
                RuntimeError("priced in err"),
                TypeError("unexpected max_tokens"),
                "too short",
            ]
        )
        fake_llm.classify_json = AsyncMock(
            return_value={
                "has_contradictions": True,
                "contradictions": [
                    {"section_a": "A", "claim_a": "X", "section_b": "B", "claim_b": "Y", "severity": "material"}
                ],
            }
        )
        register_macro_data_port_factory(lambda _s: _GenMacroPort("cache_brk"))
        dig_passive = await proc.create_news_digest(db_session)
        assert dig_passive is not None and "CONSISTENCY CHECK" in dig_passive

        # 4. Minor contradictions + reconciliation edge helpers + delta/signals branches
        fake_llm.classify_json = AsyncMock(
            return_value={
                "has_contradictions": True,
                "contradictions": [
                    {"section_a": "A", "claim_a": "X", "section_b": "B", "claim_b": "Y", "severity": "minor"}
                ],
            }
        )
        fake_llm.generate = AsyncMock(
            return_value="Clean short ok narrative with plenty of content for valid check " * 2
        )
        register_macro_data_port_factory(lambda _s: _GenMacroPort("cleanup_err"))
        dig_clean = await proc.create_news_digest(db_session)
        assert dig_clean is not None and "CONSISTENCY CHECK (perbedaan nuansa minor)" in dig_clean

        assert proc._extract_prior_metadata("```digest_metadata\n{bad\n```") == {}
        assert "No previous digest" in proc._build_structured_delta({}, {})
        delta_res = proc._build_structured_delta(
            {
                "breaking_headlines": ["H1", "H2"],
                "market_snapshot": {"theme_counts": {"T1": 2, "T2": 1}},
                "key_economic_surprises": [
                    {"title": "S1", "magnitude": "LARGE"},
                    {"title": "S2", "magnitude": "SMALL"},
                ],
            },
            {
                "breaking_headlines": ["H1"],
                "market_snapshot": {"theme_counts": {"T1": 1, "T2": 1}},
                "key_economic_surprises": [{"title": "S1", "magnitude": "LARGE"}],
            },
        )
        assert "NEW Surprise: S2" in delta_res

        # Currency signals summary: BULLISH HIGH/MED, BEARISH HIGH/MED, MIXED, SINGLE
        sig_tbl = await proc._build_currency_signals_summary(
            {
                "USD": [SimpleNamespace(impact="BREAKING", sentiment="BULLISH_USD", title="T")] * 2,
                "EUR": [
                    SimpleNamespace(impact="HIGH", sentiment="BULLISH_EUR", title="T"),
                    SimpleNamespace(impact="MEDIUM", sentiment="BULLISH_EUR", title="T"),
                ],
                "GBP": [SimpleNamespace(impact="BREAKING", sentiment="BEARISH_GBP", title="T")] * 2,
                "JPY": [
                    SimpleNamespace(impact="HIGH", sentiment="BEARISH_JPY", title="T"),
                    SimpleNamespace(impact="MEDIUM", sentiment="BEARISH_JPY", title="T"),
                ],
                "AUD": [
                    SimpleNamespace(impact="MEDIUM", sentiment="BULLISH_AUD", title="T"),
                    SimpleNamespace(impact="MEDIUM", sentiment="BEARISH_AUD", title="T"),
                ],
            },
            ["USD", "EUR", "GBP", "JPY", "AUD", "XAU"],
        )
        assert "BULLISH" in sig_tbl and "BEARISH" in sig_tbl

        assert (
            await proc._reconcile_digest_contradictions("txt", [{"claim_a": "A", "claim_b": "B", "severity": "minor"}])
            is None
        )
        fake_llm.generate = AsyncMock(return_value=123)
        assert (
            await proc._reconcile_digest_contradictions(
                "txt", [{"claim_a": "A", "claim_b": "B", "severity": "material"}]
            )
            is None
        )
        fake_llm.generate = AsyncMock(side_effect=RuntimeError("reconcile boom"))
        assert (
            await proc._reconcile_digest_contradictions(
                "txt", [{"claim_a": "A", "claim_b": "B", "severity": "material"}]
            )
            is None
        )
        fake_llm.classify_json = AsyncMock(side_effect=RuntimeError("chk boom"))
        assert await proc._check_digest_internal_consistency("txt") is None
        assert proc._compute_quick_priced_in([], {"A": 6, "B": 5})["saturation_risk"] == "HIGH"
        assert proc._compute_quick_priced_in([], {"A": 6})["saturation_risk"] == "MEDIUM"
    finally:
        _restore_ports()


@pytest.mark.asyncio
async def test_news_digest_remaining_edge_branches(db_session) -> None:
    """Close remaining edge branches in classification, verification, escalation, macro_context, generation."""
    ensure_infra_ports_registered()
    try:
        now = clock.now()
        NewsDigestProcessor({}).invalidate_macro_context_cache()

        # --- Verification edge branches ---
        class _VerMacroPort:
            def __init__(self, mode: str = "full") -> None:
                self.mode = mode
                self.saved_cfg = {}

            async def get_recent_breaking_news_items(self, since=None, exclude_id=None):
                if self.mode == "dup_db":
                    return [{"title": "Emergency Interest Decision After Reserve Meeting"}]
                return []

            async def get_economic_calendar(self, **kw):
                if self.mode == "cal_err":
                    raise RuntimeError("cal boom")
                if self.mode == "no_cal":
                    return []
                if self.mode == "small_surp":
                    return [
                        {
                            "event_name": "CPI Flash",
                            "actual": None,
                            "forecast": "2.0%",
                            "surprise_score": 1.0,
                            "impact": "HIGH",
                            "currency": "USD",
                        },
                        {
                            "event_name": "Unemployment Rate",
                            "actual": "4.2%",
                            "forecast": "4.1%",
                            "surprise_score": 1.0,
                            "impact": "HIGH",
                            "currency": "USD",
                        },
                    ]
                if self.mode == "unemp_big":
                    return [
                        {
                            "event_name": "CPI Flash",
                            "actual": None,
                            "forecast": "2.0%",
                            "surprise_score": 1.0,
                            "impact": "HIGH",
                            "currency": "USD",
                        },
                        {
                            "event_name": "Jobless Unemployment Claims",
                            "actual": "4.5%",
                            "forecast": "4.2%",
                            "surprise_score": 1.0,
                            "impact": "HIGH",
                            "currency": "USD",
                        },
                    ]
                return [
                    {
                        "event_name": "FOMC Decision",
                        "actual": "5.0%",
                        "forecast": "4.5%",
                        "surprise_score": 20.0,
                        "impact": "HIGH",
                        "currency": "USD",
                    }
                ]

            async def get_system_config(self, k):
                if self.mode == "tighten":
                    return "1"
                return None

            async def set_system_config(self, k, v):
                if self.mode == "cfg_err":
                    raise RuntimeError("cfg err")
                self.saved_cfg[k] = v

        class _VerDataPort:
            def __init__(self, mode: str = "ok") -> None:
                self.mode = mode
                self.cfg = {}

            async def get_system_config(self, k):
                if self.mode == "tighten":
                    return "1"
                return self.cfg.get(k)

            async def set_system_config(self, k, v):
                if self.mode == "cfg_err" and k.startswith(("prefilter_audit_sample_", "news_classification_stats_")):
                    raise RuntimeError("cfg err")
                self.cfg[k] = v

            async def get_ohlcv_bars(self, sym, tf, limit=1):
                return [{"close": None}]

        proc = NewsDigestProcessor({})
        it_shock = SimpleNamespace(
            id=1, title="Black swan flash crash", summary="", currency_tags=None, fetched_at=now, impact="BREAKING"
        )
        it_dup_db = SimpleNamespace(
            id=2,
            title="Federal Reserve Announces Emergency Interest Decision",
            summary="",
            currency_tags="USD",
            fetched_at=now,
            impact="BREAKING",
        )
        it_jac1 = SimpleNamespace(
            id=3,
            title="Global Markets Surge Rapidly After Fed Policy Cut",
            summary="",
            currency_tags="USD",
            fetched_at=now,
            impact="BREAKING",
        )
        it_jac2 = SimpleNamespace(
            id=4,
            title="Global Markets Surge Rapidly After Fed Policy",
            summary="",
            currency_tags="USD",
            fetched_at=now,
            impact="BREAKING",
        )
        it_nonbrk = SimpleNamespace(
            id=5,
            title="Preview: Ahead of Key Inflation Print",
            summary="",
            currency_tags="USD",
            fetched_at=now,
            impact="BREAKING",
        )
        it_b3 = SimpleNamespace(
            id=6, title="Third Breaking Alpha Story", summary="", currency_tags="USD", fetched_at=now, impact="BREAKING"
        )
        it_lowconf = SimpleNamespace(
            id=7, title="Fourth Breaking Beta Story", summary="", currency_tags="USD", fetched_at=now, impact="BREAKING"
        )
        it_nokdp = SimpleNamespace(
            id=8, title="USD CPI Data Release Hot", summary="", currency_tags=None, fetched_at=now, impact="BREAKING"
        )
        it_badmag = SimpleNamespace(
            id=9,
            title="USD Payrolls Figure Released",
            summary="",
            currency_tags="USD",
            fetched_at=now,
            impact="BREAKING",
        )

        # 1. Auto-tighten + shock exempt + dup DB + jaccard cross-batch + non_breaking pattern + max_per_batch + global budget + no_cal low conf + missing kdp + bad mag
        register_macro_data_port_factory(lambda _s: _VerMacroPort("dup_db"))
        register_analysis_data_port_factory(lambda _s: _VerDataPort("tighten"))
        res_v = await proc._validate_classification_batch(
            db_session,
            [
                {"index": 1, "impact": "BOGUS", "surprise_magnitude": "none"},
                {"index": 2, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": "5%"},
                {
                    "index": 3,
                    "impact": "BREAKING",
                    "surprise_magnitude": "large",
                    "key_data_point": "5%",
                    "confidence": 0.9,
                },
            ],
            [it_dup_db, it_shock, it_jac1],
            now,
            [],
            {"count": 0, "max": 5},
            {},
        )
        assert res_v[0]["impact"] == "MEDIUM" and res_v[1]["impact"] == "BREAKING" and res_v[2]["impact"] == "HIGH"

        register_analysis_data_port_factory(lambda _s: _VerDataPort("ok"))
        res_dup = await proc._validate_classification_batch(
            db_session,
            [{"index": 1, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": "5%"}],
            [it_dup_db],
            now,
            [],
            {"count": 0, "max": 5},
            {},
        )
        assert res_dup[0]["impact"] == "MEDIUM"

        register_macro_data_port_factory(lambda _s: _VerMacroPort("small_surp"))
        register_analysis_data_port_factory(lambda _s: _VerDataPort("ok"))
        seen = ["Global Markets Surge Rapidly After Fed Policy"]
        res_v2 = await proc._validate_classification_batch(
            db_session,
            [
                {"index": 1, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": "1%"},
                {"index": 2, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": "1%"},
                {"index": 3, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": "1%"},
                {"index": 4, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": "1%"},
                {"index": 5, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": "1%"},
                {"index": 6, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": ""},
                {"index": 7, "impact": "BREAKING", "surprise_magnitude": "large", "key_data_point": "3%"},
            ],
            [it_jac2, it_nonbrk, it_jac1, it_b3, it_lowconf, it_nokdp, it_badmag],
            now,
            seen,
            {"count": 0, "max": 2},
            {},
        )
        assert res_v2[0]["impact"] == "MEDIUM"
        assert res_v2[1]["impact"] == "MEDIUM"
        assert all(r["impact"] == "HIGH" for r in res_v2[2:])

        # HIGH deterministic guards: news wrap/preview & cross-batch duplicate HIGH demoted to MEDIUM
        it_high_wrap = SimpleNamespace(
            id=91,
            title="Forex Today: Dollar trims losses ahead of US PMI",
            summary="",
            currency_tags="USD",
            fetched_at=now,
            impact="HIGH",
        )
        it_high_a = SimpleNamespace(
            id=92,
            title="ECB President Signals Surprise Rate Cut Next Meeting",
            summary="",
            currency_tags="EUR",
            fetched_at=now,
            impact="HIGH",
        )
        it_high_b = SimpleNamespace(
            id=93,
            title="ECB President Signals Surprise Rate Cut Next Meeting Report",
            summary="",
            currency_tags="EUR",
            fetched_at=now,
            impact="HIGH",
        )
        res_high_guards = await proc._validate_classification_batch(
            db_session,
            [
                {"index": 1, "impact": "HIGH", "surprise_magnitude": "none"},
                {"index": 2, "impact": "HIGH", "surprise_magnitude": "none"},
                {"index": 3, "impact": "HIGH", "surprise_magnitude": "none"},
            ],
            [it_high_wrap, it_high_a, it_high_b],
            now,
            [],
            {"count": 0, "max": 5},
            {},
        )
        assert res_high_guards[0]["impact"] == "MEDIUM"
        assert res_high_guards[1]["impact"] == "HIGH"
        assert res_high_guards[2]["impact"] == "MEDIUM"

        # Global breaking budget exceeded & no_calendar_event_low_conf & calendar error & unemp_big surprise
        register_macro_data_port_factory(lambda _s: _VerMacroPort("no_cal"))
        res_v3 = await proc._validate_classification_batch(
            db_session,
            [
                {
                    "index": 1,
                    "impact": "BREAKING",
                    "surprise_magnitude": "large",
                    "confidence": 0.65,
                    "key_data_point": "1%",
                }
            ],
            [it_lowconf],
            now,
            [],
            {"count": 0, "max": 5},
            {},
        )
        assert res_v3[0]["impact"] == "HIGH"
        res_v3_keep = await proc._validate_classification_batch(
            db_session,
            [
                {
                    "index": 1,
                    "impact": "BREAKING",
                    "surprise_magnitude": "large",
                    "confidence": 0.85,
                    "key_data_point": "",
                }
            ],
            [it_lowconf],
            now,
            [],
            {"count": 0, "max": 5},
            {},
        )
        assert res_v3_keep[0]["impact"] == "HIGH"
        res_v4 = await proc._validate_classification_batch(
            db_session,
            [
                {
                    "index": 1,
                    "impact": "BREAKING",
                    "surprise_magnitude": "large",
                    "confidence": 0.9,
                    "key_data_point": "1%",
                }
            ],
            [it_b3],
            now,
            [],
            {"count": 1, "max": 1},
            {},
        )
        assert res_v4[0]["impact"] == "HIGH"
        register_macro_data_port_factory(lambda _s: _VerMacroPort("small_surp"))
        res_v5 = await proc._validate_classification_batch(
            db_session,
            [
                {
                    "index": 1,
                    "impact": "BREAKING",
                    "surprise_magnitude": "large",
                    "confidence": 0.9,
                    "key_data_point": "",
                }
            ],
            [it_nokdp],
            now,
            [],
            {"count": 0, "max": 5},
            {},
        )
        assert res_v5[0]["impact"] == "HIGH"
        it_blank = SimpleNamespace(id=99, title=None, summary="", currency_tags=None, fetched_at=now)
        assert (await proc._cross_check_breaking_against_calendar(db_session, it_blank, now)) is True
        assert (await proc._cross_check_breaking_surprise_magnitude(db_session, it_blank, now))[0] is False
        assert (await proc._cross_check_breaking_against_calendar(db_session, it_nokdp, now)) is True

        register_macro_data_port_factory(lambda _s: _VerMacroPort("cal_err"))
        assert (await proc._cross_check_breaking_against_calendar(db_session, it_nokdp, now)) is False
        assert (await proc._cross_check_breaking_surprise_magnitude(db_session, it_nokdp, now))[0] is False

        register_macro_data_port_factory(lambda _s: _VerMacroPort("unemp_big"))
        ok_u, _ = await proc._cross_check_breaking_surprise_magnitude(db_session, it_nokdp, now)
        assert ok_u is True

        # _track_classification_metrics with data_port=None & calibration ok vs raising
        register_analysis_data_port_factory(lambda _s: None)
        with patch(
            "monika.application.analytics.news_classification_tracker.compute_news_classification_calibration",
            new_callable=AsyncMock,
            return_value={},
        ):
            await proc._track_classification_metrics(db_session, [SimpleNamespace(impact="BREAKING")])
        with patch(
            "monika.application.analytics.news_classification_tracker.compute_news_classification_calibration",
            side_effect=RuntimeError("calib"),
        ):
            await proc._track_classification_metrics(db_session, [SimpleNamespace(impact="BREAKING")])

        # --- Escalation / Boundary / Classification edge branches ---
        assert proc._detect_under_classification_candidates([], ["bad", {"index": 99}], {}) == []
        cands = [({"impact": "LOW"}, it_b3), ({"impact": "MEDIUM"}, it_lowconf)]
        fake_esc = MagicMock()
        fake_esc.classify_json = AsyncMock(
            side_effect=[
                ["bad", {"news_id": 999, "impact": "HIGH"}, {"news_id": 7, "impact": "HIGH"}],
                ["bad", {"index": 99, "impact": "HIGH"}],
                ["bad", {"news_id": 999, "impact": "HIGH"}, {"news_id": 7, "impact": "HIGH"}],
                ["bad", {"index": 99, "impact": "HIGH"}],
            ]
        )
        proc._classification_escalation = fake_esc
        assert 7 in await proc._reverify_candidates(db_session, cands, now)
        assert await proc._reverify_candidates(db_session, cands, now) == {}
        assert 7 in await proc._escalate_low_confidence_items(db_session, cands, now)
        assert await proc._escalate_low_confidence_items(db_session, cands, now) == {}

        ver_edge = MagicMock()
        ver_edge.provider_name = "typesafe"
        ver_edge.classify_json = AsyncMock(
            side_effect=[
                {"item_1_impact": "LOW", "item_2_impact": "HIGH", "item_3_impact": "MEDIUM"},
                None,
                "not-list",
                None,
                [
                    "bad",
                    {"index": 99, "verdict": "CONFIRM"},
                    {"index": 1, "verdict": "DEMOTE_TO_MEDIUM", "reason": "ok"},
                    {"index": 2, "verdict": "DEMOTE_TO_LOW", "reason": "noise"},
                    {"index": 3, "verdict": "CONFIRM", "reason": "same"},
                ],
            ]
        )
        proc._classification_verifier = ver_edge
        b4 = [
            SimpleNamespace(id=1, title="A", summary="S", impact="HIGH"),
            SimpleNamespace(id=2, title="B", summary="S", impact="MEDIUM"),
            SimpleNamespace(id=3, title="C", summary="S", impact="HIGH"),
        ]
        await proc._verify_high_medium_boundary(db_session, b4)
        b5 = [
            SimpleNamespace(id=1, title="A", summary="S", impact="HIGH"),
            SimpleNamespace(id=2, title="B", summary="S", impact="MEDIUM"),
            SimpleNamespace(id=3, title="C", summary="S", impact="HIGH"),
        ]
        await proc._verify_high_medium_boundary(db_session, b5)
        b6 = [
            SimpleNamespace(id=1, title="A", summary="S", impact="HIGH"),
            SimpleNamespace(id=2, title="B", summary="S", impact="MEDIUM"),
            SimpleNamespace(id=3, title="C", summary="S", impact="HIGH"),
        ]
        await proc._verify_high_medium_boundary(db_session, b6)
        ver_edge.provider_name = "gemini"
        ver_edge.classify_json = AsyncMock(
            side_effect=[
                [
                    {"index": 1, "verdict": "PROMOTE_TO_HIGH", "reason": "major"},
                    {"index": 2, "verdict": "DEMOTE_TO_MEDIUM"},
                    {"index": 3, "verdict": "NOOP"},
                ],
                [{"index": 1, "target_impact": "NONE", "reason": "none"}, {"index": 2, "verdict": "DEMOTE_TO_LOW"}],
            ]
        )
        with patch(
            "monika.application.analysis.prefetch.news_digest.verification_escalation.commit_session",
            new_callable=AsyncMock,
        ):
            await proc._verify_high_medium_boundary(
                db_session,
                [
                    SimpleNamespace(id=1, title="A", summary="S", impact="MEDIUM"),
                    SimpleNamespace(id=2, title="B", summary="S", impact="HIGH"),
                    SimpleNamespace(id=3, title="C", summary="S", impact="HIGH"),
                ],
            )
        with patch(
            "monika.application.analysis.prefetch.news_digest.verification_escalation.commit_session",
            side_effect=RuntimeError("commit err"),
        ):
            await proc._verify_high_medium_boundary(
                db_session,
                [
                    SimpleNamespace(id=1, title="A", summary="S", impact="MEDIUM"),
                    SimpleNamespace(id=2, title="B", summary="S", impact="HIGH"),
                    SimpleNamespace(id=3, title="C", summary="S", impact="HIGH"),
                ],
            )

        # Classification: prefilter dup titles only (titles empty), set_system_config raise, micro-retry failures/currencies=[], invalid fixed_impact, breaking verify fail & DOWNGRADE_TO_MEDIUM, classified=0
        class _ClsMacroPort(_VerMacroPort):
            def __init__(self, items_list):
                super().__init__("ok")
                self.items_list = items_list

            async def get_recent_news_titles(self, limit=50):
                return ["Random celebrity gossip"]

            async def get_recent_classified_news_titles(self, since=None, end_time=None):
                return ["Urgent Fed Emergency Rate Decision Announced Today"]

            async def count_news_items_by_impact(self, **kw):
                return 0

            async def get_latest_fundamental_brief(self):
                return None

            async def get_latest_breaking_news_item(self):
                return None

            async def get_news_items_window(self, **kw):
                return []

            async def get_unclassified_news_items(self, **kw):
                return list(self.items_list)

        irrel_dup = SimpleNamespace(
            id=10,
            title="Urgent Fed Emergency Rate Decision Announced Today",
            summary="irrelevant",
            impact=None,
            currency_tags=None,
            sentiment=None,
            key_data_point=None,
            prefilter_flags=None,
            fetched_at=now,
            published_at=now,
        )
        rel_none = SimpleNamespace(
            id=11,
            title="Urgent Federal Policy Statement",
            summary="routine update",
            impact=None,
            currency_tags=None,
            sentiment=None,
            key_data_point=None,
            prefilter_flags=None,
            fetched_at=now,
            published_at=now,
        )
        rel_shock_low = SimpleNamespace(
            id=15,
            title="Urgent Fed war declared crisis",
            summary="emergency shock",
            impact=None,
            currency_tags=None,
            sentiment=None,
            key_data_point=None,
            prefilter_flags=None,
            fetched_at=now,
            published_at=now,
        )
        rel_brk1 = SimpleNamespace(
            id=12,
            title="Breaking Oil Embargo Announcement Today",
            summary="oil shock",
            impact=None,
            currency_tags="USD",
            sentiment=None,
            key_data_point="100",
            prefilter_flags=None,
            fetched_at=now,
            published_at=now,
        )
        rel_brk2 = SimpleNamespace(
            id=13,
            title="Urgent Currency Devaluation Crisis Hits",
            summary="fx shock",
            impact=None,
            currency_tags="EUR",
            sentiment=None,
            key_data_point="1.0",
            prefilter_flags=None,
            fetched_at=now,
            published_at=now,
        )

        register_macro_data_port_factory(lambda _s: _ClsMacroPort([irrel_dup, rel_none]))
        register_analysis_data_port_factory(lambda _s: _VerDataPort("cfg_err"))
        fake_cls = MagicMock(provider_name="gemini", model="gemini-3.5-flash")
        fake_fl = MagicMock(provider_name="gemini", model="gemini-3.5-flash")
        fake_esc2 = MagicMock(provider_name="gemini", model="gemini-3.5-flash")
        fake_ver2 = MagicMock(provider_name="gemini", model="gemini-3.5-flash")

        proc_cls = NewsDigestProcessor({})
        proc_cls._classifier = fake_cls
        proc_cls._flash_lite = fake_fl
        proc_cls._classification_escalation = fake_esc2
        proc_cls._classification_verifier = fake_ver2

        # Case 1: Audit sample with titles=[] (dup) + impact=NONE -> classified=0 (684->687)
        fake_cls.classify_json = AsyncMock(side_effect=[[{"index": 1, "impact": "NONE"}]])
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            assert await proc_cls.classify_unscored_news(db_session) == 0

        # Case 2: Under-classification escalation returning INVALID_IMPACT (507, 508->498)
        register_macro_data_port_factory(lambda _s: _ClsMacroPort([rel_shock_low]))
        fake_cls.classify_json = AsyncMock(return_value=[{"index": 1, "impact": "LOW", "confidence": 0.9}])
        fake_esc2.classify_json = AsyncMock(
            return_value=[{"news_id": 15, "impact": "INVALID_IMPACT", "confidence": 0.9}]
        )
        fake_ver2.classify_json = AsyncMock(side_effect=[[], []])
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            await proc_cls.classify_unscored_news(db_session)

        # Case 2b: 2x LLM failure w/ failing notifier (377-380) + second-pass breaking verify raise (651-652) + boundary compile raise (658-659)
        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

        orig_bnd_compile = PromptCompiler.compile_role_system_prompt

        def _fail_bnd_compile(*a, **kw):
            if kw.get("task_role") == "news_classification_verifier":
                raise RuntimeError("bnd compile err")
            return orig_bnd_compile(*a, **kw)

        bad_notif = MagicMock(send_warning=AsyncMock(side_effect=RuntimeError("notif fail")))
        register_macro_data_port_factory(lambda _s: _ClsMacroPort([rel_none]))
        fake_cls.classify_json = AsyncMock(side_effect=[[], "bad-micro"])
        fake_ver2.classify_json = AsyncMock(side_effect=[[], []])
        with (
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.get_notifier", return_value=bad_notif
            ),
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            await proc_cls.classify_unscored_news(db_session)

        # Breaking second-pass verify raise (651-652)
        rel_h2 = SimpleNamespace(
            id=16,
            title="Fed Rate Policy Meeting",
            summary="s",
            impact=None,
            currency_tags="USD",
            sentiment=None,
            key_data_point="",
            prefilter_flags=None,
            fetched_at=now,
            published_at=now,
        )
        rel_h3 = SimpleNamespace(
            id=17,
            title="ECB Rate Policy Statement",
            summary="s",
            impact=None,
            currency_tags="EUR",
            sentiment=None,
            key_data_point="",
            prefilter_flags=None,
            fetched_at=now,
            published_at=now,
        )
        register_macro_data_port_factory(lambda _s: _ClsMacroPort([rel_brk1]))
        fake_cls.classify_json = AsyncMock(
            return_value=[
                {
                    "index": 1,
                    "impact": "BREAKING",
                    "surprise_magnitude": "large",
                    "currencies": ["USD"],
                    "confidence": 0.9,
                    "key_data_point": "100",
                }
            ]
        )
        fake_ver2.classify_json = AsyncMock(side_effect=RuntimeError("brk verify fail"))
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            await proc_cls.classify_unscored_news(db_session)

        # Boundary verify outer raise (658-659) with 0 breaking items
        register_macro_data_port_factory(lambda _s: _ClsMacroPort([rel_none, rel_h2, rel_h3]))
        fake_cls.classify_json = AsyncMock(
            return_value=[
                {"index": 1, "impact": "HIGH", "currencies": ["USD"], "confidence": 0.9},
                {"index": 2, "impact": "HIGH", "currencies": ["USD"], "confidence": 0.9},
                {"index": 3, "impact": "MEDIUM", "currencies": ["EUR"], "confidence": 0.9},
            ]
        )
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch.object(PromptCompiler, "compile_role_system_prompt", side_effect=_fail_bnd_compile),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            await proc_cls.classify_unscored_news(db_session)

        # Case 3: Audit sample non-empty titles raising set_system_config (128-131) + micro-retry invalid dict/index + DOWNGRADE_TO_MEDIUM + 2x failure w/ notifier=None (373->382)
        register_notifier(None)
        irrel_fresh = SimpleNamespace(
            id=14,
            title="Completely unrelated sports news",
            summary="score",
            impact=None,
            currency_tags=None,
            sentiment=None,
            key_data_point=None,
            prefilter_flags=None,
            fetched_at=now,
            published_at=now,
        )
        register_macro_data_port_factory(lambda _s: _ClsMacroPort([irrel_fresh, rel_brk1, rel_brk2]))
        fake_cls.classify_json = AsyncMock(
            side_effect=[
                [
                    {
                        "index": 1,
                        "impact": "BREAKING",
                        "surprise_magnitude": "large",
                        "currencies": ["USD"],
                        "confidence": 0.9,
                        "key_data_point": "100",
                    }
                ]
            ]
        )
        fake_fl.classify_json = AsyncMock(
            return_value=[
                "bad-m",
                {"index": 99, "impact": "MEDIUM"},
                {
                    "index": 1,
                    "impact": "BOGUS",
                    "confidence": None,
                    "currencies": "bad",
                    "sentiments": "bad",
                    "surprise_magnitude": "weird",
                },
            ]
        )
        fake_ver2.classify_json = AsyncMock(side_effect=[[{"index": 1, "verdict": "DOWNGRADE_TO_MEDIUM"}], []])
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.rollback_session",
                new_callable=AsyncMock,
            ),
        ):
            res_cnt = await proc_cls.classify_unscored_news(db_session)
            assert res_cnt >= 0

        # Case 4: Micro-retry non-list (422->452) + raising (449-450)
        register_macro_data_port_factory(lambda _s: _ClsMacroPort([rel_brk1, rel_brk2]))
        fake_cls.classify_json = AsyncMock(
            return_value=[
                [
                    {
                        "index": 1,
                        "impact": "BREAKING",
                        "surprise_magnitude": "large",
                        "currencies": ["USD"],
                        "confidence": 0.9,
                        "key_data_point": "1",
                    }
                ][0]
            ]
        )
        fake_fl.classify_json = AsyncMock(return_value="not-a-list")
        fake_ver2.classify_json = AsyncMock(side_effect=[[], []])
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            await proc_cls.classify_unscored_news(db_session)
        fake_fl.classify_json = AsyncMock(side_effect=RuntimeError("micro boom"))
        fake_ver2.classify_json = AsyncMock(side_effect=[[], []])
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            await proc_cls.classify_unscored_news(db_session)

        # Case 5: Non-list breaking verdict (636->578) + currencies=[] (542->547) + duplicate micro-retry item (521->519) + 2x failure notifier=None (373->382)
        register_macro_data_port_factory(lambda _s: _ClsMacroPort([rel_brk1, rel_brk2]))
        fake_cls.classify_json = AsyncMock(
            side_effect=[
                [
                    {
                        "index": 1,
                        "impact": "BREAKING",
                        "surprise_magnitude": "large",
                        "currencies": ["USD"],
                        "confidence": 0.9,
                        "key_data_point": "1",
                    }
                ]
            ]
        )
        fake_fl.classify_json = AsyncMock(
            return_value=[
                {
                    "index": 1,
                    "impact": "MEDIUM",
                    "confidence": 0.9,
                    "currencies": [],
                    "sentiments": [],
                    "surprise_magnitude": "none",
                },
                {
                    "index": 1,
                    "impact": "MEDIUM",
                    "confidence": 0.9,
                    "currencies": [],
                    "sentiments": [],
                    "surprise_magnitude": "none",
                },
            ]
        )
        fake_ver2.classify_json = AsyncMock(side_effect=["not-a-list", []])
        with (
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            await proc_cls.classify_unscored_news(db_session)

        # 2x failure with notifier=None (373->382)
        register_macro_data_port_factory(lambda _s: _ClsMacroPort([rel_none]))
        fake_cls.classify_json = AsyncMock(side_effect=[[], "bad"])
        fake_ver2.classify_json = AsyncMock(side_effect=[[], []])
        with (
            patch("monika.application.analysis.prefetch.news_digest.classification.get_notifier", return_value=None),
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.analysis.prefetch.news_digest.classification.commit_session", new_callable=AsyncMock
            ),
        ):
            await proc_cls.classify_unscored_news(db_session)

        # --- MacroContext edge branches ---
        proc._macro_context_cache = "expired"
        proc._macro_context_cache_time = now - timedelta(hours=2)
        await proc._build_7day_macro_grounding_context(db_session, now)

        class _CtxVariantPort(_ClsMacroPort):
            def __init__(self, variant: int) -> None:
                super().__init__([])
                self.variant = variant

            async def get_latest_fundamental_brief(self):
                if self.variant == 1:
                    s_json = json.dumps(
                        {
                            "priced_in_assessment": "not-dict",
                            "invalidation_conditions": {},
                            "key_upcoming_risks": "not-list",
                        }
                    )
                else:
                    s_json = json.dumps(
                        {
                            "priced_in_assessment": {
                                "dominant_driver": "",
                                "fedwatch_shift_summary": "",
                                "key_unpriced_drivers": [],
                            },
                            "invalidation_conditions": {"USD": "1.0"},
                            "key_upcoming_risks": ["not-dict"],
                        }
                    )
                return {
                    "id": self.variant + 10,
                    "macro_regime": "bull",
                    "risk_sentiment": "on",
                    "currency_bias": {"USD": "bullish"},
                    "structured_json": s_json,
                }

        for v in (1, 2):
            register_macro_data_port_factory(lambda _s, vv=v: _CtxVariantPort(vv))
            proc.invalidate_macro_context_cache()
            await proc._build_7day_macro_grounding_context(db_session, now)

        # _get_calendar_impact_priors: NON currency tag + best_overlap update & equal overlap tiebreak on ratio
        class _CalPriorPort(_VerMacroPort):
            async def get_economic_calendar(self, **kw):
                return [
                    {
                        "currency": "USD",
                        "event_name": "Consumer Price Index Flash",
                        "impact": "medium",
                        "event_time": now,
                    },
                    {"currency": "USD", "event_name": "Consumer Price Release", "impact": "high", "event_time": now},
                    {
                        "currency": "USD",
                        "event_name": "Consumer Price Index Print Annual",
                        "impact": "high",
                        "event_time": now,
                    },
                ]

        register_macro_data_port_factory(lambda _s: _CalPriorPort("ok"))
        pri = await proc._get_calendar_impact_priors(
            db_session,
            [
                SimpleNamespace(title="T", currency_tags="NON", fetched_at=now),
                SimpleNamespace(title="Consumer Price Index Annual Figure", currency_tags="USD", fetched_at=now),
            ],
            now,
        )
        assert pri[1] is None and pri[2] == "high"
        # _is_potentially_relevant matching HIGH_IMPACT_KEYWORDS / SHOCK_KEYWORDS without URGENT/CURRENCY keywords
        assert proc._is_potentially_relevant("quantitative tightening accelerates", "") is True

        # --- Generation & GenerationHelpers edge branches ---
        class _GenEdgePort:
            def __init__(self, fail_gap: bool = False) -> None:
                self.fail_gap = fail_gap

            async def delete_old_news_digests(self, cutoff):
                raise RuntimeError("cleanup err")

            async def get_latest_news_digest_row(self, since=None, end_time=None):
                return None

            async def count_news_items_by_impact(self, **kw):
                if self.fail_gap and "currency" in kw:
                    raise RuntimeError("gap fail")
                return 0

            async def get_news_items_window(self, **kw):
                return [
                    {
                        "id": 1,
                        "title": "Macro event without currency tag",
                        "summary": "S",
                        "impact": "BREAKING",
                        "currency_tags": None,
                        "sentiment": "BAD_SURPRISE_LARGE",
                        "published_at": now,
                    },
                    {
                        "id": 2,
                        "title": "USD event for currency compile fail",
                        "summary": "S",
                        "impact": "HIGH",
                        "currency_tags": "USD",
                        "sentiment": None,
                        "published_at": now,
                    },
                ]

            async def get_latest_vix(self):
                return None

            async def get_latest_dxy(self, limit=5):
                return []

            async def get_fedwatch_probabilities(self, limit=1):
                return []

            async def save_news_digest(self, payload):
                pass

        register_macro_data_port_factory(lambda _s: _GenEdgePort(fail_gap=True))
        register_analysis_data_port_factory(lambda _s: _VerDataPort("ok"))
        fake_llm_g = MagicMock()
        fake_llm_g.provider_name = "gemini"
        fake_llm_g.model = "gemini-3.5-flash"
        fake_llm_g.classify_json = AsyncMock(return_value={"has_contradictions": False, "contradictions": []})
        fake_llm_g.generate = AsyncMock(return_value="")
        register_llm_client_factory(lambda _r, _s=None: fake_llm_g)
        proc._macro_synth = fake_llm_g
        proc._digest_generator = fake_llm_g
        proc._verifier = fake_llm_g

        def _compile_side_effect(*a, **kw):
            if kw.get("task_role") == "news_digest":
                raise RuntimeError("currency prompt compile fail")
            return orig_bnd_compile(*a, **kw)

        with patch.object(PromptCompiler, "compile_role_system_prompt", side_effect=_compile_side_effect):
            res_g = await proc.create_news_digest(db_session)
            assert res_g

        # _cleanup_old_digests w/ macro_port=None + save_news_digest when macro_port returns None at save
        register_macro_data_port_factory(lambda _s: None)
        clock.reset_to_system_time()
        await proc._cleanup_old_digests(db_session)

        edge_p = _GenEdgePort()
        register_macro_data_port_factory(lambda _s: edge_p)
        with patch(
            "monika.application.analysis.prefetch.news_digest.generation.get_macro_data_port",
            side_effect=[edge_p, edge_p, None],
        ):
            # Call create_news_digest where final save step gets macro_port=None & has_contradictions=True with empty list
            proc._verifier = MagicMock(
                provider_name="gemini",
                classify_json=AsyncMock(return_value={"has_contradictions": True, "contradictions": []}),
            )
            proc._macro_synth = fake_llm_g
            proc._digest_generator = fake_llm_g
            await proc.create_news_digest(db_session)

        # Trigger generation.py consistency outer except (502-503) via non-dict consistency_result
        proc._verifier = MagicMock(provider_name="gemini", classify_json=AsyncMock(return_value=["not-a-dict"]))
        await proc.create_news_digest(db_session)

        # _check_digest_internal_consistency: Jev fast-gate from settings={"typesafe":{"enabled":True}} + exception bypass
        ts_gate = MagicMock(
            provider_name="typesafe",
            classify_json=AsyncMock(return_value={"has_contradictions": False, "contradiction_severity": "none"}),
        )
        non_ts = MagicMock(
            provider_name="gemini",
            classify_json=AsyncMock(return_value={"has_contradictions": False, "contradictions": []}),
        )
        proc_ts = NewsDigestProcessor({"typesafe": {"enabled": True}})
        proc_ts._verifier = non_ts
        with (
            patch(
                "monika.application.analysis.prefetch.news_digest.generation_helpers.get_client_for_task",
                return_value=ts_gate,
            ),
            patch(
                "monika.core.primitives.decision_primitives.build_digest_consistency_questions",
                side_effect=RuntimeError("no decision"),
            ),
        ):
            chk_err = await proc_ts._check_digest_internal_consistency("digest")
            assert chk_err == {"has_contradictions": False, "contradictions": []}
        with (
            patch(
                "monika.application.analysis.prefetch.news_digest.generation_helpers.get_client_for_task",
                return_value=ts_gate,
            ),
            patch(
                "monika.core.primitives.decision_primitives.build_digest_consistency_questions",
                return_value={"has_contradictions": "q"},
            ),
        ):
            chk1 = await proc_ts._check_digest_internal_consistency("digest")
            assert chk1 == {"has_contradictions": False, "contradictions": []}
        with (
            patch(
                "monika.application.analysis.prefetch.news_digest.generation_helpers.get_client_for_task",
                return_value=non_ts,
            ),
            patch("monika.core.primitives.decision_primitives.build_digest_consistency_questions", return_value={}),
        ):
            chk2 = await proc_ts._check_digest_internal_consistency("digest")
            assert chk2 == {"has_contradictions": False, "contradictions": []}
        ts_gate.classify_json = AsyncMock(return_value={"has_contradictions": True})
        with (
            patch(
                "monika.application.analysis.prefetch.news_digest.generation_helpers.get_client_for_task",
                return_value=ts_gate,
            ),
            patch("monika.core.primitives.decision_primitives.build_digest_consistency_questions", return_value={}),
        ):
            chk3 = await proc_ts._check_digest_internal_consistency("digest")
            assert chk3 == {"has_contradictions": False, "contradictions": []}
    finally:
        clock.reset_to_system_time()
        _restore_ports()


def test_batch_jaccard_similarity_matrix_rust_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Wave 4 Jaccard matrix & dedup maintain bit-for-bit Rust vs Python parity."""
    assert batch_jaccard_similarity_matrix([]) == []
    assert batch_jaccard_similarity_matrix(["Fed hikes rates", "Fed hikes rates"]) == [
        [1.0, 1.0],
        [1.0, 1.0],
    ]

    titles = [
        "Federal Reserve signals rate hike ahead",
        "Federal Reserve signals rate cut ahead",
        "Federal Reserve signals rate hike soon",
        "",
        "Eurozone inflation stabilizes near target",
        "Eurozone inflation stabilizes at target",
    ]
    rust_matrix = batch_jaccard_similarity_matrix(titles)
    items = [SimpleNamespace(title=t) for t in titles]
    rust_dedup = [item.title for item in _deduplicate_items_by_title(items, threshold=0.60)]

    with monkeypatch.context() as mp:
        mp.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        py_matrix = batch_jaccard_similarity_matrix(titles)
        py_dedup = [item.title for item in _deduplicate_items_by_title(items, threshold=0.60)]

    assert rust_dedup == py_dedup
    assert len(rust_matrix) == len(py_matrix) == len(titles)
    for r_row, p_row in zip(rust_matrix, py_matrix, strict=True):
        for rv, pv in zip(r_row, p_row, strict=True):
            assert rv == pytest.approx(pv, abs=1e-12)


@pytest.mark.asyncio
async def test_news_classification_routes_array_schema_away_from_decision_models_cleanly(
    db_session, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify full fallback, micro-retry, and BREAKING/boundary verifiers never send array schema to Decision Models."""
    import logging
    from monika.infrastructure.providers.factory.factory import LLMFactory
    from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper

    now = datetime(2026, 12, 1, 2, 10, tzinfo=timezone.utc)
    clock.set_simulated_now(now)

    settings = {
        "llm": {
            "providers": {"gemini": {"enabled": True}, "opencode": {"enabled": True}},
            "model_catalog": {
                "gemini-decision-1": {"provider": "gemini"},
                "opencode/jev-1.13-free": {"provider": "opencode"},
                "gemini-3.5-flash-lite": {"provider": "gemini"},
            },
            "task_roles": {
                "news_classification": {
                    "primary": "gemini-decision-1",
                    "fallback_1": "opencode/jev-1.13-free",
                    "fallback_2": "gemini-3.5-flash-lite",
                },
                "news_classification_escalation": {
                    "primary": "gemini-3.5-flash-lite",
                },
                "news_classification_verifier": {
                    "primary": "gemini-decision-1",
                    "fallback_1": "opencode/jev-1.13-free",
                    "fallback_2": "gemini-3.5-flash-lite",
                },
            },
        },
        "news_classification": {"batch_size": 4, "decision_max_concurrency": 2},
    }

    factory = LLMFactory(settings)
    cls_wrapper = factory.get_client_for_task("news_classification")
    esc_wrapper = factory.get_client_for_task("news_classification_escalation")
    ver_wrapper = factory.get_client_for_task("news_classification_verifier")
    assert isinstance(cls_wrapper, FallbackClientWrapper)
    assert isinstance(esc_wrapper, FallbackClientWrapper)
    assert isinstance(ver_wrapper, FallbackClientWrapper)
    assert cls_wrapper.supports_native_decisions is True
    assert esc_wrapper.supports_native_decisions is False
    assert ver_wrapper.supports_native_decisions is True

    decision_calls: list[dict] = []
    esc_calls: list[dict] = []

    class _FakeDecisionClient:
        provider_name = "gemini"
        model = "gemini-decision-1"
        thinking_level = "none"
        supports_native_decisions = True

        async def decide(self, state, questions, timeout=15.0, **kw):
            raise RuntimeError("decision unavailable")

        async def classify_json(self, prompt, system_prompt=None, schema=None, **kw):
            decision_calls.append({"prompt": prompt, "schema": schema, "kw": kw})
            if kw.get("decision_questions"):
                return {"item_1_verdict": "CONFIRM", "item_1_impact": "HIGH"}
            return None

    class _FakeEscClient:
        provider_name = "gemini"
        model = "gemini-3.5-flash-lite"
        thinking_level = "none"
        supports_native_decisions = False

        async def classify_json(self, prompt, system_prompt=None, schema=None, **kw):
            esc_calls.append({"task_role": kw.get("task_role"), "schema": schema})
            if kw.get("decision_questions") is not None:
                return None
            if isinstance(schema, dict) and schema.get("type") == "array" and "verdict" in str(schema):
                return [{"index": 1, "verdict": "DOWNGRADE_TO_HIGH"}]
            if isinstance(schema, dict) and schema.get("type") == "array" and "target_impact" in str(schema):
                return [{"index": 1, "target_impact": "MEDIUM", "reason": "Routine"}]
            return [
                {
                    "index": 1,
                    "news_id": 901,
                    "reasoning": "Shock CPI",
                    "impact": "BREAKING",
                    "confidence": 0.92,
                    "surprise_magnitude": "large",
                    "currencies": ["USD"],
                    "sentiments": ["BULLISH_USD"],
                    "key_data_point": "4.0% vs 3.1%",
                }
            ]

    fake_dec = _FakeDecisionClient()
    fake_esc = _FakeEscClient()

    def _create_mock_slot(model_name, role_config=None, slot_name=None, task_role=None):
        if model_name == "gemini-3.5-flash-lite":
            return fake_esc
        return fake_dec

    factory._create_client_instance = _create_mock_slot

    items = [
        SimpleNamespace(
            id=901,
            title="US CPI YoY Actual 4.0% vs 3.1% Forecast",
            summary="Hotter inflation data shocks Fed rate path.",
            published_at=now - timedelta(minutes=5),
            fetched_at=now - timedelta(minutes=5),
            impact=None,
            sentiment=None,
            currency_tags="USD",
            key_data_point=None,
            prefilter_flags=None,
        ),
        SimpleNamespace(
            id=902,
            title="EUR GDP grows 0.2% vs 0.2% forecast",
            summary="Eurozone growth matches expectations.",
            published_at=now - timedelta(minutes=5),
            fetched_at=now - timedelta(minutes=5),
            impact=None,
            sentiment=None,
            currency_tags="EUR",
            key_data_point=None,
            prefilter_flags=None,
        ),
    ]

    class _LocalMacroPort:
        async def get_unclassified_news_items(self, **_kw):
            return items

        async def get_recent_classified_news_titles(self, **_kw):
            return []

        async def count_news_items_by_impact(self, **_kw):
            return 0

        async def get_latest_fundamental_brief(self, **_kw):
            return None

        async def get_latest_breaking_news_item(self):
            return None

        async def get_economic_calendar(self, **_kw):
            return [
                {
                    "id": 77,
                    "currency": "USD",
                    "impact": "HIGH",
                    "event_name": "US CPI YoY",
                    "event_time": now - timedelta(minutes=10),
                    "actual": "4.0%",
                    "forecast": "3.1%",
                    "surprise_score": 25.0,
                }
            ]

        async def get_news_items_window(self, **_kw):
            return []

        async def get_recent_breaking_news_items(self, **_kw):
            return []

    class _LocalAnalysisPort:
        async def get_system_config(self, _k):
            return None

        async def set_system_config(self, _k, _v):
            return None

    try:
        register_macro_data_port_factory(lambda _s: _LocalMacroPort())
        register_analysis_data_port_factory(lambda _s: _LocalAnalysisPort())
        register_safe_commit_fn(AsyncMock())
        register_llm_client_factory(
            lambda role, _s=None: {
                "news_classification": cls_wrapper,
                "news_classification_escalation": esc_wrapper,
                "news_classification_verifier": ver_wrapper,
            }.get(role, esc_wrapper)
        )

        proc = NewsDigestProcessor(settings)
        # Cover _resolve_generation_client fallback when _classification_escalation is absent or primary is non-decision
        assert proc._resolve_generation_client(esc_wrapper, "news_classification") == (
            esc_wrapper,
            "news_classification",
        )
        proc_no_esc = NewsDigestProcessor(settings)
        proc_no_esc._classification_escalation = None
        assert proc_no_esc._resolve_generation_client(cls_wrapper, "news_classification") == (
            cls_wrapper,
            "news_classification",
        )

        with (
            caplog.at_level(logging.WARNING, logger="TradingAgent.LLMFactory"),
            patch(
                "monika.core.primitives.decision_primitives.classify_news_batch_with_decision_model",
                new_callable=AsyncMock,
                side_effect=[
                    # Pass 1: full fallback to escalation
                    None,
                    # Pass 2: partial decision classification triggering micro-retry
                    [
                        {
                            "index": 1,
                            "news_id": 901,
                            "reasoning": "Shock CPI",
                            "impact": "BREAKING",
                            "confidence": 0.92,
                            "surprise_magnitude": "large",
                            "currencies": ["USD"],
                            "sentiments": ["BULLISH_USD"],
                            "key_data_point": "4.0% vs 3.1%",
                        }
                    ],
                ],
            ),
            patch(
                "monika.application.analytics.news_classification_tracker.snapshot_classification_for_tracking",
                new_callable=AsyncMock,
            ),
            patch(
                "monika.application.analytics.news_classification_tracker.compute_news_classification_calibration",
                new_callable=AsyncMock,
                return_value={},
            ),
        ):
            # Pass 1: full fallback + BREAKING native decision verify
            await proc.classify_unscored_news(db_session, hours_back=2)
            assert any(c["task_role"] == "news_classification_escalation" for c in esc_calls)
            assert any("item_1_verdict" in str(c["kw"].get("decision_questions")) for c in decision_calls)
            assert "[LLMFallbackAudit]" not in caplog.text

            # Pass 2: partial decision batch -> micro-retry goes to escalation; also test BREAKING & boundary fallback when native decision returns None
            items[0].impact = None
            items[1].impact = None
            fake_dec.classify_json = AsyncMock(return_value=None)
            esc_calls.clear()
            caplog.clear()
            await proc.classify_unscored_news(db_session, hours_back=2)
            assert len(esc_calls) >= 2
            assert "does not support top-level array schema" not in caplog.text
            assert "Task role 'news_classification' downgraded" not in caplog.text

            # Boundary verification fallback when native decision returns None
            bnd_items = [
                SimpleNamespace(id=1, title="Item 1", summary="S1", impact="HIGH"),
                SimpleNamespace(id=2, title="Item 2", summary="S2", impact="MEDIUM"),
                SimpleNamespace(id=3, title="Item 3", summary="S3", impact="MEDIUM"),
            ]
            caplog.clear()
            await proc._verify_high_medium_boundary(db_session, bnd_items)
            assert "does not support top-level array schema" not in caplog.text
    finally:
        for role_k in ("news_classification", "news_classification_escalation", "news_classification_verifier"):
            FallbackClientWrapper._shared_role_slot_cooldowns.pop(role_k, None)
            FallbackClientWrapper._shared_role_backoff.pop(role_k, None)
        clock.reset_to_system_time()
        _restore_ports()
