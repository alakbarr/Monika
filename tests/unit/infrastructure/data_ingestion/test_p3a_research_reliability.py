"""Comprehensive P3-A verification tests for evergreen search, 15MB paginated PDF, anti-bot fail-closed, and multi-source academic search."""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.tools.definitions.intelligence import READ_URL, SEARCH_ACADEMIC, WEB_SEARCH
from monika.application.analysis.tools.domain import web_tools
from monika.application.analysis.tools.handlers import news_tools
from monika.application.analysis.tools.registry import filter_supported_kwargs
from monika.infrastructure.adapters.market_data_feed_adapter import InfrastructureMarketDataFeedAdapter
from monika.infrastructure.adapters.tool_runtime_adapter import InfrastructureToolRuntimeAdapter
from monika.infrastructure.data_ingestion.sources import academic_search, web_reader, web_search


class _AsyncChunks:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def iter_chunked(self, _size: int):
        for chunk in self._chunks:
            yield chunk


class _MockHttpResponse:
    def __init__(
        self,
        *,
        status: int = 200,
        json_data: object = None,
        text_data: str = "",
        chunks: list[bytes] | None = None,
        headers: dict[str, str] | None = None,
        reason: str = "OK",
        encoding: str = "utf-8",
        exc: Exception | None = None,
    ) -> None:
        self.status = status
        self._json = json_data
        resolved_text = text_data if text_data else (json.dumps(json_data) if json_data is not None else "")
        self._text = resolved_text
        self.headers = headers or {}
        self.reason = reason
        self._encoding = encoding
        self._exc = exc
        raw_chunks = chunks if chunks is not None else ([resolved_text.encode("utf-8")] if resolved_text else [])
        self.content = _AsyncChunks(raw_chunks)

    async def __aenter__(self) -> _MockHttpResponse:
        if self._exc is not None:
            raise self._exc
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def json(self, content_type: str | None = None) -> object:
        return self._json

    async def text(self) -> str:
        return self._text

    def get_encoding(self) -> str:
        return self._encoding


class _RoutingSession:
    def __init__(self, post_map=None, get_map=None) -> None:
        self.post_calls: list[dict[str, object]] = []
        self.get_calls: list[dict[str, object]] = []
        self._post_map = post_map or {}
        self._get_map = get_map or {}

    def _resolve(self, mapping, url: str) -> _MockHttpResponse:
        if callable(mapping):
            return mapping(url)
        for pattern, entry in mapping.items():
            if pattern in url:
                return entry.pop(0) if isinstance(entry, list) else entry
        return _MockHttpResponse(status=404, reason="Not Found")

    def post(self, url: str, **kwargs: object) -> _MockHttpResponse:
        self.post_calls.append({"url": url, **kwargs})
        return self._resolve(self._post_map, url)

    def get(self, url: str, **kwargs: object) -> _MockHttpResponse:
        self.get_calls.append({"url": url, **kwargs})
        return self._resolve(self._get_map, url)


async def _ret(val: object) -> object:
    return val


@pytest.mark.asyncio
async def test_web_search_evergreen_defaults_and_time_range_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    web_search.WebSearchService.reset()
    try:
        monkeypatch.setenv("TAVILY_API_KEYS", "tvly-key-1")
        svc = web_search.WebSearchService(settings={})
        sess = _RoutingSession(
            post_map={
                "api.tavily.com": [
                    _MockHttpResponse(
                        status=200,
                        json_data={
                            "answer": "Wyckoff is an evergreen framework.",
                            "results": [{"title": "Wyckoff Method", "url": "https://ex.com/w", "content": "Guide"}],
                        },
                    ),
                    _MockHttpResponse(
                        status=200,
                        json_data={
                            "answer": "FOMC news today.",
                            "results": [{"title": "FOMC Today", "url": "https://ex.com/f", "content": "Rates"}],
                        },
                    ),
                ]
            }
        )
        with patch.object(
            web_search.HttpClientFactory,
            "get_instance",
            return_value=SimpleNamespace(get_public_session=lambda: _ret(sess)),
        ):
            res_default = await svc.search("wyckoff accumulation schematic")
            assert res_default["provider"] == "tavily"
            first_payload = sess.post_calls[0]["json"]
            assert isinstance(first_payload, dict)
            assert first_payload["topic"] == "general"
            assert "time_range" not in first_payload

            res_news = await svc.search("FOMC statement", topic="news", time_range="week", search_depth="basic")
            assert res_news["provider"] == "tavily"
            second_payload = sess.post_calls[1]["json"]
            assert isinstance(second_payload, dict)
            assert second_payload["topic"] == "news"
            assert second_payload["time_range"] == "week"
            assert second_payload["search_depth"] == "basic"
    finally:
        web_search.WebSearchService.reset()


