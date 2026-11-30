from tests.conftest import create_mock_async_session
import pytest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from monika.infrastructure.database.adapters import (
    extract_currency_tags,
    parse_timestamp,
    scraped_news_to_model,
    calendar_event_to_model,
    scraped_tweet_to_model,
    fed_meeting_to_models,
    batch_save_news,
    batch_save_calendar,
    batch_save_tweets,
    batch_save_fedwatch,
)
from monika.infrastructure.data_ingestion.scrapers.models import (
    ScrapedNews,
    CalendarEvent,
    ScrapedTweet,
    FedMeeting,
    FedProbability,
)
from monika.infrastructure.database.models import NewsItem, EconomicCalendar, FedWatchProbability


def test_extract_currency_tags():
    assert extract_currency_tags("The fed hiked rates") == "USD"
    assert extract_currency_tags("ECB and BOE to hike") == "EUR,GBP"
    assert extract_currency_tags("Gold prices fell") == "XAU"
    assert extract_currency_tags("Bitcoin breaks all time high") == "BTC"
    assert extract_currency_tags("OPEC agrees on crude oil cuts") == "XTI"
    assert extract_currency_tags("Nothing relevant") is None


def test_parse_timestamp():
    dt = parse_timestamp("2024-01-01T12:00:00Z")
    assert dt.year == 2024
    assert dt.tzname() == "UTC"

    # Test timezone offset conversion to UTC
    dt_wib = parse_timestamp("2026-08-27T19:30:00+07:00")
    assert dt_wib.year == 2026
    assert dt_wib.month == 8
    assert dt_wib.day == 27
    assert dt_wib.hour == 12
    assert dt_wib.minute == 30
    assert dt_wib.tzname() == "UTC"

    dt_edt = parse_timestamp("2026-08-27T08:30:00-04:00")
    assert dt_edt.hour == 12
    assert dt_edt.minute == 30
    assert dt_edt.tzname() == "UTC"

    assert parse_timestamp(None) is None
    assert parse_timestamp("invalid date") is None

    dt2 = datetime(2024, 1, 1)
    dt_parsed = parse_timestamp(dt2)
    assert dt_parsed.tzinfo == timezone.utc


def test_scraped_news_to_model():
    news = ScrapedNews(
        source="Bloomberg", title="Fed hike", summary="Details", url="http://b.com", timestamp="2024-01-01T00:00:00Z"
    )
    model = scraped_news_to_model(news)
    assert isinstance(model, NewsItem)
    assert model.source == "Bloomberg"
    assert model.currency_tags == "USD"


def test_calendar_event_to_model():
    event = CalendarEvent(
        event_name="NFP",
        time="2024-01-01T00:00:00Z",
        currency="USD",
        impact="High",
        actual="100K",
        forecast="150K",
        previous="200K",
    )
    model = calendar_event_to_model(event)
    assert isinstance(model, EconomicCalendar)
    assert model.event_name == "NFP"
    assert model.impact == "high"


def test_scraped_tweet_to_model():
    tweet = ScrapedTweet(
        id="1", username="trader", content="Long Gold!", url="http://t.co", timestamp="2024-01-01T00:00:00Z"
    )
    model = scraped_tweet_to_model(tweet)
    assert isinstance(model, NewsItem)
    assert model.source == "twitter"
    assert "XAU" in model.currency_tags


def test_fed_meeting_to_models():
    meeting = FedMeeting(
        meeting_date="2024-02-01",
        current_rate_ref="5.25-5.50%",
        most_likely="Hold",
        probabilities=[FedProbability(target_range="5.25-5.50%", probability=80.0, action="Hold")],
    )
    models = fed_meeting_to_models(meeting)
    assert len(models) == 1
    assert isinstance(models[0], FedWatchProbability)


