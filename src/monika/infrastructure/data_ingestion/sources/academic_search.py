# ==============================================================================
# File: data_sources/academic_search.py
# ==============================================================================

"""
Academic Paper Search Client.

Searches quantitative finance, statistical modeling, algorithmic trading,
and economic research publications on arXiv.org via public Atom/XML API.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List
import urllib.parse

import aiohttp
import lxml.etree as lxml_etree

from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import async_validate_request_url
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.AcademicSearch")

ARXIV_API_URL = "https://export.arxiv.org/api/query"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
_MAX_ARXIV_BYTES = 4 * 1024 * 1024
_XML_PARSER = lxml_etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


class AcademicSearchClient:
    """Client for querying academic research papers via arXiv public API."""

    def __init__(self, timeout_seconds: float = 15.0):
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def search_papers(self, query: str, max_results: int = 5) -> Dict[str, Any]:
        """
        Searches arXiv for academic literature matching the query.
        Returns list of structured paper metadata (title, summary, authors, links).
        """
        clean_query = (query or "").strip()
        if not clean_query:
            return {"success": False, "query": "", "error": "Query cannot be empty", "papers": []}

        params = {
            "search_query": f"all:{clean_query}",
            "start": "0",
            "max_results": str(max(1, min(20, max_results))),
            "sortBy": "relevance",
            "sortOrder": "descending",
        }
        encoded_query = urllib.parse.urlencode(params)
        url = f"{ARXIV_API_URL}?{encoded_query}"

        try:
            safe_url = await async_validate_request_url(url)
            session = await HttpClientFactory.get_instance().get_public_session()
            async with session.get(safe_url, timeout=self.timeout) as response:
                if response.status != 200:
                    return {
                        "success": False,
                        "query": clean_query,
                        "status": response.status,
                        "error": f"arXiv API returned HTTP {response.status}",
                        "papers": [],
                    }

                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    raw.extend(chunk)
                    if len(raw) > _MAX_ARXIV_BYTES:
                        raise ValueError(f"arXiv response exceeded {_MAX_ARXIV_BYTES} bytes cap")

                papers = self._parse_atom_feed(bytes(raw).decode("utf-8", errors="replace"))
                return {
                    "success": True,
                    "query": clean_query,
                    "total_results": len(papers),
                    "papers": papers,
                }

        except asyncio.TimeoutError:
            logger.warning(f"AcademicSearch timeout for query: '{clean_query}'")
            return {"success": False, "query": clean_query, "error": "Search timed out", "papers": []}
        except Exception as e:
            logger.warning(f"AcademicSearch error: {e}")
            return {"success": False, "query": clean_query, "error": str(e), "papers": []}

    def _parse_atom_feed(self, xml_text: str) -> List[Dict[str, Any]]:
        """Parses arXiv Atom XML response safely with entity resolution and network disabled."""
        papers: List[Dict[str, Any]] = []
        try:
            xml_bytes = xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text
            root = lxml_etree.fromstring(xml_bytes, parser=_XML_PARSER)
            for entry in root.findall("atom:entry", ATOM_NS):
                title_elem = entry.find("atom:title", ATOM_NS)
                summary_elem = entry.find("atom:summary", ATOM_NS)
                published_elem = entry.find("atom:published", ATOM_NS)
                id_elem = entry.find("atom:id", ATOM_NS)

                authors = []
                for author_elem in entry.findall("atom:author", ATOM_NS):
                    name_elem = author_elem.find("atom:name", ATOM_NS)
                    if name_elem is not None and name_elem.text:
                        authors.append(name_elem.text.strip())

                paper_url = ""
                for link_elem in entry.findall("atom:link", ATOM_NS):
                    if link_elem.get("title") == "pdf":
                        paper_url = link_elem.get("href", "")
                        break
                    elif not paper_url:
                        paper_url = link_elem.get("href", "")

                raw_title = " ".join((title_elem.text or "").split()) if title_elem is not None else "Untitled"
                raw_summary = " ".join((summary_elem.text or "").split()) if summary_elem is not None else ""
                title = PromptInjectionScanner.sanitize_or_block(raw_title, source="arxiv_title")
                summary = (
                    PromptInjectionScanner.sanitize_or_block(raw_summary, source="arxiv_summary") if raw_summary else ""
                )
                published = (published_elem.text or "")[:10] if published_elem is not None else ""
                arxiv_id = (id_elem.text or "") if id_elem is not None else ""

                final_url = paper_url or arxiv_id
                if final_url.startswith("http://"):
                    final_url = "https://" + final_url[7:]
                if arxiv_id.startswith("http://"):
                    arxiv_id = "https://" + arxiv_id[7:]

                papers.append(
                    {
                        "title": title,
                        "authors": authors,
                        "summary": summary,
                        "published": published,
                        "url": final_url,
                        "arxiv_id": arxiv_id,
                    }
                )
        except Exception as e:
            logger.error(f"Failed to parse arXiv Atom XML: {e}")

        return papers