@pytest.mark.asyncio
async def test_web_search_zero_negative_caching_antibot_and_wikipedia_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web_search.WebSearchService.reset()
    try:
        svc = web_search.WebSearchService(settings={})
        svc.tavily_keys = []
        svc.brave_api_key = ""

        # 1. DDG 202 anti-bot challenge -> NOT cached, second call still hits DDG -> then Wikipedia rescues!
        ddg_responses = [
            _MockHttpResponse(status=202),
            _MockHttpResponse(
                status=200, text_data="<html><body>Please wait anomaly.js verify you are human</body></html>"
            ),
            _MockHttpResponse(status=500),
            _MockHttpResponse(status=200, text_data="<html><body>No results container</body></html>"),
        ]
        wiki_responses = [
            _MockHttpResponse(status=404),
            _MockHttpResponse(status=200, json_data={"query": {"search": []}}),
            _MockHttpResponse(
                status=200,
                json_data={
                    "query": {
                        "search": [
                            "not-a-dict",
                            {
                                "title": "Wyckoff Analytics",
                                "snippet": "<span class='searchmatch'>Accumulation</span> schematic rules",
                                "timestamp": "2026-01-01T00:00:00Z",
                            },
                        ]
                    }
                },
            ),
            _MockHttpResponse(status=200, json_data={"query": {"search": []}}),
        ]
        sess = _RoutingSession(
            post_map={"duckduckgo.com": ddg_responses},
            get_map={"wikipedia.org": wiki_responses},
        )
        with (
            patch.object(
                web_search.HttpClientFactory,
                "get_instance",
                return_value=SimpleNamespace(get_public_session=lambda: _ret(sess)),
            ),
            patch.object(web_search, "async_validate_request_url", AsyncMock(side_effect=lambda u: u)),
        ):
            r_202 = await svc.search("wyckoff schematic")
            assert r_202["results"] == []
            assert r_202["blocked_by_antibot"] is True
            assert r_202["cached"] is False
            assert len(svc._cache) == 0

            r_captcha = await svc.search("wyckoff schematic")
            assert r_captcha["blocked_by_antibot"] is True
            assert "challenge" in r_captcha["error"].lower()
            assert len(svc._cache) == 0

            r_wiki = await svc.search("wyckoff schematic")
            assert r_wiki["provider"] == "wikipedia"
            assert r_wiki["source"] == "wikipedia"
            assert r_wiki["cached"] is False
            assert r_wiki["results"][0]["title"] == "Wyckoff Analytics"
            assert "Accumulation schematic rules" in r_wiki["results"][0]["content"]
            assert len(svc._cache) == 1

            r_wiki_cached = await svc.search("wyckoff schematic")
            assert r_wiki_cached["cached"] is True

            assert (await svc.search("unknown blank"))["results"] == []

        assert await svc._search_wikipedia("   ") is None

        # Brave + DDG + Wikipedia CancelledError propagation
        svc.brave_api_key = "bkey"
        sess_cancel = _RoutingSession(
            post_map={"duckduckgo.com": _MockHttpResponse(exc=asyncio.CancelledError())},
            get_map={
                "search.brave.com": _MockHttpResponse(exc=asyncio.CancelledError()),
                "wikipedia.org": _MockHttpResponse(exc=asyncio.CancelledError()),
            },
        )
        with (
            patch.object(
                web_search.HttpClientFactory,
                "get_instance",
                return_value=SimpleNamespace(get_public_session=lambda: _ret(sess_cancel)),
            ),
            patch.object(web_search, "async_validate_request_url", AsyncMock(side_effect=lambda u: u)),
        ):
            with pytest.raises(asyncio.CancelledError):
                await svc._search_brave("q")
            with pytest.raises(asyncio.CancelledError):
                await svc._search_duckduckgo("q")
            with pytest.raises(asyncio.CancelledError):
                await svc._search_wikipedia("q")

        with patch.object(web_search, "async_validate_request_url", side_effect=RuntimeError("dns err")):
            assert await svc._search_wikipedia("q") is None
    finally:
        web_search.WebSearchService.reset()


