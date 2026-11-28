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

MAX_BODY_BYTES = 2 * 1024 * 1024  # 2MB maximum response payload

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
        browser_fallback: bool = True,
        browser_timeout_seconds: float = 20.0,
        allow_wayback_fallback: bool = False,
    ):
        self.max_chars = max_chars
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self.max_body_bytes = max_body_bytes
        self.browser_fallback = browser_fallback
        self.browser_timeout_seconds = browser_timeout_seconds
        self.allow_wayback_fallback = allow_wayback_fallback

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

    def _extract_pdf_content(self, url: str, raw_bytes: bytes) -> Optional[Dict[str, Any]]:
        """Extracts clean text from binary PDF payload using pypdf."""
        try:
            import io

            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(raw_bytes))
            pages_text = []
            for idx, page in enumerate(reader.pages[:30]):
                text = page.extract_text() or ""
                if text.strip():
                    pages_text.append(f"--- Halaman {idx + 1} ---\n{text.strip()}")
            full_text = "\n\n".join(pages_text)
            return {
                "success": True,
                "url": url,
                "title": f"PDF Document ({len(reader.pages)} pages)",
                "content": full_text[: self.max_chars],
                "engine": "pypdf",
                "pages_count": len(reader.pages),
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
                    if res.get("content") and len(res.get("content", "")) > 100:
                        res["engine"] = "archive_fallback"
                        res["title"] = f"[Archived] {res.get('title', '')}"
                        return res
        except Exception as e:
            logger.debug(f"Wayback fallback error for {url}: {e}")
        return None

    async def read_url(self, url: str) -> Dict[str, Any]:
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
                        http_err_res = {
                            "success": False,
                            "url": clean_url,
                            "status": response.status,
                            "error": f"HTTP {response.status}: {response.reason}",
                            "content": "",
                            "title": "",
                            "engine": "http",
                        }
                        if self.browser_fallback and is_challenge_or_empty(response.status, "", ""):
                            browser_res = await self._read_url_with_browser(current_url)
                            if browser_res and browser_res.get("success") and browser_res.get("content"):
                                return browser_res
                        return http_err_res

                    chunks = []
                    total_bytes = 0
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        total_bytes += len(chunk)
                        if total_bytes > self.max_body_bytes:
                            logger.warning(
                                f"WebReader response body exceeded {self.max_body_bytes} bytes limit for {current_url}"
                            )
                            return {
                                "success": False,
                                "url": clean_url,
                                "error": f"Response size exceeded {self.max_body_bytes} bytes limit",
                                "content": "",
                                "title": "",
                                "engine": "http",
                            }
                        chunks.append(chunk)

                    raw_bytes = b"".join(chunks)
                    content_type = str(response.headers.get("Content-Type", "")).lower()

                    # 1. PDF Document Extraction via pypdf (CPU-bound -> threaded)
                    if (
                        "application/pdf" in content_type
                        or clean_url.lower().endswith(".pdf")
                        or raw_bytes.startswith(b"%PDF")
                    ):
                        pdf_res = await asyncio.to_thread(self._extract_pdf_content, clean_url, raw_bytes)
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
                    if self.browser_fallback and is_challenge_or_empty(
                        response.status, content_res.get("content", ""), html
                    ):
                        logger.info(
                            f"WebReader detected challenge or empty SPA in HTTP response for {clean_url}, trying browser fallback"
                        )
                        browser_res = await self._read_url_with_browser(current_url)
                        if browser_res and browser_res.get("success") and browser_res.get("content"):
                            return browser_res
                        # Try Wayback archive fallback if explicitly enabled and browser also failed
                        if self.allow_wayback_fallback:
                            archive_res = await self._read_archive_fallback(clean_url)
                            if archive_res and archive_res.get("success"):
                                return archive_res
                    return content_res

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
