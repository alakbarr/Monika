from tests.conftest import create_mock_async_session

"""Unit tests for MyFxBook and FXSSI sentiment scrapers and FRED series integration."""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from monika.infrastructure.data_ingestion.scrapers.sentiment.myfxbook_sentiment import MyFxBookSentimentFetcher
from monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment import FXSSISentimentFetcher
from monika.infrastructure.data_ingestion.sources.fred_treasury_yield import (
    FREDDataFetcher,
    SERIES_TO_TENOR,
    TENOR_SERIES,
)


def test_myfxbook_parse_html_multi_asset():
    """Test MyFxBook HTML parser with Forex and Gold."""
    sample_html = """
    <html>
        <body>
            <table class="outlookTable">
                <tr><td>EURUSD</td><td>SHORT 35%</td><td>LONG 65%</td></tr>
                <tr><td>GBP/USD</td><td>SHORT 40%</td><td>LONG 60%</td></tr>
                <tr><td>USD/JPY</td><td>SHORT 70%</td><td>LONG 30%</td></tr>
                <tr><td>AUD/USD</td><td>SHORT 45%</td><td>LONG 55%</td></tr>
                <tr><td>GOLD</td><td>SHORT 25%</td><td>LONG 75%</td></tr>
            </table>
        </body>
    </html>
    """
    fetcher = MyFxBookSentimentFetcher(session=MagicMock())
    results = fetcher._parse_html(sample_html)

    assert "EURUSD" in results
    assert results["EURUSD"]["long_percent"] == 65.0
    assert results["EURUSD"]["short_percent"] == 35.0

    assert "GBPUSD" in results
    assert results["GBPUSD"]["long_percent"] == 60.0

    assert "USDJPY" in results
    assert results["USDJPY"]["short_percent"] == 70.0

    assert "AUDUSD" in results
    assert results["AUDUSD"]["long_percent"] == 55.0

    assert "XAUUSD" in results
    assert results["XAUUSD"]["long_percent"] == 75.0


def test_fxssi_parse_html_dom_and_regex():
    """Test FXSSI HTML parser with DOM cards and regex fallback."""
    sample_html_dom = """
    <html>
        <body>
            <div class="cur-rat-container">
                <div class="cur-rat-cur-pair" data-filter="EURUSD">
                    <div class="cur-rat-title">EURUSD</div>
                    <div class="cur-rat-broker" data-name="Average">
                        <div class="ratio-bar-left">58%</div>
                        <div class="ratio-bar-right">42%</div>
                    </div>
                </div>
                <div class="cur-rat-cur-pair" data-filter="XAUUSD">
                    <div class="cur-rat-title">XAUUSD</div>
                    <div class="cur-rat-broker" data-name="Average">
                        <div class="ratio-bar-left">72%</div>
                        <div class="ratio-bar-right">28%</div>
                    </div>
                </div>
            </div>
            <div>
                GBPUSD Average 60% 40%
                USDJPY Average 30% 70%
                AUDUSD Average 52% 48%
                WTI Average 45% 55%
                BTCUSD Average 85% 15%
            </div>
        </body>
    </html>
    """
    fetcher = FXSSISentimentFetcher(session=MagicMock())
    results = fetcher._parse_html(sample_html_dom)

    assert "EURUSD" in results
    assert results["EURUSD"]["long_percent"] == 58.0
    assert results["EURUSD"]["short_percent"] == 42.0

    assert "XAUUSD" in results
    assert results["XAUUSD"]["long_percent"] == 72.0

    assert "GBPUSD" in results
    assert results["GBPUSD"]["long_percent"] == 60.0

    assert "USDJPY" in results
    assert results["USDJPY"]["short_percent"] == 70.0

    assert "AUDUSD" in results
    assert results["AUDUSD"]["long_percent"] == 52.0

    assert "XTIUSD" in results
    assert results["XTIUSD"]["long_percent"] == 45.0

    assert "BTCUSD" in results
    assert results["BTCUSD"]["long_percent"] == 85.0


