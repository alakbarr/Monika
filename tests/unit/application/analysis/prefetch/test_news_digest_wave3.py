"""Unit tests for Wave 3 Slice 6 optimizations in news_digest."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.prefetch.news_digest import (
    generation as generation_mod,
    generation_helpers as gen_helpers_mod,
    macro_context as macro_context_mod,
    processor as processor_mod,
)
from monika.application.analysis.prefetch.news_digest.helpers import (
    _flag_ungrounded_numbers,
    _jaccard_similarity_from_tokens,
    _jaccard_title_similarity,
    _tokenize_title_for_jaccard,
)
from monika.application.analysis.prefetch.news_digest.processor import NewsDigestProcessor
from monika.infrastructure.database.models import NewsItem


def _make_processor(monkeypatch: pytest.MonkeyPatch) -> NewsDigestProcessor:
    monkeypatch.setattr(processor_mod, "get_client_for_task", lambda *_a, **_k: None)
    monkeypatch.setattr(generation_mod, "get_client_for_task", lambda *_a, **_k: None)
    monkeypatch.setattr(gen_helpers_mod, "get_client_for_task", lambda *_a, **_k: None)
    return NewsDigestProcessor({})


@pytest.mark.asyncio
async def test_get_calendar_impact_priors_batches_single_query(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = _make_processor(monkeypatch)
    now_utc = datetime(2026, 11, 27, 14, 0, tzinfo=timezone.utc)
    calls: list[dict[str, Any]] = []

    async def _fake_get_calendar(**kwargs: Any) -> list[dict[str, Any]]:
        calls.append(kwargs)
        return [
            {
                "event_time": now_utc - timedelta(minutes=10),
                "currency": "USD",
                "event_name": "Nonfarm Payrolls Employment Report",
                "impact": "High",
            },
            {
                "event_time": now_utc - timedelta(minutes=15),
                "currency": "EUR",
                "event_name": "Eurozone Consumer Price Index",
                "impact": "Medium",
            },
        ]

    fake_port = SimpleNamespace(get_economic_calendar=_fake_get_calendar)
    monkeypatch.setattr(macro_context_mod, "get_macro_data_port", lambda _s: fake_port)

    batch = [
        SimpleNamespace(
            title="US Nonfarm Payrolls Employment Report beats estimates",
            currency_tags="USD",
            fetched_at=now_utc,
        ),
        SimpleNamespace(
            title="Eurozone Consumer Price Index rises slightly",
            currency_tags="EUR",
            fetched_at=now_utc,
        ),
        SimpleNamespace(
            title="Uncorrelated headline",
            currency_tags="NON",
            fetched_at=now_utc,
        ),
    ]
    priors = await proc._get_calendar_impact_priors(object(), batch, now_utc)
    assert len(calls) == 1
    assert calls[0]["currencies"] == ["EUR", "USD"]
    assert priors[1] == "high"
    assert priors[2] == "medium"
    assert priors[3] is None

    monkeypatch.setattr(macro_context_mod, "get_macro_data_port", lambda _s: None)
    assert await proc._get_calendar_impact_priors(object(), batch, now_utc) == {1: None, 2: None, 3: None}


@pytest.mark.asyncio
async def test_compute_coverage_gaps_uses_grouped_currency_query(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = _make_processor(monkeypatch)
    grouped_calls: list[Any] = []

    async def _grouped(*, since: datetime, end_time: datetime, currencies: list[str]) -> dict[str, int]:
        grouped_calls.append(tuple(currencies))
        return {c: (2 if c == "USD" else 0) for c in currencies}

    async def _fail_per_currency(**_kwargs: Any) -> int:
        raise AssertionError("per-currency fallback should not be called when grouped query exists")

    fake_port = SimpleNamespace(
        count_high_breaking_news_by_currency=_grouped,
        count_news_items_by_impact=_fail_per_currency,
    )
    monkeypatch.setattr(gen_helpers_mod, "get_macro_data_port", lambda _s: fake_port)

    gaps_text = await proc._compute_coverage_gaps(object(), "EUR Nuances: steady\n")
    assert len(grouped_calls) == 1
    assert "USD" not in gaps_text
    assert "EUR" not in gaps_text
    assert "GBP" in gaps_text


@pytest.mark.asyncio
async def test_create_news_digest_builds_metadata_dict_once(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_utc = datetime.now(timezone.utc)
    db_session.add_all(
        [
            NewsItem(
                source="rss_fx",
                title="Federal Reserve holds interest rates steady amid inflation watch",
                summary="FOMC maintains policy stance.",
                url="https://digest-wave3.example/1",
                currency_tags="USD",
                fetched_at=now_utc - timedelta(minutes=15),
                impact="BREAKING",
                sentiment="neutral",
            ),
            NewsItem(
                source="rss_fx",
                title="ECB officials signal cautious eurozone rate outlook",
                summary="Policy path remains data dependent.",
                url="https://digest-wave3.example/2",
                currency_tags="EUR",
                fetched_at=now_utc - timedelta(minutes=10),
                impact="HIGH",
                sentiment="neutral",
            ),
        ]
    )
    await db_session.flush()

    proc = _make_processor(monkeypatch)
    orig_build = proc._build_structured_metadata_dict
    meta_calls = 0

    async def _counted_build(session: Any, all_significant: Any) -> dict[str, Any]:
        nonlocal meta_calls
        meta_calls += 1
        return await orig_build(session, all_significant)

    monkeypatch.setattr(proc, "_build_structured_metadata_dict", _counted_build)
    monkeypatch.setattr(proc, "_check_digest_internal_consistency", AsyncMock(return_value=None))

    digest = await proc.create_news_digest(db_session, hours_back=12)
    assert digest is not None
    assert "digest_metadata" in digest
    assert meta_calls == 1


def test_tokenize_title_for_jaccard_and_similarity_parity() -> None:
    _tokenize_title_for_jaccard.cache_clear()
    tok_empty = _tokenize_title_for_jaccard("")
    tok_a = _tokenize_title_for_jaccard("Fed rate hike boosts USD yields")
    tok_b = _tokenize_title_for_jaccard("Fed rate cut weakens USD yields")
    tok_c = _tokenize_title_for_jaccard("Fed rate hike lifts USD bond yields")

    assert _jaccard_similarity_from_tokens(tok_empty, tok_a) == 0.0
    assert _jaccard_similarity_from_tokens(tok_a, tok_b) == 0.0
    assert _jaccard_similarity_from_tokens(tok_a, tok_c) == pytest.approx(
        _jaccard_title_similarity("Fed rate hike boosts USD yields", "Fed rate hike lifts USD bond yields")
    )
    _tokenize_title_for_jaccard("Fed rate hike boosts USD yields")
    assert _tokenize_title_for_jaccard.cache_info().hits >= 1
    assert _flag_ungrounded_numbers("Gold near 4552", "Gold hit 4550") == []
