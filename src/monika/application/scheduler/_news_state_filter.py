"""Persistent state management, news fetching, and rule-based impact filtering helpers."""

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from monika.domain.market.news_impact_keywords import SHOCK_KEYWORDS

logger = logging.getLogger("TradingAgent.NewsWatcher")


def check_day_rollover(watcher: Any) -> bool:
    """Reset counters if UTC day has rolled over. Returns True if rolled over."""
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if watcher._forced_rerun_day != today_utc or watcher._targeted_rerun_day != today_utc:
        watcher._forced_rerun_day = today_utc
        watcher._targeted_rerun_day = today_utc
        watcher._forced_reruns_today = 0
        watcher._targeted_reruns_today = 0
        watcher._save_persistent_state()
        return True
    return False


def load_persistent_state(watcher: Any) -> None:
    """Load persisted state from disk on startup."""
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    watcher._forced_rerun_day = today_utc
    watcher._targeted_rerun_day = today_utc

    try:
        if not os.path.exists(watcher._state_file):
            return

        with open(watcher._state_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, dict):
            logger.warning(f"NewsWatcher: State file {watcher._state_file} is not a valid dict, ignoring.")
            return

        now_utc = datetime.now(timezone.utc)

        ts_str = data.get("last_seen_at")
        if ts_str and isinstance(ts_str, str):
            try:
                dt = datetime.fromisoformat(ts_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                else:
                    dt = dt.astimezone(timezone.utc)
                if dt <= now_utc:
                    watcher._last_seen_at = dt
                else:
                    logger.warning(f"NewsWatcher: Ignoring future last_seen_at {dt}")
            except Exception as e:
                logger.debug(f"NewsWatcher: Unparseable last_seen_at '{ts_str}': {e}")

        saved_forced_day = data.get("forced_rerun_day")
        saved_targeted_day = data.get("targeted_rerun_day") or saved_forced_day

        raw_forced = data.get("forced_reruns_today", 0)
        raw_targeted = data.get("targeted_reruns_today", 0)
        try:
            forced_reruns = int(raw_forced) if raw_forced is not None and int(raw_forced) >= 0 else 0
        except ValueError, TypeError:
            forced_reruns = 0
        try:
            targeted_reruns = int(raw_targeted) if raw_targeted is not None and int(raw_targeted) >= 0 else 0
        except ValueError, TypeError:
            targeted_reruns = 0

        if saved_targeted_day is not None and saved_targeted_day != today_utc:
            watcher._targeted_reruns_today = 0
            watcher._targeted_rerun_day = today_utc
        else:
            watcher._targeted_reruns_today = targeted_reruns
            watcher._targeted_rerun_day = saved_targeted_day or today_utc

        if saved_forced_day is not None and saved_forced_day != today_utc:
            watcher._forced_reruns_today = 0
            watcher._forced_rerun_day = today_utc
        else:
            watcher._forced_reruns_today = forced_reruns
            watcher._forced_rerun_day = saved_forced_day or today_utc

        raw_last_reanalysis = data.get("last_reanalysis")
        if isinstance(raw_last_reanalysis, dict):
            for sym, ts_val in raw_last_reanalysis.items():
                if not isinstance(sym, str) or not isinstance(ts_val, str):
                    continue
                try:
                    dt = datetime.fromisoformat(ts_val)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    else:
                        dt = dt.astimezone(timezone.utc)
                    if dt <= now_utc:
                        watcher._last_reanalysis[sym] = dt
                    else:
                        logger.warning(f"NewsWatcher: Ignoring future last_reanalysis timestamp for {sym}: {dt}")
                except Exception as e:
                    logger.debug(
                        f"NewsWatcher: Ignoring unparseable last_reanalysis timestamp for {sym} ('{ts_val}'): {e}"
                    )

        logger.info(
            f"NewsWatcher: Loaded persistent state. last_seen_at={watcher._last_seen_at}, "
            f"targeted_reruns={watcher._targeted_reruns_today}/{watcher._max_targeted_reruns}, "
            f"cooldown_symbols={list(watcher._last_reanalysis.keys())}"
        )
    except Exception as e:
        logger.warning(f"NewsWatcher: Could not load persistent state: {e}")


def save_persistent_state(watcher: Any) -> None:
    """Save state to disk atomically using a temp file and os.replace."""
    tmp_path = f"{watcher._state_file}.tmp"
    try:
        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        forced_day = watcher._forced_rerun_day or today_utc
        targeted_day = watcher._targeted_rerun_day or today_utc

        state_dir = os.path.dirname(os.path.abspath(watcher._state_file))
        os.makedirs(state_dir, exist_ok=True)

        data = {
            "last_seen_at": watcher._last_seen_at.isoformat() if watcher._last_seen_at else None,
            "forced_reruns_today": watcher._forced_reruns_today,
            "forced_rerun_day": forced_day,
            "targeted_reruns_today": getattr(watcher, "_targeted_reruns_today", 0),
            "targeted_rerun_day": targeted_day,
            "last_reanalysis": {
                sym: (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc))
                .astimezone(timezone.utc)
                .isoformat()
                for sym, dt in watcher._last_reanalysis.items()
                if isinstance(dt, datetime)
            },
        }

        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, watcher._state_file)
    except Exception as e:
        logger.warning(f"NewsWatcher: Could not save persistent state: {e}")
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as exc:
                logger.debug("Failed deleting temporary news filter state file %s: %s", tmp_path, exc)


