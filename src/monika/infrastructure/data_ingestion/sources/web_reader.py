# ==============================================================================
# File: data_sources/web_reader.py
# ==============================================================================

"""
Web Reader Data Source.

Fetches and extracts clean, readable text content from full web pages,
stripping navigation, scripts, stylesheets, ads, and boilerplate elements.
Useful for deep research, earnings calls, economic reports, and news verification.
"""

import asyncio
from collections.abc import Mapping
import logging
import re
from typing import Any, Dict, Optional
from urllib.parse import urljoin
import uuid

import aiohttp
import lxml.etree as lxml_etree
import lxml.html as lxml_html

from monika.core.security.ssrf_guard import (
    SSRFViolationError,
    async_validate_request_url,
    is_ip_private_or_reserved,
)
from monika.infrastructure.browser.playwright_controller import (
    PlaywrightUnavailableError,
    get_playwright_browser_controller,
)
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.WebReader")

MAX_BODY_BYTES = 2 * 1024 * 1024  # 2MB maximum HTML/text response payload
MAX_PDF_BODY_BYTES = 15 * 1024 * 1024  # 15MB maximum PDF research document payload
_DEFAULT_PDF_PAGE_WINDOW = 30

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

DISALLOWED_TAGS = [
    "script",
    "style",
    "nav",
    "header",
    "footer",
    "aside",
    "form",
    "noscript",
    "svg",
    "button",
    "iframe",
    "menu",
    "template",
]

CHALLENGE_PHRASES = [
    "just a moment",
    "attention required",
    "security check",
    "cf-turnstile",
    "challenges.cloudflare.com",
    "enable javascript and cookies to continue",
    "checking your browser",
    "verify you are human",
    "pemeriksaan keamanan",
    "tunggu sebentar",
]


def is_challenge_or_empty(status: int, content: str = "", html: str = "") -> bool:
    """Detects if response indicates a bot challenge, WAF block, or unrendered SPA."""
    if status in (403, 429, 503):
        return True
    content_lower = (content or "").lower()
    html_lower = (html or "").lower()
    if any(phrase in content_lower or phrase in html_lower for phrase in CHALLENGE_PHRASES):
        return True
    # Suspiciously empty text on rich JS/SPA document
    if len(content_lower.strip()) < 80 and (
        "<script" in html_lower or 'id="root"' in html_lower or 'id="app"' in html_lower or "cf-" in html_lower
    ):
        return True
    return False


def is_prohibited_ip(ip_str: str) -> bool:
    """Check if IP address is loopback, private, link-local, multicast, or reserved."""
    return is_ip_private_or_reserved(ip_str)


async def validate_url_ip(url: str) -> Optional[str]:
    """
    Resolves hostname of URL and verifies it does not map to private,
    loopback, or cloud-metadata IPs. Returns None if safe, or error message string if prohibited.
    """
    try:
        await async_validate_request_url(url)
        return None
    except SSRFViolationError as ssrf_err:
        return f"SSRF blocked: {ssrf_err}"
    except Exception as e:
        return f"DNS resolution failed: {e}"


