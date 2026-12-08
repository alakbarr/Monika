# ==============================================================================
# File: scrapers/macro/central_bank_doc_scraper.py
# ==============================================================================

"""
Central Bank Full-Document Scraper (Async).
Scrapes and persists complete text and paragraph arrays for FOMC Statements,
Meeting Minutes, SEP Dot Plots, Beige Book, ECB Accounts, and BoE Minutes.
Persists records to `central_bank_documents` table.
"""

import asyncio
from datetime import datetime, timezone
import importlib
import io
import logging
import re
from typing import Any, Dict, List, Optional, Sequence
import urllib.parse

import aiohttp
import lxml.etree as lxml_etree
import lxml.html as lxml_html
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.core.primitives.decision_primitives import (
    Choice,
    Noul,
    normalize_decisions_questions,
    parse_noul_bool,
    safe_finite_float,
)
from monika.core.serialization import fast_json
from monika.domain.ports.runtime_ports import create_llm_client, resolve_native_decision_client
from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry
from monika.infrastructure.database.models import CentralBankDocument
from monika.infrastructure.database.safe_ops import safe_commit
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.CentralBankDocScraper")

# Curated monetary policy keywords for hawkish/dovish tone baseline scoring
HAWKISH_TERMS = {
    "elevated",
    "inflation persistent",
    "further firming",
    "tightening",
    "restrictive stance",
    "upside risks",
    "labor market tight",
    "higher for longer",
    "rate hike",
    "price pressures",
    "overheating",
    "vigilant",
}
DOVISH_TERMS = {
    "disinflation",
    "rate cuts",
    "easing",
    "downside risks",
    "labor market cooling",
    "growth slowing",
    "recessionary",
    "slack",
    "below target",
    "accommodative",
    "soft landing",
    "modest expansion",
}

FED_CALENDAR_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
ECB_PRESS_URL = "https://www.ecb.europa.eu/press/press_conference/html/index.en.html"


def _normalize_meeting_date(dt: Optional[datetime]) -> datetime:
    """Normalizes meeting date to midnight UTC to ensure deterministic deduplication."""
    if dt is None:
        dt = clock.now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _parse_cb_doc_html(html: str) -> Optional[lxml_html.HtmlElement]:
    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(html, parser=parser)
        if doc.tag.lower() not in ("html", "body"):
            wrapper = lxml_html.Element("body")
            wrapper.append(doc)
            return wrapper
        return doc
    except lxml_etree.ParserError, ValueError:
        return None


def _extract_fed_link(html: str, doc_type: str) -> Optional[tuple[str, str]]:
    doc = _parse_cb_doc_html(html)
    if doc is None:
        return None
    matching_links: List[tuple[str, str, str]] = []
    for a in doc.xpath(".//a[@href]"):
        href = a.get("href") or ""
        if doc_type in ("STATEMENT", "RATE_DECISION"):
            if "monetary" in href and "a.htm" in href:
                date_match = re.search(r"(\d{8})", href)
                d_val = date_match.group(1) if date_match else "00000000"
                link_text = "".join(a.itertext()).strip()
                matching_links.append((d_val, href, f"Federal Reserve FOMC Statement ({link_text or 'Latest'})"))
        else:
            if "fomcminutes" in href and href.endswith(".htm"):
                date_match = re.search(r"(\d{8})", href)
                d_val = date_match.group(1) if date_match else "00000000"
                matching_links.append((d_val, href, "Federal Reserve FOMC Meeting Minutes"))
    if not matching_links:
        return None
    matching_links.sort(key=lambda x: x[0], reverse=True)
    _, target_link, doc_title = matching_links[0]
    return target_link, doc_title


def _extract_fed_paragraphs(doc_html: str) -> List[str]:
    doc = _parse_cb_doc_html(doc_html)
    if doc is None:
        return []
    articles = doc.xpath(".//div[@id='article']") or doc.xpath(
        ".//div[contains(concat(' ', normalize-space(@class), ' '), ' col-xs-12 ')]"
    )
    container = articles[0] if articles else doc
    raw_paras = ["".join(p.itertext()).strip() for p in container.xpath(".//p")]
    return [p for p in raw_paras if len(p) > 40]