async def fetch_new_news(watcher: Any, session: Any) -> list[Any]:
    """Mengambil berita baru sejak pengecekan terakhir (berdasarkan _last_seen_at)."""
    from monika.application.scheduler import news_watcher as _nw

    since = watcher._last_seen_at
    if since is None:
        since = datetime.now(timezone.utc) - timedelta(minutes=watcher.check_interval_minutes)
    else:
        max_lookback = datetime.now(timezone.utc) - timedelta(hours=2)
        if since < max_lookback:
            logger.info(f"NewsWatcher: Clamping lookback from {since} to {max_lookback} (max 2h)")
            since = max_lookback

    return await _nw._market_store().fetch_new_news_since(since=since, tx=session)


def text_for_classification(news: Any) -> str:
    """Menggabungkan title dan summary untuk pencocokan regex."""
    parts = [news.title or ""]
    if news.summary:
        parts.append(news.summary)
    return " ".join(parts)


def is_high_impact(watcher: Any, news: Any) -> bool:
    text = text_for_classification(news)
    return bool(watcher._high_re.search(text))


def is_shock_only(watcher: Any, news: Any) -> bool:
    text = text_for_classification(news)
    return bool(watcher._shock_re.search(text))


async def matches_recent_calendar_window(news: Any) -> bool:
    """Cek apakah berita ini berdekatan (+/-2h) dengan event kalender high-impact."""
    from monika.application.scheduler import news_watcher as _nw

    try:
        check_time = news.fetched_at or datetime.now(timezone.utc)
        async with _nw.get_session(read_only=True) as session:
            return await _nw._market_store().has_high_impact_calendar_near(
                center_time=check_time,
                window_hours=2.0,
                tx=session,
            )
    except Exception:
        return False


async def is_shock_only_strict(watcher: Any, news: Any) -> bool:
    """Fallback classifier konservatif."""
    text = watcher._text_for_classification(news).lower()
    if "breaking data:" in text:
        return True
    matches = [kw for kw in SHOCK_KEYWORDS if kw in text]
    if len(matches) >= 2:
        return True
    if len(matches) == 1:
        return await watcher._matches_recent_calendar_window(news)
    return False


def is_medium_impact(watcher: Any, news: Any) -> bool:
    text = text_for_classification(news)
    return bool(watcher._medium_re.search(text))


def get_affected_symbols(watcher: Any, items: list[Any]) -> list[str]:
    """Mengidentifikasi aset yang terdampak berita."""
    from monika.application.scheduler import news_watcher as _nw

    affected: set[str] = set()
    currency_map = _nw.CURRENCY_TO_SYMBOLS
    tier1_keywords = _nw.TIER1_MACRO_KEYWORDS

    for news in items:
        if news.currency_tags:
            for tag in news.currency_tags.split(","):
                tag = tag.strip().upper()
                for sym in currency_map.get(tag, []):
                    affected.add(sym)

        title_upper = (news.title or "").upper()
        for currency, symbols in currency_map.items():
            if currency in title_upper:
                affected.update(symbols)

    text_combined = " ".join(watcher._text_for_classification(n) for n in items).lower()
    if any(k in text_combined for k in tier1_keywords):
        for syms in currency_map.values():
            affected.update(syms)

    if not affected and items:
        affected.update(["EURUSD", "USDJPY", "XAUUSD"])

    return sorted(affected)