@pytest.mark.asyncio
async def test_web_reader_15mb_pdf_pagination_and_post_browser_antibot(monkeypatch: pytest.MonkeyPatch) -> None:
    assert web_reader.MAX_BODY_BYTES == 2 * 1024 * 1024
    assert web_reader.MAX_PDF_BODY_BYTES == 15 * 1024 * 1024

    reader = web_reader.WebReader(
        max_chars=120,
        max_body_bytes=1024,
        max_pdf_body_bytes=4096,
        browser_fallback=True,
        allow_wayback_fallback=True,
    )

    # 1. PDF stream larger than max_body_bytes (1024) but within max_pdf_body_bytes (4096) succeeds!
    pdf_pages = [SimpleNamespace(extract_text=lambda i=idx: f"Section {i + 1} " + ("body " * 6)) for idx in range(35)]
    blank_pages = [SimpleNamespace(extract_text=lambda: "   ") for _ in range(3)]

    with monkeypatch.context() as mp:
        mp.setattr(web_reader, "validate_url_ip", lambda u: _ret(None))
        mp.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda bio: SimpleNamespace(pages=[])))
        empty_pdf = reader._extract_pdf_content("https://ex.com/empty.pdf", b"%PDF-1.4")
        assert empty_pdf is not None and empty_pdf["pages_count"] == 0 and empty_pdf["scanned_or_empty"] is True

        mp.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda bio: SimpleNamespace(pages=blank_pages)))
        scanned_pdf = reader._extract_pdf_content("https://ex.com/scan.pdf", b"%PDF-1.4")
        assert scanned_pdf is not None and scanned_pdf["scanned_or_empty"] is True
        assert "scanned/image-based" in scanned_pdf["content"]

        mp.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda bio: SimpleNamespace(pages=pdf_pages)))
        page_oob = reader._extract_pdf_content("https://ex.com/big.pdf", b"%PDF-1.4", page_start=99)
        assert page_oob is not None and "exceeds total_pages" in page_oob["content"]

        p1 = reader._extract_pdf_content("https://ex.com/big.pdf", b"%PDF-1.4")
        assert (
            p1 is not None and p1["has_more_pages"] is True and p1["next_page_start"] == 31 and p1["truncated"] is True
        )

        # Via HTTP with magic bytes %PDF sniffed on generic URL (> 1024 HTML cap, <= 4096 PDF cap) & exceeding PDF cap
        sess = _RoutingSession(
            get_map={
                "paper": [
                    _MockHttpResponse(status=200, chunks=[b"%PDF-1.7 " + (b"0" * 2000)]),
                    _MockHttpResponse(
                        status=200, chunks=[b"%PDF-1.7 " + (b"0" * 5000)], headers={"Content-Type": "application/pdf"}
                    ),
                ]
            }
        )
        mp.setattr(
            web_reader.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(sess)),
        )
        fetched_p2 = await reader.read_url("https://ex.com/paper", page_start=31, page_end=35)
        assert fetched_p2["success"] is True
        assert fetched_p2["page_start"] == 31
        assert fetched_p2["page_end"] == 35
        assert fetched_p2["has_more_pages"] is False

        oversized_pdf = await reader.read_url("https://ex.com/paper.pdf")
        assert oversized_pdf["success"] is False and "4096 bytes" in oversized_pdf["error"]

        # Post-Playwright anti-bot fail-closed + HTTP 200 challenge with Wayback miss/hit
        cf_html = (
            "<html><head><title>Just a moment...</title></head><body>cf-turnstile verify you are human</body></html>"
        )
        ctrl_cf = SimpleNamespace(
            get_or_open_page=lambda sid, url="": _ret(SimpleNamespace(content=lambda: _ret(cf_html))),
            close_session=lambda sid: _ret(None),
        )
        sess_cf = _RoutingSession(
            get_map={
                "web.archive.org": [
                    _MockHttpResponse(status=404),
                    _MockHttpResponse(
                        status=200,
                        chunks=[
                            ("<html><body><p>" + ("Archived research content " * 10) + "</p></body></html>").encode()
                        ],
                    ),
                ],
                "blocked.ex": _MockHttpResponse(status=200, chunks=[cf_html.encode("utf-8")]),
            }
        )
        mp.setattr(web_reader, "get_playwright_browser_controller", lambda: ctrl_cf)
        mp.setattr(
            web_reader.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_cf)),
        )
        blocked_res = await reader.read_url("https://blocked.ex/article")
        assert blocked_res["success"] is False
        assert blocked_res["blocked_by_antibot"] is True
        assert blocked_res["blocked_reason"] == "antibot_or_paywall"

        archived_res = await reader.read_url("https://blocked.ex/article")
        assert archived_res["success"] is True and archived_res["engine"] == "archive_fallback"

        # Without Playwright fallback, HTTP 200 explicit challenge still fails closed
        reader_no_pw = web_reader.WebReader(browser_fallback=False, allow_wayback_fallback=False)
        blocked_http = await reader_no_pw.read_url("https://blocked.ex/article")
        assert blocked_http["success"] is False
        assert blocked_http["blocked_by_antibot"] is True