def _extract_ecb_link(html: str) -> Optional[str]:
    doc = _parse_cb_doc_html(html)
    if doc is None:
        return None
    for a in doc.xpath(".//a[@href]"):
        href = a.get("href") or ""
        txt = "".join(a.itertext()).strip().lower()
        if not href or href.startswith("javascript:") or href.startswith("mailto:"):
            continue
        if (
            ("monetary-policy-statement" in href or "is" in href)
            and "index" not in href
            and ("ecb.is" in href or href.endswith(".html"))
        ):
            return href
        elif "monetary policy statement" in txt and "index" not in href and href.endswith(".html"):
            return href
    return None


def _extract_ecb_paragraphs(doc_html: str) -> List[str]:
    doc = _parse_cb_doc_html(doc_html)
    if doc is None:
        return []
    sections = doc.xpath(".//main") or doc.xpath(
        ".//div[contains(concat(' ', normalize-space(@class), ' '), ' section ')]"
    )
    container = sections[0] if sections else doc
    raw_paras = ["".join(p.itertext()).strip() for p in container.xpath(".//p")]
    return [p for p in raw_paras if len(p) > 50]


_BOJ_NOISE_MARKERS = ("Location", "Guide Map", "Visiting the Bank", "Copyright", "Site Map")


def _extract_boj_link(html: str) -> Optional[str]:
    doc = _parse_cb_doc_html(html)
    if doc is None:
        return None
    for a in doc.xpath(".//a[@href]"):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        lower_href = href.lower()
        clean_href = lower_href.split("?", 1)[0].split("#", 1)[0]
        if clean_href.endswith(("index.htm", "index.html")):
            continue
        if not clean_href.endswith((".pdf", ".htm")):
            continue
        if clean_href.startswith(("http://", "https://", "/")) and "/en/mopo/" not in clean_href:
            continue
        txt = "".join(a.itertext()).strip().lower()
        if "statement on monetary policy" in txt or "state_" in lower_href:
            return href
    return None


def _filter_boj_lines(raw_text: str) -> List[str]:
    raw_lines = [line.strip() for line in raw_text.splitlines() if len(line.strip()) > 35]
    return [line for line in raw_lines if not any(k in line for k in _BOJ_NOISE_MARKERS)]


def _extract_boj_paragraphs(doc_html: str) -> List[str]:
    doc = _parse_cb_doc_html(doc_html)
    if doc is None:
        return []
    mains = doc.xpath(".//main")
    container = mains[0] if mains else doc
    return _filter_boj_lines("".join(container.itertext()))


def _load_pypdf() -> Any:
    """Lazy-load `pypdf` with 1-shot `importlib.invalidate_caches()` recovery after transient OS OOM."""
    try:
        return importlib.import_module("pypdf")
    except ModuleNotFoundError:
        importlib.invalidate_caches()
        return importlib.import_module("pypdf")


def _extract_boj_pdf_paragraphs(pdf_bytes: bytes) -> List[str]:
    """Extract clean policy statement paragraphs from BOJ PDF bytes; fail closed with [] on invalid data."""
    if not pdf_bytes:
        return []
    try:
        pypdf_mod = _load_pypdf()
        reader = pypdf_mod.PdfReader(io.BytesIO(pdf_bytes))
        raw_text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:
        return []
    return _filter_boj_lines(raw_text)


_CB_NEGATION_MARKERS: tuple[str, ...] = (
    "no longer ",
    "not ",
    "unlikely to ",
    "ruled out ",
    "stopped short of ",
    "without ",
    "declined to ",
    "decline to ",
    "avoid ",
    "paused ",
    "less ",
)


def _has_cb_negation_prefix(text_lower: str, match_start: int) -> bool:
    """Detect negation cue within a tight clause-bounded prefix before a matched policy phrase."""
    if match_start <= 0:
        return False
    window = text_lower[max(0, match_start - 32) : match_start]
    for sep in (".", ";", "!", ",", " while ", " although ", " whereas ", " but ", " though "):
        if sep in window:
            window = window.rsplit(sep, 1)[-1]
    return any(marker in window for marker in _CB_NEGATION_MARKERS)


