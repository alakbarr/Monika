# ==============================================================================
# File: tests/scrapers/test_http_client_factory.py
# ==============================================================================

import asyncio
import aiohttp
import pytest

from monika.infrastructure.network.http_client_factory import HttpClientFactory


@pytest.mark.asyncio
async def test_http_client_factory_singleton_and_pool():
    factory = HttpClientFactory.get_instance()
    session_1 = await factory.get_session()
    assert isinstance(session_1, aiohttp.ClientSession)
    assert not session_1.closed

    # Second call returns the exact same pooled session
    session_2 = await factory.get_session()
    assert session_2 is session_1

    # Graceful shutdown closes all connections
    await factory.close_all()
    assert session_1.closed

    # Next call cleanly creates a fresh active pooled session
    session_3 = await factory.get_session()
    assert isinstance(session_3, aiohttp.ClientSession)
    assert not session_3.closed
    assert session_3 is not session_1

    await factory.close_all()


@pytest.mark.asyncio
async def test_fetch_public_url_conditional_cache_304_and_resolver_fallback(monkeypatch):
    from types import SimpleNamespace
    from monika.infrastructure.network import http_client_factory
    from monika.infrastructure.network._conditional_http import ConditionalHeaderCache

    # Direct ConditionalHeaderCache coverage (empty, miss, store overwrite, apply headers)
    cache = ConditionalHeaderCache()
    hdrs: dict[str, str] = {}
    cache.apply_headers("https://missing.example/rss", hdrs)
    assert hdrs == {}
    cache.store_from_response("https://missing.example/rss", {})
    cache.apply_headers("https://missing.example/rss", hdrs)
    assert hdrs == {}
    cache.store_from_response(
        "https://feed.example/rss",
        {"ETag": '"v1"', "Last-Modified": "Mon, 01 Jan 2024 00:00:00 GMT"},
    )
    cache.apply_headers("https://feed.example/rss", hdrs)
    assert hdrs["If-None-Match"] == '"v1"'
    assert hdrs["If-Modified-Since"] == "Mon, 01 Jan 2024 00:00:00 GMT"

    class _FakeStreamContent:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        async def iter_chunked(self, _size: int):
            for chunk in self._chunks:
                yield chunk

    class _FakeResp:
        def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
            self.status = status
            self.headers = headers
            self.content = _FakeStreamContent([body] if body else [])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

    seen_req_headers: list[dict[str, str]] = []
    responses = [
        _FakeResp(
            200,
            {"ETag": '"tag-1"', "Last-Modified": "Tue, 02 Jan 2024 00:00:00 GMT", "Content-Type": "text/xml"},
            b"<rss/>",
        ),
        _FakeResp(304, {"ETag": '"tag-2"'}, b""),
        _FakeResp(200, {"Content-Type": "text/plain"}, b"resolved-ok"),
    ]

    class _FakeSession:
        def get(self, _url: str, headers: dict[str, str], **_kw):
            seen_req_headers.append(dict(headers))
            return responses.pop(0)

    factory = HttpClientFactory()
    monkeypatch.setattr(factory, "get_public_session", lambda: _async_val(_FakeSession()))
    monkeypatch.setattr(http_client_factory, "async_resolve_and_validate_ips", lambda *_a, **_kw: _async_val([]))

    # 1. Literal IP hits 283->288 without DNS lookup; 200 stores conditional headers
    s1, ct1, b1 = await factory.fetch_public_url("https://1.1.1.1/feed.xml", use_conditional_cache=True)
    assert (s1, ct1, b1) == (200, "text/xml", b"<rss/>")

    # 2. Second request sends If-None-Match & receives 304 -> updates conditional cache
    s2, ct2, b2 = await factory.fetch_public_url("https://1.1.1.1/feed.xml", use_conditional_cache=True)
    assert (s2, ct2, b2) == (304, "", b"")
    assert seen_req_headers[1]["If-None-Match"] == '"tag-1"'

    # 3. Hostname with _public_resolver=None calls async_resolve_and_validate_ips (line 287)
    factory._public_resolver = None
    s3, ct3, b3 = await factory.fetch_public_url("https://public.example/ok", use_conditional_cache=False)
    assert (s3, ct3, b3) == (200, "text/plain", b"resolved-ok")

    # 3b. Hostname with active _public_resolver calls resolver.resolve directly
    responses.append(_FakeResp(200, {"Content-Type": "text/plain"}, b"pinned-ok"))
    resolver_calls: list[tuple[str, int]] = []

    class _FakeResolver:
        async def resolve(self, host: str, port: int, _family: int):
            resolver_calls.append((host, port))
            return []

    monkeypatch.setattr(factory, "_public_resolver", _FakeResolver())
    s3b, ct3b, b3b = await factory.fetch_public_url("https://public.example/pinned", use_conditional_cache=False)
    assert (s3b, ct3b, b3b) == (200, "text/plain", b"pinned-ok")
    assert resolver_calls == [("public.example", 443)]

    # 4. fetch_public_url_sync inside running event loop dispatches via ThreadPoolExecutor (lines 388-408)
    monkeypatch.setattr(
        HttpClientFactory,
        "fetch_public_url",
        lambda self, *_a, **_kw: _async_val((200, "text/plain", b"from-loop")),
    )
    from monika.infrastructure.network.http_client_factory import fetch_public_url_sync

    sync_in_loop = fetch_public_url_sync("https://1.1.1.1/sync-loop")
    assert sync_in_loop == (200, "text/plain", b"from-loop")


