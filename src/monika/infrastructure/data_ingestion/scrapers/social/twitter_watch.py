# ==============================================================================
# File: scrapers/social/twitter_watch.py
# ==============================================================================

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import logging
from pathlib import Path
import random
import re
import time
from typing import Any, List, Optional

import lxml.etree as lxml_etree
import lxml.html as lxml_html

from monika.core.paths import get_data_dir
from monika.core.primitives import clock
from monika.core.primitives.async_tasks import drain_tracked_tasks, spawn_tracked_task
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.serialization import fast_json
from monika.infrastructure.browser.playwright_controller import (
    DEFAULT_BLOCK_TYPES,
    BrowserMemoryDeferredError,
    _guarded_context_route,
    get_playwright_browser_controller,
)
from monika.infrastructure.browser.stealth_helpers import (
    STEALTH_INIT_SCRIPT,
    build_stealth_context_kwargs,
    normalize_playwright_cookies,
    run_coro_sync,
)
from monika.infrastructure.data_ingestion.scrapers.models import ScrapedTweet

logger = logging.getLogger("TradingAgent.TwitterScraper")

_QUARANTINE_TTL_SECONDS = 6 * 3600
_DEFAULT_QUARANTINE_TTL_HOURS = 6
_TWITTER_EPOCH_MS = 1288834974657
_SNOWFLAKE_MIN_ID = 10**15
_STATUS_LINK_RE = re.compile(r'href="(/([A-Za-z0-9_]{1,30})/status/(\d+))"')
_REPOST_KEYWORDS = ("reposted", "retweeted", "diposting ulang", "meretweet")
_PINNED_KEYWORDS = ("pinned", "disematkan")


def set_default_twitter_quarantine_ttl_hours(hours: int) -> None:
    """Update process-wide default Twitter session quarantine TTL in hours."""
    global _DEFAULT_QUARANTINE_TTL_HOURS
    _DEFAULT_QUARANTINE_TTL_HOURS = max(1, int(hours))


def _mask_session_filename(session_file: str) -> str:
    """Mask account identifiers in Twitter session filenames before logging."""
    p = Path(session_file)
    stem = p.stem
    suffix = p.suffix
    prefix = "twitter_session_"
    if stem.startswith(prefix):
        acct = stem[len(prefix) :]
        masked = f"***{acct[-4:]}" if len(acct) > 4 else "***"
        return f"{prefix}{masked}{suffix}"
    masked = f"***{stem[-4:]}" if len(stem) > 4 else "***"
    return f"{masked}{suffix}"