class WebReader:
    """Service to fetch full webpage content and extract clean text with headless browser fallback."""

    def __init__(
        self,
        max_chars: int = 16000,
        timeout_seconds: float = 12.0,
        max_body_bytes: int = MAX_BODY_BYTES,
        max_pdf_body_bytes: Optional[int] = None,
        browser_fallback: bool = True,
        browser_timeout_seconds: float = 20.0,
        allow_wayback_fallback: bool = False,
        settings: Optional[Mapping[str, Any]] = None,
        decision_client: Any = None,
    ):
        self.max_chars = max_chars
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self.max_body_bytes = max_body_bytes
        self.max_pdf_body_bytes = max_pdf_body_bytes if max_pdf_body_bytes is not None else MAX_PDF_BODY_BYTES
        self.browser_fallback = browser_fallback
        self.browser_timeout_seconds = browser_timeout_seconds
        self.allow_wayback_fallback = allow_wayback_fallback
        self.settings = settings
        self.decision_client = decision_client

    async def _apply_semantic_tier2(self, result: Dict[str, Any], source: str) -> Dict[str, Any]:
        """Run optional Tier-2 semantic injection verification on successful async web fetch."""
        raw_content = str(result.get("content") or "")
        if not result.get("success") or not raw_content.strip():
            return result
        if self.decision_client is None and not (isinstance(self.settings, Mapping) and self.settings.get("llm")):
            return result
        from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
        from monika.domain.ports.runtime_ports import resolve_native_decision_client

        if not PromptInjectionScanner.semantic_tier2_enabled(self.settings):
            return result
        dec_client = resolve_native_decision_client(
            settings=self.settings,
            primary_client=self.decision_client,
            gateway_role="decision_news_realtime",
            task_role="decision_news_realtime",
        )
        if dec_client is None:
            return result
        scan_res = await PromptInjectionScanner.ascan_semantic(
            raw_content, client=dec_client, settings=self.settings, source=source
        )
        if scan_res.is_safe:
            return result
        names = ", ".join(scan_res.detected_patterns)
        blocked_msg = (
            f"[BLOCKED: Data from '{source}' contained potential injection/manipulation "
            f"patterns ({names}). Content not loaded to protect execution safety.]"
        )
        updated = dict(result)
        updated["content"] = blocked_msg
        updated["length"] = len(blocked_msg)
        updated["semantic_blocked"] = True
        return updated

    @staticmethod
    def _has_challenge_phrase(content: str = "", html: str = "") -> bool:
        content_lower = (content or "").lower()
        html_lower = (html or "").lower()
        return any(phrase in content_lower or phrase in html_lower for phrase in CHALLENGE_PHRASES)

    async def _read_url_with_browser(self, url: str) -> Optional[Dict[str, Any]]:
        """Asynchronously renders page via hardened PlaywrightBrowserController and SSRF proxy."""
        ssrf_err = await validate_url_ip(url)
        if ssrf_err:
            logger.warning(f"WebReader browser SSRF blocked for {url}: {ssrf_err}")
            return None

        controller = get_playwright_browser_controller()
        session_id = f"webreader_{uuid.uuid4().hex[:12]}"
        try:
            async with asyncio.timeout(self.browser_timeout_seconds):
                page = await controller.get_or_open_page(session_id, url=url)
                if page is None:
                    return None
                if hasattr(page, "content"):
                    html = await page.content()
                else:
                    snap = await controller.get_snapshot(session_id)
                    html = (
                        f"<html><title>{snap.title}</title><body><p>{snap.text_excerpt}</p></body></html>"
                        if snap
                        else ""
                    )
                if not html:
                    return None
                result = self._extract_content(url, html)
                if is_challenge_or_empty(200, str(result.get("content", "")), html):
                    return {
                        "success": False,
                        "url": url,
                        "title": result.get("title", ""),
                        "content": "",
                        "error": "Blocked by anti-bot challenge or paywall after browser rendering",
                        "blocked_by_antibot": True,
                        "blocked_reason": "antibot_or_paywall",
                        "engine": "browser",
                    }
                result["engine"] = "browser"
                return result
        except asyncio.CancelledError:
            raise
        except TimeoutError, asyncio.TimeoutError:
            logger.warning(f"WebReader Playwright fallback timed out for {url}")
            return None
        except PlaywrightUnavailableError as pw_err:
            logger.debug(f"WebReader Playwright unavailable for {url}: {pw_err}")
            return None
        except Exception as exc:
            logger.warning(f"WebReader Playwright fallback error for {url}: {exc}")
            return None
        finally:
            try:
                await controller.close_session(session_id)
            except Exception as close_err:
                logger.debug(f"WebReader Playwright close_session note: {close_err}")

    def _extract_pdf_content(
        self,
        url: str,
        raw_bytes: bytes,
        *,
        page_start: Optional[int] = None,
        page_end: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Extracts paginated text from binary PDF payload using pypdf with injection scanning."""
        try:
            import importlib
            import io

            PdfReader = importlib.import_module("pypdf").PdfReader

            from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

            reader = PdfReader(io.BytesIO(raw_bytes))
            total_pages = len(reader.pages)
            if total_pages == 0:
                return {
                    "success": True,
                    "url": url,
                    "title": "PDF Document (0 pages)",
                    "content": "[WARNING: PDF contains 0 readable pages.]",
                    "engine": "pypdf",
                    "pages_count": 0,
                    "page_start": 1,
                    "page_end": 0,
                    "has_more_pages": False,
                    "next_page_start": None,
                    "scanned_or_empty": True,
                }

            eff_start = max(1, int(page_start)) if page_start is not None else 1
            if page_end is not None:
                eff_end = max(eff_start, min(total_pages, int(page_end)))
            else:
                eff_end = min(total_pages, eff_start + _DEFAULT_PDF_PAGE_WINDOW - 1)

            if eff_start > total_pages:
                return {
                    "success": True,
                    "url": url,
                    "title": f"PDF Document ({total_pages} pages)",
                    "content": f"[WARNING: Requested page_start={eff_start} exceeds total_pages={total_pages}.]",
                    "engine": "pypdf",
                    "pages_count": total_pages,
                    "page_start": eff_start,
                    "page_end": total_pages,
                    "has_more_pages": False,
                    "next_page_start": None,
                    "scanned_or_empty": False,
                }

            pages_text = []
            for idx in range(eff_start - 1, eff_end):
                text = reader.pages[idx].extract_text() or ""
                if text.strip():
                    pages_text.append(f"--- Halaman {idx + 1} ---\n{text.strip()}")

            full_text = "\n\n".join(pages_text)
            scanned_or_empty = not bool(full_text.strip())
            if scanned_or_empty:
                sanitized_text = (
                    f"[WARNING: Pages {eff_start}-{eff_end} of PDF yielded no extractable text; "
                    "document may be scanned/image-based.]"
                )
                truncated = False
            else:
                sanitized_text = PromptInjectionScanner.sanitize_or_block(full_text, source=url)
                truncated = len(sanitized_text) > self.max_chars
                if truncated:
                    sanitized_text = sanitized_text[: self.max_chars] + "\n\n... [PDF Page Slice Truncated]"

            has_more = eff_end < total_pages
            return {
                "success": True,
                "url": url,
                "title": f"PDF Document ({total_pages} pages, pp. {eff_start}-{eff_end})",
                "content": sanitized_text,
                "engine": "pypdf",
                "pages_count": total_pages,
                "page_start": eff_start,
                "page_end": eff_end,
                "has_more_pages": has_more,
                "next_page_start": eff_end + 1 if has_more else None,
                "truncated": truncated,
                "scanned_or_empty": scanned_or_empty,
            }
        except Exception as e:
            logger.warning(f"WebReader PDF extraction failed for {url}: {e}")
            return None

    async def _read_archive_fallback(self, url: str) -> Optional[Dict[str, Any]]:
        """Attempts to fetch archived mirror from Wayback Machine with bounded size & SSRF guard."""
        if not self.allow_wayback_fallback:
            return None
        try:
            wayback_url = f"https://web.archive.org/web/2/{url}"
            ssrf_err = await validate_url_ip(wayback_url)
            if ssrf_err:
                logger.warning(f"WebReader archive SSRF blocked for {wayback_url}: {ssrf_err}")
                return None
            logger.info(f"WebReader attempting archive fallback via Wayback Machine: {wayback_url}")
            session = await HttpClientFactory.get_instance().get_public_session()
            async with session.get(
                wayback_url,
                headers=DEFAULT_HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status == 200:
                    chunks = []
                    total_bytes = 0
                    async for chunk in resp.content.iter_chunked(64 * 1024):
                        total_bytes += len(chunk)
                        if total_bytes > self.max_body_bytes:
                            logger.warning(
                                f"Wayback fallback exceeded {self.max_body_bytes} bytes cap for {wayback_url}"
                            )
                            return None
                        chunks.append(chunk)
                    html = b"".join(chunks).decode(resp.get_encoding() or "utf-8", errors="replace")
                    res = await asyncio.to_thread(self._extract_content, url, html)
                    if (
                        res.get("content")
                        and len(res.get("content", "")) > 100
                        and not self._has_challenge_phrase(res.get("content", ""), html)
                    ):
                        res["engine"] = "archive_fallback"
                        res["title"] = f"[Archived] {res.get('title', '')}"
                        return res
        except Exception as e:
            logger.debug(f"Wayback fallback error for {url}: {e}")
        return None

    async def read_url(
        self,
        url: str,
        *,
        page_start: Optional[int] = None,
        page_end: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Fetches the given URL and parses readable article/document text.
        Returns dictionary with url, title, content, and metadata.
        """
        clean_url = (url or "").strip()
        if not clean_url or not clean_url.startswith(("http://", "https://")):
            return {
                "success": False,
                "url": clean_url,
                "error": f"Invalid URL: '{clean_url}'",
                "content": "",
                "title": "",
                "engine": "http",
            }

        try:
            current_url = clean_url
            max_redirects = 3

            for _ in range(max_redirects + 1):
                ssrf_error = await validate_url_ip(current_url)
                if ssrf_error:
                    logger.warning(f"WebReader SSRF check failed for {current_url}: {ssrf_error}")
                    return {
                        "success": False,
                        "url": clean_url,
                        "error": ssrf_error,
                        "content": "",
                        "title": "",
                        "engine": "http",
                    }

                session = await HttpClientFactory.get_instance().get_public_session()
                async with session.get(
                    current_url,
                    headers=DEFAULT_HEADERS,
                    timeout=self.timeout,
                    allow_redirects=False,
                ) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            break
                        current_url = urljoin(current_url, location)
                        continue

                    if response.status != 200:
                        is_antibot = is_challenge_or_empty(response.status, "", "")
                        http_err_res: Dict[str, Any] = {
                            "success": False,
                            "url": clean_url,
                            "status": response.status,
                            "error": f"HTTP {response.status}: {response.reason}",
                            "content": "",
                            "title": "",
                            "engine": "http",
                        }
                        if is_antibot:
                            http_err_res["blocked_by_antibot"] = True
                            http_err_res["blocked_reason"] = "antibot_or_paywall"
                        if self.browser_fallback and is_antibot:
                            browser_res = await self._read_url_with_browser(current_url)
                            if browser_res and browser_res.get("success") and browser_res.get("content"):
                                return browser_res
                        return http_err_res

                    content_type = str(response.headers.get("Content-Type", "")).lower()
                    is_pdf_hint = (
                        "application/pdf" in content_type
                        or clean_url.lower().endswith(".pdf")
                        or current_url.lower().endswith(".pdf")
                    )
                    chunks: list[bytes] = []
                    total_bytes = 0
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        total_bytes += len(chunk)
                        if not chunks and not is_pdf_hint and chunk.startswith(b"%PDF"):
                            is_pdf_hint = True
                        active_limit = self.max_pdf_body_bytes if is_pdf_hint else self.max_body_bytes
                        if total_bytes > active_limit:
                            logger.warning(
                                f"WebReader response body exceeded {active_limit} bytes limit for {current_url}"
                            )
                            return {
                                "success": False,
                                "url": clean_url,
                                "error": f"Response size exceeded {active_limit} bytes limit",
                                "content": "",
                                "title": "",
                                "engine": "http",
                            }
                        chunks.append(chunk)

                    raw_bytes = b"".join(chunks)

                    # 1. PDF Document Extraction via pypdf (CPU-bound -> threaded)
                    if is_pdf_hint or raw_bytes.startswith(b"%PDF"):
                        pdf_res = await asyncio.to_thread(
                            self._extract_pdf_content,
                            clean_url,
                            raw_bytes,
                            page_start=page_start,
                            page_end=page_end,
                        )
                        if pdf_res:
                            return pdf_res

                    # 2. Pre-HTML binary/non-HTML MIME sniff guard
                    if content_type:
                        mime_main = content_type.split(";", 1)[0].strip()
                        if mime_main.startswith(("image/", "audio/", "video/", "font/")) or mime_main in (
                            "application/octet-stream",
                            "application/zip",
                            "application/x-gzip",
                            "application/x-tar",
                            "application/x-msdownload",
                            "application/x-bzip2",
                            "application/x-7z-compressed",
                        ):
                            return {
                                "success": False,
                                "url": clean_url,
                                "error": f"Unsupported binary content-type: {mime_main}",
                                "content": "",
                                "title": "",
                                "engine": "http",
                            }

                    encoding = response.get_encoding() or "utf-8"
                    try:
                        html = raw_bytes.decode(encoding, errors="replace")
                    except Exception:
                        html = raw_bytes.decode("utf-8", errors="replace")

                    content_res = await asyncio.to_thread(self._extract_content, clean_url, html)
                    has_explicit_challenge = self._has_challenge_phrase(content_res.get("content", ""), html)
                    if is_challenge_or_empty(response.status, content_res.get("content", ""), html):
                        browser_res: Optional[Dict[str, Any]] = None
                        if self.browser_fallback:
                            logger.info(
                                f"WebReader detected challenge or empty SPA in HTTP response for {clean_url}, trying browser fallback"
                            )
                            browser_res = await self._read_url_with_browser(current_url)
                            if browser_res and browser_res.get("success") and browser_res.get("content"):
                                return await self._apply_semantic_tier2(browser_res, current_url)
                        if self.allow_wayback_fallback and (self.browser_fallback or has_explicit_challenge):
                            archive_res = await self._read_archive_fallback(clean_url)
                            if archive_res and archive_res.get("success"):
                                return await self._apply_semantic_tier2(archive_res, clean_url)
                        if browser_res and browser_res.get("blocked_by_antibot"):
                            return browser_res
                        if has_explicit_challenge:
                            return {
                                "success": False,
                                "url": clean_url,
                                "title": content_res.get("title", ""),
                                "content": "",
                                "error": "Blocked by anti-bot challenge or paywall",
                                "blocked_by_antibot": True,
                                "blocked_reason": "antibot_or_paywall",
                                "engine": "http",
                            }
                    return await self._apply_semantic_tier2(content_res, clean_url)

            return {
                "success": False,
                "url": clean_url,
                "error": "Too many redirects",
                "content": "",
                "title": "",
                "engine": "http",
            }

        except asyncio.TimeoutError:
            logger.warning(f"WebReader timeout for URL: {clean_url}")
            if self.browser_fallback:
                browser_res = await self._read_url_with_browser(clean_url)
                if browser_res and browser_res.get("success") and browser_res.get("content"):
                    return browser_res
            return {
                "success": False,
                "url": clean_url,
                "error": "Request timed out",
                "content": "",
                "title": "",
                "engine": "http",
            }
        except Exception as e:
            logger.warning(f"WebReader error fetching {clean_url}: {e}")
            return {
                "success": False,
                "url": clean_url,
                "error": str(e),
                "content": "",
                "title": "",
                "engine": "http",
            }

    def _extract_content(self, url: str, html: str, max_dom_depth: int = 512) -> Dict[str, Any]:
        """Extracts title, meta description, and clean paragraphs from raw HTML."""
        # Guard against pathological deeply-nested DOM bombs before lxml traversal
        void_tags = {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }
        depth = 0
        for match in re.finditer(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*?(/?)>", html):
            is_close, tag_name, self_close = match.group(1), match.group(2).lower(), match.group(3)
            if is_close:
                depth = max(0, depth - 1)
            elif not self_close and tag_name not in void_tags:
                depth += 1
                if depth > max_dom_depth:
                    return {
                        "success": False,
                        "url": url,
                        "title": "",
                        "content": "",
                        "error": f"HTML DOM nesting depth exceeded {max_dom_depth}",
                        "engine": "http",
                    }

        try:
            parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
            doc = lxml_html.fromstring(html, parser=parser)
            if doc.tag.lower() != "html":
                root = lxml_html.Element("html")
                body = lxml_html.Element("body")
                body.append(doc)
                root.append(body)
                doc = root
        except lxml_etree.ParserError, ValueError:
            doc = lxml_html.Element("html")

        # Clamp extreme colspan values to mitigate table-expansion memory bombs
        for cell in doc.xpath(".//td[@colspan] | .//th[@colspan]"):
            try:
                if int(str(cell.get("colspan"))) > 64:
                    cell.set("colspan", "64")
            except ValueError, TypeError:
                cell.set("colspan", "1")

        # Extract title
        title = ""
        title_els = doc.xpath(".//title")
        title_text = "".join(title_els[0].itertext()).strip() if title_els else ""
        if title_text:
            title = title_text
        else:
            h1_els = doc.xpath(".//h1")
            if h1_els:
                title = "".join(h1_els[0].itertext()).strip()

        # Remove boilerplate tags
        disallowed_xpath = " | ".join(f".//{t}" for t in DISALLOWED_TAGS)
        for tag in list(doc.xpath(disallowed_xpath)):
            tag.drop_tree()

        # Strip CSS-hidden prompt-injection elements (display:none, visibility:hidden, opacity:0, font-size:0)
        hidden_style_re = re.compile(
            r"(display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)|font-size\s*:\s*0(?:px|pt|em|rem)?\s*(?:;|$))",
            re.IGNORECASE,
        )
        for styled_el in list(doc.xpath(".//*[@style]")):
            if hidden_style_re.search(styled_el.get("style", "")):
                styled_el.drop_tree()

        # Prefer main article container if available (avoid bool(element) FutureWarning)
        id_re = re.compile(r"content|main|article|body", re.I)
        cls_re = re.compile(r"content|main|article|post", re.I)
        article = next(
            (
                cand
                for cand in (
                    next(iter(doc.xpath(".//article")), None),
                    next(iter(doc.xpath(".//main")), None),
                    next((el for el in doc.xpath(".//*[@id]") if id_re.search(el.get("id", ""))), None),
                    next((el for el in doc.xpath(".//*[@class]") if cls_re.search(el.get("class", ""))), None),
                    next(iter(doc.xpath(".//body")), None),
                )
                if cand is not None
            ),
            doc,
        )

        # Extract text blocks
        lines = []
        for elem in article.xpath(".//p | .//h1 | .//h2 | .//h3 | .//h4 | .//li | .//blockquote"):
            text = "".join(elem.itertext()).strip()
            if text and len(text) > 20:
                lines.append(text)

        extracted_text = "\n\n".join(lines)
        if not extracted_text:
            extracted_text = " ".join(" ".join(chunk.split()) for chunk in article.itertext() if chunk.strip())
            extracted_text = re.sub(r"\s+", " ", extracted_text)

        # Truncate to max_chars
        is_truncated = len(extracted_text) > self.max_chars
        if is_truncated:
            extracted_text = extracted_text[: self.max_chars] + "\n\n... [Content Truncated]"

        from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

        extracted_text = PromptInjectionScanner.sanitize_or_block(extracted_text, source=url)
        wrapped_text = f'<untrusted_web_content url="{url}">\n{extracted_text}\n</untrusted_web_content>'

        return {
            "success": True,
            "url": url,
            "title": title,
            "content": wrapped_text,
            "length": len(wrapped_text),
            "truncated": is_truncated,
            "engine": "http",
        }
