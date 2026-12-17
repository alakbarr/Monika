# ==============================================================================
# File: scrapers/macro/cme_fedwatch.py
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, List, Optional

import lxml.etree as lxml_etree
import lxml.html as lxml_html

from monika.infrastructure.browser.playwright_controller import (
    SCRAPER_BLOCK_TYPES,
    _guarded_context_route,
    get_playwright_browser_controller,
)
from monika.infrastructure.browser.stealth_helpers import (
    STEALTH_INIT_SCRIPT,
    build_stealth_context_kwargs,
    run_coro_sync,
)
from monika.infrastructure.data_ingestion.scrapers.models import FedMeeting, FedProbability

logger = logging.getLogger(__name__)

_QUIKSTRIKE_DEFAULT_URL = (
    "https://cmegroup-tools.quikstrike.net/User/QuikStrikeTools.aspx?viewitemid=IntegratedFedWatchTool"
)
_ENSURE_QUIKSTRIKE_JS = f"""
() => {{
    let existing = document.querySelector('iframe[src*="quikstrike"]');
    if (!existing) {{
        let link = document.querySelector('.iframe.block a[href*="quikstrike"]') || document.querySelector('a[href*="quikstrike"]');
        let targetUrl = link ? link.href : "{_QUIKSTRIKE_DEFAULT_URL}";
        let iframe = document.createElement('iframe');
        iframe.src = targetUrl;
        iframe.id = 'quikstrike_injected';
        iframe.width = '100%';
        iframe.height = '1000px';
        document.body.appendChild(iframe);
    }}
}}
"""
_IN_ASYNC_POSTBACK_JS = (
    "() => typeof Sys !== 'undefined' && Boolean(Sys.WebForms) "
    "&& Boolean(Sys.WebForms.PageRequestManager) "
    "&& Sys.WebForms.PageRequestManager.getInstance().get_isInAsyncPostBack()"
)


def _normalize_rate_pct(raw_val: float) -> float:
    """Normalizes policy rate or target rate to a uniform percentage float (e.g. 5.25 for 5.25%)."""
    if raw_val <= 0.20:
        return raw_val * 100.0
    if raw_val > 50.0:
        return raw_val / 100.0
    return raw_val


def _el_text(el: lxml_html.HtmlElement) -> str:
    return " ".join(" ".join(c.split()) for c in el.itertext() if c.strip())


def _parse_pct(val_str: Any) -> Optional[float]:
    try:
        return float(str(val_str).replace(",", ".").replace("%", "").strip())
    except ValueError, TypeError, AttributeError:
        return None


def _find_probability_table(doc: lxml_html.HtmlElement) -> Optional[lxml_html.HtmlElement]:
    """Dynamically detect CME FedWatch probability table using hardened lxml.html."""
    tables = doc.xpath("descendant-or-self::table")
    if not tables:
        return None

    for t in tables:
        headers = [_el_text(c).upper() for c in t.xpath(".//th | .//td")]
        header_str = " ".join(headers)
        if "TARGET RATE" in header_str and ("PROBABILITY" in header_str or "PROB" in header_str):
            return t

    for t in tables:
        t_text = _el_text(t).upper()
        if "TARGET RATE" in t_text and ("PROBABILITY" in t_text or "PROB" in t_text):
            return t

    for t in tables:
        if "(CURRENT)" in _el_text(t).upper():
            return t

    for t in tables:
        matching_rows = sum(1 for r in t.xpath(".//tr") if "-" in _el_text(r) and "%" in _el_text(r))
        if matching_rows >= 2:
            return t

    if len(tables) > 4:
        return tables[4]
    return tables[0]