@pytest.mark.asyncio
async def test_fred_series_mapping():
    """Test FREDDataFetcher series mappings include inflation and real yields."""
    assert "T10YIE" in TENOR_SERIES
    assert "DFII10" in TENOR_SERIES
    assert SERIES_TO_TENOR["T10YIE"] == "10Y_INFLATION"
    assert SERIES_TO_TENOR["DFII10"] == "10Y_REAL"

    mock_session = create_mock_async_session()
    config = {
        "series": {
            "treasury_10y": "DGS10",
            "inflation_expectation_10y": "T10YIE",
            "real_yield_10y": "DFII10",
        }
    }
    fetcher = FREDDataFetcher(session=mock_session, config=config, api_key="dummy_key")
    fetcher._call_fred = AsyncMock(return_value=[])
    fetcher._fetch_treasury_series = AsyncMock(return_value=1)

    result = await fetcher.fetch_all()
    assert result["treasury"] == 3
    assert fetcher._fetch_treasury_series.call_count == 3


def test_stealth_helpers_locale_and_cookie_normalization():
    """Test stealth_helpers enforces en-US context args and cookie normalization."""
    from monika.infrastructure.browser.stealth_helpers import (
        build_stealth_context_kwargs,
        normalize_playwright_cookies,
    )

    kwargs = build_stealth_context_kwargs()
    assert kwargs["locale"] == "en-US"
    assert "en-US" in kwargs["extra_http_headers"]["Accept-Language"]
    cookies = normalize_playwright_cookies({"auth_token": "abc"}, default_domain=".x.com")
    assert cookies[0]["domain"] == ".x.com"


def test_myfxbook_fetch_sync_error_resilience():
    """Test MyFxBookSentimentFetcher.fetch_sync handles Playwright failure without unhandled crash."""
    from unittest.mock import patch

    fetcher = MyFxBookSentimentFetcher(session=MagicMock())
    fake_ctrl = MagicMock()
    fake_ctrl.fetch_page = AsyncMock(side_effect=Exception("Playwright connection failed 127.0.0.1:16944"))
    with patch(
        "monika.infrastructure.data_ingestion.scrapers.sentiment.myfxbook_sentiment.get_playwright_browser_controller",
        return_value=fake_ctrl,
    ):
        res = fetcher.fetch_sync()
        assert "error" in res
        assert "127.0.0.1:16944" in res["error"]


@pytest.mark.asyncio
async def test_sentiment_handlers_cache_hit_with_ratios_and_fetched_at():
    """Test SentimentToolHandlers cache hit with {"ratios": {"EURUSD": ...}, "fetched_at": ...}."""
    import json
    from datetime import datetime, timezone
    from monika.application.analysis.tools.domain.sentiment_handlers import SentimentToolHandlers

    mock_session = create_mock_async_session()
    now_str = datetime.now(timezone.utc).isoformat()
    cached_payload = json.dumps(
        {
            "source": "myfxbook",
            "ratios": {
                "EURUSD": {"long_percent": 65.0, "short_percent": 35.0, "long_short_ratio": 1.8571},
                "GBPUSD": {"long_percent": 60.0, "short_percent": 40.0, "long_short_ratio": 1.5},
            },
            "fetched_at": now_str,
        }
    )

    mock_cfg = MagicMock()
    mock_cfg.value = cached_payload

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = mock_cfg
    mock_session.execute = AsyncMock(return_value=mock_result)

    handlers = SentimentToolHandlers()

    # 1. Query specific symbol EURUSD
    res = await handlers.get_retail_sentiment("EURUSD", session=mock_session)
    assert res.get("cached") is True
    assert res.get("long_percent") == 65.0
    assert res.get("short_percent") == 35.0

    # 2. Query with empty symbol / arguments={} -> returns full ratios map
    all_res = await handlers.get_retail_sentiment(symbol="", session=mock_session)
    assert all_res.get("status") == "success"
    assert all_res.get("source") == "myfxbook"
    assert "EURUSD" in all_res.get("ratios", {})
    assert all_res.get("cached") is True

    # 3. Query get_fxssi_sentiment
    fxssi_payload = json.dumps(
        {
            "source": "fxssi",
            "ratios": {"XTIUSD": {"long_percent": 45.0, "short_percent": 55.0}},
            "fetched_at": now_str,
        }
    )
    mock_cfg.value = fxssi_payload
    fxssi_res = await handlers.get_fxssi_sentiment("XTIUSD", session=mock_session)
    assert fxssi_res.get("cached") is True
    assert fxssi_res.get("long_percent") == 45.0