@pytest.mark.asyncio
async def test_batch_save_news():
    """Bulk dedup: 1 query VIX + 1 bulk URL check; kedua news baru -> keduanya disimpan."""
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()
    mock_vix_result = MagicMock()
    mock_vix_result.scalar_one_or_none.return_value = None  # no VIX row -> no warning prefix
    mock_url_result = MagicMock()
    mock_url_result.scalars.return_value.all.return_value = []  # no existing URLs
    mock_session.execute = AsyncMock(side_effect=[mock_vix_result, mock_url_result])

    news1 = ScrapedNews(source="A", title="T1", summary="", url="http://u1", timestamp=None)
    news2 = ScrapedNews(source="A", title="T2", summary="", url="http://u2", timestamp=None)

    res = await batch_save_news(mock_session, [news1, news2])

    assert res == 2
    assert mock_session.add.call_count == 2
    mock_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_batch_save_news_skips_duplicates():
    """URL yang sudah ada di DB di-skip tanpa query per-item (anti N+1)."""
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()
    mock_vix_result = MagicMock()
    mock_vix_result.scalar_one_or_none.return_value = None
    mock_url_result = MagicMock()
    mock_url_result.scalars.return_value.all.return_value = ["http://u1"]  # news1 exists
    mock_session.execute = AsyncMock(side_effect=[mock_vix_result, mock_url_result])

    news1 = ScrapedNews(source="A", title="T1", summary="", url="http://u1", timestamp=None)
    news2 = ScrapedNews(source="A", title="T2", summary="", url="http://u2", timestamp=None)

    res = await batch_save_news(mock_session, [news1, news2])

    assert res == 1
    assert mock_session.add.call_count == 1
    added = mock_session.add.call_args[0][0]
    assert added.url == "http://u2"
    mock_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_batch_save_calendar():
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_session.execute = AsyncMock(return_value=mock_result)

    event1 = CalendarEvent(
        event_name="E1",
        time="2024-01-01T00:00:00Z",
        currency="USD",
        impact="High",
        actual=None,
        forecast=None,
        previous=None,
    )

    res = await batch_save_calendar(mock_session, [event1])
    assert res == 1
    assert mock_session.add.call_count >= 1
    mock_session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_batch_save_calendar_updates_existing_event():
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()

    existing_event = MagicMock()
    existing_event.actual = None
    existing_event.forecast = "1.0"
    existing_event.previous = "0.8"
    existing_event.fetched_at = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)

    # 1st execute: finding existing event
    mock_res_event = MagicMock()
    mock_res_event.scalar_one_or_none.return_value = existing_event

    # 2nd execute: finding SystemConfig for last_calendar_fetch_at
    existing_cfg = MagicMock()
    mock_res_cfg = MagicMock()
    mock_res_cfg.scalar_one_or_none.return_value = existing_cfg

    mock_session.execute.side_effect = [mock_res_event, mock_res_cfg]

    event_released = CalendarEvent(
        event_name="E1",
        time="2024-01-01T00:00:00Z",
        currency="USD",
        impact="High",
        actual="1.2",
        forecast="1.0",
        previous="0.8",
    )

    res = await batch_save_calendar(mock_session, [event_released])
    assert res == 0  # 0 new, 1 updated
    assert existing_event.actual == "1.2"
    assert existing_event.fetched_at is not None
    assert existing_cfg.value is not None
    mock_session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_batch_save_calendar_self_heals_corrupt_timestamp():
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()

    # Existing event has corrupted time (19:30 UTC instead of 12:30 UTC)
    corrupted_existing_event = MagicMock()
    corrupted_existing_event.event_time = datetime(2026, 8, 27, 19, 30, tzinfo=timezone.utc)
    corrupted_existing_event.actual = None
    corrupted_existing_event.forecast = "230K"
    corrupted_existing_event.previous = "235K"

    # 1st execute: 30-min window query returns None
    mock_res_30m = MagicMock()
    mock_res_30m.scalar_one_or_none.return_value = None

    # 2nd execute: same-day fallback query finds the corrupted event
    mock_res_day = MagicMock()
    mock_res_day.scalar_one_or_none.return_value = corrupted_existing_event

    # 3rd execute: SystemConfig fetch
    mock_res_cfg = MagicMock()
    mock_res_cfg.scalar_one_or_none.return_value = MagicMock()

    mock_session.execute.side_effect = [mock_res_30m, mock_res_day, mock_res_cfg]

    # Incoming event with corrected time (12:30 UTC)
    corrected_event = CalendarEvent(
        event_name="Initial Jobless Claims",
        time="2026-08-27T12:30:00Z",
        currency="USD",
        impact="High",
        actual="228K",
        forecast="230K",
        previous="235K",
    )

    res = await batch_save_calendar(mock_session, [corrected_event])
    assert res == 0
    # Verifikasi bahwa timestamp yang korup berhasil diperbaiki ke 12:30 UTC
    assert corrupted_existing_event.event_time == datetime(2026, 8, 27, 12, 30, tzinfo=timezone.utc)
    assert corrupted_existing_event.actual == "228K"
    mock_session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_batch_save_tweets():
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_session.execute = AsyncMock(return_value=mock_result)

    tweet1 = ScrapedTweet(id="1", username="U1", content="C1", url="http://t1", timestamp=None)

    res = await batch_save_tweets(mock_session, [tweet1])
    assert res == 1
    mock_session.add.assert_called_once()
    mock_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_batch_save_fedwatch():
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()

    meeting = FedMeeting(meeting_date="2024-02-01", current_rate_ref="", most_likely="", probabilities=[])

    res = await batch_save_fedwatch(mock_session, [meeting])
    assert res == 1
    mock_session.add.assert_called_once()
    mock_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_batch_save_news_and_tweets_chunk_over_500_urls(db_session):
    news_items = [
        ScrapedNews(source="rss", title=f"Title {i}", summary="", url=f"https://news.example/{i}", timestamp=None)
        for i in range(505)
    ]
    saved_first = await batch_save_news(db_session, news_items)
    assert saved_first == 505

    news_items_retry = news_items + [
        ScrapedNews(source="rss", title="New Tail", summary="", url="https://news.example/505", timestamp=None)
    ]
    saved_second = await batch_save_news(db_session, news_items_retry)
    assert saved_second == 1

    tweets = [
        ScrapedTweet(
            id=f"tw-{i}", username="macro", content=f"Tweet {i}", url=f"https://x.com/m/status/{i}", timestamp=None
        )
        for i in range(505)
    ]
    saved_tw_first = await batch_save_tweets(db_session, tweets)
    assert saved_tw_first == 505

    tweets_retry = tweets + [
        ScrapedTweet(id="tw-505", username="macro", content="Tail", url="https://x.com/m/status/505", timestamp=None)
    ]
    saved_tw_second = await batch_save_tweets(db_session, tweets_retry)
    assert saved_tw_second == 1