def _parse_fedwatch_meeting_html(
    html: str,
    meeting_date: str,
    fallback_policy_rate: Optional[float],
) -> Optional[FedMeeting]:
    """Parse one QuikStrike FedWatch meeting HTML table cleanly with fail-closed rate resolution."""
    if not html or not str(html).strip():
        return None
    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(str(html), parser=parser)
    except lxml_etree.ParserError, ValueError:
        return None

    table = _find_probability_table(doc)
    if table is None:
        return None

    rows = table.xpath(".//tr")
    current_rate: Optional[float] = None
    for row in rows:
        texts = [_el_text(c) for c in row.xpath(".//th | .//td")]
        if len(texts) >= 5 and "(Current)" in texts[0]:
            raw_target = texts[0].replace(" (Current)", "")
            if "-" in raw_target:
                try:
                    current_rate = _normalize_rate_pct(float(raw_target.split("-")[1]))
                except ValueError as exc:
                    logger.debug("Unable to parse Fed target rate upper bound %r: %s", raw_target, exc)
            break

    if current_rate is None and fallback_policy_rate is not None:
        current_rate = _normalize_rate_pct(fallback_policy_rate)
        logger.warning(f"[FedWatch] Target rate marker not found in table, using rate {current_rate:.2f}%")
    elif current_rate is None:
        logger.warning(
            "[FedWatch] Target rate marker not found and fallback policy rate unavailable; failing closed with action='UNKNOWN'."
        )

    probs_raw: list[dict[str, Any]] = []
    for row in rows:
        texts = [_el_text(c) for c in row.xpath(".//th | .//td")]
        if len(texts) >= 5 and "-" in texts[0]:
            target_range = texts[0].replace(" (Current)", "")
            prob_str = texts[1].replace(",", ".").replace("%", "").strip()
            try:
                prob_val = float(prob_str)
            except ValueError:
                continue
            if prob_val > 0:
                probs_raw.append(
                    {
                        "target": target_range,
                        "prob": prob_val,
                        "prior_1d": _parse_pct(texts[2]) if len(texts) > 2 else None,
                        "prior_1w": _parse_pct(texts[3]) if len(texts) > 3 else None,
                        "prior_1m": _parse_pct(texts[4]) if len(texts) > 4 else None,
                    }
                )

    final_probs: list[FedProbability] = []
    for p in probs_raw:
        try:
            upper_bound = _normalize_rate_pct(float(p["target"].split("-")[1]))
        except ValueError:
            continue

        if current_rate is None:
            action = "UNKNOWN"
        else:
            diff = upper_bound - current_rate
            if abs(diff) < 0.125:
                action = "HOLD"
            elif diff < 0:
                bps = int(round(abs(diff) * 100.0 / 25.0) * 25.0)
                action = f"CUT {bps} bps"
            else:
                bps = int(round(diff * 100.0 / 25.0) * 25.0)
                action = f"HIKE {bps} bps"

        final_probs.append(
            FedProbability(
                target_range=p["target"],
                probability=p["prob"],
                action=action,
                prior_1d=p["prior_1d"],
                prior_1w=p["prior_1w"],
                prior_1m=p["prior_1m"],
            )
        )

    if not final_probs:
        return None
    top = sorted(final_probs, key=lambda x: x.probability, reverse=True)[0]
    rate_ref: float | str = round(current_rate / 100.0, 2) if current_rate is not None else "UNKNOWN"
    return FedMeeting(
        meeting_date=meeting_date,
        current_rate_ref=rate_ref,
        probabilities=final_probs,
        most_likely=f"{top.action} ({top.probability}%)",
    )


