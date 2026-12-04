import pytest
from unittest.mock import MagicMock, AsyncMock, patch
import aiohttp
import asyncio
from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry


class TestHTTPRetry:
    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.asyncio.sleep")
    async def test_fetch_success(self, mock_sleep, mock_session_cls):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.json = AsyncMock(return_value={"data": "test"})

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        res = await fetch_with_retry("http://test.com")
        assert res == {"data": "test"}
        mock_sleep.assert_not_called()

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.asyncio.sleep", new_callable=AsyncMock)
    async def test_fetch_retry_429(self, mock_sleep, mock_session_cls):
        # First call 429, second call 200
        mock_resp_429 = MagicMock()
        mock_resp_429.status = 429
        mock_resp_429.text = AsyncMock(return_value="rate limit")

        mock_resp_200 = MagicMock()
        mock_resp_200.status = 200
        mock_resp_200.json = AsyncMock(return_value={"data": "test"})
        mock_resp_200.text = AsyncMock(return_value="ok")

        mock_req_ctx_1 = AsyncMock()
        mock_req_ctx_1.__aenter__.return_value = mock_resp_429

        mock_req_ctx_2 = AsyncMock()
        mock_req_ctx_2.__aenter__.return_value = mock_resp_200

        mock_session = MagicMock()
        mock_session.request.side_effect = [mock_req_ctx_1, mock_req_ctx_2]
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        res = await fetch_with_retry("http://test.com", max_retries=2, base_delay=0)
        assert res == {"data": "test"}
        assert mock_sleep.call_count == 1

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.asyncio.sleep", new_callable=AsyncMock)
    async def test_fetch_fail_after_retries(self, mock_sleep, mock_session_cls):
        # Always 500
        mock_resp = MagicMock()
        mock_resp.status = 500

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        res = await fetch_with_retry("http://test.com", max_retries=2, base_delay=0)
        assert res is None
        assert mock_sleep.call_count == 1  # Never sleep after the final exhausted attempt

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    async def test_fetch_raise_429_with_retry_after(self, mock_session_cls):
        from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError, _CIRCUIT_BREAKER

        _CIRCUIT_BREAKER.clear()
        mock_resp = MagicMock()
        mock_resp.status = 429
        mock_resp.headers = {"Retry-After": "12.5"}
        mock_resp.text = AsyncMock(return_value="Rate limit exceeded")

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        with pytest.raises(RateLimitError) as exc_info:
            await fetch_with_retry("http://test-429.com", raise_on_429=True, use_circuit_breaker=False)

        assert exc_info.value.retry_after == 12.5
        assert exc_info.value.status == 429
        assert "Rate limit exceeded" in exc_info.value.body

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    async def test_fetch_return_error_info(self, mock_session_cls):
        from monika.infrastructure.llm.rate_limiting.http_retry import _CIRCUIT_BREAKER

        _CIRCUIT_BREAKER.clear()
        mock_resp = MagicMock()
        mock_resp.status = 403
        mock_resp.text = AsyncMock(return_value="Forbidden access")

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        res = await fetch_with_retry("http://test-403.com", return_error_info=True, use_circuit_breaker=False)
        assert res is not None
        assert res.get("_error") is True
        assert res.get("_status") == 403
        assert res.get("_body") == "Forbidden access"

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    async def test_fetch_with_timeout_seconds_and_kwargs(self, mock_session_cls):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.json = AsyncMock(return_value={"ok": True})
        mock_resp.headers = {}

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        res = await fetch_with_retry(
            "http://test-kwargs.com",
            timeout_seconds=15,
            extra_custom_kwarg="ignored_safely",
            use_circuit_breaker=False,
        )
        assert res == {"ok": True}

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    async def test_fetch_with_default_and_custom_ssl(self, mock_session_cls):
        import ssl

        from monika.infrastructure.llm.rate_limiting.http_retry import get_default_ssl_context

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.json = AsyncMock(return_value={"ssl": "ok"})
        mock_resp.headers = {}

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        # 1. Default SSL context (certifi)
        res = await fetch_with_retry("https://test-ssl.com", use_circuit_breaker=False)
        assert res == {"ssl": "ok"}
        _, kwargs = mock_session.request.call_args
        assert isinstance(kwargs.get("ssl"), ssl.SSLContext)
        assert kwargs.get("ssl") is get_default_ssl_context()

        # 2. Custom explicit ssl=False override
        res_custom = await fetch_with_retry("https://test-ssl.com", ssl=False, use_circuit_breaker=False)
        assert res_custom == {"ssl": "ok"}
        _, kwargs_custom = mock_session.request.call_args
        assert kwargs_custom.get("ssl") is False

    def test_jittered_delay_bounds(self):
        from monika.infrastructure.llm.rate_limiting.http_retry import _jittered_delay, _jitter_retry_after

        # Base delay 2.0, attempt 1 -> nominal delay = 4.0. With jitter [0.75 * 4.0, 4.0] -> [3.0, 4.0]
        for _ in range(50):
            d = _jittered_delay(2.0, 1)
            assert 3.0 <= d <= 4.0

        # Base delay 0 -> delay 0
        assert _jittered_delay(0.0, 1) == 0.0

        # Retry-After 10.0 -> [9.0, 10.0]
        for _ in range(50):
            ra = _jitter_retry_after(10.0)
            assert 9.0 <= ra <= 10.0

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.asyncio.sleep", new_callable=AsyncMock)
    async def test_circuit_breaker_consecutive_failure_threshold(self, mock_sleep, mock_session_cls):
        from monika.infrastructure.llm.rate_limiting.http_retry import (
            _CIRCUIT_BREAKER,
            _CIRCUIT_BREAKER_FAILURES,
            CIRCUIT_BREAKER_THRESHOLD,
        )

        domain = "test-cb-threshold.com"
        _CIRCUIT_BREAKER.pop(domain, None)
        _CIRCUIT_BREAKER_FAILURES.pop(domain, None)

        mock_resp = MagicMock()
        mock_resp.status = 500

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        # 1st failure: consecutive failure = 1, circuit breaker should NOT trip yet
        res1 = await fetch_with_retry(f"http://{domain}/api", max_retries=1, base_delay=0)
        assert res1 is None
        assert _CIRCUIT_BREAKER_FAILURES.get(domain) == 1
        assert domain not in _CIRCUIT_BREAKER

        # 2nd failure: consecutive failure = 2, still should NOT trip
        res2 = await fetch_with_retry(f"http://{domain}/api", max_retries=1, base_delay=0)
        assert res2 is None
        assert _CIRCUIT_BREAKER_FAILURES.get(domain) == 2
        assert domain not in _CIRCUIT_BREAKER

        # 3rd failure (hits threshold): circuit breaker trips!
        res3 = await fetch_with_retry(f"http://{domain}/api", max_retries=1, base_delay=0)
        assert res3 is None
        assert _CIRCUIT_BREAKER_FAILURES.get(domain) == CIRCUIT_BREAKER_THRESHOLD
        assert domain in _CIRCUIT_BREAKER

        # 4th call: circuit breaker is open, should be skipped immediately without request
        mock_session.request.reset_mock()
        res4 = await fetch_with_retry(f"http://{domain}/api", max_retries=1, base_delay=0)
        assert res4 is None
        mock_session.request.assert_not_called()

        # Clean up
        _CIRCUIT_BREAKER.pop(domain, None)
        _CIRCUIT_BREAKER_FAILURES.pop(domain, None)

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.asyncio.sleep", new_callable=AsyncMock)
    async def test_circuit_breaker_resets_on_success(self, mock_sleep, mock_session_cls):
        from monika.infrastructure.llm.rate_limiting.http_retry import (
            _CIRCUIT_BREAKER,
            _CIRCUIT_BREAKER_FAILURES,
        )

        domain = "test-cb-reset.com"
        _CIRCUIT_BREAKER_FAILURES[domain] = 2

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.json = AsyncMock(return_value={"ok": True})

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        _CIRCUIT_BREAKER.pop(domain, None)
        res = await fetch_with_retry(f"http://{domain}/api", use_circuit_breaker=True, max_retries=1)
        assert res == {"ok": True}
        assert _CIRCUIT_BREAKER_FAILURES.get(domain) == 0
        assert domain not in _CIRCUIT_BREAKER

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    async def test_fetch_with_provided_session_reuses_connection(self, mock_session_cls):
        """Verifies session passthrough does not create new ClientSession and reuses provided session."""
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.json = AsyncMock(return_value={"pooled": True})

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        custom_session = MagicMock()
        custom_session.request.return_value = mock_req_ctx

        res = await fetch_with_retry(
            "http://pooled-test.com/api",
            session=custom_session,
            max_retries=1,
            use_circuit_breaker=False,
        )
        assert res == {"pooled": True}
        # ClientSession should NOT have been instantiated
        mock_session_cls.assert_not_called()
        # Custom session request should have been awaited
        custom_session.request.assert_called_once()
        _, kwargs = custom_session.request.call_args
        assert kwargs["timeout"].total == 30
        assert kwargs["timeout"].connect == 15.0

    @pytest.mark.asyncio
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.aiohttp.ClientSession")
    @patch("monika.infrastructure.llm.rate_limiting.http_retry.logger.log")
    async def test_fetch_with_custom_error_log_level(self, mock_logger_log, mock_session_cls):
        """Verifies fetch_with_retry logs failure at custom error_log_level."""
        import logging

        mock_resp = MagicMock()
        mock_resp.status = 500
        mock_resp.text = AsyncMock(return_value="server error")

        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx
        mock_session_cls.return_value.__aenter__.return_value = mock_session

        res = await fetch_with_retry(
            "http://test-error-level.com/api",
            max_retries=1,
            error_log_level=logging.WARNING,
            use_circuit_breaker=False,
        )
        assert res is None
        mock_logger_log.assert_called_with(
            logging.WARNING, "Failed to fetch http://test-error-level.com/api after 1 attempts"
        )

    @pytest.mark.asyncio
    async def test_fetch_with_retry_public_pool_and_trusted_edge_branches(self, monkeypatch):
        import types
        from monika.core.security.ssrf_guard import SSRFViolationError
        from monika.infrastructure.llm.rate_limiting import http_retry
        from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError
        from monika.infrastructure.network.http_client_factory import HttpClientFactory

        domain = "public-pool-edge.example"
        http_retry._CIRCUIT_BREAKER.pop(domain, None)
        http_retry._CIRCUIT_BREAKER_FAILURES.pop(domain, None)

        seq: list[tuple[int, str, bytes]] = []

        async def _fake_pub(*_a, **_kw):
            return seq.pop(0)

        monkeypatch.setattr(
            HttpClientFactory, "get_instance", lambda: types.SimpleNamespace(fetch_public_url=_fake_pub)
        )
        monkeypatch.setattr(http_retry.asyncio, "sleep", AsyncMock())

        # 304 on public GET clears breaker cleanly (lines 325-328)
        seq[:] = [(304, "", b"")]
        assert await fetch_with_retry(f"https://{domain}/r", use_public_session=True, use_circuit_breaker=True) is None

        seq[:] = [(304, "", b"")]
        assert await fetch_with_retry(f"https://{domain}/r", use_public_session=True, use_circuit_breaker=False) is None

        # 429 raise_on_429=True with breaker True and False (lines 329-339)
        for use_cb in (True, False):
            seq[:] = [(429, "text/plain", b"limit")]
            with pytest.raises(RateLimitError):
                await fetch_with_retry(
                    f"https://{domain}/r", use_public_session=True, raise_on_429=True, use_circuit_breaker=use_cb
                )
        http_retry._CIRCUIT_BREAKER.pop(domain, None)

        # 429 retry exhausted -> returns None (lines 340-344)
        seq[:] = [(429, "text/plain", b"limit"), (429, "text/plain", b"limit")]
        assert (
            await fetch_with_retry(
                f"https://{domain}/r", max_retries=2, base_delay=0.0, use_public_session=True, use_circuit_breaker=False
            )
            is None
        )

        # 503 retry exhausted (lines 345-355)
        seq[:] = [(503, "text/plain", b"bad"), (503, "text/plain", b"bad")]
        assert (
            await fetch_with_retry(
                f"https://{domain}/r", max_retries=2, base_delay=0.0, use_public_session=True, use_circuit_breaker=False
            )
            is None
        )

        # 404 return_error_info False vs True (lines 356-362)
        seq[:] = [(404, "text/plain", b"nf"), (404, "text/plain", b"nf")]
        assert await fetch_with_retry(f"https://{domain}/r", max_retries=1, use_public_session=True) is None
        err_payload = await fetch_with_retry(
            f"https://{domain}/r", max_retries=1, use_public_session=True, return_error_info=True
        )
        assert isinstance(err_payload, dict) and err_payload["_status"] == 404

        # 200 text fallback on non-JSON body with use_circuit_breaker False (lines 178-179, 363->365)
        seq[:] = [(200, "text/plain", b"plain-not-json")]
        assert (
            await fetch_with_retry(
                f"https://{domain}/r",
                max_retries=1,
                response_type="json",
                use_public_session=True,
                use_circuit_breaker=False,
            )
            == "plain-not-json"
        )

        # Guard error (SSRFViolationError & ValueError) with return_error_info True and False (lines 444-449)
        async def _raise_ssrf(*_a, **_kw):
            raise SSRFViolationError("blocked")

        monkeypatch.setattr(
            HttpClientFactory, "get_instance", lambda: types.SimpleNamespace(fetch_public_url=_raise_ssrf)
        )
        assert await fetch_with_retry(f"https://{domain}/r", max_retries=1, use_public_session=True) is None
        ssrf_err = await fetch_with_retry(
            f"https://{domain}/r", max_retries=1, use_public_session=True, return_error_info=True
        )
        assert isinstance(ssrf_err, dict) and ssrf_err["_status"] == 403

        async def _raise_cap(*_a, **_kw):
            raise ValueError("cap exceeded")

        monkeypatch.setattr(
            HttpClientFactory, "get_instance", lambda: types.SimpleNamespace(fetch_public_url=_raise_cap)
        )
        cap_err = await fetch_with_retry(
            f"https://{domain}/r", max_retries=1, use_public_session=True, return_error_info=True
        )
        assert isinstance(cap_err, dict) and cap_err["_status"] == 413

        # Trusted session 304 (with & without CB) and response_type='text' (lines 376-379, 438)
        r304 = MagicMock(status=304, headers={})
        rtxt = MagicMock(status=200, headers={}, text=AsyncMock(return_value="ok-text"))
        req_ctxs = []
        for r in (r304, r304, rtxt):
            ctx = AsyncMock()
            ctx.__aenter__.return_value = r
            req_ctxs.append(ctx)
        trusted_sess = MagicMock()
        trusted_sess.request.side_effect = req_ctxs
        assert await fetch_with_retry(f"https://{domain}/t", session=trusted_sess, use_circuit_breaker=True) is None
        assert await fetch_with_retry(f"https://{domain}/t", session=trusted_sess, use_circuit_breaker=False) is None
        assert (
            await fetch_with_retry(
                f"https://{domain}/t", session=trusted_sess, response_type="text", use_circuit_breaker=False
            )
            == "ok-text"
        )

    @pytest.mark.asyncio
    async def test_fetch_with_retry_hooks_error_detail_and_per_attempt_breaker(self, monkeypatch, caplog):
        import json
        import logging
        import types
        from typing import Any

        async def _async_val(v: Any) -> Any:
            return v

        from monika.infrastructure.llm.rate_limiting import http_retry
        from monika.infrastructure.network.http_client_factory import HttpClientFactory

        domain = "fred-obs.example"
        http_retry._CIRCUIT_BREAKER.pop(domain, None)
        http_retry._CIRCUIT_BREAKER_FAILURES.pop(domain, None)
        monkeypatch.setattr(http_retry.asyncio, "sleep", AsyncMock())

        # format_api_error_summary & _brief_error_detail for FRED error_message + long detail truncation
        assert (
            http_retry.format_api_error_summary(500, json.dumps({"error_message": "Internal Server Error"}))
            == "HTTP 500: Internal Server Error"
        )
        assert http_retry._brief_error_detail(500, "") == ""
        assert http_retry._brief_error_detail(500, "   ") == ""
        long_detail = http_retry._brief_error_detail(500, json.dumps({"error_message": "x" * 150}))
        assert long_detail.endswith("...)") and len(long_detail) == 123

        # Hooks + sanitized params + public pool 429/500/200 callbacks
        events: list[tuple[str, Any]] = []
        seq = [
            (429, "application/json", json.dumps({"error_message": "Too many"}).encode()),
            (500, "application/json", json.dumps({"error_message": "Internal Server Error"}).encode()),
            (200, "application/json", json.dumps({"ok": 1}).encode()),
        ]

        async def _pub_seq(*_a, **_kw):
            return seq.pop(0)

        async def _before(att: int) -> None:
            events.append(("attempt", att))

        monkeypatch.setattr(HttpClientFactory, "get_instance", lambda: types.SimpleNamespace(fetch_public_url=_pub_seq))
        with caplog.at_level(logging.WARNING, logger="TradingAgent.HTTPRetry"):
            res = await fetch_with_retry(
                f"https://{domain}/obs",
                params={"series_id": "DGS10", "api_key": "SECRET_KEY_123"},
                max_retries=4,
                base_delay=0.1,
                use_public_session=True,
                before_attempt=_before,
                on_retryable_status=lambda st, ra: events.append(("retryable", st, ra)),
                on_success=lambda: events.append(("success",)),
            )
        assert res == {"ok": 1}
        assert events == [
            ("attempt", 0),
            ("retryable", 429, None),
            ("attempt", 1),
            ("retryable", 500, None),
            ("attempt", 2),
            ("success",),
        ]
        assert "series_id=DGS10" in caplog.text
        assert "SECRET_KEY_123" not in caplog.text
        assert "(Internal Server Error)" in caplog.text
        assert "(attempt 2/4)" in caplog.text

        # Per-attempt breaker opens during retry loop + during before_attempt (with return_error_info True/False)
        async def _open_during_attempt(att: int) -> None:
            if att == 0:
                http_retry._CIRCUIT_BREAKER[domain] = http_retry.time.time() + 30.0

        res_open_before = await fetch_with_retry(
            f"https://{domain}/obs",
            use_public_session=True,
            before_attempt=_open_during_attempt,
            return_error_info=True,
        )
        assert isinstance(res_open_before, dict) and res_open_before["_status"] == 503
        http_retry._CIRCUIT_BREAKER.pop(domain, None)

        async def _trip_after_first(*_a, **_kw):
            http_retry._CIRCUIT_BREAKER[domain] = http_retry.time.time() + 30.0
            return (500, "text/plain", b"err")

        monkeypatch.setattr(
            HttpClientFactory, "get_instance", lambda: types.SimpleNamespace(fetch_public_url=_trip_after_first)
        )
        assert (
            await fetch_with_retry(f"https://{domain}/obs", max_retries=2, base_delay=0.0, use_public_session=True)
            is None
        )
        http_retry._CIRCUIT_BREAKER.pop(domain, None)

        # Trusted session hooks (500->200) and non-string _read_resp_text edge
        resp_500 = MagicMock(status=500, headers={}, text=AsyncMock(return_value=None))
        resp_200 = MagicMock(status=200, headers={}, json=AsyncMock(return_value={"trusted": True}))
        ctxs = []
        for r in (resp_500, resp_200):
            c = AsyncMock()
            c.__aenter__.return_value = r
            ctxs.append(c)
        sess = MagicMock()
        sess.request.side_effect = ctxs
        trusted_events: list[str] = []
        res_tr = await fetch_with_retry(
            f"https://{domain}/t",
            session=sess,
            max_retries=2,
            base_delay=0.0,
            on_retryable_status=lambda st, _ra: trusted_events.append(f"r:{st}"),
            on_success=lambda: trusted_events.append("ok"),
        )
        assert res_tr == {"trusted": True}
        assert trusted_events == ["r:500", "ok"]

        # Additional hook/method edges: POST with session (259), 304 on_success (404, 472), trusted 429 hook (478)
        sess_post = MagicMock()
        ctx_post = AsyncMock()
        ctx_post.__aenter__.return_value = MagicMock(status=200, headers={}, json=AsyncMock(return_value={"post": 1}))
        sess_post.request.return_value = ctx_post
        assert await fetch_with_retry(
            f"https://{domain}/p", method="POST", session=sess_post, use_circuit_breaker=False
        ) == {"post": 1}

        sess_304_429 = MagicMock()
        c304 = AsyncMock()
        c304.__aenter__.return_value = MagicMock(status=304, headers={})
        c429 = AsyncMock()
        c429.__aenter__.return_value = MagicMock(status=429, headers={}, text=AsyncMock(return_value="rl"))
        sess_304_429.request.side_effect = [c304, c429]
        extra_events: list[str] = []
        assert (
            await fetch_with_retry(
                f"https://{domain}/e",
                session=sess_304_429,
                max_retries=1,
                use_circuit_breaker=False,
                on_success=lambda: extra_events.append("t304"),
            )
            is None
        )
        assert (
            await fetch_with_retry(
                f"https://{domain}/e",
                session=sess_304_429,
                max_retries=1,
                use_circuit_breaker=False,
                on_retryable_status=lambda st, _ra: extra_events.append(f"t:{st}"),
            )
            is None
        )
        monkeypatch.setattr(
            HttpClientFactory,
            "get_instance",
            lambda: types.SimpleNamespace(fetch_public_url=lambda *_a, **_kw: _async_val((304, "", b""))),
        )
        assert (
            await fetch_with_retry(
                f"https://{domain}/e",
                use_public_session=True,
                use_circuit_breaker=False,
                on_success=lambda: extra_events.append("p304"),
            )
            is None
        )
        assert extra_events == ["t304", "t:429", "p304"]
        http_retry._CIRCUIT_BREAKER.pop(domain, None)
        http_retry._CIRCUIT_BREAKER_FAILURES.pop(domain, None)

    def test_format_api_error_summary_strips_html_style_and_script_blocks(self):
        """Verifies closed and truncated HTML <style>/<script> blocks never leak raw CSS/JS into summaries."""
        from monika.infrastructure.llm.rate_limiting.http_retry import format_api_error_summary

        ecb_html = (
            "<html><head><title>European Central Bank</title>"
            '<style>body{ font-family: "Droid Sans", sans-serif; margin:0; }</style>'
            "<script>window.track && track();</script></head>"
            "<body><h1>Service Temporarily Unavailable</h1></body></html>"
        )
        summary = format_api_error_summary(503, ecb_html)
        assert "European Central Bank" in summary
        assert "Service Temporarily Unavailable" in summary
        assert "font-family" not in summary
        assert "Droid Sans" not in summary
        assert "window.track" not in summary

        truncated_html = (
            "<html><head><title>European Central Bank</title><style>body{ font-family: 'Droid Sans'; color: #fff;"
        )
        trunc_summary = format_api_error_summary(503, truncated_html)
        assert "European Central Bank" in trunc_summary
        assert "font-family" not in trunc_summary

    @pytest.mark.asyncio
    async def test_fetch_with_retry_503_respects_custom_error_log_level(self, caplog):
        """Verifies retryable 5xx logs honor error_log_level=logging.INFO (no WARNING noise for fallback chains)."""
        import logging

        mock_resp = MagicMock()
        mock_resp.status = 503
        mock_resp.headers = {}
        mock_resp.text = AsyncMock(
            return_value="<html><title>European Central Bank</title><style>body{margin:0;}</style><body>Busy</body></html>"
        )
        mock_req_ctx = AsyncMock()
        mock_req_ctx.__aenter__.return_value = mock_resp
        mock_session = MagicMock()
        mock_session.request.return_value = mock_req_ctx

        with caplog.at_level(logging.INFO, logger="TradingAgent.HTTPRetry"):
            res = await fetch_with_retry(
                "https://data-api.ecb.europa.eu/service/data/YC/test",
                session=mock_session,
                max_retries=2,
                base_delay=0.0,
                error_log_level=logging.INFO,
                use_circuit_breaker=False,
            )

        assert res is None
        assert not any(r.levelno >= logging.WARNING for r in caplog.records)
        assert any("Server error 503" in r.message and "margin:0" not in r.message for r in caplog.records)
