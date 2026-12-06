# ==============================================================================
# File: data_sources/academic_search.py
# ==============================================================================

"""
Multi-Source Academic Paper Search Client.

Queries quantitative finance, statistical modeling, algorithmic trading,
and economics research publications concurrently across:
1. arXiv public Atom/XML API
2. OpenAlex public REST Works API
3. Semantic Scholar public Graph API
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Sequence
import urllib.parse

import aiohttp
import lxml.etree as lxml_etree

from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import async_validate_request_url
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.AcademicSearch")

ARXIV_API_URL = "https://export.arxiv.org/api/query"
OPENALEX_API_URL = "https://api.openalex.org/works"
SEMANTIC_SCHOLAR_API_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
DEFAULT_ACADEMIC_SOURCES: tuple[str, ...] = ("arxiv", "openalex", "semanticscholar")
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
_MAX_ARXIV_BYTES = 4 * 1024 * 1024
_XML_PARSER = lxml_etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


def _normalize_doi(raw_doi: object) -> str:
    if not raw_doi:
        return ""
    doi = str(raw_doi).strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if doi.startswith(prefix):
            doi = doi[len(prefix) :]
    return doi.strip()


def _normalize_title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (title or "").lower())


def _extract_arxiv_key(url_or_id: str) -> str:
    if not url_or_id:
        return ""
    match = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]+\.[0-9]+)", url_or_id.lower())
    return match.group(1) if match else ""


def _reconstruct_openalex_abstract(inverted_index: object) -> str:
    if not isinstance(inverted_index, dict):
        return ""
    positioned: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos >= 0:
                positioned.append((pos, str(word)))
    if not positioned:
        return ""
    positioned.sort(key=lambda item: item[0])
    return " ".join(word for _, word in positioned)


async def _read_bounded_bytes(response: Any, max_bytes: int, label: str) -> bytes:
    raw = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        raw.extend(chunk)
        if len(raw) > max_bytes:
            raise ValueError(f"{label} response exceeded {max_bytes} bytes cap")
    return bytes(raw)


class AcademicSearchClient:
    """Client for querying academic research papers concurrently across public scholarly APIs."""

    def __init__(self, timeout_seconds: float = 15.0):
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def search_papers(
        self,
        query: str,
        max_results: int = 5,
        *,
        sources: Optional[Sequence[str]] = None,
        categories: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """
        Searches scholarly databases in parallel matching the query.
        Deduplicates results across sources by DOI, arXiv ID, and normalized title.
        """
        clean_query = (query or "").strip()
        if not clean_query:
            return {"success": False, "query": "", "error": "Query cannot be empty", "papers": []}

        eff_max = max(1, min(20, int(max_results)))
        eff_sources = self._normalize_sources(sources)
        if not eff_sources:
            return {
                "success": False,
                "query": clean_query,
                "error": "No valid academic sources specified",
                "papers": [],
            }

        eff_categories = [str(cat).strip() for cat in (categories or []) if str(cat).strip()]
        dispatch = {
            "arxiv": lambda: self._search_arxiv(clean_query, eff_max, categories=eff_categories or None),
            "openalex": lambda: self._search_openalex(clean_query, eff_max),
            "semanticscholar": lambda: self._search_semantic_scholar(clean_query, eff_max),
        }
        raw_outcomes = await asyncio.gather(
            *(dispatch[src]() for src in eff_sources),
            return_exceptions=True,
        )

        source_results: list[Dict[str, Any]] = []
        partial_errors: Dict[str, str] = {}
        source_counts: Dict[str, int] = {}
        for src, outcome in zip(eff_sources, raw_outcomes):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, BaseException):
                partial_errors[src] = str(outcome)
                source_counts[src] = 0
                continue
            if outcome.get("success"):
                papers = list(outcome.get("papers") or [])
                source_results.extend(papers)
                source_counts[src] = len(papers)
            else:
                partial_errors[src] = str(outcome.get("error") or f"{src} query failed")
                source_counts[src] = 0
                if len(eff_sources) == 1:
                    return outcome

        if len(partial_errors) == len(eff_sources):
            first_err = next(iter(partial_errors.values()), "All academic sources failed")
            return {
                "success": False,
                "query": clean_query,
                "error": first_err,
                "partial_errors": partial_errors,
                "sources_queried": list(eff_sources),
                "source_counts": source_counts,
                "papers": [],
            }

        deduped = self._deduplicate_papers(source_results)
        ranked = sorted(
            deduped,
            key=lambda p: (
                1 if p.get("pdf_url") or p.get("open_access_pdf") else 0,
                int(p.get("citations") or 0),
            ),
            reverse=True,
        )[:eff_max]
        return {
            "success": True,
            "query": clean_query,
            "total_results": len(ranked),
            "papers": ranked,
            "sources_queried": list(eff_sources),
            "source_counts": source_counts,
            "partial_errors": partial_errors,
        }

    @staticmethod
    def _normalize_sources(sources: Optional[Sequence[str]]) -> list[str]:
        if sources is None:
            return list(DEFAULT_ACADEMIC_SOURCES)
        seen: list[str] = []
        alias_map = {
            "arxiv": "arxiv",
            "openalex": "openalex",
            "semantic_scholar": "semanticscholar",
            "semanticscholar": "semanticscholar",
            "s2": "semanticscholar",
        }
        for src in sources:
            canon = alias_map.get(str(src).strip().lower())
            if canon and canon not in seen:
                seen.append(canon)
        return seen

    @staticmethod
    def _deduplicate_papers(papers: Sequence[Dict[str, Any]]) -> list[Dict[str, Any]]:
        merged: list[Dict[str, Any]] = []
        index_by_key: Dict[str, int] = {}

        for raw_paper in papers:
            paper = dict(raw_paper)
            keys: list[str] = []
            doi = _normalize_doi(paper.get("doi"))
            if doi:
                keys.append(f"doi:{doi}")
            arxiv_id = _extract_arxiv_key(str(paper.get("arxiv_id") or paper.get("url") or ""))
            if arxiv_id:
                keys.append(f"arxiv:{arxiv_id}")
            title_key = _normalize_title_key(str(paper.get("title") or ""))
            if title_key and title_key != "untitled":
                keys.append(f"title:{title_key}")

            match_idx: Optional[int] = next((index_by_key[k] for k in keys if k in index_by_key), None)
            if match_idx is None:
                match_idx = len(merged)
                merged.append(paper)
            else:
                existing = merged[match_idx]
                src = str(paper.get("source") or "")
                also_in = list(existing.get("also_in") or [])
                if src and src != existing.get("source") and src not in also_in:
                    also_in.append(src)
                    existing["also_in"] = also_in
                if paper.get("citations") is not None:
                    prev_cit = existing.get("citations")
                    existing["citations"] = (
                        max(int(prev_cit), int(paper["citations"])) if prev_cit is not None else int(paper["citations"])
                    )
                if not existing.get("pdf_url") and paper.get("pdf_url"):
                    existing["pdf_url"] = paper["pdf_url"]
                if not existing.get("open_access_pdf") and paper.get("open_access_pdf"):
                    existing["open_access_pdf"] = paper["open_access_pdf"]
                if not existing.get("doi") and paper.get("doi"):
                    existing["doi"] = paper["doi"]
                if len(str(paper.get("summary") or "")) > len(str(existing.get("summary") or "")):
                    existing["summary"] = paper["summary"]

            for k in keys:
                index_by_key[k] = match_idx

        return merged

    async def _search_arxiv(
        self,
        clean_query: str,
        max_results: int,
        *,
        categories: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        search_expr = f"all:{clean_query}"
        if categories:
            cat_filter = " OR ".join(f"cat:{c}" for c in categories)
            search_expr = f"({cat_filter}) AND ({search_expr})"
        params = {
            "search_query": search_expr,
            "start": "0",
            "max_results": str(max_results),
            "sortBy": "relevance",
            "sortOrder": "descending",
        }
        url = f"{ARXIV_API_URL}?{urllib.parse.urlencode(params)}"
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
                raw_bytes = await _read_bounded_bytes(response, _MAX_ARXIV_BYTES, "arXiv")
                papers = self._parse_atom_feed(raw_bytes.decode("utf-8", errors="replace"))
                return {
                    "success": True,
                    "query": clean_query,
                    "total_results": len(papers),
                    "papers": papers,
                }
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            logger.warning(f"AcademicSearch timeout for query: '{clean_query}'")
            return {"success": False, "query": clean_query, "error": "Search timed out", "papers": []}
        except Exception as e:
            logger.warning(f"AcademicSearch error (arXiv): {e}")
            return {"success": False, "query": clean_query, "error": str(e), "papers": []}

    async def _search_openalex(self, clean_query: str, max_results: int) -> Dict[str, Any]:
        params = {
            "search": clean_query,
            "per-page": str(max_results),
            "select": "id,doi,title,publication_year,publication_date,cited_by_count,open_access,primary_location,authorships,abstract_inverted_index",
        }
        url = f"{OPENALEX_API_URL}?{urllib.parse.urlencode(params)}"
        try:
            safe_url = await async_validate_request_url(url)
            session = await HttpClientFactory.get_instance().get_public_session()
            async with session.get(safe_url, timeout=self.timeout) as response:
                if response.status != 200:
                    return {
                        "success": False,
                        "query": clean_query,
                        "status": response.status,
                        "error": f"OpenAlex API returned HTTP {response.status}",
                        "papers": [],
                    }
                raw_bytes = await _read_bounded_bytes(response, _MAX_ARXIV_BYTES, "OpenAlex")
                data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                works = data.get("results", []) if isinstance(data, dict) else []
                papers: list[Dict[str, Any]] = []
                for work in works[:max_results]:
                    if not isinstance(work, dict):
                        continue
                    raw_title = " ".join(str(work.get("title") or "Untitled").split())
                    raw_abs = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
                    authors = [
                        str((auth.get("author") or {}).get("display_name") or "").strip()
                        for auth in (work.get("authorships") or [])
                        if isinstance(auth, dict) and (auth.get("author") or {}).get("display_name")
                    ]
                    oa = work.get("open_access") or {}
                    primary_loc = work.get("primary_location") or {}
                    oa_pdf = str(oa.get("oa_url") or primary_loc.get("pdf_url") or "").strip()
                    landing = str(primary_loc.get("landing_page_url") or work.get("id") or "").strip()
                    doi_clean = _normalize_doi(work.get("doi"))
                    final_url = oa_pdf or landing or (f"https://doi.org/{doi_clean}" if doi_clean else "")
                    papers.append(
                        {
                            "source": "openalex",
                            "title": PromptInjectionScanner.sanitize_or_block(raw_title, source="openalex_title"),
                            "authors": authors,
                            "summary": PromptInjectionScanner.sanitize_or_block(raw_abs, source="openalex_summary")
                            if raw_abs
                            else "",
                            "published": str(work.get("publication_date") or work.get("publication_year") or "")[:10],
                            "citations": int(work.get("cited_by_count") or 0),
                            "doi": doi_clean or None,
                            "url": final_url,
                            "pdf_url": oa_pdf or None,
                            "open_access_pdf": oa_pdf or None,
                        }
                    )
                return {"success": True, "query": clean_query, "total_results": len(papers), "papers": papers}
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            return {"success": False, "query": clean_query, "error": "OpenAlex search timed out", "papers": []}
        except Exception as e:
            logger.warning(f"AcademicSearch error (OpenAlex): {e}")
            return {"success": False, "query": clean_query, "error": str(e), "papers": []}

    async def _search_semantic_scholar(self, clean_query: str, max_results: int) -> Dict[str, Any]:
        params = {
            "query": clean_query,
            "limit": str(max_results),
            "fields": "title,abstract,authors,year,publicationDate,citationCount,openAccessPdf,externalIds,url",
        }
        url = f"{SEMANTIC_SCHOLAR_API_URL}?{urllib.parse.urlencode(params)}"
        headers: Dict[str, str] = {}
        api_key = os.getenv("SEMANTIC_SCHOLAR_API_KEY", "").strip()
        if api_key and not api_key.startswith("${"):
            headers["x-api-key"] = api_key
        try:
            safe_url = await async_validate_request_url(url)
            session = await HttpClientFactory.get_instance().get_public_session()
            req_ctx = (
                session.get(safe_url, headers=headers, timeout=self.timeout)
                if headers
                else session.get(safe_url, timeout=self.timeout)
            )
            async with req_ctx as response:
                if response.status != 200:
                    return {
                        "success": False,
                        "query": clean_query,
                        "status": response.status,
                        "error": f"Semantic Scholar API returned HTTP {response.status}",
                        "papers": [],
                    }
                raw_bytes = await _read_bounded_bytes(response, _MAX_ARXIV_BYTES, "SemanticScholar")
                data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                rows = data.get("data", []) if isinstance(data, dict) else []
                papers: list[Dict[str, Any]] = []
                for row in rows[:max_results]:
                    if not isinstance(row, dict):
                        continue
                    raw_title = " ".join(str(row.get("title") or "Untitled").split())
                    raw_abs = " ".join(str(row.get("abstract") or "").split())
                    authors = [
                        str(a.get("name") or "").strip()
                        for a in (row.get("authors") or [])
                        if isinstance(a, dict) and a.get("name")
                    ]
                    ext = row.get("externalIds") or {}
                    oa = row.get("openAccessPdf") or {}
                    oa_pdf = str(oa.get("url") or "").strip()
                    doi_clean = _normalize_doi(ext.get("DOI"))
                    arxiv_ext = str(ext.get("ArXiv") or "").strip()
                    final_url = oa_pdf or str(row.get("url") or "").strip()
                    papers.append(
                        {
                            "source": "semanticscholar",
                            "title": PromptInjectionScanner.sanitize_or_block(
                                raw_title, source="semanticscholar_title"
                            ),
                            "authors": authors,
                            "summary": PromptInjectionScanner.sanitize_or_block(
                                raw_abs, source="semanticscholar_summary"
                            )
                            if raw_abs
                            else "",
                            "published": str(row.get("publicationDate") or row.get("year") or "")[:10],
                            "citations": int(row.get("citationCount") or 0),
                            "doi": doi_clean or None,
                            "arxiv_id": f"https://arxiv.org/abs/{arxiv_ext}" if arxiv_ext else None,
                            "url": final_url,
                            "pdf_url": oa_pdf or None,
                            "open_access_pdf": oa_pdf or None,
                        }
                    )
                return {"success": True, "query": clean_query, "total_results": len(papers), "papers": papers}
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            return {"success": False, "query": clean_query, "error": "Semantic Scholar search timed out", "papers": []}
        except Exception as e:
            logger.warning(f"AcademicSearch error (Semantic Scholar): {e}")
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
                pdf_url = ""
                for link_elem in entry.findall("atom:link", ATOM_NS):
                    href = link_elem.get("href", "")
                    if link_elem.get("title") == "pdf":
                        paper_url = href
                        pdf_url = href
                        break
                    elif not paper_url:
                        paper_url = href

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
                if pdf_url.startswith("http://"):
                    pdf_url = "https://" + pdf_url[7:]
                if arxiv_id.startswith("http://"):
                    arxiv_id = "https://" + arxiv_id[7:]

                papers.append(
                    {
                        "source": "arxiv",
                        "title": title,
                        "authors": authors,
                        "summary": summary,
                        "published": published,
                        "url": final_url,
                        "pdf_url": pdf_url or (final_url if "/pdf/" in final_url else None),
                        "open_access_pdf": pdf_url or (final_url if "/pdf/" in final_url else None),
                        "arxiv_id": arxiv_id,
                        "citations": None,
                    }
                )
        except Exception as e:
            logger.error(f"Failed to parse arXiv Atom XML: {e}")

        return papers