@pytest.mark.asyncio
async def test_batch_save_calendar_noop_skips_config_and_commit():
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()

    initial_fetched_at = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
    existing_event = MagicMock()
    existing_event.event_time = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
    existing_event.impact = "High"
    existing_event.actual = "1.2"
    existing_event.forecast = "1.0"
    existing_event.previous = "0.8"
    existing_event.fetched_at = initial_fetched_at

    mock_res_event = MagicMock()
    mock_res_event.scalar_one_or_none.return_value = existing_event
    mock_session.execute = AsyncMock(return_value=mock_res_event)

    unchanged = CalendarEvent(
        event_name="E1",
        time="2024-01-01T12:00:00Z",
        currency="USD",
        impact="High",
        actual="1.2",
        forecast="1.0",
        previous="0.8",
    )
    res = await batch_save_calendar(mock_session, [unchanged])
    assert res == 0
    assert existing_event.fetched_at == initial_fetched_at
    assert mock_session.execute.await_count == 1
    mock_session.add.assert_not_called()
    mock_session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_batch_save_fedwatch_dedup_unchanged_and_updates_changed(db_session):
    from sqlalchemy import select

    meeting_v1 = FedMeeting(
        meeting_date="2026-12-10",
        current_rate_ref="4.25-4.50%",
        most_likely="4.25-4.50%",
        probabilities=[FedProbability(target_range="4.25-4.50%", probability=85.0, action="Hold")],
    )
    assert await batch_save_fedwatch(db_session, [meeting_v1]) == 1
    assert await batch_save_fedwatch(db_session, [meeting_v1]) == 0

    rows_after_noop = (await db_session.execute(select(FedWatchProbability))).scalars().all()
    assert len(rows_after_noop) == 1

    meeting_v2 = FedMeeting(
        meeting_date="2026-12-10",
        current_rate_ref="4.25-4.50%",
        most_likely="4.00-4.25%",
        probabilities=[FedProbability(target_range="4.00-4.25%", probability=72.0, action="Cut")],
    )
    assert await batch_save_fedwatch(db_session, [meeting_v2]) == 1
    rows_after_change = (await db_session.execute(select(FedWatchProbability))).scalars().all()
    assert len(rows_after_change) == 2
    assert await batch_save_fedwatch(db_session, [meeting_v2]) == 0
    assert await batch_save_fedwatch(db_session, []) == 0


