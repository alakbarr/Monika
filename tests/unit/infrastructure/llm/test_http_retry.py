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