@pytest.mark.asyncio
async def test_academic_search_parallel_multisource_dedup_and_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    client = academic_search.AcademicSearchClient(timeout_seconds=5.0)

    # Helpers edge cases
    assert academic_search._normalize_doi("https://doi.org/10.1000/XYZ") == "10.1000/xyz"
    assert academic_search._reconstruct_openalex_abstract("not-a-dict") == ""
    assert academic_search._reconstruct_openalex_abstract({"bad": "x", "ok": [-1]}) == ""
    assert academic_search._reconstruct_openalex_abstract({"world": [1], "Hello": [0]}) == "Hello world"
    assert academic_search._extract_arxiv_key("") == ""

    bad_src = await client.search_papers("volatility", sources=["nonexistent"])
    assert bad_src["success"] is False and "No valid" in bad_src["error"]

    atom_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/abs/2401.1234</id>
        <title>Order Flow Toxicity</title>
        <summary>Short summary.</summary>
        <published>2025-05-01T00:00:00Z</published>
        <author><name>Alice</name></author>
        <link href="http://arxiv.org/abs/2401.1234"/>
        <link title="pdf" href="http://arxiv.org/pdf/2401.1234.pdf"/>
      </entry>
    </feed>"""

    openalex_json = {
        "results": [
            "skip-non-dict",
            {
                "id": "https://openalex.org/W1",
                "doi": "https://doi.org/10.1000/abc",
                "title": "High Frequency Liquidity",
                "publication_date": "2024-03-15",
                "cited_by_count": 42,
                "open_access": {"oa_url": "https://oa.ex/hf.pdf"},
                "primary_location": {"landing_page_url": "https://oa.ex/hf"},
                "authorships": [{"author": {"display_name": "Bob"}}],
                "abstract_inverted_index": {"Detailed": [0], "liquidity": [1], "paper": [2]},
            },
        ]
    }
    s2_json = {
        "data": [
            "skip-non-dict",
            {
                "title": "Order Flow Toxicity",
                "abstract": "Much longer detailed Semantic Scholar abstract for deduplication enrichment.",
                "authors": [{"name": "Alice"}],
                "publicationDate": "2025-05-02",
                "citationCount": 95,
                "openAccessPdf": {"url": "https://s2.ex/oft.pdf"},
                "externalIds": {"DOI": "10.1000/oft", "ArXiv": "2401.1234"},
                "url": "https://semanticscholar.org/paper/1",
            },
            {
                "title": "High Frequency Liquidity",
                "abstract": "",
                "authors": [],
                "year": 2024,
                "citationCount": 120,
                "openAccessPdf": {},
                "externalIds": {"DOI": "10.1000/abc"},
                "url": "https://semanticscholar.org/paper/2",
            },
        ]
    }

    with monkeypatch.context() as mp:
        mp.setattr(academic_search, "async_validate_request_url", lambda u: _ret(u))
        mp.setenv("SEMANTIC_SCHOLAR_API_KEY", "s2-secret-key")
        sess = _RoutingSession(
            get_map={
                "export.arxiv.org": _MockHttpResponse(status=200, chunks=[atom_xml]),
                "api.openalex.org": _MockHttpResponse(status=200, chunks=[json.dumps(openalex_json).encode("utf-8")]),
                "api.semanticscholar.org": _MockHttpResponse(status=200, chunks=[json.dumps(s2_json).encode("utf-8")]),
            }
        )
        mp.setattr(
            academic_search.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(sess)),
        )
        multi_res = await client.search_papers("order flow", max_results=5, categories=["q-fin", "stat.ML"])
        assert multi_res["success"] is True
        assert multi_res["total_results"] == 2
        assert multi_res["source_counts"] == {"arxiv": 1, "openalex": 1, "semanticscholar": 2}
        assert multi_res["partial_errors"] == {}
        hfl = next(p for p in multi_res["papers"] if p["title"] == "High Frequency Liquidity")
        assert hfl["citations"] == 120 and "semanticscholar" in hfl["also_in"]
        oft = next(p for p in multi_res["papers"] if p["title"] == "Order Flow Toxicity")
        assert oft["citations"] == 95 and oft["doi"] == "10.1000/oft" and "Detailed" not in oft["summary"]
        assert "Much longer detailed" in oft["summary"]
        assert any("cat%3Aq-fin" in str(call["url"]) for call in sess.get_calls if "arxiv" in str(call["url"]))
        assert any(
            call.get("headers", {}).get("x-api-key") == "s2-secret-key"
            for call in sess.get_calls
            if "semanticscholar" in str(call["url"])
        )

        # Partial failure + enrichment from Semantic Scholar onto DOI/PDF-less first paper + OpenAlex/S2 error branches
        sess_partial = _RoutingSession(
            get_map={
                "export.arxiv.org": _MockHttpResponse(status=200, chunks=[atom_xml]),
                "api.openalex.org": _MockHttpResponse(status=503),
                "api.semanticscholar.org": _MockHttpResponse(exc=asyncio.TimeoutError()),
            }
        )
        mp.setattr(
            academic_search.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_partial)),
        )
        partial = await client.search_papers("order flow")
        assert partial["success"] is True
        assert "openalex" in partial["partial_errors"]
        assert "semanticscholar" in partial["partial_errors"]

        # All sources fail (including non-200 S2, Timeout OpenAlex, generic exception)
        sess_all_fail = _RoutingSession(
            get_map={
                "export.arxiv.org": _MockHttpResponse(exc=RuntimeError("arxiv down")),
                "api.openalex.org": _MockHttpResponse(exc=asyncio.TimeoutError()),
                "api.semanticscholar.org": _MockHttpResponse(status=429),
            }
        )
        mp.setattr(
            academic_search.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_all_fail)),
        )
        failed_all = await client.search_papers("order flow")
        assert failed_all["success"] is False and len(failed_all["partial_errors"]) == 3

        assert (await client._search_semantic_scholar("q", 2))["status"] == 429
        sess_errs = _RoutingSession(
            get_map={
                "api.openalex.org": _MockHttpResponse(exc=ValueError("oa err")),
                "api.semanticscholar.org": _MockHttpResponse(exc=ValueError("s2 err")),
            }
        )
        mp.setattr(
            academic_search.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_errs)),
        )
        assert (await client._search_openalex("q", 2))["success"] is False
        assert (await client._search_semantic_scholar("q", 2))["success"] is False

        # Exception inside asyncio.gather element + CancelledError propagation
        class _FailingArxivClient(academic_search.AcademicSearchClient):
            async def _search_arxiv(
                self, clean_query: str, max_results: int, *, categories: Any = None
            ) -> dict[str, Any]:
                raise RuntimeError("boom")

            async def _search_semantic_scholar(self, clean_query: str, max_results: int) -> dict[str, Any]:
                return {"success": True, "papers": []}

        res_ex = await _FailingArxivClient().search_papers("q", sources=["arxiv", "semanticscholar"])
        assert res_ex["success"] is True and "arxiv" in res_ex["partial_errors"]

        # Deduplicate enrichment when second paper supplies pdf_url / open_access_pdf / doi missing on first
        deduped = client._deduplicate_papers(
            [
                {"source": "openalex", "title": "Paper X", "summary": "S"},
                {
                    "source": "openalex",
                    "title": "Paper X",
                    "summary": "S",
                },
                {
                    "source": "semanticscholar",
                    "title": "Paper X",
                    "summary": "S",
                    "pdf_url": "https://pdf",
                    "open_access_pdf": "https://oa",
                    "doi": "10.1/x",
                },
            ]
        )
        assert deduped[0]["pdf_url"] == "https://pdf" and deduped[0]["doi"] == "10.1/x"

        # Semantic Scholar without API key omits header cleanly
        mp.delenv("SEMANTIC_SCHOLAR_API_KEY", raising=False)
        sess_no_key = _RoutingSession(
            get_map={
                "api.semanticscholar.org": _MockHttpResponse(status=200, chunks=[json.dumps({"data": []}).encode()])
            }
        )
        mp.setattr(
            academic_search.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_no_key)),
        )
        assert (await client._search_semantic_scholar("q", 1))["papers"] == []

        # CancelledError propagation in each source + search_papers gather
        class _CancelArxivClient(academic_search.AcademicSearchClient):
            async def _search_arxiv(
                self, clean_query: str, max_results: int, *, categories: Any = None
            ) -> dict[str, Any]:
                raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await _CancelArxivClient().search_papers("q", sources=["arxiv"])
        mp.setattr(academic_search, "async_validate_request_url", AsyncMock(side_effect=asyncio.CancelledError()))
        with pytest.raises(asyncio.CancelledError):
            await client._search_arxiv("q", 1)
        with pytest.raises(asyncio.CancelledError):
            await client._search_openalex("q", 1)
        with pytest.raises(asyncio.CancelledError):
            await client._search_semantic_scholar("q", 1)


@pytest.mark.asyncio
async def test_p3a_adapters_tools_handlers_and_definitions(tmp_path) -> None:
    # Definitions check
    assert WEB_SEARCH["input_schema"]["properties"]["topic"]["enum"] == ["general", "finance", "news"]
    assert "any" in WEB_SEARCH["input_schema"]["properties"]["time_range"]["enum"]
    assert "page_start" in READ_URL["input_schema"]["properties"]
    assert "sources" in SEARCH_ACADEMIC["input_schema"]["properties"]

    # filter_supported_kwargs branches
    assert filter_supported_kwargs(lambda **kw: kw, {"a": 1}) == {"a": 1}
    assert filter_supported_kwargs(lambda x: x, {"x": 1, "y": 2}) == {"x": 1}
    assert filter_supported_kwargs(123, {"a": 1}) == {"a": 1}

    # InfrastructureToolRuntimeAdapter pagination & max_chars branches
    tr = InfrastructureToolRuntimeAdapter()
    fake_reader_instance = MagicMock(read_url=AsyncMock(return_value={"success": True, "engine": "pypdf"}))
    with patch("monika.infrastructure.data_ingestion.sources.web_reader.WebReader", return_value=fake_reader_instance):
        res_mc = await tr.web_read_url("https://ex.com/a.pdf", page_start=2, page_end=4, max_chars=5000)
        assert res_mc["engine"] == "pypdf"
        res_pg = await tr.web_read_url("https://ex.com/a.pdf", page_start=1)
        assert res_pg["engine"] == "pypdf"

    # MarketDataFeedAdapter preserves non-arxiv source
    feed_adapter = InfrastructureMarketDataFeedAdapter(
        academic_client=SimpleNamespace(
            search_papers=AsyncMock(
                return_value={
                    "papers": [{"title": "OA Paper", "url": "https://oa", "summary": "S", "source": "openalex"}]
                }
            )
        )
    )
    acad_items = await feed_adapter.search_academic("volatility")
    assert acad_items[0].source == "openalex"

    # domain/web_tools pagination + antibot error formatting
    rt_mock = SimpleNamespace(
        web_search=AsyncMock(return_value={"results": [{"title": "ok"}]}),
        web_read_url=AsyncMock(
            side_effect=[
                {"success": False, "blocked_by_antibot": True, "error": "Cloudflare challenge"},
                {"success": True, "title": "PDF", "content": "Page 31 content"},
            ]
        ),
    )
    with patch.object(web_tools, "resolve_port", return_value=rt_mock):
        await web_tools.handle_web_search(web_tools.WebSearchInput(query="wyckoff", topic="general", time_range="any"))
        blocked_out = await web_tools.handle_web_fetch(web_tools.WebFetchInput(url="https://ex.com/cf"))
        assert "blocked by anti-bot/paywall" in blocked_out
        pdf_out = await web_tools.handle_web_fetch(
            web_tools.WebFetchInput(url="https://ex.com/paper.pdf", page_start=31, page_end=35)
        )
        assert "Page 31 content" in pdf_out

    # handlers/news_tools helpers & forwarding
    assert news_tools._parse_optional_int(True) is None
    assert news_tools._parse_optional_int("bad") is None
    assert news_tools._parse_optional_int("5") == 5
    assert news_tools._parse_str_list("arxiv, openalex") == ["arxiv", "openalex"]
    assert news_tools._parse_str_list(["q-fin"]) == ["q-fin"]
    assert news_tools._parse_str_list(123) is None

    mock_reader = SimpleNamespace(read_url=AsyncMock(return_value={"success": True, "page_start": 2}))
    mock_acad = SimpleNamespace(search_papers=AsyncMock(return_value={"success": True, "papers": []}))
    runtime_port = SimpleNamespace(
        create_web_reader=lambda max_chars=12000: mock_reader,
        create_academic_search_client=lambda: mock_acad,
    )
    with patch("monika.application.bootstrap.resolve_port", return_value=runtime_port):
        await news_tools.handle_read_url({"url": "https://ex.com/doc.pdf", "page_start": 2, "page_end": 5})
        mock_reader.read_url.assert_awaited_with("https://ex.com/doc.pdf", page_start=2, page_end=5)
        await news_tools.handle_search_academic({"query": "vpin", "sources": "arxiv,openalex", "categories": ["q-fin"]})
        mock_acad.search_papers.assert_awaited_with(
            query="vpin", max_results=5, sources=["arxiv", "openalex"], categories=["q-fin"]
        )