async def _async_val(val):
    return val


def test_fetch_public_url_sync_no_running_loop(monkeypatch):
    from monika.infrastructure.network.http_client_factory import fetch_public_url_sync

    monkeypatch.setattr(
        HttpClientFactory,
        "fetch_public_url",
        lambda self, *_a, **_kw: _async_val((200, "text/plain", b"no-loop")),
    )
    assert fetch_public_url_sync("https://1.1.1.1/sync-direct") == (200, "text/plain", b"no-loop")


@pytest.mark.asyncio
async def test_fetch_public_url_permanent_redirect_cache_and_eviction(monkeypatch):
    from monika.infrastructure.network import http_client_factory

    class _FakeStreamContent:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        async def iter_chunked(self, _size: int):
            for chunk in self._chunks:
                yield chunk

    class _FakeResp:
        def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
            self.status = status
            self.headers = headers
            self.content = _FakeStreamContent([body] if body else [])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

    seen_calls: list[tuple[str, dict[str, str]]] = []
    actions: list[object] = [
        # 1. 301 -> /v1 -> 200 (caller If-None-Match on hop 0, stored under /v1)
        _FakeResp(301, {"Location": "https://cdn.example/v1"}, b""),
        _FakeResp(200, {"ETag": '"v1"', "Content-Type": "application/xml"}, b"<rss>v1</rss>"),
        # 2. Cached shortcut -> directly hits /v1 with If-None-Match -> 304
        _FakeResp(304, {"ETag": '"v1"'}, b""),
        # 3. Cached /v1 returns 404 -> evicts redirect cache -> re-resolves /legacy -> 301 -> /v2 -> 200
        _FakeResp(404, {}, b"gone"),
        _FakeResp(301, {"Location": "https://cdn.example/v2"}, b""),
        _FakeResp(200, {"ETag": '"v2"', "Content-Type": "application/xml"}, b"<rss>v2</rss>"),
        # 4. Cached /v2 raises ClientError -> evicts redirect cache -> /legacy -> 301 -> /v3 -> 304
        aiohttp.ClientError("reset"),
        _FakeResp(301, {"Location": "https://cdn.example/v3"}, b""),
        _FakeResp(304, {"ETag": '"v3"'}, b""),
        # 5. Direct non-cached ClientError propagates
        aiohttp.ClientError("direct-boom"),
        # 6. Temporary 302 redirect does NOT populate permanent redirect cache
        _FakeResp(302, {"Location": "https://cdn.example/temp"}, b""),
        _FakeResp(200, {"ETag": '"t1"', "Content-Type": "text/plain"}, b"temp-ok"),
    ]

    class _FakeSession:
        def get(self, url: str, headers: dict[str, str], **_kw):
            seen_calls.append((url, dict(headers)))
            nxt = actions.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

    factory = HttpClientFactory()
    monkeypatch.setattr(factory, "get_public_session", lambda: _async_val(_FakeSession()))
    monkeypatch.setattr(http_client_factory, "async_resolve_and_validate_ips", lambda *_a, **_kw: _async_val([]))

    # 1. Initial 301 -> 200
    s1, _, b1 = await factory.fetch_public_url(
        "https://legacy.example/rss",
        headers={"If-None-Match": '"caller"'},
        use_conditional_cache=True,
    )
    assert (s1, b1) == (200, b"<rss>v1</rss>")
    assert seen_calls[0][1]["If-None-Match"] == '"caller"'
    assert "If-None-Match" not in seen_calls[1][1]

    # 2. Cached redirect skips /legacy and sends If-None-Match to /v1 -> 304
    s2, _, b2 = await factory.fetch_public_url("https://legacy.example/rss", use_conditional_cache=True)
    assert (s2, b2) == (304, b"")
    assert seen_calls[2] == ("https://cdn.example/v1", {"If-None-Match": '"v1"'})

    # 3. 404 eviction -> /v2
    s3, _, b3 = await factory.fetch_public_url("https://legacy.example/rss", use_conditional_cache=True)
    assert (s3, b3) == (200, b"<rss>v2</rss>")
    assert factory._permanent_redirects.get("https://legacy.example/rss") == "https://cdn.example/v2"

    # 4. ClientError eviction -> /v3 -> 304
    s4, _, b4 = await factory.fetch_public_url("https://legacy.example/rss", use_conditional_cache=True)
    assert (s4, b4) == (304, b"")
    assert factory._permanent_redirects.get("https://legacy.example/rss") == "https://cdn.example/v3"

    # 5. Uncached ClientError propagates
    with pytest.raises(aiohttp.ClientError, match="direct-boom"):
        await factory.fetch_public_url("https://direct.example/rss", use_conditional_cache=False)

    # 6. Temporary 302 does not get stored as permanent redirect
    s6, _, b6 = await factory.fetch_public_url("https://temp.example/rss", use_conditional_cache=True)
    assert (s6, b6) == (200, b"temp-ok")
    assert factory._permanent_redirects.get("https://temp.example/rss") is None