class FedWatchScraper:
    """CME FedWatch tool scraper backed by consolidated stealth Playwright + lxml.html."""

    def __init__(self, headless: bool = True):
        self.headless = headless
        self.cme_url = "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html"
        self.max_meetings = 10
        self.is_closed = False
        self.browser_pid: Optional[int] = None

    def __enter__(self) -> FedWatchScraper:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        self.is_closed = True

    async def _aget_fallback_policy_rate(self) -> Optional[float]:
        """Fetch dynamic policy rate from DB, config settings, or env; fail closed with None."""
        try:
            from sqlalchemy import desc, select

            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.models import InterestRate, SystemConfig

            async with get_session(read_only=True) as session:
                res = await session.execute(
                    select(InterestRate.rate_percent)
                    .where(InterestRate.bank.ilike("%FED%"))
                    .order_by(desc(InterestRate.effective_date))
                    .limit(1)
                )
                val = res.scalar_one_or_none()
                if val is None:
                    res_cfg = await session.execute(
                        select(SystemConfig.value)
                        .where(SystemConfig.key.in_(["fed_funds_rate", "fed_policy_rate", "policy_rate_fed"]))
                        .limit(1)
                    )
                    val = res_cfg.scalar_one_or_none()
                if val is not None:
                    rate = float(val)
                    return rate / 100.0 if rate > 1.0 else rate
        except Exception as e:
            logger.debug(f"[FedWatch] Could not fetch policy rate from DB: {e}")

        try:
            import monika.core.config.settings as settings_mod

            cached_settings = settings_mod._LKG_SETTINGS_CACHE
            settings = cached_settings if cached_settings else settings_mod.get_settings()
            macro_cfg = settings.get("macro") if isinstance(settings, dict) else getattr(settings, "macro", None)
            if macro_cfg:
                cfg_rate = (
                    macro_cfg.get("fed_funds_rate")
                    if isinstance(macro_cfg, dict)
                    else getattr(macro_cfg, "fed_funds_rate", None)
                )
                if isinstance(cfg_rate, (int, float)):
                    rate = float(cfg_rate)
                    return rate / 100.0 if rate > 1.0 else rate
        except Exception as exc:
            logger.debug("Config target rate lookup skipped: %s", exc)

        env_rate = os.getenv("DEFAULT_FED_FUNDS_RATE") or os.getenv("FED_FUNDS_RATE") or os.getenv("POLICY_RATE_FED")
        if env_rate:
            try:
                rate = float(env_rate)
                return rate / 100.0 if rate > 1.0 else rate
            except ValueError as exc:
                logger.debug("Invalid FED_TARGET_RATE env override %r: %s", env_rate, exc)
        return None

    async def _ensure_quikstrike_iframe(self, page: Any) -> None:
        try:
            consent = page.locator('button[id*="onetrust-accept"], button[id*="accept-recommended"]')
            first_btn = getattr(consent, "first", consent)
            if await first_btn.count() > 0:
                await first_btn.click(timeout=1500)
        except Exception as exc:
            logger.debug("CME cookie consent click skipped: %s", exc)
        try:
            await page.evaluate(_ENSURE_QUIKSTRIKE_JS)
        except Exception as e:
            logger.debug(f"[FedWatch] _ensure_quikstrike_iframe error: {e}")

    async def _locate_quikstrike_frame(self, page: Any, max_wait_seconds: float = 25.0) -> Optional[Any]:
        start = time.monotonic()
        await self._ensure_quikstrike_iframe(page)
        while time.monotonic() - start < max_wait_seconds:
            if getattr(self, "is_closed", False):
                return None
            frames = list(getattr(page, "frames", []) or [])
            frame = next((f for f in frames if "quikstrike" in str(getattr(f, "url", "") or "").lower()), None)
            if frame is not None:
                try:
                    tab0 = frame.locator('a[id*="ctrl0_lbMeeting"], a[id*="ctrl0"]')
                    first_tab = getattr(tab0, "first", tab0)
                    if await first_tab.count() > 0:
                        return frame
                except Exception as exc:
                    logger.debug("CME FedWatch frame tab inspection failed: %s", exc)
            else:
                await self._ensure_quikstrike_iframe(page)
            await asyncio.sleep(0.5)
        return None

    async def _wait_for_quikstrike_settled(self, frame: Any, timeout: float = 3.0) -> None:
        start = time.monotonic()
        await asyncio.sleep(0.2)
        while time.monotonic() - start < timeout:
            if getattr(self, "is_closed", False):
                break
            try:
                in_prm = await frame.evaluate(_IN_ASYNC_POSTBACK_JS)
                if in_prm is not True:
                    break
            except Exception:
                await asyncio.sleep(0.1)
                continue
            await asyncio.sleep(0.05)

    async def afetch_probabilities(self) -> List[FedMeeting]:
        """Fetch CME FedWatch meeting probabilities asynchronously via stealth Playwright."""
        if getattr(self, "is_closed", False):
            return []

        meetings: List[FedMeeting] = []
        try:
            controller = get_playwright_browser_controller()
            async with controller.acquire_browser(priority="normal") as browser:
                context = await browser.new_context(**build_stealth_context_kwargs())
                try:
                    if hasattr(context, "add_init_script"):
                        await context.add_init_script(STEALTH_INIT_SCRIPT)
                    if hasattr(context, "route"):

                        async def _route_handler(route: Any) -> None:
                            await _guarded_context_route(route, SCRAPER_BLOCK_TYPES, block_telemetry=True)

                        await context.route("**/*", _route_handler)

                    page = await context.new_page()
                    logger.info("Navigating to CME FedWatch Tool via Playwright...")
                    await page.goto(self.cme_url, wait_until="domcontentloaded", timeout=25000)

                    frame = await self._locate_quikstrike_frame(page, max_wait_seconds=25.0)
                    if frame is None or getattr(self, "is_closed", False):
                        if frame is None:
                            logger.warning(
                                "Could not find QuikStrike iframe after adaptive wait — skipping CME FedWatch scrape"
                            )
                        return []

                    fallback_rate: Optional[float] = None
                    fallback_loaded = False
                    for i in range(self.max_meetings):
                        if getattr(self, "is_closed", False):
                            break
                        tab_id = (
                            f"ctl00_MainContent_ucViewControl_IntegratedFedWatchTool_uccv_lvMeetings_ctrl{i}_lbMeeting"
                        )
                        tab_found = False
                        meeting_parsed = False
                        for attempt in range(3):
                            if getattr(self, "is_closed", False):
                                break
                            try:
                                tab_loc = frame.locator(f"#{tab_id}")
                                target_tab = getattr(tab_loc, "first", tab_loc)
                                if await target_tab.count() <= 0:
                                    break
                                tab_found = True
                                meeting_date = str((await target_tab.inner_text()) or "").strip()
                                logger.info(f"Scraping meeting: {meeting_date}")
                                await target_tab.click(timeout=5000)
                                await self._wait_for_quikstrike_settled(frame, timeout=3.0)
                                html = str((await frame.content()) or "")
                                if "(Current)" not in html and not fallback_loaded:
                                    fallback_rate = await self._aget_fallback_policy_rate()
                                    fallback_loaded = True
                                meeting = await asyncio.to_thread(
                                    _parse_fedwatch_meeting_html, html, meeting_date, fallback_rate
                                )
                                if meeting is not None:
                                    meetings.append(meeting)
                                    meeting_parsed = True
                                    break
                                logger.warning(
                                    f"Could not find probability table for {meeting_date} (attempt {attempt + 1}/3)"
                                )
                                await asyncio.sleep(0.25)
                            except asyncio.CancelledError:
                                raise
                            except Exception as tab_err:
                                logger.warning(f"[FedWatch] Tab {i} error (attempt {attempt + 1}/3): {tab_err}")
                                await asyncio.sleep(0.25 * (attempt + 1))
                                fresh = await self._locate_quikstrike_frame(page, max_wait_seconds=3.0)
                                if fresh is not None:
                                    frame = fresh

                        if not meeting_parsed and not tab_found:
                            logger.info(f"Meeting tab {i} not found, stopping pagination.")
                            break
                finally:
                    try:
                        await context.close()
                    except Exception as close_err:
                        logger.debug(f"[FedWatch] Context close note: {close_err}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Error fetching CME FedWatch: {e}")

        return meetings

    def fetch_probabilities(self) -> List[FedMeeting]:
        if getattr(self, "is_closed", False):
            return []
        return run_coro_sync(self.afetch_probabilities)