@pytest.mark.asyncio
async def test_coinglass_funding_bybit_open_interest_fallback():
    """Verify CoinglasFundingFetcher falls back to Bybit when Binance openInterest fails."""
    from monika.infrastructure.data_ingestion.sources.coinglass_funding import (
        BINANCE_OI_URL,
        BYBIT_OI_URL,
        CoinglasFundingFetcher,
    )

    fetcher = CoinglasFundingFetcher()

    async def mock_fetch(url, **kwargs):
        if url == BINANCE_OI_URL:
            return None  # Binance fails
        elif url == BYBIT_OI_URL:
            return {
                "retCode": 0,
                "result": {
                    "category": "linear",
                    "symbol": "BTCUSDT",
                    "list": [{"openInterest": "58142.32"}],
                },
            }
        return None

    with patch(
        "monika.infrastructure.data_ingestion.sources.coinglass_funding.fetch_with_retry", side_effect=mock_fetch
    ):
        oi_res = await fetcher.fetch_open_interest_btc()
        assert oi_res["status"] == "success"
        assert oi_res["open_interest_coins"] == 58142.32
        assert oi_res["open_interest_usd"] is None


def test_fxssi_fetch_via_http_success():
    """Verify FXSSISentimentFetcher._fetch_via_http parses SSR HTML directly."""
    fetcher = FXSSISentimentFetcher(session=MagicMock())
    sample_html = """
    <html><body>
        <div class="cur-rat-container">
            <div class="cur-rat-cur-pair" data-filter="EURUSD">
                <div class="cur-rat-broker" data-name="Average">
                    <div class="ratio-bar-left">55%</div>
                    <div class="ratio-bar-right">45%</div>
                </div>
            </div>
            <div class="cur-rat-cur-pair" data-filter="GBPUSD">
                <div class="cur-rat-broker" data-name="Average">
                    <div class="ratio-bar-left">60%</div>
                    <div class="ratio-bar-right">40%</div>
                </div>
            </div>
            <div class="cur-rat-cur-pair" data-filter="USDJPY">
                <div class="cur-rat-broker" data-name="Average">
                    <div class="ratio-bar-left">30%</div>
                    <div class="ratio-bar-right">70%</div>
                </div>
            </div>
        </div>
    </body></html>
    """
    with patch(
        "monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment.fetch_public_url_sync",
        return_value=(200, "text/html", sample_html.encode("utf-8")),
    ):
        res = fetcher.fetch_sync()
        assert res.get("source") == "fxssi"
        assert "EURUSD" in res.get("ratios", {})
        assert res["ratios"]["EURUSD"]["long_percent"] == 55.0


def test_fxssi_fetch_sync_falls_back_to_browser_on_http_failure():
    """Verify FXSSISentimentFetcher falls back to Playwright if HTTP fails and parses page HTML."""
    fetcher = FXSSISentimentFetcher(session=MagicMock())

    # Mock HTTP failure -> falls back to Playwright controller
    with patch(
        "monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment.fetch_public_url_sync",
        side_effect=RuntimeError("Cloudflare blocked"),
    ):
        sample_html = """
        <html><body>
            <div class="cur-rat-container">
                <div class="cur-rat-cur-pair" data-filter="EURUSD">
                    <div class="cur-rat-broker" data-name="Average">
                        <div class="ratio-bar-left">52%</div>
                        <div class="ratio-bar-right">48%</div>
                    </div>
                </div>
            </div>
        </body></html>
        """
        fake_ctrl = MagicMock()
        fake_ctrl.fetch_page = AsyncMock(return_value=sample_html)

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment.get_playwright_browser_controller",
            return_value=fake_ctrl,
        ):
            res = fetcher.fetch_sync()
            assert res.get("source") == "fxssi"
            assert "EURUSD" in res.get("ratios", {})
            assert res["ratios"]["EURUSD"]["long_percent"] == 52.0
            fake_ctrl.fetch_page.assert_awaited_once()


