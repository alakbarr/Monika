"""Full statement and branch coverage tests for infrastructure.network."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.security.ssrf_guard import SSRFViolationError
from monika.infrastructure.network import HttpClientFactory
from monika.infrastructure.network.http_client_factory import assert_loopback_url


def test_assert_loopback_url_all_branches() -> None:
    with pytest.raises(SSRFViolationError, match="Empty or invalid"):
        assert_loopback_url("")

    with pytest.raises(SSRFViolationError, match="must use http/https"):
        assert_loopback_url("ftp://127.0.0.1:8080")

    with pytest.raises(SSRFViolationError, match="must not embed credentials"):
        assert_loopback_url("http://user:pass@127.0.0.1:8080")

    with pytest.raises(SSRFViolationError, match="missing a hostname"):
        assert_loopback_url("http:///path")

    with pytest.raises(SSRFViolationError, match="not a loopback address"):
        assert_loopback_url("http://example.com:8080")

    with pytest.raises(SSRFViolationError, match="not loopback"):
        assert_loopback_url("http://8.8.8.8:8080")

    with pytest.raises(SSRFViolationError, match="Invalid loopback port"):
        assert_loopback_url("http://127.0.0.1:0")

    with pytest.raises(SSRFViolationError, match="not in allowed loopback ports"):
        assert_loopback_url("http://127.0.0.1:9000", allowed_ports={8080})

    assert assert_loopback_url("http://localhost/health") == "http://localhost/health"
    assert assert_loopback_url("https://127.0.0.1/health", allowed_ports={443}) == "https://127.0.0.1/health"


@pytest.mark.asyncio
async def test_http_client_factory_pools_recycle_and_close_errors() -> None:
    HttpClientFactory.reset()
    factory = HttpClientFactory.get_instance()

    # Acquire public and local sessions + hit fast path and double-checked lock path
    pub1 = await factory.get_public_session()
    pub2 = await factory.get_public_session()
    assert pub1 is pub2

    loc1 = await factory.get_local_session()
    loc2 = await factory.get_local_session()
    assert loc1 is loc2

    # Exercise inner double-checked lock branches when another task wins the lock
    class _ToggleClosedSession:
        def __init__(self) -> None:
            self._calls = 0

        @property
        def closed(self) -> bool:
            self._calls += 1
            return self._calls % 2 == 1

    toggle_sess = _ToggleClosedSession()
    factory._session = toggle_sess
    factory._public_session = toggle_sess
    factory._local_session = toggle_sess
    factory._loop = asyncio.get_running_loop()

    assert await factory.get_session() is toggle_sess
    assert await factory.get_public_session() is toggle_sess
    assert await factory.get_local_session() is toggle_sess

    # Reset real sessions before testing loop-change recycling & close errors
    factory._session = None
    factory._public_session = None
    factory._local_session = None
    factory._loop = None

    await factory.get_session()
    await factory.get_public_session()
    await factory.get_local_session()

    # Simulate loop change by setting _loop to another mock loop
    factory._loop = MagicMock()
    new_pub = await factory.get_public_session()
    assert not new_pub.closed

    # Simulate close errors on both session and connector
    bad_sess = MagicMock(closed=False)
    bad_sess.close = AsyncMock(side_effect=RuntimeError("sess close boom"))
    bad_conn = MagicMock(closed=False)
    bad_conn.close = AsyncMock(side_effect=RuntimeError("conn close boom"))
    factory._session = bad_sess
    factory._connector = bad_conn

    await factory.close_all()
    assert factory._session is None
    assert factory._connector is None
    HttpClientFactory.reset()


@pytest.mark.asyncio
async def test_fetch_public_url_all_branches() -> None:
    HttpClientFactory.reset()
    factory = HttpClientFactory.get_instance()

    class _FakeContent:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        async def iter_chunked(self, _size: int):
            for ch in self._chunks:
                yield ch

    class _FakeResp:
        def __init__(self, status: int, headers: dict[str, str], chunks: list[bytes]) -> None:
            self.status = status
            self.headers = headers
            self.content = _FakeContent(chunks)

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_args: object) -> bool:
            return False

    fake_session = MagicMock()

    async def _always_valid(url: str, **_kwargs: object) -> str:
        return url

    with (
        patch.object(factory, "get_public_session", AsyncMock(return_value=fake_session)),
        patch(
            "monika.infrastructure.network.http_client_factory.async_validate_request_url", side_effect=_always_valid
        ),
    ):
        # 1. Redirect without Location header returns immediately
        fake_session.get.return_value = _FakeResp(302, {"Content-Type": "text/plain"}, [])
        status, ctype, body = await factory.fetch_public_url("https://example.com/a")
        assert (status, ctype, body) == (302, "text/plain", b"")

        # 2. Redirect with Location followed by 200 OK with non-integer Content-Length
        fake_session.get.side_effect = [
            _FakeResp(301, {"Location": "/next"}, []),
            _FakeResp(200, {"Content-Length": "invalid", "Content-Type": "text/html"}, [b"hello", b" world"]),
        ]
        status, ctype, body = await factory.fetch_public_url("https://example.com/start")
        assert (status, ctype, body) == (200, "text/html", b"hello world")

        # 2b. Valid Content-Length within cap
        fake_session.get.side_effect = [
            _FakeResp(200, {"Content-Length": "5", "Content-Type": "text/plain"}, [b"hello"])
        ]
        status, ctype, body = await factory.fetch_public_url("https://example.com/ok", max_bytes=10)
        assert (status, ctype, body) == (200, "text/plain", b"hello")

        # 3. Content-Length exceeds cap -> ValueError
        fake_session.get.side_effect = [_FakeResp(200, {"Content-Length": "999"}, [])]
        with pytest.raises(ValueError, match="exceeds cap"):
            await factory.fetch_public_url("https://example.com/big", max_bytes=10)

        # 4. Streaming body exceeds cap -> ValueError
        fake_session.get.side_effect = [_FakeResp(200, {}, [b"12345", b"678901"])]
        with pytest.raises(ValueError, match="exceeded maximum allowed cap"):
            await factory.fetch_public_url("https://example.com/stream", max_bytes=10)

        # 5. Exceeded maximum redirects -> SSRFViolationError
        fake_session.get.side_effect = [
            _FakeResp(307, {"Location": "/r1"}, []),
            _FakeResp(308, {"Location": "/r2"}, []),
        ]
        with pytest.raises(SSRFViolationError, match="Exceeded maximum redirects"):
            await factory.fetch_public_url("https://example.com/loop", max_redirects=1)

        # 6. 304 without conditional cache + ConditionalHeaderCache partial header branches
        fake_session.get.side_effect = [_FakeResp(304, {"ETag": '"tag-304"'}, [])]
        status, ctype, body = await factory.fetch_public_url(
            "https://example.com/nocache304", use_conditional_cache=False
        )
        assert (status, ctype, body) == (304, "", b"")

    from monika.infrastructure.network._conditional_http import ConditionalHeaderCache

    cond_cache = ConditionalHeaderCache()
    cond_cache.store_from_response("https://example.com/only-etag", {"ETag": '"only-e"'})
    hdrs_e: dict[str, str] = {"if-none-match": '"caller"'}
    cond_cache.apply_headers("https://example.com/only-etag", hdrs_e)
    assert hdrs_e == {"if-none-match": '"caller"'}
    cond_cache.store_from_response("https://example.com/only-lm", {"Last-Modified": "Wed, 03 Jan 2024 00:00:00 GMT"})
    hdrs_lm: dict[str, str] = {}
    cond_cache.apply_headers("https://example.com/only-lm", hdrs_lm)
    assert hdrs_lm == {"If-Modified-Since": "Wed, 03 Jan 2024 00:00:00 GMT"}

    await factory.close_all()
    HttpClientFactory.reset()
