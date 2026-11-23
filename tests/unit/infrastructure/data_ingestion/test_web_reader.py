"""Unit tests for WebReader SSRF protection, body stream limit, and browser/archive fallback."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.data_ingestion.sources.web_reader import WebReader, is_prohibited_ip


def test_is_prohibited_ip():
    assert is_prohibited_ip("127.0.0.1") is True
    assert is_prohibited_ip("127.0.0.254") is True
    assert is_prohibited_ip("::1") is True
    assert is_prohibited_ip("10.0.0.1") is True
    assert is_prohibited_ip("172.16.0.1") is True
    assert is_prohibited_ip("172.31.255.255") is True
    assert is_prohibited_ip("192.168.1.1") is True
    assert is_prohibited_ip("169.254.169.254") is True
    assert is_prohibited_ip("169.254.1.1") is True
    assert is_prohibited_ip("8.8.8.8") is False
    assert is_prohibited_ip("104.26.12.31") is False


@pytest.mark.asyncio
async def test_ssrf_blocked_for_private_hosts():
    reader = WebReader()

    for blocked_url in (
        "http://127.0.0.1:8080/secret",
        "http://169.254.169.254/latest/meta-data",
        "http://192.168.1.50/admin",
    ):
        res = await reader.read_url(blocked_url)
        assert res["success"] is False
        assert "SSRF blocked" in res["error"]


@pytest.mark.asyncio
async def test_web_reader_body_stream_limit():
    """Verify responses exceeding max_body_bytes abort safely via public read_url()."""
    reader = WebReader(max_body_bytes=1024)

    async def chunk_iter(*args, **kwargs):
        yield b"A" * 800
        yield b"B" * 800

    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.headers = {}
    mock_response.content.iter_chunked = chunk_iter
    mock_response.get_encoding.return_value = "utf-8"

    with (
        patch("monika.infrastructure.data_ingestion.sources.web_reader.validate_url_ip", AsyncMock(return_value=None)),
        patch("aiohttp.ClientSession.get") as mock_get,
    ):
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_response
        mock_get.return_value = mock_ctx

        res = await reader.read_url("https://example.com/huge-file.html")
        assert res["success"] is False
        assert "exceeded" in res["error"]


@pytest.mark.asyncio
async def test_web_reader_browser_fallback_on_403_challenge():
    """Verify HTTP 403 triggers real Playwright browser fallback through public read_url()."""
    reader = WebReader(browser_fallback=True, browser_timeout_seconds=5.0)

    mock_response = MagicMock()
    mock_response.status = 403
    mock_response.reason = "Forbidden"

    mock_page = MagicMock()
    mock_page.content = AsyncMock(
        return_value="<html><title>Unblocked Article</title><body><p>Full article content after rendering.</p></body></html>"
    )
    mock_controller = MagicMock()
    mock_controller.get_or_open_page = AsyncMock(return_value=mock_page)
    mock_controller.close_session = AsyncMock(return_value=True)

    with (
        patch("monika.infrastructure.data_ingestion.sources.web_reader.validate_url_ip", AsyncMock(return_value=None)),
        patch("aiohttp.ClientSession.get") as mock_get,
        patch(
            "monika.infrastructure.data_ingestion.sources.web_reader.get_playwright_browser_controller",
            return_value=mock_controller,
        ),
    ):
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_response
        mock_get.return_value = mock_ctx

        res = await reader.read_url("https://example.com/cf-protected")
        assert res["success"] is True
        assert res["engine"] == "browser"
        assert "Full article content" in res["content"]
        assert mock_controller.get_or_open_page.await_count == 1
        assert mock_controller.close_session.await_count == 1


@pytest.mark.asyncio
async def test_web_reader_browser_fallback_on_challenge_content_in_200():
    """Verify HTTP 200 with challenge marker triggers real Playwright browser fallback."""
    reader = WebReader(browser_fallback=True, browser_timeout_seconds=5.0)
    challenge_html = (
        "<html><head><title>Just a moment...</title></head>"
        "<body><div class='cf-turnstile'>Verify you are human</div></body></html>"
    )

    async def chunk_iter(*args, **kwargs):
        yield challenge_html.encode("utf-8")

    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.headers = {}
    mock_response.content.iter_chunked = chunk_iter
    mock_response.get_encoding.return_value = "utf-8"

    mock_page = MagicMock()
    mock_page.content = AsyncMock(
        return_value="<html><title>Rendered Page</title><body><p>Rendered paragraph from market report.</p></body></html>"
    )
    mock_controller = MagicMock()
    mock_controller.get_or_open_page = AsyncMock(return_value=mock_page)
    mock_controller.close_session = AsyncMock(return_value=True)

    with (
        patch("monika.infrastructure.data_ingestion.sources.web_reader.validate_url_ip", AsyncMock(return_value=None)),
        patch("aiohttp.ClientSession.get") as mock_get,
        patch(
            "monika.infrastructure.data_ingestion.sources.web_reader.get_playwright_browser_controller",
            return_value=mock_controller,
        ),
    ):
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_response
        mock_get.return_value = mock_ctx

        res = await reader.read_url("https://example.com/turnstile-page")
        assert res["success"] is True
        assert res["engine"] == "browser"
        assert "Rendered paragraph" in res["content"]
        assert mock_controller.close_session.await_count == 1


@pytest.mark.asyncio
async def test_web_reader_browser_fallback_disabled_and_graceful_failure():
    """Verify browser_fallback=False and Playwright failure both fail safely returning HTTP 403."""
    mock_response = MagicMock()
    mock_response.status = 403
    mock_response.reason = "Forbidden"

    mock_controller_fail = MagicMock()
    mock_controller_fail.get_or_open_page = AsyncMock(side_effect=RuntimeError("browser crash"))
    mock_controller_fail.close_session = AsyncMock(return_value=True)

    with (
        patch("monika.infrastructure.data_ingestion.sources.web_reader.validate_url_ip", AsyncMock(return_value=None)),
        patch("aiohttp.ClientSession.get") as mock_get,
        patch(
            "monika.infrastructure.data_ingestion.sources.web_reader.get_playwright_browser_controller",
            return_value=mock_controller_fail,
        ),
    ):
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_response
        mock_get.return_value = mock_ctx

        # 1. Disabled -> browser controller never invoked
        disabled_reader = WebReader(browser_fallback=False)
        res_disabled = await disabled_reader.read_url("https://example.com/blocked")
        assert res_disabled["success"] is False
        assert "HTTP 403" in res_disabled["error"]
        assert mock_controller_fail.get_or_open_page.await_count == 0

        # 2. Enabled but Playwright throws -> session still closed and HTTP 403 returned gracefully
        fallback_reader = WebReader(browser_fallback=True, browser_timeout_seconds=5.0)
        res_graceful = await fallback_reader.read_url("https://example.com/blocked")
        assert res_graceful["success"] is False
        assert "HTTP 403" in res_graceful["error"]
        assert mock_controller_fail.close_session.await_count == 1


@pytest.mark.asyncio
async def test_web_reader_wayback_enforces_max_body_bytes_via_read_url():
    """Verify archive fallback triggered through public read_url() rejects oversized Wayback responses."""
    reader = WebReader(max_body_bytes=512, browser_fallback=True, allow_wayback_fallback=True)
    challenge_html = "<html><head><title>Just a moment...</title></head><body>cf-turnstile</body></html>"

    async def challenge_iter(*args, **kwargs):
        yield challenge_html.encode("utf-8")

    async def oversized_iter(*args, **kwargs):
        yield b"X" * 1024

    primary_resp = MagicMock()
    primary_resp.status = 200
    primary_resp.headers = {}
    primary_resp.content.iter_chunked = challenge_iter
    primary_resp.get_encoding.return_value = "utf-8"

    archive_resp = MagicMock()
    archive_resp.status = 200
    archive_resp.headers = {}
    archive_resp.content.iter_chunked = oversized_iter
    archive_resp.get_encoding.return_value = "utf-8"

    ctx_primary = AsyncMock()
    ctx_primary.__aenter__.return_value = primary_resp
    ctx_archive = AsyncMock()
    ctx_archive.__aenter__.return_value = archive_resp

    mock_controller = MagicMock()
    mock_controller.get_or_open_page = AsyncMock(return_value=None)
    mock_controller.close_session = AsyncMock(return_value=True)

    with (
        patch("monika.infrastructure.data_ingestion.sources.web_reader.validate_url_ip", AsyncMock(return_value=None)),
        patch("aiohttp.ClientSession.get", side_effect=[ctx_primary, ctx_archive]),
        patch(
            "monika.infrastructure.data_ingestion.sources.web_reader.get_playwright_browser_controller",
            return_value=mock_controller,
        ),
    ):
        res = await reader.read_url("https://example.com/large")
        # Oversized archive is rejected, leaving primary minimal extraction without archive override
        assert res["engine"] == "http"
        assert len(res["content"]) < 512