class CentralBankDocScraper:
    """Ingestion engine for full-text central bank documents."""

    def __init__(self, session: AsyncSession, settings: Optional[Dict[str, Any]] = None):
        self.session = session
        self.settings: Dict[str, Any] = dict(settings or {})

    async def fetch_and_store_document(
        self,
        bank: str = "FED",
        doc_type: str = "MINUTES",
        meeting_date: Optional[datetime] = None,
        title: Optional[str] = None,
        raw_text: Optional[str] = None,
        source_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Ingests, parses, splits into paragraphs, scores tone, and stores the document.
        If raw_text is not provided, attempts live scraping.
        Fails closed without persisting synthetic benchmark text if live scraping returns empty.
        """
        bank_clean = bank.strip().upper()
        doc_clean = doc_type.strip().upper()
        dt_meeting = _normalize_meeting_date(meeting_date)

        # If raw_text is not passed, attempt live fetch
        if raw_text is None:
            live_doc = await self.fetch_live_document(bank_clean, doc_clean)
            if live_doc and live_doc.get("full_text"):
                return live_doc

            logger.warning(
                f"Live scraping returned no content for {bank_clean} {doc_clean}. "
                f"Failing closed without persisting synthetic benchmark text."
            )
            return {
                "error": f"Live scraping returned no content for {bank_clean} {doc_clean}",
                "status": "failed",
                "bank": bank_clean,
                "doc_type": doc_clean,
            }

        # Process provided raw text
        paragraphs = await asyncio.to_thread(self._extract_clean_paragraphs, raw_text)
        tone_score, key_phrases = await self._score_paragraphs_tone(paragraphs, bank=bank_clean, doc_type=doc_clean)

        doc_title = title or f"{bank_clean} Monetary Policy {doc_clean.title()} ({dt_meeting.strftime('%B %Y')})"
        doc_url = (
            source_url
            or f"https://www.federalreserve.gov/monetarypolicy/fomcminutes{dt_meeting.strftime('%Y%m%d')}.htm"
        )

        return await self._persist_document_record(
            bank=bank_clean,
            doc_type=doc_clean,
            meeting_date=dt_meeting,
            title=doc_title,
            source_url=doc_url,
            paragraphs=paragraphs,
            tone_score=tone_score,
            key_phrases=key_phrases,
        )

    # Backward-compatible alias for existing callers/tests
    ingest_central_bank_document = fetch_and_store_document

    async def fetch_live_document(
        self,
        bank: str = "FED",
        doc_type: str = "MINUTES",
    ) -> Optional[Dict[str, Any]]:
        """
        Attempts to scrape live central bank documents from official portals:
        - Federal Reserve: fomccalendars.htm -> statements / minutes HTML
        - ECB: press_conference/html -> monetary policy statements
        - BoJ: mpr_2026 / mpr_2025 -> statement HTML
        """
        bank_clean = bank.strip().upper()
        doc_clean = doc_type.strip().upper()

        try:
            if bank_clean == "FED":
                return await self._scrape_live_fed(None, doc_clean)
            elif bank_clean == "ECB":
                return await self._scrape_live_ecb(None, doc_clean)
            elif bank_clean in ("BOJ", "BOJ_JAPAN"):
                return await self._scrape_live_boj(None, doc_clean)
        except Exception as e:
            err_type = type(e).__name__
            err_msg = str(e).strip() or err_type
            logger.warning(f"Live scraping error for {bank_clean} {doc_clean}: {err_msg}")

        return None

    async def _scrape_live_fed(
        self, http_client: Optional[aiohttp.ClientSession], doc_type: str
    ) -> Optional[Dict[str, Any]]:
        """Scrapes Federal Reserve FOMC Statement or Minutes directly from federalreserve.gov."""
        session_pool = http_client or await HttpClientFactory.get_instance().get_public_session()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        }
        html = await fetch_with_retry(
            FED_CALENDAR_URL,
            headers=headers,
            response_type="text",
            timeout=15,
            max_retries=2,
            session=session_pool,
        )
        if not html or not isinstance(html, str):
            return None

        matched = await asyncio.to_thread(_extract_fed_link, html, doc_type)
        if not matched:
            return None

        target_link, doc_title = matched

        if target_link.startswith("/"):
            target_link = "https://www.federalreserve.gov" + target_link

        doc_html = await fetch_with_retry(
            target_link,
            headers=headers,
            response_type="text",
            timeout=15,
            max_retries=2,
            session=session_pool,
        )
        if not doc_html or not isinstance(doc_html, str):
            return None

        paragraphs = await asyncio.to_thread(_extract_fed_paragraphs, doc_html)

        if not paragraphs:
            return None

        tone_score, key_phrases = await self._score_paragraphs_tone(paragraphs, bank="FED", doc_type=doc_type)
        logger.info(f"Live scraped FED {doc_type}: {len(paragraphs)} paragraphs from {target_link}")

        doc_date = _normalize_meeting_date(None)
        date_match = re.search(r"(\d{8})", target_link)
        if date_match:
            try:
                doc_date = datetime.strptime(date_match.group(1), "%Y%m%d").replace(tzinfo=timezone.utc)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return await self._persist_document_record(
            bank="FED",
            doc_type=doc_type,
            meeting_date=doc_date,
            title=doc_title or f"Federal Reserve FOMC {doc_type.title()}",
            source_url=target_link,
            paragraphs=paragraphs,
            tone_score=tone_score,
            key_phrases=key_phrases,
        )

    async def _scrape_live_ecb(
        self, http_client: Optional[aiohttp.ClientSession], doc_type: str
    ) -> Optional[Dict[str, Any]]:
        """Scrapes ECB Monetary Policy Statement from ecb.europa.eu."""
        session_pool = http_client or await HttpClientFactory.get_instance().get_public_session()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        }
        html = await fetch_with_retry(
            ECB_PRESS_URL,
            headers=headers,
            response_type="text",
            timeout=15,
            max_retries=2,
            session=session_pool,
        )
        if not html or not isinstance(html, str):
            return None

        target_link = await asyncio.to_thread(_extract_ecb_link, html)

        if not target_link:
            return None

        if target_link.startswith("/"):
            target_link = "https://www.ecb.europa.eu" + target_link

        from monika.core.security.ssrf_guard import SSRFViolationError, async_validate_request_url

        try:
            target_link = await async_validate_request_url(target_link)
        except (ValueError, SSRFViolationError) as ssrf_err:
            logger.warning(f"Blocked unsafe ECB document URL {target_link!r}: {ssrf_err}")
            return None

        doc_html = await fetch_with_retry(
            target_link,
            headers=headers,
            response_type="text",
            timeout=15,
            max_retries=2,
            session=session_pool,
        )
        if not doc_html or not isinstance(doc_html, str):
            return None

        paragraphs = await asyncio.to_thread(_extract_ecb_paragraphs, doc_html)

        if not paragraphs:
            return None

        tone_score, key_phrases = await self._score_paragraphs_tone(paragraphs, bank="ECB", doc_type=doc_type)
        logger.info(f"Live scraped ECB {doc_type}: {len(paragraphs)} paragraphs from {target_link}")

        ecb_date = _normalize_meeting_date(None)
        date_match = re.search(r"(\d{4}-\d{2}-\d{2})", target_link) or re.search(r"(\d{8})", target_link)
        if date_match:
            try:
                ds = date_match.group(1).replace("-", "")
                ecb_date = datetime.strptime(ds, "%Y%m%d").replace(tzinfo=timezone.utc)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return await self._persist_document_record(
            bank="ECB",
            doc_type=doc_type,
            meeting_date=ecb_date,
            title=f"ECB Monetary Policy Statement (Governing Council)",
            source_url=target_link,
            paragraphs=paragraphs,
            tone_score=tone_score,
            key_phrases=key_phrases,
        )

    async def _scrape_live_boj(
        self, http_client: Optional[aiohttp.ClientSession], doc_type: str
    ) -> Optional[Dict[str, Any]]:
        """Scrapes Bank of Japan Monetary Policy Statement from boj.or.jp."""
        session_pool = http_client or await HttpClientFactory.get_instance().get_public_session()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        }
        for year in ["2026", "2025"]:
            boj_url = f"https://www.boj.or.jp/en/mopo/mpmdeci/mpr_{year}/index.htm"
            try:
                html = await fetch_with_retry(
                    boj_url,
                    headers=headers,
                    response_type="text",
                    timeout=15,
                    max_retries=2,
                    session=session_pool,
                )
                if not html or not isinstance(html, str):
                    continue

                target_link = await asyncio.to_thread(_extract_boj_link, html)

                if target_link:
                    if not target_link.lower().startswith(("http://", "https://")):
                        target_link = urllib.parse.urljoin(boj_url, target_link)

                    paragraphs: List[str] = []
                    clean_target = target_link.lower().split("?", 1)[0].split("#", 1)[0]
                    if clean_target.endswith(".pdf"):
                        status, _, pdf_bytes = await HttpClientFactory.get_instance().fetch_public_url(
                            target_link,
                            headers=headers,
                            max_bytes=5 * 1024 * 1024,
                            timeout_seconds=15.0,
                        )
                        if status == 200 and pdf_bytes:
                            paragraphs = await asyncio.to_thread(_extract_boj_pdf_paragraphs, pdf_bytes)
                    else:
                        doc_html = await fetch_with_retry(
                            target_link,
                            headers=headers,
                            response_type="text",
                            timeout=15,
                            max_retries=2,
                            session=session_pool,
                        )
                        if doc_html and isinstance(doc_html, str):
                            paragraphs = await asyncio.to_thread(_extract_boj_paragraphs, doc_html)

                    if paragraphs:
                        tone_score, key_phrases = await self._score_paragraphs_tone(
                            paragraphs, bank="BOJ", doc_type=doc_type
                        )
                        logger.info(f"Live scraped BOJ {doc_type}: {len(paragraphs)} paragraphs from {target_link}")

                        boj_date = _normalize_meeting_date(None)
                        date_match = re.search(r"(\d{8})", target_link) or re.search(r"(\d{6})", target_link)
                        if date_match:
                            try:
                                ds = date_match.group(1)
                                if len(ds) == 8:
                                    boj_date = datetime.strptime(ds, "%Y%m%d").replace(tzinfo=timezone.utc)
                                else:
                                    boj_date = datetime.strptime(ds, "%y%m%d").replace(tzinfo=timezone.utc)
                            except Exception:
                                logging.getLogger("monika.suppressed").debug("suppressed")

                        return await self._persist_document_record(
                            bank="BOJ",
                            doc_type=doc_type,
                            meeting_date=boj_date,
                            title="Bank of Japan Statement on Monetary Policy",
                            source_url=target_link,
                            paragraphs=paragraphs,
                            tone_score=tone_score,
                            key_phrases=key_phrases,
                        )
            except Exception as e:
                logger.debug(f"BoJ year {year} scrape failed: {e}")

        return None

    async def _persist_document_record(
        self,
        bank: str,
        doc_type: str,
        meeting_date: datetime,
        title: str,
        source_url: str,
        paragraphs: List[str],
        tone_score: float,
        key_phrases: List[str],
    ) -> Dict[str, Any]:
        """Upserts document to database with conflict handling."""
        norm_date = _normalize_meeting_date(meeting_date)
        record = {
            "bank": bank,
            "doc_type": doc_type,
            "meeting_date": norm_date,
            "title": title,
            "source_url": source_url,
            "full_text": "\n\n".join(paragraphs),
            "paragraphs_json": fast_json.dumps(paragraphs),
            "hawkish_dovish_score": tone_score,
            "key_phrases_json": fast_json.dumps(key_phrases),
            "fetched_at": clock.now(),
        }

        bind = getattr(self.session, "bind", None)
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "postgresql")

        if dialect_name == "postgresql":
            stmt = pg_insert(CentralBankDocument).values(record)
            stmt = stmt.on_conflict_do_update(
                index_elements=["bank", "doc_type", "meeting_date"],
                set_={
                    "title": stmt.excluded.title,
                    "source_url": stmt.excluded.source_url,
                    "full_text": stmt.excluded.full_text,
                    "paragraphs_json": stmt.excluded.paragraphs_json,
                    "hawkish_dovish_score": stmt.excluded.hawkish_dovish_score,
                    "key_phrases_json": stmt.excluded.key_phrases_json,
                    "fetched_at": clock.now(),
                },
            )
            await self.session.execute(stmt)
        elif dialect_name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            stmt = sqlite_insert(CentralBankDocument).values(record)
            stmt = stmt.on_conflict_do_update(
                index_elements=["bank", "doc_type", "meeting_date"],
                set_={
                    "title": stmt.excluded.title,
                    "source_url": stmt.excluded.source_url,
                    "full_text": stmt.excluded.full_text,
                    "paragraphs_json": stmt.excluded.paragraphs_json,
                    "hawkish_dovish_score": stmt.excluded.hawkish_dovish_score,
                    "key_phrases_json": stmt.excluded.key_phrases_json,
                    "fetched_at": clock.now(),
                },
            )
            await self.session.execute(stmt)
        else:
            existing = (
                await self.session.execute(
                    select(CentralBankDocument).where(
                        CentralBankDocument.bank == bank,
                        CentralBankDocument.doc_type == doc_type,
                        CentralBankDocument.meeting_date == norm_date,
                    )
                )
            ).scalar_one_or_none()
            if existing:
                for k, v in record.items():
                    setattr(existing, k, v)
            else:
                self.session.add(CentralBankDocument(**record))
        await safe_commit(self.session)

        logger.info(f"Persisted {bank} {doc_type} to database ({len(paragraphs)} paragraphs, score={tone_score:+.2f})")
        return record

    def _extract_clean_paragraphs(self, raw_html_or_text: str) -> List[str]:
        """Strips HTML boilerplate and cleans text into coherent paragraphs."""
        if "<p" in raw_html_or_text or "<div" in raw_html_or_text:
            doc = _parse_cb_doc_html(raw_html_or_text)
            if doc is not None:
                for tag in list(doc.xpath(".//script | .//style | .//nav | .//footer | .//header")):
                    tag.drop_tree()
                raw_paras = ["".join(p.itertext()).strip() for p in doc.xpath(".//p")]
            else:
                raw_paras = []
        else:
            raw_paras = raw_html_or_text.split("\n\n")

        clean_paras = []
        for p in raw_paras:
            p_clean = re.sub(r"\s+", " ", p).strip()
            if len(p_clean) > 40:  # Skip trivial headings or footer lines
                clean_paras.append(p_clean)
        return clean_paras

    def _analyze_tone_polarity(self, paragraphs: List[str]) -> tuple[float, List[str]]:
        """Calculates Hawkish (+1.0) vs Dovish (-1.0) tone score with negation-window handling."""
        full_lower = " ".join(paragraphs).lower()
        hawk_count = 0
        dove_count = 0
        matched_phrases: List[str] = []

        for term in HAWKISH_TERMS:
            pos = full_lower.find(term)
            while pos != -1:
                if _has_cb_negation_prefix(full_lower, pos):
                    dove_count += 1
                    matched_phrases.append(f"[Negated-Hawk->Dovish] {term}")
                else:
                    hawk_count += 1
                    matched_phrases.append(f"[Hawkish] {term}")
                pos = full_lower.find(term, pos + len(term))

        for term in DOVISH_TERMS:
            pos = full_lower.find(term)
            while pos != -1:
                if _has_cb_negation_prefix(full_lower, pos):
                    hawk_count += 1
                    matched_phrases.append(f"[Negated-Dove->Hawkish] {term}")
                else:
                    dove_count += 1
                    matched_phrases.append(f"[Dovish] {term}")
                pos = full_lower.find(term, pos + len(term))

        total = hawk_count + dove_count
        if total == 0:
            score = 0.0
        else:
            score = round((hawk_count - dove_count) / float(total), 3)

        return score, matched_phrases

    def _is_cb_decision_scorer_enabled(self) -> bool:
        scraping_cfg = self.settings.get("scraping")
        if isinstance(scraping_cfg, dict):
            return bool(scraping_cfg.get("cb_decision_scorer_enabled", True))
        return True

    def _resolve_cb_decision_client(
        self,
        *,
        primary_client: Any = None,
        secondary_client: Any = None,
    ) -> tuple[Any, Any]:
        pri = resolve_native_decision_client(
            settings=self.settings,
            primary_client=primary_client,
            gateway_role="decision_validator",
            task_role="decision_validator",
        )
        sec = secondary_client
        if sec is None and isinstance(self.settings.get("llm"), dict):
            try:
                cand_sec = create_llm_client(
                    "opencode/jev-1.13-free", self.settings, {"task_role": "decision_validator"}
                )
                if getattr(cand_sec, "supports_native_decisions", False) is True and callable(
                    getattr(cand_sec, "classify_json", None)
                ):
                    sec = cand_sec
            except Exception:
                sec = None
        return pri, sec

    async def score_central_bank_document_with_decision_model(
        self,
        paragraphs: Sequence[str],
        *,
        bank: str = "FED",
        doc_type: str = "STATEMENT",
        primary_client: Any = None,
        secondary_client: Any = None,
    ) -> tuple[float, List[str], Dict[str, Any]]:
        """Score CB statement polarity with negation awareness via Decision Model + deterministic fallback."""
        para_list = [str(p) for p in paragraphs if str(p).strip()]
        det_score, det_phrases = self._analyze_tone_polarity(para_list)
        if not para_list or not self._is_cb_decision_scorer_enabled():
            return det_score, det_phrases, {"source": "deterministic_negation_safe", "score": det_score}

        pri, sec = self._resolve_cb_decision_client(
            primary_client=primary_client,
            secondary_client=secondary_client,
        )
        questions = normalize_decisions_questions(
            {
                "policy_stance": Choice(
                    instructions=(
                        "Evaluate net forward monetary policy stance of this central bank document, accounting strictly "
                        "for negation cues (e.g. 'no longer further firming', 'unlikely to hike', 'ruled out cuts'):"
                    ),
                    criteria={
                        "hawkish": "Signals tightening, higher-for-longer rates, persistent inflation alarm, or rejection of cuts",
                        "neutral": "Balanced data-dependent hold with symmetrical risks",
                        "dovish": "Signals easing, rate cuts, disinflation confidence, or end of tightening cycle",
                    },
                ),
                "is_rate_hike_likely": Noul(
                    instructions="Does the document signal that future policy rate hikes remain likely or actively considered?"
                ),
                "is_rate_cut_signaled": Noul(
                    instructions="Does the document signal upcoming rate cuts, easing, or end of restrictive tightening?"
                ),
                "has_policy_reversal_or_negation": Noul(
                    instructions="Does the text explicitly negate or walk back prior hawkish/dovish guidance?"
                ),
            },
            allow_indeterminate=True,
        )
        state = {
            "bank": bank,
            "doc_type": doc_type,
            "full_text": "\n\n".join(para_list)[:60000],
        }

        for src_name, client in (("gemini_decision_1", pri), ("opencode_jev_1_13_free", sec)):
            if client is None or not callable(getattr(client, "classify_json", None)):
                continue
            try:
                res = await client.classify_json(
                    prompt="",
                    state=state,
                    decision_questions=questions,
                    task_role="decision_validator",
                )
                if not isinstance(res, dict) or not res:
                    continue
                stance = str(res.get("policy_stance") or "").strip().lower()
                if stance == "indeterminate":
                    continue
                probs = (res.get("_probabilities") or {}).get("policy_stance")
                if isinstance(probs, dict):
                    p_hawk = safe_finite_float(probs.get("hawkish")) or 0.0
                    p_dove = safe_finite_float(probs.get("dovish")) or 0.0
                    score = round(max(-1.0, min(1.0, p_hawk - p_dove)), 3)
                else:
                    score = 0.75 if stance == "hawkish" else (-0.75 if stance == "dovish" else 0.0)
                phrases = list(det_phrases)
                phrases.append(f"[Decision:{src_name}] stance={stance}")
                if parse_noul_bool(res.get("has_policy_reversal_or_negation"), default=False):
                    phrases.append("[Decision] policy_negation_detected")
                return (
                    score,
                    phrases,
                    {
                        "source": src_name,
                        "policy_stance": stance,
                        "score": score,
                    },
                )
            except Exception as cb_err:
                logger.debug(f"[CentralBankDocScraper] Decision scorer '{src_name}' bypassed: {cb_err}")

        return det_score, det_phrases, {"source": "deterministic_negation_safe", "score": det_score}

    async def _score_paragraphs_tone(
        self,
        paragraphs: List[str],
        *,
        bank: str,
        doc_type: str,
    ) -> tuple[float, List[str]]:
        score, phrases, _ = await self.score_central_bank_document_with_decision_model(
            paragraphs,
            bank=bank,
            doc_type=doc_type,
        )
        return score, phrases

    @classmethod
    async def purge_synthetic_benchmark_documents(cls, session: AsyncSession) -> int:
        """
        Safely purges duplicate fake benchmark records that were historically generated
        by fallback to static 2024 benchmark text.
        """
        from sqlalchemy import or_

        stmt = select(CentralBankDocument).where(
            or_(
                CentralBankDocument.full_text.like("%5-1/4 to 5-1/2 percent%"),
                CentralBankDocument.full_text.like("%5.25 to 5.50 percent%"),
            )
        )
        fake_docs = (await session.execute(stmt)).scalars().all()
        count = len(fake_docs)
        if count > 0:
            for doc in fake_docs:
                await session.delete(doc)
            await safe_commit(session, label="CentralBankDocScraper.purge_synthetic")
            logger.info(f"Purged {count} synthetic benchmark documents from database.")
        return count