@pytest.mark.asyncio
async def test_rollback_if_unowned_tx_preserves_caller_tx_and_rolls_back_implicit() -> None:
    from monika.infrastructure.database.safe_ops import (
        rollback_if_unowned_tx,
        session_in_sync_transaction,
    )

    caller_sess = MagicMock()
    caller_sess.in_transaction = MagicMock(return_value=True)
    caller_sess.rollback = AsyncMock()
    assert session_in_sync_transaction(caller_sess) is True
    await rollback_if_unowned_tx(caller_sess, was_in_tx=True)
    caller_sess.rollback.assert_not_awaited()

    await rollback_if_unowned_tx(caller_sess, was_in_tx=False)
    caller_sess.rollback.assert_awaited_once()

    async_mock_sess = MagicMock()
    async_mock_sess.in_transaction = AsyncMock(return_value=True)
    assert session_in_sync_transaction(async_mock_sess) is False

    err_sess = MagicMock()
    err_sess.in_transaction = MagicMock(return_value=True)
    err_sess.rollback = AsyncMock(side_effect=RuntimeError("rb boom"))
    await rollback_if_unowned_tx(err_sess, was_in_tx=False)


@pytest.mark.asyncio
async def test_batch_save_fedwatch_empty_date_and_non_list_rows_plus_safe_ops_branches() -> None:
    from types import SimpleNamespace

    from monika.infrastructure.database.models import SystemConfig
    from monika.infrastructure.database.safe_ops import safe_bulk_upsert, safe_db_op, safe_upsert

    mock_sess = create_mock_async_session()
    mock_sess.add = MagicMock()
    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = None
    mock_sess.execute = AsyncMock(return_value=mock_res)

    # Triggers non-list rows check + empty meeting_date branches cleanly
    m_with_date = FedMeeting(meeting_date="2026-12-11", current_rate_ref="", most_likely="", probabilities=[])
    m_empty_date = FedMeeting(meeting_date="", current_rate_ref="", most_likely="", probabilities=[])
    assert await batch_save_fedwatch(mock_sess, [m_with_date, m_empty_date]) == 2

    # safe_ops: safe_db_op rollback success path (_safe_expunge_all), pg/sqlite extra_update_values branches
    rb_sess = create_mock_async_session()
    rb_sess.is_active = True
    rb_sess.rollback = AsyncMock()
    rb_sess.expunge_all = MagicMock()

    async def _boom(_s):
        raise RuntimeError("op err")

    assert await safe_db_op(rb_sess, _boom, default="fb", label="t") == "fb"
    rb_sess.expunge_all.assert_called_once()

    pg_sess = create_mock_async_session()
    pg_sess.bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    pg_sess.execute = AsyncMock()
    await safe_upsert(pg_sess, SystemConfig, {"key": "k1", "value": "v1"}, ["key"], extra_update_values={"value": "v2"})
    assert (
        await safe_bulk_upsert(
            pg_sess, SystemConfig, [{"key": "k2", "value": "v2"}], ["key"], extra_update_values={"value": "v3"}
        )
        == 1
    )

    sq_sess = create_mock_async_session()
    sq_sess.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    sq_sess.execute = AsyncMock()
    await safe_upsert(sq_sess, SystemConfig, {"key": "k3", "value": "v3"}, ["key"], extra_update_values=None)


@pytest.mark.asyncio
async def test_batch_save_calendar_heartbeat_updates_on_unchanged_nonempty_and_skips_empty(db_session):
    """record_fetch_heartbeat=True refreshes last_calendar_fetch_at on non-empty unchanged feeds, never on empty feeds."""
    from sqlalchemy import select
    from monika.infrastructure.database.models import SystemConfig

    ev = CalendarEvent(
        event_name="US CPI",
        time="2026-11-30T13:30:00Z",
        currency="USD",
        impact="High",
        actual=None,
        forecast="2.7%",
        previous="2.6%",
    )
    assert await batch_save_calendar(db_session, [ev], record_fetch_heartbeat=True) == 1
    cfg = (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    ).scalar_one()
    old_ts = "2020-01-01T00:00:00+00:00"
    cfg.value = old_ts
    await db_session.commit()

    # Empty feed MUST NOT update timestamp (fail-closed)
    assert await batch_save_calendar(db_session, [], record_fetch_heartbeat=True) == 0
    cfg_after_empty = (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    ).scalar_one()
    assert cfg_after_empty.value == old_ts

    # Non-empty unchanged feed MUST refresh last_calendar_fetch_at when record_fetch_heartbeat=True
    assert await batch_save_calendar(db_session, [ev], record_fetch_heartbeat=True) == 0
    cfg_after_noop = (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    ).scalar_one()
    assert cfg_after_noop.value != old_ts
