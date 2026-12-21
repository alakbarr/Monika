"""Full statement and branch coverage tests for infrastructure.browser."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.security.ssrf_guard import SSRFViolationError
import monika.infrastructure.browser.playwright_controller as pc_mod
from monika.infrastructure.browser import (
    BrowserSessionError,
    PlaywrightBrowserController,
    PlaywrightUnavailableError,
    get_playwright_browser_controller,
)
from monika.infrastructure.browser.ssrf_proxy import SSRFEnforcingProxy, resolve_and_validate_host


@pytest.mark.asyncio
async def test_playwright_controller_full_branches() -> None:
    # _validate_browser_url empty rejected
    with pytest.raises(BrowserSessionError, match="Empty browser navigation URL"):
        await pc_mod._validate_browser_url("   ")

    # _ssrf_route_guard: non-http scheme, SSRFViolationError, and allowed
    route_non_http = MagicMock()
    route_non_http.request.url = "file:///etc/passwd"
    route_non_http.abort = AsyncMock()
    await pc_mod._ssrf_route_guard(route_non_http)
    route_non_http.abort.assert_awaited_once_with("blockedbyclient")

    route_ssrf = MagicMock()
    route_ssrf.request.url = "https://127.0.0.1/secret"
    route_ssrf.abort = AsyncMock()
    with patch.object(pc_mod, "async_validate_request_url", AsyncMock(side_effect=SSRFViolationError("private"))):
        await pc_mod._ssrf_route_guard(route_ssrf)
    route_ssrf.abort.assert_awaited_once_with("blockedbyclient")

    route_ok = MagicMock()
    route_ok.request.url = "https://example.com/ok"
    route_ok.continue_ = AsyncMock()
    with patch.object(pc_mod, "async_validate_request_url", AsyncMock(return_value="https://example.com/ok")):
        await pc_mod._ssrf_route_guard(route_ok)
    route_ok.continue_.assert_awaited_once()

    controller = PlaywrightBrowserController()
    # Missing session click/type_text/get_snapshot/close_session
    with pytest.raises(PlaywrightUnavailableError):
        await controller.click("missing", "e1")
    with pytest.raises(PlaywrightUnavailableError):
        await controller.type_text("missing", "e1", "abc")
    assert await controller.get_snapshot("missing") is None
    assert await controller.close_session("missing") is False

    # ImportError when playwright is missing
    with patch("importlib.import_module", side_effect=ImportError("no playwright")):
        with pytest.raises(PlaywrightUnavailableError, match="Playwright is required"):
            await controller._ensure_browser()

    # Mock Playwright driver & browser lifecycle (including disconnected browser & close errors)
    mock_page = MagicMock()
    mock_page.url = "https://example.com/app"
    mock_page.goto = AsyncMock()
    mock_page.click = AsyncMock()
    mock_page.fill = AsyncMock()
    mock_page.title = AsyncMock(return_value="App")
    mock_page.inner_text = AsyncMock(return_value="Body text")
    mock_page.evaluate = MagicMock(
        return_value=[
            "skip-non-dict",
            {"tag": "button", "label": "Submit", "selector": "#submit"},
            {"tag": "input"},
        ]
    )

    mock_context = MagicMock()
    del mock_context.route  # exercise hasattr(context, "route") == False branch
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.close = AsyncMock(side_effect=RuntimeError("ctx close err"))

    mock_browser = MagicMock()
    mock_browser.is_connected = MagicMock(return_value=True)
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock(side_effect=RuntimeError("browser close err"))

    mock_pw_driver = MagicMock()
    mock_pw_driver.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_pw_driver.stop = AsyncMock(side_effect=RuntimeError("pw stop err"))

    mock_pw_mod = MagicMock()
    mock_pw_mod.async_playwright = MagicMock(return_value=MagicMock(start=AsyncMock(return_value=mock_pw_driver)))

    with (
        patch.object(pc_mod, "async_validate_request_url", AsyncMock(return_value="https://example.com/app")),
        patch("importlib.import_module", return_value=mock_pw_mod),
    ):
        # Open page with url=None -> skips goto, reuses existing page on second call
        p1 = await controller.get_or_open_page("s0", url=None)
        assert p1 is mock_page
        assert await controller.get_or_open_page("s0", url=None) is mock_page

        # Re-ensure browser when connected returns same browser; when disconnected resets & relaunches
        assert await controller._ensure_browser() is mock_browser
        mock_browser.is_connected.return_value = False
        assert await controller._ensure_browser() is mock_browser
        mock_browser.is_connected.return_value = True

        # Re-add s0 after reset, navigate, snapshot, click, type_text, resolve_selector
        snap = await controller.navigate("s0", "https://example.com/app")
        assert snap.interactive_elements_count == 2
        assert controller.resolve_selector("s0", "#direct") == "#direct"
        assert controller.resolve_selector("s0", "@e1") == "#submit"
        assert controller.resolve_selector("s0", "e99") == "[data-monika-aria-ref='e99']"
        assert await controller.click("s0", "@e1") is True
        assert await controller.type_text("s0", "e2", "hello") is True
        snap2 = await controller.get_snapshot("s0")
        assert snap2 is not None

        # _extract_aria_refs edge branches: evaluate raises, returns non-list, no evaluate attr
        mock_page.evaluate = AsyncMock(side_effect=RuntimeError("eval boom"))
        assert await controller._extract_aria_refs("s0", mock_page) == []
        mock_page.evaluate = AsyncMock(return_value="not-a-list")
        assert await controller._extract_aria_refs("s0", mock_page) == []

        minimal_page = object()
        assert await controller._extract_aria_refs("s0", minimal_page) == []
        minimal_snap = await controller._build_snapshot("s0", minimal_page, default_url="https://fallback")
        assert minimal_snap.url == "https://fallback"

        # Evict oldest session when _MAX_SESSIONS reached
        for i in range(1, 17):
            await controller.get_or_open_page(f"s_{i}")
        assert len(controller._pages) == 16

    await controller.close()

    # Singleton helper
    pc_mod._GLOBAL_PLAYWRIGHT_CONTROLLER = None
    c1 = get_playwright_browser_controller()
    c2 = get_playwright_browser_controller()
    assert c1 is c2
    await c1.close()
    pc_mod._GLOBAL_PLAYWRIGHT_CONTROLLER = None


@pytest.mark.asyncio
async def test_ssrf_proxy_resolution_and_helpers() -> None:
    # Disallowed port
    with pytest.raises(PermissionError, match="disallowed port"):
        await resolve_and_validate_host("example.com", 22)

    # Loopback hostname
    with pytest.raises(PermissionError, match="blocked loopback hostname"):
        await resolve_and_validate_host("localhost", 80)

    # SSRFViolationError -> PermissionError
    with patch(
        "monika.infrastructure.browser.ssrf_proxy.async_resolve_and_validate_ips",
        AsyncMock(side_effect=SSRFViolationError("blocked")),
    ):
        with pytest.raises(PermissionError, match="private/reserved"):
            await resolve_and_validate_host("internal.local", 80)

    # Empty resolution -> ConnectionError
    with patch(
        "monika.infrastructure.browser.ssrf_proxy.async_resolve_and_validate_ips",
        AsyncMock(return_value=[]),
    ):
        with pytest.raises(ConnectionError, match="No valid IP"):
            await resolve_and_validate_host("empty.example", 80)

    # Valid resolution -> returns (ip, port)
    with patch(
        "monika.infrastructure.browser.ssrf_proxy.async_resolve_and_validate_ips",
        AsyncMock(return_value=[{"host": "93.184.216.34"}]),
    ):
        assert await resolve_and_validate_host("example.com", 443) == ("93.184.216.34", 443)

    proxy = SSRFEnforcingProxy(require_auth=False, allowed_ports={80, 443})
    assert proxy._check_proxy_auth({}) is True
    await proxy.stop()  # stop when not started

    p_auth = SSRFEnforcingProxy(require_auth=True)
    assert p_auth._check_proxy_auth({}) is False
    assert p_auth._check_proxy_auth({"proxy-authorization": "Basic !!!invalid!!!"}) is False
    token = base64.b64encode(f"{p_auth.username}:{p_auth.password}".encode("utf-8")).decode("ascii")
    assert p_auth._check_proxy_auth({"proxy-authorization": f"Basic {token}"}) is True

    port = await p_auth.start()
    assert await p_auth.start() == port
    assert p_auth.proxy_url == f"http://127.0.0.1:{port}"
    await p_auth.stop()


async def _send_raw_to_proxy(port: int, payload: bytes, *, send_eof: bool = False) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(payload)
        await writer.drain()
        if send_eof and writer.can_write_eof():
            writer.write_eof()
        chunks: list[bytes] = []
        while True:
            try:
                data = await asyncio.wait_for(reader.read(4096), timeout=3.0)
            except ConnectionResetError:
                break
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks)
    finally:
        writer.close()


@pytest.mark.asyncio
async def test_ssrf_proxy_http_smuggling_connect_and_forwarding(caplog: pytest.LogCaptureFixture) -> None:
    proxy = SSRFEnforcingProxy(require_auth=True, allowed_ports={80, 443})
    port = await proxy.start()
    token = base64.b64encode(f"{proxy.username}:{proxy.password}".encode("utf-8")).decode("ascii")
    auth_hdr = f"Proxy-Authorization: Basic {token}\r\n"

    try:
        # 1. Semaphore locked -> 503 (+ send error / close error coverage)
        proxy._conn_semaphore = asyncio.Semaphore(0)
        resp_503 = await _send_raw_to_proxy(port, b"GET http://example.com/ HTTP/1.1\r\n\r\n")
        assert b"503 Service Unavailable" in resp_503

        # Direct call when _send_status & close raise inside locked branch
        bad_writer = MagicMock()
        bad_writer.write.side_effect = RuntimeError("w fail")
        bad_writer.close.side_effect = RuntimeError("c fail")
        await proxy._handle_client(MagicMock(), bad_writer)

        proxy._conn_semaphore = asyncio.Semaphore(64)

        # 2. Malformed requests & smuggling rejections
        r_empty = await _send_raw_to_proxy(port, b"\r\n\r\n")
        assert r_empty == b""

        r_bad_line = await _send_raw_to_proxy(port, b"INVALID\r\n\r\n")
        assert b"400 Bad Request" in r_bad_line

        r_bad_hdr = await _send_raw_to_proxy(port, b"GET http://example.com/ HTTP/1.1\r\nBadHeader\r\n\r\n")
        assert b"400 Bad Request" in r_bad_hdr

        r_cl_cl = await _send_raw_to_proxy(
            port, b"POST http://example.com/ HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\n"
        )
        assert b"400 Bad Request" in r_cl_cl

        r_te_cl = await _send_raw_to_proxy(
            port,
            b"POST http://example.com/ HTTP/1.1\r\nTransfer-Encoding: chunked\r\nContent-Length: 1\r\n\r\n",
        )
        assert b"400 Bad Request" in r_te_cl

        r_407 = await _send_raw_to_proxy(port, b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
        assert b"407 Proxy Authentication Required" in r_407

        # Oversized headers (> 64KB) -> 431 (both LimitOverrunError and head_bytes > _MAX_HEAD_BYTES)
        big_hdr = b"X-Pad: " + b"a" * 70000 + b"\r\n"
        r_431 = await _send_raw_to_proxy(port, b"GET http://example.com/ HTTP/1.1\r\n" + big_hdr + b"\r\n")
        assert b"431 Request Header Fields Too Large" in r_431

        # 3. CONNECT validation failures
        for bad_target in ("user@example.com:443", "example.com:badport", "example.com:0"):
            r_conn_bad = await _send_raw_to_proxy(port, f"CONNECT {bad_target} HTTP/1.1\r\n{auth_hdr}\r\n".encode())
            assert b"400 Bad Request" in r_conn_bad

        # 4. Plain HTTP validation failures
        r_403 = await _send_raw_to_proxy(port, f"GET https://example.com/ HTTP/1.1\r\n{auth_hdr}\r\n".encode())
        assert b"403 Forbidden" in r_403

        for bad_http in (
            "http://u:p@example.com/",
            "http://example.com:badport/",
            "http://example.com:0/",
        ):
            r_h_bad = await _send_raw_to_proxy(port, f"GET {bad_http} HTTP/1.1\r\n{auth_hdr}\r\n".encode())
            assert b"400 Bad Request" in r_h_bad

        with patch(
            "monika.infrastructure.browser.ssrf_proxy.resolve_and_validate_host",
            AsyncMock(return_value=("93.184.216.34", 80)),
        ):
            r_neg_cl = await _send_raw_to_proxy(
                port, f"POST http://example.com/ HTTP/1.1\r\n{auth_hdr}Content-Length: -1\r\n\r\n".encode()
            )
            assert b"400 Bad Request" in r_neg_cl

            r_te_501 = await _send_raw_to_proxy(
                port, f"POST http://example.com/ HTTP/1.1\r\n{auth_hdr}Transfer-Encoding: gzip\r\n\r\n".encode()
            )
            assert b"501 Not Implemented" in r_te_501

            r_big_cl = await _send_raw_to_proxy(
                port, f"POST http://example.com/ HTTP/1.1\r\n{auth_hdr}Content-Length: 99999999\r\n\r\n".encode()
            )
            assert b"413 Payload Too Large" in r_big_cl

            r_trunc_cl = await _send_raw_to_proxy(
                port,
                f"POST http://example.com/ HTTP/1.1\r\n{auth_hdr}Content-Length: 10\r\n\r\nhi".encode(),
                send_eof=True,
            )
            assert b"400 Bad Request" in r_trunc_cl

            # Chunked body errors: negative chunk, truncated, overflow, bad CRLF
            for chunk_payload in (
                b"",
                b"-1\r\n",
                b"300000\r\n",
                b"2\r\nabXX",
            ):
                r_ch_err = await _send_raw_to_proxy(
                    port,
                    f"POST http://example.com/ HTTP/1.1\r\n{auth_hdr}Transfer-Encoding: chunked\r\n\r\n".encode()
                    + chunk_payload,
                    send_eof=True,
                )
                assert b"400 Bad Request" in r_ch_err or b"413 Payload Too Large" in r_ch_err

        # 5. Successful CONNECT & HTTP forwarding against a local echo/HTTP server
        received_http: list[bytes] = []

        async def _fake_remote(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            data = await r.read(4096)
            received_http.append(data)
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await w.drain()
            w.close()

        remote_srv = await asyncio.start_server(_fake_remote, "127.0.0.1", 0)
        remote_port = int(remote_srv.sockets[0].getsockname()[1])

        try:
            with patch(
                "monika.infrastructure.browser.ssrf_proxy.resolve_and_validate_host",
                AsyncMock(return_value=("127.0.0.1", remote_port)),
            ):
                # CONNECT tunnel
                r_conn_ok = await _send_raw_to_proxy(
                    port, f"CONNECT example.com:443 HTTP/1.1\r\n{auth_hdr}\r\nping".encode(), send_eof=True
                )
                assert b"200 Connection Established" in r_conn_ok

                # Plain HTTP POST with chunked encoding, trailer, query, IPv6 host, and Connection hop-by-hop strip
                r_post_ok = await _send_raw_to_proxy(
                    port,
                    (
                        f"POST http://[2001:4860:4860::8888]:80/q?x=1 HTTP/1.1\r\n"
                        f"{auth_hdr}"
                        f"Connection: X-Hop\r\n"
                        f"X-Hop: secret\r\n"
                        f"X-Keep: yes\r\n"
                        f"Transfer-Encoding: chunked\r\n\r\n"
                        f"5;ext=1\r\nhello\r\n0\r\nX-Trailer: 1\r\n\r\n"
                    ).encode(),
                )
                assert b"200 OK" in r_post_ok
                assert any(b"X-Keep: yes" in msg and b"X-Hop" not in msg for msg in received_http)

                # Plain HTTP POST with Content-Length: 0 and Content-Length: 3
                r_cl0 = await _send_raw_to_proxy(
                    port, f"POST http://example.com/ HTTP/1.1\r\n{auth_hdr}Content-Length: 0\r\n\r\n".encode()
                )
                assert b"200 OK" in r_cl0

                r_cl3 = await _send_raw_to_proxy(
                    port, f"POST http://example.com/ HTTP/1.1\r\n{auth_hdr}Content-Length: 3\r\n\r\nabc".encode()
                )
                assert b"200 OK" in r_cl3

                r_get_nobody = await _send_raw_to_proxy(
                    port, f"GET http://example.com/ HTTP/1.1\r\n{auth_hdr}\r\n".encode()
                )
                assert b"200 OK" in r_get_nobody

            # Upstream connection failure -> 502 Bad Gateway
            orig_open_conn = asyncio.open_connection

            async def _open_conn_fail_remote(host: str, p: int, *args: object, **kwargs: object):
                if p == remote_port:
                    raise OSError("connect refused")
                return await orig_open_conn(host, p, *args, **kwargs)

            with (
                patch(
                    "monika.infrastructure.browser.ssrf_proxy.resolve_and_validate_host",
                    AsyncMock(return_value=("127.0.0.1", remote_port)),
                ),
                patch("asyncio.open_connection", side_effect=_open_conn_fail_remote),
            ):
                r_502 = await _send_raw_to_proxy(port, f"GET http://example.com/ HTTP/1.1\r\n{auth_hdr}\r\n".encode())
                assert b"502 Bad Gateway" in r_502
        finally:
            remote_srv.close()
            await remote_srv.wait_closed()

        # Direct unit test for _MAX_HEAD_BYTES > limit & error-reply exception swallows
        fake_reader = MagicMock()
        fake_reader.readuntil = AsyncMock(return_value=b"A" * (65 * 1024))
        fake_writer = MagicMock()
        fake_writer.write = MagicMock()
        fake_writer.drain = AsyncMock()
        fake_writer.close = MagicMock()
        await proxy._handle_client_inner(fake_reader, fake_writer)

        # Error swallows on PermissionError / LimitOverrunError / Exception when client_writer raises
        err_writer = MagicMock()
        err_writer.write.side_effect = RuntimeError("write broken")
        err_writer.close.side_effect = RuntimeError("close broken")

        fake_reader.readuntil = AsyncMock(side_effect=PermissionError("denied"))
        await proxy._handle_client_inner(fake_reader, err_writer)

        fake_reader.readuntil = AsyncMock(side_effect=asyncio.LimitOverrunError("too big", 10))
        await proxy._handle_client_inner(fake_reader, err_writer)

        fake_reader.readuntil = AsyncMock(side_effect=RuntimeError("boom"))
        await proxy._handle_client_inner(fake_reader, err_writer)

        # Normal peer disconnect errors log at DEBUG and never write 502 Bad Gateway
        no_502_writer = MagicMock()
        no_502_writer.write = MagicMock()
        no_502_writer.drain = AsyncMock()
        no_502_writer.close = MagicMock()
        with caplog.at_level(logging.DEBUG, logger="TradingAgent.Infrastructure.Browser.SSRFProxy"):
            caplog.clear()
            fake_reader.readuntil = AsyncMock(side_effect=asyncio.IncompleteReadError(b"", 10))
            await proxy._handle_client_inner(fake_reader, no_502_writer)
            fake_reader.readuntil = AsyncMock(side_effect=ConnectionResetError("peer reset"))
            await proxy._handle_client_inner(fake_reader, no_502_writer)
        no_502_writer.write.assert_not_called()
        debug_msgs = [r for r in caplog.records if "Peer closed connection before request completed" in r.message]
        assert len(debug_msgs) == 2
        assert all(r.levelno == logging.DEBUG for r in debug_msgs)

        # _read_bounded_fixed_body(0) & remote_writer.close() error inside finally
        assert await proxy._read_bounded_fixed_body(MagicMock(), 0) == b""
        bad_rem_w = MagicMock()
        bad_rem_w.close.side_effect = RuntimeError("rem close err")
        bad_rem_w.write = MagicMock()
        bad_rem_w.drain = AsyncMock(side_effect=RuntimeError("drain err"))
        ok_req = f"GET http://example.com/ HTTP/1.1\r\n{auth_hdr}\r\n".encode()
        r_sim = MagicMock()
        r_sim.readuntil = AsyncMock(return_value=ok_req)
        with (
            patch(
                "monika.infrastructure.browser.ssrf_proxy.resolve_and_validate_host",
                AsyncMock(return_value=("127.0.0.1", 80)),
            ),
            patch("asyncio.open_connection", AsyncMock(return_value=(MagicMock(), bad_rem_w))),
        ):
            await proxy._handle_client_inner(r_sim, err_writer)

        # _pipe error swallow on close
        bad_pipe_reader = MagicMock()
        bad_pipe_reader.read = AsyncMock(side_effect=RuntimeError("read err"))
        bad_pipe_writer = MagicMock()
        bad_pipe_writer.close.side_effect = RuntimeError("close err")
        await proxy._pipe(bad_pipe_reader, bad_pipe_writer)
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_ssrf_pinning_resolver_stealth_helpers_and_wave2_controller_full_coverage(tmp_path) -> None:
    from monika.core.security.ssrf_guard import SSRFPinningResolver
    from monika.infrastructure.browser import stealth_helpers

    # 1. resolve_and_validate_host with SSRFPinningResolver + caching + non-caching errors
    call_cnt = {"n": 0}

    async def _fake_resolve(host: str, port: int = 80, family: int = 0):
        call_cnt["n"] += 1
        if host == "bad.local":
            raise SSRFViolationError("private")
        return [{"host": "93.184.216.34"}]

    resolver = SSRFPinningResolver(cache_ttl_seconds=60.0)
    with patch("monika.core.security.ssrf_guard.async_resolve_and_validate_ips", side_effect=_fake_resolve):
        assert await resolve_and_validate_host("example.com", 443, resolver=resolver) == ("93.184.216.34", 443)
        assert await resolve_and_validate_host("example.com", 443, resolver=resolver) == ("93.184.216.34", 443)
        assert call_cnt["n"] == 1
        for _ in range(2):
            with pytest.raises(PermissionError, match="private/reserved"):
                await resolve_and_validate_host("bad.local", 80, resolver=resolver)
        assert call_cnt["n"] == 3  # errors never cached!

    # 2. stealth_helpers full branch coverage
    assert stealth_helpers.should_abort_resource_type("IMAGE", frozenset({"image", "font"})) is True
    assert stealth_helpers.should_abort_resource_type("document", frozenset({"image"})) is False

    mock_pw = MagicMock()
    mock_pw.chromium.launch = AsyncMock(side_effect=[RuntimeError("no chrome"), RuntimeError("no edge"), "chromium_br"])
    br_ok = await stealth_helpers.launch_browser_with_stealth_fallback(
        mock_pw, proxy_config={"server": "http://127.0.0.1:9999"}
    )
    assert br_ok == "chromium_br"

    mock_pw.chromium.launch = AsyncMock(side_effect=["only_chrome", "only_chromium"])
    assert (await stealth_helpers.launch_browser_with_stealth_fallback(mock_pw, tier_mode="chrome")) == "only_chrome"
    assert (
        await stealth_helpers.launch_browser_with_stealth_fallback(mock_pw, tier_mode="chromium")
    ) == "only_chromium"

    mock_pw.chromium.launch = AsyncMock(side_effect=RuntimeError("all failed"))
    with pytest.raises(RuntimeError, match="all failed"):
        await stealth_helpers.launch_browser_with_stealth_fallback(mock_pw)

    assert stealth_helpers.normalize_playwright_cookies(None) == []
    assert stealth_helpers.normalize_playwright_cookies("bad-type") == []
    dict_cookies = stealth_helpers.normalize_playwright_cookies({"": "skip", "tok": None, "sid": "1"})
    assert len(dict_cookies) == 2 and dict_cookies[0]["value"] == "" and dict_cookies[1]["domain"] == ".x.com"
    list_cookies = stealth_helpers.normalize_playwright_cookies(
        [
            "not-dict",
            {"name": ""},
            {"name": "c1", "value": "v1", "httpOnly": True, "sameSite": "strict"},
            {"name": "c2", "value": None, "domain": ".y.com", "sameSite": "bad_val"},
        ],
        default_domain=".example.com",
    )
    assert len(list_cookies) == 2
    assert list_cookies[0]["sameSite"] == "Strict" and list_cookies[0]["domain"] == ".example.com"
    assert "sameSite" not in list_cookies[1] and list_cookies[1]["value"] == ""

    assert await stealth_helpers._await_coro(AsyncMock(return_value=42)) == 42
    assert stealth_helpers.run_coro_sync(AsyncMock(return_value=99)) == 99

    # 3. _guarded_context_route branches
    r_bad_scheme = MagicMock(request=MagicMock(url="ftp://x", resource_type="document"), abort=AsyncMock())
    await pc_mod._guarded_context_route(r_bad_scheme, pc_mod.DEFAULT_BLOCK_TYPES)
    r_bad_scheme.abort.assert_awaited_once_with("blockedbyclient")

    r_ssrf = MagicMock(request=MagicMock(url="http://127.0.0.1/", resource_type="document"), abort=AsyncMock())
    with patch.object(pc_mod, "async_validate_request_url", AsyncMock(side_effect=SSRFViolationError("blocked"))):
        await pc_mod._guarded_context_route(r_ssrf, pc_mod.DEFAULT_BLOCK_TYPES)
    r_ssrf.abort.assert_awaited_once_with("blockedbyclient")

    r_heavy = MagicMock(
        request=MagicMock(url="https://cdn.example.com/a.png", resource_type="image"), abort=AsyncMock()
    )
    with patch.object(pc_mod, "async_validate_request_url", AsyncMock(return_value="https://cdn.example.com/a.png")):
        await pc_mod._guarded_context_route(r_heavy, pc_mod.DEFAULT_BLOCK_TYPES)
    r_heavy.abort.assert_awaited_once_with("blockedbyclient")

    r_allow = MagicMock(request=MagicMock(url="https://example.com/", resource_type="document"), continue_=AsyncMock())
    with patch.object(pc_mod, "async_validate_request_url", AsyncMock(return_value="https://example.com/")):
        await pc_mod._guarded_context_route(r_allow, pc_mod.DEFAULT_BLOCK_TYPES)
    r_allow.continue_.assert_awaited_once()

    # 4. PlaywrightBrowserController priority acquire_browser, cancellation handoff, fetch_page, extract, screenshot, prune_idle, launch failure
    ctrl = PlaywrightBrowserController(idle_ttl_seconds=0.05)
    assert ctrl._get_browser_semaphore() is not None
    assert await ctrl.prune_idle() is False  # _browser is None

    fail_pw = MagicMock()
    fail_pw.stop = AsyncMock(side_effect=RuntimeError("stop fail"))
    fail_pw_mod = MagicMock(async_playwright=MagicMock(return_value=MagicMock(start=AsyncMock(return_value=fail_pw))))
    with (
        patch("importlib.import_module", return_value=fail_pw_mod),
        patch.object(pc_mod, "launch_browser_with_stealth_fallback", AsyncMock(side_effect=RuntimeError("launch err"))),
        patch.object(pc_mod, "snapshot_child_pids", return_value=set()),
        patch.object(pc_mod, "track_and_confine_new_children", return_value=(111, [222])),
        patch.object(pc_mod, "release_confined_processes") as mock_rel,
    ):
        with pytest.raises(RuntimeError, match="launch err"):
            await ctrl._ensure_browser()
        mock_rel.assert_called_once_with(111, [222])
    await ctrl.close()

    # Priority ordering + cancellation while waiting + waiter already-done cancellation handoff
    ctrl_p = PlaywrightBrowserController(idle_ttl_seconds=0.02)
    fake_page = MagicMock()
    fake_page.url = "https://example.com"
    fake_page.goto = AsyncMock()
    fake_page.wait_for_selector = AsyncMock()
    fake_page.content = AsyncMock(return_value="<html>ok</html>")
    fake_page.inner_text = AsyncMock(return_value="body")
    fake_page.screenshot = AsyncMock()
    loc_mock = MagicMock(first=MagicMock(inner_text=AsyncMock(return_value="loc txt")))
    fake_page.locator = MagicMock(return_value=loc_mock)

    captured_routes: list[object] = []

    async def _fake_route(_pat: str, handler: object) -> None:
        captured_routes.append(handler)

    fake_ctx = MagicMock()
    fake_ctx.add_init_script = AsyncMock()
    fake_ctx.add_cookies = AsyncMock()
    fake_ctx.clear_cookies = AsyncMock(side_effect=RuntimeError("clr err"))
    fake_ctx.route = AsyncMock(side_effect=_fake_route)
    fake_ctx.new_page = AsyncMock(return_value=fake_page)
    fake_ctx.close = AsyncMock(side_effect=RuntimeError("ctx err"))
    fake_page.context = fake_ctx

    fake_br = MagicMock(
        is_connected=MagicMock(return_value=True), new_context=AsyncMock(return_value=fake_ctx), close=AsyncMock()
    )
    ok_pw = MagicMock(stop=AsyncMock())
    ok_pw_mod = MagicMock(async_playwright=MagicMock(return_value=MagicMock(start=AsyncMock(return_value=ok_pw))))

    with (
        patch("importlib.import_module", return_value=ok_pw_mod),
        patch.object(pc_mod, "launch_browser_with_stealth_fallback", AsyncMock(return_value=fake_br)),
        patch.object(pc_mod, "snapshot_child_pids", return_value=set()),
        patch.object(pc_mod, "track_and_confine_new_children", return_value=(10, [20])),
        patch.object(pc_mod, "release_confined_processes"),
        patch.object(pc_mod, "async_validate_request_url", AsyncMock(return_value="https://example.com")),
    ):
        order: list[str] = []
        holder_entered = asyncio.Event()
        holder_release = asyncio.Event()

        async def _holder() -> None:
            async with ctrl_p.acquire_browser(priority="normal"):
                holder_entered.set()
                await holder_release.wait()
                order.append("holder")

        async def _normal_waiter(name: str) -> None:
            async with ctrl_p.acquire_browser(priority="normal"):
                order.append(name)

        async def _critical_waiter() -> None:
            async with ctrl_p.acquire_browser(priority="release_critical"):
                order.append("critical")

        t_hold = asyncio.create_task(_holder())
        await holder_entered.wait()
        t_norm1 = asyncio.create_task(_normal_waiter("norm1"))
        t_norm_cancel = asyncio.create_task(_normal_waiter("cancel"))
        t_crit = asyncio.create_task(_critical_waiter())
        await asyncio.sleep(0)

        t_norm_cancel.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t_norm_cancel

        holder_release.set()
        await asyncio.gather(t_hold, t_norm1, t_crit)
        assert order[0] == "holder"
        assert order[1] == "critical"

        # Waiter resolved before task cancellation triggers _handoff_next_waiter
        ctrl_p._browser_busy = True
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(None)
        ctrl_p._browser_waiters.append((1, 999, fut))
        ctrl_p._handoff_next_waiter()
        assert ctrl_p._browser_busy is False

        # fetch_page with cookies + wait_selector + ephemeral route invocation
        html = await ctrl_p.fetch_page(
            "https://example.com",
            wait_selector="#main",
            cookies={"sid": "abc"},
        )
        assert html == "<html>ok</html>"
        await captured_routes[-1](r_allow)

        # fetch_page + get_or_open_page with context missing add_init_script / add_cookies / route / clear_cookies
        minimal_ctx = MagicMock(spec=["new_page", "close"])
        minimal_ctx.new_page = AsyncMock(return_value=fake_page)
        minimal_ctx.close = AsyncMock()
        fake_br.new_context = AsyncMock(return_value=minimal_ctx)
        assert await ctrl_p.fetch_page("https://example.com") == "<html>ok</html>"
        await ctrl_p.get_or_open_page("min_ctx_sid")
        await ctrl_p.close_session("min_ctx_sid")
        fake_br.new_context = AsyncMock(return_value=fake_ctx)

        # get_or_open_page with allow_stylesheets=False -> session route guard invocation (both block True & False)
        with pytest.raises(PlaywrightUnavailableError):
            await ctrl_p.extract("missing")
        with pytest.raises(PlaywrightUnavailableError):
            await ctrl_p.screenshot("missing", str(tmp_path / "m.png"))

        await ctrl_p.get_or_open_page("s_css", "https://example.com", block_heavy_assets=True, allow_stylesheets=False)
        r_css = MagicMock(
            request=MagicMock(url="https://example.com/a.css", resource_type="stylesheet"),
            abort=AsyncMock(),
            continue_=AsyncMock(),
        )
        await captured_routes[-1](r_css)
        r_css.abort.assert_awaited_once_with("blockedbyclient")

        assert await ctrl_p.extract("s_css", "#btn") == "loc txt"
        assert await ctrl_p.extract("s_css") == "body"
        del fake_page.locator
        assert await ctrl_p.extract("s_css", "#raw") == "body"

        shot_p = tmp_path / "shot.png"
        saved_p = await ctrl_p.screenshot("s_css", str(shot_p))
        assert saved_p.endswith("shot.png")
        ctrl_p._pages["raw_prefs_none"] = fake_page
        assert (await ctrl_p.screenshot("raw_prefs_none", str(tmp_path / "raw.png"))).endswith("raw.png")
        ctrl_p._pages.pop("raw_prefs_none", None)
        ctrl_p._session_block_prefs["s_css"]["block_heavy_assets"] = False
        await captured_routes[-1](r_css)
        r_css.continue_.assert_awaited_once()

        assert await ctrl_p.prune_idle() is False  # open page skips reap
        await ctrl_p.close_session("s_css")
        assert await ctrl_p.prune_idle(idle_ttl_seconds=999.0) is False
        assert await ctrl_p.prune_idle(idle_ttl_seconds=0.0) is True

        # Trigger _idle_reaper_loop natural sleep tick once
        await ctrl_p.get_or_open_page("s_loop")
        ctrl_p._pages.clear()
        await asyncio.sleep(0.05)
        await ctrl_p.close()

    # Cancelled future inside acquire_browser else branch (`fut.done()` True + False on cancellation)
    ctrl_c = PlaywrightBrowserController(idle_ttl_seconds=0.0)
    ctrl_c._start_idle_reaper_unlocked()
    ctrl_c._ensure_loop_sync(asyncio.get_running_loop())
    ctrl_c._browser_busy = True

    async def _acquire_then_preempt_cancel() -> None:
        async with ctrl_c.acquire_browser(priority="normal"):
            return None

    t_ac = asyncio.create_task(_acquire_then_preempt_cancel())
    await asyncio.sleep(0)
    ctrl_c._handoff_next_waiter()  # resolves fut cleanly right before task cancel -> hits `if fut.done() and not fut.cancelled():`
    t_ac.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_ac
    assert ctrl_c._browser_busy is False

    ctrl_c._browser_busy = True
    t_ac2 = asyncio.create_task(_acquire_then_preempt_cancel())
    await asyncio.sleep(0)
    t_ac2.cancel()  # fut.cancelled() is True -> keeps _browser_busy True and enters else: fut.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_ac2
    assert ctrl_c._browser_busy is True
    await ctrl_c.close()

    peeked_ctrl = pc_mod.peek_playwright_browser_controller()
    assert peeked_ctrl is None or isinstance(peeked_ctrl, PlaywrightBrowserController)

    # _ensure_browser failure when async_playwright().start() returns None -> hits `if self._playwright is not None:` False branch
    ctrl_pw_err = PlaywrightBrowserController(idle_ttl_seconds=0.0)
    pw_none_start = MagicMock()
    pw_none_start.return_value.start = AsyncMock(return_value=None)
    with (
        patch("playwright.async_api.async_playwright", pw_none_start),
        patch.object(
            pc_mod, "launch_browser_with_stealth_fallback", AsyncMock(side_effect=RuntimeError("launch failed"))
        ),
    ):
        with pytest.raises(RuntimeError, match="launch failed"):
            await ctrl_pw_err._ensure_browser()
    await ctrl_pw_err.close()

    # ScrapingConfig application + cached 5s psutil RAM guard (defer normal, allow release_critical)
    ctrl_cfg = PlaywrightBrowserController()
    ctrl_cfg.apply_scraping_config(
        {
            "browser_idle_ttl_seconds": 15,
            "min_browser_free_ram_mb": 400,
            "browser_tier_mode": "chromium",
        }
    )
    assert ctrl_cfg._idle_ttl_seconds == 15.0
    assert ctrl_cfg._min_browser_free_ram_mb == 400
    assert ctrl_cfg._browser_tier_mode == "chromium"
    ctrl_cfg.apply_scraping_config(
        {"browser_idle_ttl_seconds": True, "min_browser_free_ram_mb": 10, "browser_tier_mode": "unknown"}
    )
    assert ctrl_cfg._idle_ttl_seconds == 15.0
    assert ctrl_cfg._min_browser_free_ram_mb == 400
    assert ctrl_cfg._browser_tier_mode == "chromium"

    low_mem = MagicMock(available=200 * 1024 * 1024)
    high_mem = MagicMock(available=1024 * 1024 * 1024)
    vm_mock = MagicMock(side_effect=[low_mem, high_mem])
    with patch.object(pc_mod.psutil, "virtual_memory", vm_mock):
        with pytest.raises(pc_mod.BrowserMemoryDeferredError, match="Cold browser launch deferred"):
            await ctrl_cfg._ensure_browser(priority="normal")
        # Within 5s cache TTL: second call hits cache without another psutil lookup
        with pytest.raises(pc_mod.BrowserMemoryDeferredError, match="Cold browser launch deferred"):
            await ctrl_cfg._ensure_browser(priority="normal")
        assert vm_mock.call_count == 1
        # release_critical bypasses low-RAM deferral even under cached low RAM
        with (
            patch("playwright.async_api.async_playwright", pw_none_start),
            patch.object(
                pc_mod, "launch_browser_with_stealth_fallback", AsyncMock(side_effect=RuntimeError("crit launch"))
            ),
        ):
            with pytest.raises(RuntimeError, match="crit launch"):
                await ctrl_cfg._ensure_browser(priority="release_critical")
    await ctrl_cfg.close()


def test_stealth_args_low_ram_flags_and_no_disable_features() -> None:
    from monika.infrastructure.browser import stealth_helpers

    expected_flags = (
        "--in-process-gpu",
        "--disable-software-rasterizer",
        "--disable-site-isolation-trials",
        "--disable-component-extensions-with-background-pages",
        "--disable-component-update",
        "--disable-default-apps",
        "--disk-cache-size=1",
        "--media-cache-size=1",
    )
    for flag in expected_flags:
        assert flag in stealth_helpers.STEALTH_ARGS
    assert not any(arg.startswith("--disable-features") for arg in stealth_helpers.STEALTH_ARGS)


@pytest.mark.asyncio
async def test_telemetry_denylist_guarded_route_and_atomic_prune_idle() -> None:
    assert pc_mod.DEFAULT_BROWSER_IDLE_TTL_SECONDS == 30.0
    assert pc_mod.DEFAULT_BLOCK_TYPES == frozenset({"image", "media", "font"})
    assert pc_mod.SCRAPER_BLOCK_TYPES == frozenset({"image", "media", "font", "stylesheet"})

    # Telemetry host matching: empty, exact, subdomain/trailing-dot, non-matching
    assert pc_mod.is_blocked_telemetry_host("") is False
    assert pc_mod.is_blocked_telemetry_host("about:blank") is False
    assert pc_mod.is_blocked_telemetry_host("https://sentry.io/api/1/store/") is True
    assert pc_mod.is_blocked_telemetry_host("HTTPS://PAGEAD2.GOOGLESYNDICATION.COM./pagead/js") is True
    assert pc_mod.is_blocked_telemetry_host("https://www.investing.com/economic-calendar/") is False
    assert pc_mod.is_blocked_telemetry_host("https://notsentry.io/script.js") is False

    # SSRF check MUST execute before telemetry check
    r_ssrf_tel = MagicMock(request=MagicMock(url="https://sentry.io/", resource_type="script"), abort=AsyncMock())
    with (
        patch.object(pc_mod, "async_validate_request_url", AsyncMock(side_effect=SSRFViolationError("private"))),
        patch.object(pc_mod, "is_blocked_telemetry_host", return_value=True) as spy_tel,
    ):
        await pc_mod._guarded_context_route(r_ssrf_tel, pc_mod.SCRAPER_BLOCK_TYPES, block_telemetry=True)
    r_ssrf_tel.abort.assert_awaited_once_with("blockedbyclient")
    spy_tel.assert_not_called()

    # Telemetry blocking enabled vs disabled
    r_tel_block = MagicMock(
        request=MagicMock(url="https://www.googletagmanager.com/gtm.js", resource_type="script"),
        abort=AsyncMock(),
        continue_=AsyncMock(),
    )
    r_tel_pass = MagicMock(
        request=MagicMock(url="https://www.googletagmanager.com/gtm.js", resource_type="script"),
        abort=AsyncMock(),
        continue_=AsyncMock(),
    )
    r_css_block = MagicMock(
        request=MagicMock(url="https://www.investing.com/main.css", resource_type="stylesheet"),
        abort=AsyncMock(),
        continue_=AsyncMock(),
    )
    r_doc_allow = MagicMock(
        request=MagicMock(url="https://www.investing.com/calendar", resource_type="document"),
        abort=AsyncMock(),
        continue_=AsyncMock(),
    )
    with patch.object(pc_mod, "async_validate_request_url", AsyncMock(side_effect=lambda u: u)):
        await pc_mod._guarded_context_route(r_tel_block, pc_mod.SCRAPER_BLOCK_TYPES, block_telemetry=True)
        await pc_mod._guarded_context_route(r_tel_pass, pc_mod.SCRAPER_BLOCK_TYPES, block_telemetry=False)
        await pc_mod._guarded_context_route(r_css_block, pc_mod.SCRAPER_BLOCK_TYPES, block_telemetry=True)
        await pc_mod._guarded_context_route(r_doc_allow, pc_mod.SCRAPER_BLOCK_TYPES, block_telemetry=True)
    r_tel_block.abort.assert_awaited_once_with("blockedbyclient")
    r_tel_pass.continue_.assert_awaited_once()
    r_css_block.abort.assert_awaited_once_with("blockedbyclient")
    r_doc_allow.continue_.assert_awaited_once()

    # Atomic prune_idle: fast-path guards (incl. _browser_waiters), in-lock race re-check, and 0.0 TTL
    ctrl_race = PlaywrightBrowserController(idle_ttl_seconds=0.0)
    fake_br = MagicMock(close=AsyncMock())
    ctrl_race._browser = fake_br
    ctrl_race._last_activity_at = time.monotonic()

    waiter_fut = asyncio.get_running_loop().create_future()
    ctrl_race._browser_waiters.append((1, 1, waiter_fut))
    assert await ctrl_race.prune_idle(idle_ttl_seconds=0.0) is False
    ctrl_race._browser_waiters.clear()
    waiter_fut.cancel()

    ctrl_race._active_browser_ops = 1
    assert await ctrl_race.prune_idle(idle_ttl_seconds=0.0) is False
    ctrl_race._active_browser_ops = 0

    lock = ctrl_race._get_lock()
    async with lock:
        prune_task = asyncio.create_task(ctrl_race.prune_idle(idle_ttl_seconds=0.0))
        await asyncio.sleep(0)
        # Mutate state while prune_idle waits for lock -> in-lock re-check MUST abort prune
        ctrl_race._browser_busy = True
    assert await prune_task is False
    fake_br.close.assert_not_awaited()

    ctrl_race._browser_busy = False
    assert await ctrl_race.prune_idle(idle_ttl_seconds=0.0) is True
    fake_br.close.assert_awaited_once()

    # Self-cancel guard when _idle_reaper_loop itself calls prune_idle() -> _close_unlocked()
    ctrl_self = PlaywrightBrowserController(idle_ttl_seconds=0.01)
    fake_br_self = MagicMock(close=AsyncMock())
    ctrl_self._browser = fake_br_self
    ctrl_self._last_activity_at = time.monotonic() - 10.0
    reaper = asyncio.create_task(ctrl_self._idle_reaper_loop())
    ctrl_self._reaper_task = reaper
    await reaper
    assert not reaper.cancelled()
    assert ctrl_self._reaper_task is None
    assert ctrl_self._browser is None
    fake_br_self.close.assert_awaited_once()
