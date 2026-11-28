"""Unit and local-proxy SSRF tests for CurlCffiClient."""

from __future__ import annotations

import pytest

from monika.core.security.ssrf_guard import SSRFViolationError
from monika.infrastructure.network.curl_cffi_client import CurlCffiClient


class _FakeCurlResp:
    def __init__(
        self,
        status_code: int,
        headers: dict[str, str],
        chunks: list[bytes],
    ) -> None:
        self.status_code = status_code
        self.headers = headers
        self._chunks = chunks
        self.closed = False

    def iter_content(self, chunk_size: int = 65536):
        yield from self._chunks

    def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_curl_cffi_client_ssrf_blocks_loopback_and_redirects() -> None:
    client = CurlCffiClient()
    async with client:
        assert client._proxy is not None
        assert client._proxy.port > 0
        for bad_url in (
            "http://127.0.0.1/admin",
            "http://localhost/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
        ):
            with pytest.raises(SSRFViolationError):
                await client.fetch_public_url(bad_url)
    assert client._proxy is None


@pytest.mark.asyncio
async def test_curl_cffi_client_proxy_routing_redirects_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_proxies: list[tuple[str, object, bool]] = []
    responses: list[_FakeCurlResp] = [
        _FakeCurlResp(301, {"Location": "/final", "Content-Type": "text/plain"}, []),
        _FakeCurlResp(200, {"Content-Type": "text/html", "Content-Length": "11"}, [b"", b"hello ", b"world"]),
    ]

    class _FakeSession:
        def __init__(self, **kw: object) -> None:
            seen_proxies.append((str(kw.get("proxy")), kw.get("proxy_auth"), bool(kw.get("trust_env"))))
            self._resp_iter = iter(responses)

        def __enter__(self) -> _FakeSession:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def get(self, url: str, **_kw: object) -> _FakeCurlResp:
            return responses.pop(0)

    async def _allow_public(url: str, **_kw: object) -> str:
        if "127.0.0.1" in url:
            raise SSRFViolationError("loopback blocked")
        return url

    monkeypatch.setattr("monika.infrastructure.network.curl_cffi_client.CurlSession", _FakeSession)
    monkeypatch.setattr(
        "monika.infrastructure.network.curl_cffi_client.async_validate_request_url",
        _allow_public,
    )

    client = CurlCffiClient()
    status, ctype, body = await client.fetch_public_url("https://example.com/start")
    assert (status, ctype, body) == (200, "text/html", b"hello world")
    assert len(seen_proxies) == 2
    assert all(p[0].startswith("http://127.0.0.1:") and p[1] is not None and p[2] is False for p in seen_proxies)

    # Loop-changed / stopped proxy restarts cleanly
    assert client._proxy is not None
    await client._proxy.stop()
    proxy_restarted = await client._ensure_proxy()
    assert proxy_restarted.port > 0
    await client.close()

    # Empty redirect Location returns immediately
    responses.extend([_FakeCurlResp(302, {"Content-Type": "text/plain"}, [])])
    st302, _, b302 = await client.fetch_public_url("https://example.com/noloc")
    assert (st302, b302) == (302, b"")

    # Exceeded max_redirects raises SSRFViolationError
    responses.extend(
        [
            _FakeCurlResp(307, {"Location": "/r1"}, []),
            _FakeCurlResp(308, {"Location": "/r2"}, []),
        ]
    )
    with pytest.raises(SSRFViolationError, match="Exceeded maximum redirects"):
        await client.fetch_public_url("https://example.com/loop", max_redirects=1)

    # Redirect targeting loopback raises SSRFViolationError
    responses.extend([_FakeCurlResp(302, {"Location": "http://127.0.0.1/secret"}, [])])
    with pytest.raises(SSRFViolationError, match="loopback"):
        await client.fetch_public_url("https://example.com/redir-ssrf")

    # Content-Length header exceeding cap + malformed Content-Length + streaming cap
    responses.extend([_FakeCurlResp(200, {"Content-Length": "999"}, [])])
    with pytest.raises(ValueError, match="exceeds cap"):
        await client.fetch_public_url("https://example.com/big-hdr", max_bytes=10)

    responses.extend([_FakeCurlResp(200, {"Content-Length": "not-an-int"}, [b"abc"])])
    st_badlen, _, b_badlen = await client.fetch_public_url("https://example.com/bad-hdr", max_bytes=10)
    assert (st_badlen, b_badlen) == (200, b"abc")

    responses.extend([_FakeCurlResp(200, {}, [b"123456", b"78901"])])
    with pytest.raises(ValueError, match="exceeded maximum allowed cap"):
        await client.fetch_public_url("https://example.com/big-stream", max_bytes=10)

    await client.close()
    await client.close()