def _parse_iso_dt(iso_string: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(iso_string).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _snowflake_to_utc(status_id: int | str) -> Optional[datetime]:
    """Decode a Twitter/X 64-bit Snowflake status ID into a UTC datetime."""
    try:
        sid = int(status_id)
    except TypeError, ValueError:
        return None
    if sid < _SNOWFLAKE_MIN_ID:
        return None
    ts_ms = (sid >> 22) + _TWITTER_EPOCH_MS
    try:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
        if 2010 <= dt.year <= 2090:
            return dt
    except OverflowError, OSError, ValueError:
        return None
    return None


def _parse_twitter_article_html(
    html: str,
    *,
    cutoff_time: datetime,
    seen_urls: set[str],
) -> tuple[Optional[ScrapedTweet], bool]:
    """Parse one rendered <article> HTML fragment across legacy data-testid and Tailwind/Base-UI X DOMs."""
    if not html or not str(html).strip():
        return None, False

    link_match = _STATUS_LINK_RE.search(html)
    if not link_match:
        return None, False

    permalink, url_handle, status_id_str = link_match.group(1), link_match.group(2), link_match.group(3)
    full_url = f"https://x.com{permalink}"
    if full_url in seen_urls:
        return None, False

    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(str(html), parser=parser)
    except lxml_etree.ParserError, ValueError:
        return None, False

    tweet_time: Optional[datetime] = None
    time_els = doc.xpath("descendant-or-self::time[@datetime]")
    if time_els:
        dt_str = str(time_els[0].get("datetime") or "").strip()
        if dt_str:
            tweet_time = _parse_iso_dt(dt_str)
    if tweet_time is None:
        tweet_time = _snowflake_to_utc(int(status_id_str))
    if tweet_time is None:
        return None, False
    if tweet_time < cutoff_time:
        return None, True

    username = url_handle.lower()
    user_blocks = doc.xpath('descendant-or-self::div[@data-testid="User-Name"]')
    if user_blocks:
        for txt in user_blocks[0].itertext():
            s = txt.strip()
            if s.startswith("@"):
                username = s.replace("@", "").lower()
                break

    is_retweet = False
    rt_context: Optional[str] = None
    social_ctxs = doc.xpath('descendant-or-self::div[@data-testid="socialContext"]')
    if social_ctxs:
        ctx_raw = " ".join(" ".join(c.split()) for c in social_ctxs[0].itertext() if c.strip())
        ctx_lower = ctx_raw.lower()
        if any(kw in ctx_lower for kw in _REPOST_KEYWORDS):
            is_retweet = True
            rt_context = ctx_raw
        elif any(kw in ctx_lower for kw in _PINNED_KEYWORDS):
            return None, False
    elif len(doc) > 0 and not doc[0].xpath('descendant-or-self::*[@data-post-avatar="true"]'):
        top_txt = " ".join(" ".join(c.split()) for c in doc[0].itertext() if c.strip())
        top_lower = top_txt.lower()
        if any(kw in top_lower for kw in _PINNED_KEYWORDS):
            return None, False
        if any(kw in top_lower for kw in _REPOST_KEYWORDS):
            is_retweet = True
            rt_context = top_txt[:120]

    text_divs = doc.xpath('descendant-or-self::div[@data-testid="tweetText"]')
    raw_content = ""
    if text_divs:
        raw_content = "\n".join(c.strip() for c in text_divs[0].itertext() if c.strip())
    else:
        body_divs = doc.xpath(
            'descendant-or-self::div[@dir="auto" and @lang] '
            '| descendant-or-self::div[@dir="auto" and contains(@class, "whitespace-pre-wrap")]'
        )
        if body_divs:
            raw_content = "\n".join(
                s for node in body_divs[0].xpath(".//text()[not(ancestor::button)]") if (s := str(node).strip())
            )

    content = ""
    if raw_content:
        content = PromptInjectionScanner.sanitize_or_block(raw_content, source="twitter_watch")
        content = content.replace("[", "(").replace("]", ")")

    media_urls: List[str] = []
    for img in doc.xpath(
        'descendant-or-self::div[@data-testid="tweetPhoto"]//img[@src] '
        '| descendant-or-self::img[@src and contains(@src, "pbs.twimg.com/media/")]'
    ):
        src_val = str(img.get("src") or "").strip()
        if src_val and src_val not in media_urls:
            media_urls.append(src_val)

    if not content and not media_urls:
        return None, False

    tweet = ScrapedTweet(
        id=hashlib.sha256(full_url.encode("utf-8")).hexdigest()[:16],
        username=username,
        content=content,
        url=full_url,
        timestamp=tweet_time.isoformat(),
        is_retweet=is_retweet,
        retweet_context=rt_context,
        media_urls=media_urls,
        tweet_id=status_id_str,
        is_pinned=False,
    )
    return tweet, False


class TwitterWatchScraper:
    """X/Twitter list timeline scraper powered by stealth Playwright, clear_cookies, and 6h TTL quarantine."""

    def __init__(
        self,
        headless: bool = True,
        list_url: Optional[str] = None,
        quarantine_ttl_hours: Optional[int] = None,
        settings: Optional[dict[str, Any]] = None,
        decision_client: Any = None,
    ):
        self.headless = headless
        self.settings = settings
        self.decision_client = decision_client
        self.session_dir = get_data_dir() / "sessions"
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.rotation_state_file = self.session_dir / "twitter_pool_state.json"
        self.quarantined_file = self.session_dir / "twitter_quarantined.json"
        self.target_list_url = list_url or "https://x.com/i/lists/2024453847716970688"
        ttl_hours = _DEFAULT_QUARANTINE_TTL_HOURS if quarantine_ttl_hours is None else max(1, int(quarantine_ttl_hours))
        self._quarantine_ttl_seconds: float = float(ttl_hours * 3600)
        self.max_fetch_limit = 200
        self.seen_urls: set[str] = set()
        self.had_rendered_articles: bool = False
        self.last_dom_articles_count: int = 0
        self.last_old_articles_count: int = 0
        self.last_fetch_status: str = "init"
        self.is_closed: bool = False
        self.browser_pid: Optional[int] = None
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def __enter__(self) -> TwitterWatchScraper:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        self.is_closed = True

    async def aclose(self, timeout: float = 5.0) -> None:
        self.close()
        await drain_tracked_tasks(self._background_tasks, timeout=timeout)

    def _load_quarantined(self, *, ttl_seconds: Optional[float] = None) -> dict[str, str]:
        """Load non-expired (<configured TTL) quarantined session records."""
        effective_ttl = self._quarantine_ttl_seconds if ttl_seconds is None else ttl_seconds
        if not self.quarantined_file.exists():
            return {}
        try:
            raw = fast_json.loads(self.quarantined_file.read_bytes())
        except Exception:
            return {}

        now_utc = clock.now()
        active: dict[str, str] = {}
        if isinstance(raw, list):
            # Legacy list migration: stamp current time so entries expire in 6h
            stamp = now_utc.isoformat()
            for item in raw:
                if isinstance(item, str) and item:
                    active[item] = stamp
            return active

        if isinstance(raw, dict):
            for s_file, ts_raw in raw.items():
                if not isinstance(s_file, str) or not isinstance(ts_raw, str):
                    continue
                q_dt = _parse_iso_dt(ts_raw)
                if q_dt is not None and 0.0 <= (now_utc - q_dt).total_seconds() < effective_ttl:
                    active[s_file] = ts_raw
        return active

    def _mark_quarantined(self, session_file: str) -> None:
        """Quarantine an expired/blocked Twitter session with a 6h TTL timestamp."""
        quarantined = self._load_quarantined()
        quarantined[session_file] = clock.now().isoformat()
        self.quarantined_file.parent.mkdir(parents=True, exist_ok=True)
        self.quarantined_file.write_bytes(fast_json.dumps_bytes(quarantined))
        logger.warning(f"Quarantined session (6h TTL): {_mask_session_filename(session_file)}")

    def _pick_session(self) -> Optional[str]:
        all_sessions = [str(p) for p in self.session_dir.glob("twitter_session*.json") if "poisoned" not in p.name]
        quarantined = self._load_quarantined()
        active = [s for s in all_sessions if s not in quarantined]

        if not active:
            logger.error("No active Twitter sessions available! ALL sessions are quarantined or missing.")
            try:
                running_loop = asyncio.get_running_loop()

                async def _alert() -> None:
                    try:
                        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                        await AgentNotifier().send_warning(
                            "[PERINGATAN] <b>Twitter Scraper Alert</b>\n"
                            "All Twitter sessions are quarantined! "
                            "Please refresh cookies in <code>data/sessions/</code>. "
                            "Twitter-sourced news will be missing from analysis."
                        )
                    except Exception as exc:
                        logger.debug("Twitter quarantine alert dispatch skipped: %s", exc)

                if running_loop.is_running():
                    spawn_tracked_task(
                        _alert(),
                        task_set=self._background_tasks,
                        name="twitter_watch.quarantine_alert",
                        logger=logger,
                        loop=running_loop,
                    )
            except Exception as exc:
                logger.debug("No running event loop for Twitter quarantine alert: %s", exc)
            return None

        rotation_state: dict[str, list[str]] = {"available": active.copy(), "used": []}
        if self.rotation_state_file.exists():
            try:
                saved = fast_json.loads(self.rotation_state_file.read_bytes())
                if isinstance(saved, dict):
                    rotation_state["available"] = [s for s in saved.get("available", []) if s in active]
                    rotation_state["used"] = [s for s in saved.get("used", []) if s in active]
            except Exception as exc:
                logger.debug("Failed loading Twitter rotation state, resetting pool: %s", exc)

        if not rotation_state["available"]:
            logger.info("Session pool rotation complete. Resetting pool.")
            rotation_state = {"available": active.copy(), "used": []}

        chosen = random.choice(rotation_state["available"])
        rotation_state["available"].remove(chosen)
        rotation_state["used"].append(chosen)
        self.rotation_state_file.write_bytes(fast_json.dumps_bytes(rotation_state))
        return chosen

    def _load_cookies(self, session_file: str) -> Optional[List[dict[str, Any]]]:
        """Load dict or list cookies normalized onto `.x.com` with `lang=en` enforced (no secret logging)."""
        try:
            raw_data = fast_json.loads(Path(session_file).read_bytes())
            if not raw_data:
                return None
            if isinstance(raw_data, dict):
                raw_dict = dict(raw_data)
                raw_dict["lang"] = "en"
                norm = normalize_playwright_cookies(raw_dict, default_domain=".x.com")
            elif isinstance(raw_data, list):
                norm = normalize_playwright_cookies(raw_data, default_domain=".x.com")
                if not norm:
                    return None
                for cookie in norm:
                    if "twitter.com" in str(cookie.get("domain", "")):
                        cookie["domain"] = ".x.com"
                norm = [c for c in norm if c.get("name") != "lang"]
                norm.append({"name": "lang", "value": "en", "domain": ".x.com", "path": "/", "secure": True})
            else:
                return None
            return norm
        except Exception as e:
            logger.error(f"Error loading cookies from {_mask_session_filename(session_file)}: {type(e).__name__}")
            return None

    @staticmethod
    async def _is_login_wall(page: Any) -> bool:
        url_str = str(getattr(page, "url", "") or "").lower()
        if "login" in url_str or "i/flow" in url_str:
            return True
        if hasattr(page, "locator"):
            try:
                loc = page.locator("text=Sign in to X")
                if await loc.count() > 0:
                    return True
            except Exception as exc:
                logger.debug("Twitter login wall locator check skipped: %s", exc)
        return False

    async def afetch_latest_tweets(self, max_age_minutes: int = 1440) -> List[ScrapedTweet]:
        """Fetch latest English timeline tweets via stealth Playwright with isolated cookies."""
        loop_deadline = time.monotonic() + 65.0
        self.had_rendered_articles = False
        self.last_dom_articles_count = 0
        self.last_old_articles_count = 0
        self.last_fetch_status = "init"

        if getattr(self, "is_closed", False):
            self.last_fetch_status = "no_browser"
            return []

        target_url = self.target_list_url
        if "lang=" not in target_url:
            separator = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{separator}lang=en"

        tried_sessions: set[str] = set()
        max_session_attempts = 2
        collected_tweets: List[ScrapedTweet] = []

        try:
            controller = get_playwright_browser_controller()
            async with controller.acquire_browser(priority="normal") as browser:
                context = await browser.new_context(**build_stealth_context_kwargs())
                try:
                    if hasattr(context, "add_init_script"):
                        await context.add_init_script(STEALTH_INIT_SCRIPT)
                    if hasattr(context, "route"):

                        async def _route_handler(route: Any) -> None:
                            await _guarded_context_route(route, DEFAULT_BLOCK_TYPES, block_telemetry=True)

                        await context.route("**/*", _route_handler)

                    page = await context.new_page()

                    for _attempt in range(max_session_attempts):
                        if getattr(self, "is_closed", False) or time.monotonic() >= loop_deadline:
                            break
                        session_file = self._pick_session()
                        if not session_file or session_file in tried_sessions:
                            break
                        tried_sessions.add(session_file)

                        cookies = self._load_cookies(session_file)
                        if not cookies:
                            self._mark_quarantined(session_file)
                            continue

                        if hasattr(context, "clear_cookies"):
                            await context.clear_cookies()
                        if hasattr(context, "add_cookies"):
                            await context.add_cookies(cookies)

                        logger.info(
                            f"Navigating to Twitter/X list via Playwright ({_mask_session_filename(session_file)})..."
                        )
                        await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)

                        if await self._is_login_wall(page):
                            logger.warning(
                                f"Session {_mask_session_filename(session_file)} expired/unauthorized. Quarantining 6h..."
                            )
                            self._mark_quarantined(session_file)
                            continue

                        try:
                            await page.wait_for_selector("article", timeout=20000)
                            self.had_rendered_articles = True
                            self.last_fetch_status = "ok"
                            break
                        except Exception:
                            if await self._is_login_wall(page):
                                logger.warning(
                                    f"Session {_mask_session_filename(session_file)} redirected to login after hydration. Quarantining 6h..."
                                )
                                self._mark_quarantined(session_file)
                                continue
                            logger.warning(
                                f"No articles rendered with session {_mask_session_filename(session_file)}; trying next session if available..."
                            )

                    if not self.had_rendered_articles:
                        self.last_fetch_status = "no_articles"
                        logger.info(
                            f"TwitterWatchScraper: no articles rendered after trying {len(tried_sessions)} session(s)."
                        )
                        return []

                    cutoff_time = datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
                    scrolls = 0
                    max_scrolls = 8
                    consecutive_old = 0

                    while scrolls < max_scrolls:
                        if getattr(self, "is_closed", False) or time.monotonic() >= loop_deadline:
                            break
                        article_htmls: list[str] = []
                        if hasattr(page, "evaluate"):
                            raw_list = await page.evaluate(
                                "() => Array.from(document.querySelectorAll('article')).map(a => a.outerHTML)"
                            )
                            if isinstance(raw_list, list):
                                article_htmls = [str(h) for h in raw_list if h]
                                self.last_dom_articles_count += len(article_htmls)
                        for art_html in article_htmls:
                            if getattr(self, "is_closed", False) or time.monotonic() >= loop_deadline:
                                break
                            tweet, is_old = await asyncio.to_thread(
                                _parse_twitter_article_html,
                                art_html,
                                cutoff_time=cutoff_time,
                                seen_urls=self.seen_urls,
                            )
                            if is_old:
                                self.last_old_articles_count += 1
                                consecutive_old += 1
                                continue
                            if tweet is not None:
                                consecutive_old = 0
                                collected_tweets.append(tweet)
                                self.seen_urls.add(tweet.url)
                                if len(collected_tweets) >= self.max_fetch_limit:
                                    break

                        if len(collected_tweets) >= self.max_fetch_limit or consecutive_old > 5:
                            break
                        if hasattr(page, "evaluate"):
                            await page.evaluate(f"window.scrollBy(0, {random.randint(400, 700)})")
                        await asyncio.sleep(random.uniform(0.4, 0.9))
                        scrolls += 1

                    if self.last_dom_articles_count > 0 and not collected_tweets and self.last_old_articles_count == 0:
                        self.last_fetch_status = "dom_parse_failed"
                        logger.warning(
                            "TwitterWatchScraper rendered %d <article> nodes but parsed 0 tweets (possible X DOM change).",
                            self.last_dom_articles_count,
                        )
                finally:
                    if hasattr(context, "clear_cookies"):
                        try:
                            await context.clear_cookies()
                        except Exception as exc:
                            logger.debug("Failed clearing Twitter browser cookies: %s", exc)
                    try:
                        await context.close()
                    except Exception as close_err:
                        logger.debug(f"[TwitterWatch] Context close note: {close_err}")
        except asyncio.CancelledError:
            raise
        except BrowserMemoryDeferredError as err:
            self.last_fetch_status = "deferred_low_ram"
            logger.info(f"TwitterWatchScraper deferred due to low RAM: {err}")
            return []
        except Exception as err:
            self.last_fetch_status = "error"
            logger.warning(f"TwitterWatchScraper failed cleanly: {err}")
            return []

        if (
            collected_tweets
            and (self.decision_client is not None or (isinstance(self.settings, dict) and self.settings.get("llm")))
            and PromptInjectionScanner.semantic_tier2_enabled(self.settings)
        ):
            from monika.domain.ports.runtime_ports import resolve_native_decision_client

            dec_client = resolve_native_decision_client(
                settings=self.settings,
                primary_client=self.decision_client,
                gateway_role="decision_news_realtime",
                task_role="decision_news_realtime",
            )
            if dec_client is not None:
                verdicts = await PromptInjectionScanner.ascan_semantic_batch(
                    [{"text": f"@{tw.username}: {tw.content}"} for tw in collected_tweets],
                    client=dec_client,
                    settings=self.settings,
                    source="social:twitter_watch",
                    include_catalyst_triage=True,
                    chunk_size=12,
                )
                screened: List[ScrapedTweet] = []
                for tw, v in zip(collected_tweets, verdicts):
                    if not v["is_safe"]:
                        pats = ", ".join(v["detected_patterns"])
                        blocked = (
                            f"[BLOCKED: Data from 'social:twitter_watch' contained potential injection/manipulation "
                            f"patterns ({pats}). Content not loaded to protect execution safety.]"
                        )
                        screened.append(replace(tw, content=blocked))
                    elif v["is_catalyst"] or float(v.get("urgency", 0.0)) >= 0.75:
                        screened.append(tw)
                return screened
        return collected_tweets

    def fetch_latest_tweets(self, max_age_minutes: int = 1440) -> List[ScrapedTweet]:
        return run_coro_sync(lambda: self.afetch_latest_tweets(max_age_minutes=max_age_minutes))