@pytest.mark.asyncio
async def test_myfxbook_official_api_waf_gate_proactive_refresh_and_ram_deferral(monkeypatch):
    """Cover MyFxBook Tier 0 Official JSON API, Cloudflare WAF gate, 3h proactive refresh, and RAM deferral."""
    import asyncio
    from datetime import datetime, timedelta, timezone
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    from monika.infrastructure.browser.playwright_controller import BrowserMemoryDeferredError
    from monika.infrastructure.data_ingestion.scrapers.sentiment import myfxbook_sentiment as mfb_mod

    mfb_mod.MyFxBookSentimentFetcher.reset_api_session()
    try:
        # Helper predicates
        assert mfb_mod._is_cloudflare_challenge(200, b"challenges.cloudflare.com") is False
        assert mfb_mod._is_cloudflare_challenge(403, b"") is False
        assert mfb_mod._is_cloudflare_challenge(403, b"<html><title>Just a moment...</title></html>") is True

        assert mfb_mod._parse_api_outlook("bad") == {}
        assert mfb_mod._parse_api_outlook({"error": True, "symbols": []}) == {}
        assert mfb_mod._parse_api_outlook({"error": False, "symbols": "not_list"}) == {}
        parsed = mfb_mod._parse_api_outlook(
            {
                "error": False,
                "symbols": [
                    "bad_entry",
                    {"name": "", "shortPercentage": 50, "longPercentage": 50},
                    {"name": "EURUSD", "shortPercentage": "bad", "longPercentage": 50},
                    {"name": "EUR/USD", "shortPercentage": 35.0, "longPercentage": 65.0},
                ],
            }
        )
        assert parsed["EURUSD"]["long_percent"] == 65.0

        # Tier 0 Official API: placeholder credentials rejected, valid login + expired session retry + cached reuse
        monkeypatch.setenv("MYFXBOOK_EMAIL", "your_email_here")
        monkeypatch.setenv("MYFXBOOK_PASSWORD", "secret123")
        fetcher = MyFxBookSentimentFetcher(session=None)
        assert fetcher._resolve_api_credentials() is None

        monkeypatch.setenv("MYFXBOOK_EMAIL", "trader@example.com")
        monkeypatch.setenv("MYFXBOOK_PASSWORD", "real-pass-99")

        api_calls: list[str] = []
        api_mode = {"step": 0}

        class _FakeHttp:
            async def fetch_public_url(self, url: str, **_kw):
                api_calls.append(url)
                step = api_mode["step"]
                api_mode["step"] += 1
                if "login.json" in url:
                    if step == 0:
                        return 500, "application/json", b""
                    if step == 1:
                        return 200, "application/json", json.dumps({"error": True}).encode()
                    return 200, "application/json", json.dumps({"error": False, "session": "tok_live"}).encode()
                if step == 3:
                    return 500, "application/json", b""
                if step == 4:
                    # Simulate expired session on cached token -> triggers reset + retry
                    return 200, "application/json", json.dumps({"error": True, "message": "Invalid session"}).encode()
                if step == 6:
                    return (
                        200,
                        "application/json",
                        json.dumps(
                            {
                                "error": False,
                                "symbols": [{"name": "EURUSD", "shortPercentage": 40, "longPercentage": 60}],
                            }
                        ).encode(),
                    )
                return 200, "application/json", json.dumps({"error": False, "symbols": []}).encode()

        monkeypatch.setattr(mfb_mod.HttpClientFactory, "get_instance", classmethod(lambda cls: _FakeHttp()))

        # step 0: login HTTP 500 -> None
        assert await fetcher._fetch_via_official_api() is None
        # step 1: login error=True -> None
        assert await fetcher._fetch_via_official_api() is None
        # step 2 (login ok) + step 3 (outlook 500) -> None
        assert await fetcher._fetch_via_official_api() is None
        # step 4 (cached token) + step 5 (expired error) -> reset + step 6 (re-login) + step 7 (success!)
        api_res = await fetcher._fetch_via_official_api()
        assert api_res is not None
        assert api_res["tier"] == "official_api"
        assert api_res["ratios"]["EURUSD"]["long_percent"] == 60.0
        # step 8 (cached token, empty symbols non-error -> break -> None)
        assert await fetcher._fetch_via_official_api() is None

        # Loop exhaustion branch: attempt 0 error=True -> reset + attempt 1 error=True -> loop finishes -> None
        mfb_mod.MyFxBookSentimentFetcher.reset_api_session()
        exhaust_calls = iter(
            [
                (200, "application/json", json.dumps({"error": False, "session": "tok_retry_1"}).encode()),
                (200, "application/json", json.dumps({"error": True}).encode()),
                (200, "application/json", json.dumps({"error": False, "session": "tok_retry_2"}).encode()),
                (200, "application/json", json.dumps({"error": True}).encode()),
            ]
        )

        async def _exhaust_fetch(*_a, **_kw):
            return next(exhaust_calls)

        with patch.object(
            mfb_mod.HttpClientFactory,
            "get_instance",
            classmethod(lambda cls: SimpleNamespace(fetch_public_url=AsyncMock(side_effect=_exhaust_fetch))),
        ):
            assert await fetcher._fetch_via_official_api() is None

        # Tier 0 official API success short-circuits _try_fast_http_tiers cleanly
        mfb_mod.MyFxBookSentimentFetcher.reset_api_session()
        t0_ok_calls = iter(
            [
                (200, "application/json", json.dumps({"error": False, "session": "tok_t0"}).encode()),
                (
                    200,
                    "application/json",
                    json.dumps(
                        {"error": False, "symbols": [{"name": "EURUSD", "longPercentage": 60, "shortPercentage": 40}]}
                    ).encode(),
                ),
            ]
        )

        async def _t0_ok_fetch(*_a, **_kw):
            return next(t0_ok_calls)

        with patch.object(
            mfb_mod.HttpClientFactory,
            "get_instance",
            classmethod(lambda cls: SimpleNamespace(fetch_public_url=AsyncMock(side_effect=_t0_ok_fetch))),
        ):
            t0_res, t0_waf, t0_err = await fetcher._try_fast_http_tiers()
            assert t0_res is not None and t0_res["tier"] == "official_api" and t0_waf is False and t0_err is None
            assert t0_res["ratios"]["EURUSD"]["long_percent"] == 60.0

        # Tier 0 CancelledError propagation at HTTP boundary
        with patch.object(
            mfb_mod.HttpClientFactory,
            "get_instance",
            classmethod(lambda cls: SimpleNamespace(fetch_public_url=AsyncMock(side_effect=asyncio.CancelledError()))),
        ):
            with pytest.raises(asyncio.CancelledError):
                await fetcher._try_fast_http_tiers()

        # Cloudflare 403 WAF gate skips Playwright completely
        class _FakeWafCurl:
            def __init__(self, **_kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return None

            async def fetch_public_url(self, *_a, **_kw):
                return (
                    403,
                    "text/html",
                    b"<html><script src='https://challenges.cloudflare.com/turnstile'></script></html>",
                )

        # Tier 0 official API raises RuntimeError -> falls through cleanly to Tier 1 WAF
        mfb_mod.MyFxBookSentimentFetcher.reset_api_session()
        with (
            patch.object(
                mfb_mod.HttpClientFactory,
                "get_instance",
                classmethod(
                    lambda cls: SimpleNamespace(fetch_public_url=AsyncMock(side_effect=RuntimeError("api down")))
                ),
            ),
            patch.object(mfb_mod, "CurlCffiClient", _FakeWafCurl),
        ):
            res_fb, waf_flag, err_fb = await fetcher._try_fast_http_tiers()
            assert res_fb is None and waf_flag is True and err_fb is None

        monkeypatch.delenv("MYFXBOOK_EMAIL", raising=False)
        monkeypatch.delenv("MYFXBOOK_PASSWORD", raising=False)

        with (
            patch.object(mfb_mod, "CurlCffiClient", _FakeWafCurl),
            patch.object(
                mfb_mod,
                "get_playwright_browser_controller",
                side_effect=AssertionError("WAF challenge must not launch Playwright"),
            ),
        ):
            waf_res = await fetcher.fetch()
            assert waf_res["status"] == "waf_gated"
            assert waf_res["ratios"] == {}

        # Proactive refresh (cache age 4h: between 3h proactive & 6h max TTL)
        now_utc = datetime.now(timezone.utc)
        four_hours_ago = (now_utc - timedelta(hours=4)).isoformat()
        cached_4h = {
            "source": "myfxbook",
            "ratios": {"EURUSD": {"long_percent": 55.0, "short_percent": 45.0, "long_short_ratio": 1.2222}},
            "fetched_at": four_hours_ago,
        }
        mock_sess = create_mock_async_session()
        mock_cfg = MagicMock(value=json.dumps(cached_4h))
        mock_sess.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=mock_cfg)))
        fetcher_db = MyFxBookSentimentFetcher(session=mock_sess)

        # Case A: proactive refresh fails (WAF) -> serves existing <6h DB cache cleanly
        with patch.object(mfb_mod, "CurlCffiClient", _FakeWafCurl):
            res_keep = await fetcher_db.fetch()
            assert res_keep["cached"] is True
            assert res_keep["ratios"]["EURUSD"]["long_percent"] == 55.0

        # Case B: proactive refresh succeeds via Tier 1 curl_cffi -> persists & returns fresh ratios
        fresh_html = b"<html><body><table><tr><td>EURUSD</td><td>Short: 38% Long: 62%</td></tr></table></body></html>"

        class _FakeFreshCurl:
            def __init__(self, **_kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return None

            async def fetch_public_url(self, *_a, **_kw):
                return (200, "text/html", fresh_html)

        fresh_payload = {
            "source": "myfxbook",
            "ratios": {"EURUSD": {"long_percent": 62.0, "short_percent": 38.0, "long_short_ratio": 1.6316}},
            "fetched_at": now_utc.isoformat(),
        }
        with (
            patch.object(mfb_mod, "CurlCffiClient", _FakeFreshCurl),
            patch.object(mfb_mod, "safe_commit", AsyncMock()),
        ):
            res_new = await fetcher_db.fetch()
            assert res_new["ratios"]["EURUSD"]["long_percent"] == 62.0

        # _persist_sentiment with session=None is a safe no-op
        await fetcher._persist_sentiment("myfxbook_sentiment_latest", fresh_payload)

        # Low-RAM deferral in both MyFxBook and FXSSI -> INFO + structured deferred_low_ram (no warning crash)
        fake_mem_ctrl = MagicMock()
        fake_mem_ctrl.fetch_page = AsyncMock(side_effect=BrowserMemoryDeferredError("RAM 23 MB < 350 MB"))
        with patch.object(mfb_mod, "get_playwright_browser_controller", return_value=fake_mem_ctrl):
            mfb_ram = await fetcher._afetch_via_browser()
            assert mfb_ram["status"] == "deferred_low_ram"
            assert mfb_ram["ratios"] == {}

        fxssi = FXSSISentimentFetcher(session=None)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment.get_playwright_browser_controller",
            return_value=fake_mem_ctrl,
        ):
            fx_ram = await fxssi._afetch_via_browser()
            assert fx_ram["status"] == "deferred_low_ram"
            assert fx_ram["ratios"] == {}
    finally:
        mfb_mod.MyFxBookSentimentFetcher.reset_api_session()
