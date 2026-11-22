# ==============================================================================
# File: scrapers/macro/cme_fedwatch.py
# ==============================================================================

import logging
import os
import time
from typing import Any, List, Optional

from bs4 import BeautifulSoup
from DrissionPage.errors import ContextLostError, ElementLostError

from monika.infrastructure.data_ingestion.scrapers.base_scraper import BaseScraper
from monika.infrastructure.data_ingestion.scrapers.models import FedMeeting, FedProbability

logger = logging.getLogger(__name__)


def _normalize_rate_pct(raw_val: float) -> float:
    """Normalizes policy rate or target rate to a uniform percentage float (e.g. 5.25 for 5.25%)."""
    if raw_val <= 0.20:
        return raw_val * 100.0
    if raw_val > 50.0:
        return raw_val / 100.0
    return raw_val


class FedWatchScraper(BaseScraper):
    def __init__(self, headless=True):
        super().__init__(headless)
        self.cme_url = "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html"
        self.max_meetings = 4

    def _ensure_quikstrike_iframe(self) -> None:
        """
        Ensures the QuikStrike iframe is mounted on the CME Group DOM.
        On modern Adobe Edge Delivery Services (AEM EDS / Franklin) layouts, CME Group renders
        the tool container as a content block (.iframe.block a[href*='quikstrike']), which
        does not always decorate into an <iframe> in headless Chrome or when third-party
        scripts are gated by consent banners.
        Mounting or declaring the iframe directly within the www.cmegroup.com origin ensures
        the browser passes the required 'Referer: https://www.cmegroup.com/' header to QuikStrike.
        """
        if not self.page or getattr(self, "is_closed", False):
            return
        page_obj: Any = self.page
        try:
            # Dismiss cookie consent if present to avoid blocking overlays
            try:
                accept_btn = page_obj.ele(
                    'xpath://button[contains(@id, "onetrust-accept") or contains(@id, "accept-recommended")]',
                    timeout=1.0,
                )
                if accept_btn:
                    accept_btn.click()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

            js = """
            let existing = document.querySelector('iframe[src*="quikstrike"]');
            if (!existing) {
                let link = document.querySelector('.iframe.block a[href*="quikstrike"]') || document.querySelector('a[href*="quikstrike"]');
                let targetUrl = link ? link.href : "https://cmegroup-tools.quikstrike.net/User/QuikStrikeTools.aspx?viewitemid=IntegratedFedWatchTool";
                let iframe = document.createElement('iframe');
                iframe.src = targetUrl;
                iframe.id = 'quikstrike_injected';
                iframe.width = '100%';
                iframe.height = '1000px';
                document.body.appendChild(iframe);
            }
            """
            page_obj.run_js(js)
        except Exception as e:
            logger.debug(f"[FedWatch] _ensure_quikstrike_iframe error: {e}")

    def _locate_quikstrike_iframe(self, max_wait_seconds: int = 30):
        """Mencari iframe QuikStrike secara adaptif dengan polling loop dan fallback ke headed jika perlu."""
        if not self.page:
            return None
        page_obj: Any = self.page
        start_time = time.time()
        iframe = None

        # Proactively ensure iframe exists on modern AEM page
        self._ensure_quikstrike_iframe()

        while time.time() - start_time < max_wait_seconds:
            if getattr(self, "is_closed", False):
                return None
            try:
                iframe = page_obj.get_frame('xpath://iframe[contains(@src, "quikstrike")]')
                if iframe:
                    tab_0 = iframe.ele(
                        'xpath://a[contains(@id, "ctrl0_lbMeeting")] | //a[contains(@id, "ctrl0")]', timeout=1.5
                    )
                    if tab_0:
                        logger.info(f"QuikStrike iframe detected and ready ({round(time.time() - start_time, 1)}s)")
                        return iframe
                else:
                    self._ensure_quikstrike_iframe()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            time.sleep(2)

        # Fallback ke headed HANYA jika eksplisit diizinkan via environment SCRAPER_ALLOW_GUI_FALLBACK
        allow_gui = os.getenv("SCRAPER_ALLOW_GUI_FALLBACK", "false").lower() == "true"
        if self.headless and allow_gui and not getattr(self, "is_closed", False):
            logger.info(
                "QuikStrike iframe not ready in headless mode. Attempting fallback to headed mode (SCRAPER_ALLOW_GUI_FALLBACK=true)..."
            )
            try:
                self.close()
                self.headless = False
                self.page = self._initialize_browser(self.headless)
                if not self.page:
                    return None
                page_obj = self.page
                page_obj.get(self.cme_url)
                self._ensure_quikstrike_iframe()

                fallback_start = time.time()
                while time.time() - fallback_start < 25:
                    if getattr(self, "is_closed", False):
                        return None
                    try:
                        iframe = page_obj.get_frame('xpath://iframe[contains(@src, "quikstrike")]')
                        if iframe:
                            tab_0 = iframe.ele('xpath://a[contains(@id, "lbMeeting")]', timeout=1.5)
                            if tab_0:
                                logger.info(
                                    f"QuikStrike iframe ready in headed fallback mode ({round(time.time() - fallback_start, 1)}s)"
                                )
                                return iframe
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                    time.sleep(2)
            except Exception as fallback_err:
                logger.warning(f"Headed fallback for CME FedWatch encountered error: {fallback_err}")

        return iframe

    def _wait_for_quikstrike_settled(self, iframe: Any, timeout: float = 3.0) -> None:
        """
        Wait for ASP.NET AJAX asynchronous postback to complete in QuikStrike iframe.
        Prevents CDP StaleElementReference / ElementLostError during tab navigation.
        """
        start = time.time()
        time.sleep(0.25)
        while time.time() - start < timeout:
            if getattr(self, "is_closed", False):
                break
            try:
                in_prm = iframe.run_js(
                    "return typeof Sys !== 'undefined' && Boolean(Sys.WebForms) && Boolean(Sys.WebForms.PageRequestManager) "
                    "&& Sys.WebForms.PageRequestManager.getInstance().get_isInAsyncPostBack();"
                )
                if in_prm is not True:
                    break
            except Exception:
                time.sleep(0.1)
                continue
            time.sleep(0.05)

    def _find_probability_table(self, soup: BeautifulSoup) -> Optional[Any]:
        """Dynamically detect CME FedWatch probability table by inspecting headers and content."""
        tables = soup.find_all("table")
        if not tables:
            return None

        # 1. Primary: Scan table headers for TARGET RATE and PROBABILITY
        for t in tables:
            headers = [th.get_text(strip=True).upper() for th in t.find_all(["th", "td"])]
            header_str = " ".join(headers)
            if "TARGET RATE" in header_str and ("PROBABILITY" in header_str or "PROB" in header_str):
                return t

        # 2. Secondary: Scan full table text for TARGET RATE and PROBABILITY
        for t in tables:
            t_text = t.get_text().upper()
            if "TARGET RATE" in t_text and ("PROBABILITY" in t_text or "PROB" in t_text):
                return t

        # 3. Tertiary: Table containing '(Current)' marker
        for t in tables:
            t_text = t.get_text()
            if "(Current)" in t_text or "(CURRENT)" in t_text.upper():
                return t

        # 4. Quaternary: Table with rows containing target range and percentage
        for t in tables:
            rows = t.find_all("tr")
            matching_rows = 0
            for r in rows:
                row_text = r.get_text()
                if "-" in row_text and "%" in row_text:
                    matching_rows += 1
            if matching_rows >= 2:
                return t

        # 5. Fallback to index 4 if available
        if len(tables) > 4:
            return tables[4]

        return tables[0] if tables else None

    def _get_fallback_policy_rate(self) -> Optional[float]:
        """Fetch dynamic policy rate from DB (InterestRate/SystemConfig), config, or env."""
        import asyncio

        # 1. Try DB
        try:
            from sqlalchemy import desc, select

            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.models import InterestRate, SystemConfig

            async def _query():
                async with get_session() as session:
                    stmt = (
                        select(InterestRate.rate_percent)
                        .where(InterestRate.bank.ilike("%FED%"))
                        .order_by(desc(InterestRate.effective_date))
                        .limit(1)
                    )
                    res = await session.execute(stmt)
                    val = res.scalar_one_or_none()
                    if val is not None:
                        return float(val)

                    stmt_cfg = (
                        select(SystemConfig.value)
                        .where(SystemConfig.key.in_(["fed_funds_rate", "fed_policy_rate", "policy_rate_fed"]))
                        .limit(1)
                    )
                    res_cfg = await session.execute(stmt_cfg)
                    val_cfg = res_cfg.scalar_one_or_none()
                    if val_cfg is not None:
                        return float(val_cfg)
                    return None

            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

            if loop and loop.is_running():
                import threading

                if threading.current_thread() is threading.main_thread():
                    val = None
                else:
                    future = asyncio.run_coroutine_threadsafe(_query(), loop)
                    val = future.result(timeout=5)
            else:
                val = asyncio.run(_query())

            if val is not None:
                rate = float(val)
                return rate / 100.0 if rate > 1.0 else rate
        except Exception as e:
            logger.debug(f"[FedWatch] Could not fetch policy rate from DB: {e}")

        # 2. Try settings
        try:
            from monika.core.config.settings import get_settings

            settings = get_settings()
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
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        # 3. Try Environment variable
        env_rate = os.getenv("DEFAULT_FED_FUNDS_RATE") or os.getenv("FED_FUNDS_RATE") or os.getenv("POLICY_RATE_FED")
        if env_rate:
            try:
                rate = float(env_rate)
                return rate / 100.0 if rate > 1.0 else rate
            except ValueError:
                logging.getLogger("monika.suppressed").debug("suppressed")

        # 4. Fail closed: never fabricate a hardcoded 5.25% rate when upstream is unavailable
        return None

    def fetch_probabilities(self) -> List[FedMeeting]:
        meetings = []
        if getattr(self, "is_closed", False) or not self.page:
            return meetings
        page_obj: Any = self.page
        try:
            logger.info("Navigating to CME FedWatch Tool...")
            page_obj.get(self.cme_url)

            iframe = self._locate_quikstrike_iframe(max_wait_seconds=30)
            if not iframe or getattr(self, "is_closed", False):
                if not iframe:
                    logger.warning(
                        "Could not find QuikStrike iframe after adaptive wait — skipping CME FedWatch scrape"
                    )
                return meetings

            for i in range(self.max_meetings):
                if getattr(self, "is_closed", False):
                    break
                tab_id = f"ctl00_MainContent_ucViewControl_IntegratedFedWatchTool_uccv_lvMeetings_ctrl{i}_lbMeeting"

                meeting_parsed = False
                tab_found = False
                max_tab_retries = 3

                for attempt in range(max_tab_retries):
                    if getattr(self, "is_closed", False):
                        break
                    try:
                        tab_ele = iframe.ele(f'xpath://a[@id="{tab_id}"]', timeout=3)
                        if not tab_ele:
                            break
                        tab_found = True

                        meeting_date = tab_ele.text
                        logger.info(f"Scraping meeting: {meeting_date}")

                        # Klik tab via JavaScript dispatch untuk mencegah race condition CDP & stale element
                        tab_ele.click(by_js=True)
                        self._wait_for_quikstrike_settled(iframe, timeout=3.0)

                        html = iframe.html
                        try:
                            soup = BeautifulSoup(html, "lxml")
                        except Exception:
                            soup = BeautifulSoup(html, "html.parser")

                        table = self._find_probability_table(soup)

                        if table:
                            rows = table.find_all("tr")

                            probs_raw = []
                            current_rate = None

                            # Cari tingkat suku bunga saat ini
                            for row in rows:
                                cols = row.find_all(["th", "td"])
                                texts = [c.get_text(strip=True) for c in cols]
                                if len(texts) >= 5 and "(Current)" in texts[0]:
                                    raw_target = texts[0].replace(" (Current)", "")
                                    if "-" in raw_target:
                                        parts = raw_target.split("-")
                                        try:
                                            current_rate = _normalize_rate_pct(float(parts[1]))
                                        except ValueError:
                                            logging.getLogger("monika.suppressed").debug("suppressed")
                                    break

                            if current_rate is None:
                                fallback_val = self._get_fallback_policy_rate()
                                if fallback_val is not None:
                                    current_rate = _normalize_rate_pct(fallback_val)
                                    logger.warning(
                                        f"[FedWatch] Target rate marker not found in table, using rate {current_rate:.2f}%"
                                    )
                                else:
                                    logger.warning(
                                        "[FedWatch] Target rate marker not found and fallback policy rate unavailable; failing closed with action='UNKNOWN'."
                                    )

                            for row in rows:
                                cols = row.find_all(["th", "td"])
                                texts = [c.get_text(strip=True) for c in cols]

                                if len(texts) >= 5 and "-" in texts[0]:
                                    target_range = texts[0].replace(" (Current)", "")
                                    prob_str = texts[1].replace(",", ".").replace("%", "")

                                    def _parse_pct(val_str):
                                        try:
                                            return float(val_str.replace(",", ".").replace("%", "").strip())
                                        except ValueError, TypeError, AttributeError:
                                            return None

                                    try:
                                        prob_val = float(prob_str)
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
                                    except ValueError:
                                        logging.getLogger("monika.suppressed").debug("suppressed")

                            # Hitung probabilitas tindakan Fed
                            final_probs = []
                            for p in probs_raw:
                                target_str = p["target"]
                                if "-" in target_str:
                                    try:
                                        upper_bound = _normalize_rate_pct(float(target_str.split("-")[1]))
                                    except ValueError:
                                        continue
                                else:
                                    continue

                                if current_rate is None:
                                    action = "UNKNOWN"
                                else:
                                    diff = upper_bound - current_rate

                                    action = "N/A"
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
                                        prior_1d=p.get("prior_1d"),
                                        prior_1w=p.get("prior_1w"),
                                        prior_1m=p.get("prior_1m"),
                                    )
                                )

                            if final_probs:
                                top = sorted(final_probs, key=lambda x: x.probability, reverse=True)[0]
                                most_likely = f"{top.action} ({top.probability}%)"
                                rate_ref: float | str = (
                                    round(current_rate / 100.0, 2) if current_rate is not None else "UNKNOWN"
                                )
                                meetings.append(
                                    FedMeeting(
                                        meeting_date=meeting_date,
                                        current_rate_ref=rate_ref,
                                        probabilities=final_probs,
                                        most_likely=most_likely,
                                    )
                                )
                            meeting_parsed = True
                            break
                        else:
                            logger.warning(
                                f"Could not find probability table for {meeting_date} (attempt {attempt + 1}/{max_tab_retries})"
                            )
                            time.sleep(0.5)

                    except (ElementLostError, ContextLostError) as ele_err:
                        logger.warning(
                            f"[FedWatch] Tab {i} hit transient DOM/AJAX update (attempt {attempt + 1}/{max_tab_retries}): {ele_err}"
                        )
                        time.sleep(0.5 * (attempt + 1))
                        try:
                            fresh_iframe = page_obj.get_frame(
                                'xpath://iframe[contains(@src, "quikstrike")]'
                            ) or self._locate_quikstrike_iframe(max_wait_seconds=5)
                            if fresh_iframe:
                                iframe = fresh_iframe
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                    except Exception as tab_err:
                        logger.warning(f"[FedWatch] Tab {i} error (attempt {attempt + 1}/{max_tab_retries}): {tab_err}")
                        time.sleep(0.5 * (attempt + 1))
                        try:
                            fresh_iframe = page_obj.get_frame(
                                'xpath://iframe[contains(@src, "quikstrike")]'
                            ) or self._locate_quikstrike_iframe(max_wait_seconds=5)
                            if fresh_iframe:
                                iframe = fresh_iframe
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")

                if not meeting_parsed and not tab_found:
                    logger.info(f"Meeting tab {i} not found, stopping pagination.")
                    break

        except Exception as e:
            logger.error(f"Error fetching CME FedWatch: {e}")

        return meetings
