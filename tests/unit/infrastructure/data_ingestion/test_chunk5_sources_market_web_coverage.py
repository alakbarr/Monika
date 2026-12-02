"""Full-coverage unit tests for Chunk 5 of infrastructure/data_ingestion (sources/ market/crypto/web/breaker — 9 files)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import runpy
import sys
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from monika.core.primitives import clock
from monika.core.security.ssrf_guard import SSRFViolationError
from monika.infrastructure.data_ingestion.sources import (
    circuit_breaker,
    coinglass_funding,
    crypto_orderbook_depth,
    dxy_yfinance,
    prediction_market,
    vix_mt5,
    vix_yfinance,
    web_reader,
    web_search,
)
from monika.infrastructure.database.domain_models.market import FedWatchProbability
from monika.infrastructure.database.models import DXYData, SystemConfig, VIXData


async def _ret(val: object) -> object:
    return val


class _ChunkStream:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def iter_chunked(self, size: int):
        for ch in self._chunks:
            yield ch


class _FakeHttpResp:
    def __init__(
        self,
        status: int = 200,
        json_data: object = None,
        text_data: str = "",
        chunks: list[bytes] | None = None,
        headers: dict[str, str] | None = None,
        reason: str = "OK",
        encoding: str | None = "utf-8",
        has_content: bool = True,
        exc: BaseException | None = None,
    ) -> None:
        self.status = status
        self._json = json_data
        self._text = text_data
        self.headers = headers or {}
        self.reason = reason
        self._enc = encoding
        self.content = _ChunkStream(chunks or []) if has_content else None
        self._exc = exc

    async def __aenter__(self) -> _FakeHttpResp:
        if self._exc is not None:
            raise self._exc
        return self

    async def __aexit__(self, *a: object) -> None:
        return None

    async def json(self, content_type: str | None = None) -> object:
        return self._json

    async def text(self) -> str:
        return self._text

    def get_encoding(self) -> str | None:
        return self._enc


class _FakeHttpSess:
    def __init__(self, seq: list[object]) -> None:
        self._seq = list(seq)

    def get(self, url: str, **kwargs: object) -> _FakeHttpResp:
        nxt = self._seq.pop(0)
        return (
            nxt
            if isinstance(nxt, _FakeHttpResp)
            else _FakeHttpResp(500, exc=nxt if isinstance(nxt, BaseException) else None)
        )

    def post(self, url: str, **kwargs: object) -> _FakeHttpResp:
        nxt = self._seq.pop(0)
        return (
            nxt
            if isinstance(nxt, _FakeHttpResp)
            else _FakeHttpResp(500, exc=nxt if isinstance(nxt, BaseException) else None)
        )


def test_circuit_breaker_and_crypto_orderbook_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        clock.set_simulated_now(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
        circuit_breaker.DataFeedCircuitBreaker.reset_instance()

        # 1. DataFeedCircuitBreaker
        fs_empty = circuit_breaker.FeedStatus(name="x")
        assert fs_empty.age_seconds == float("inf") and fs_empty.is_stale is True

        cb = circuit_breaker.DataFeedCircuitBreaker(custom_ttls={"custom_feed": 10.0})
        assert cb.check_feed("unregistered")["registered"] is False
        assert cb.is_feed_stale("unregistered") is True
        assert cb.is_tripped("unregistered") is False

        # Heartbeat new feed + metadata + check_feed + is_feed_stale custom max_age
        cb.record_feed_heartbeat("brand_new", metadata={"k": 1})
        assert cb.check_feed("brand_new")["registered"] is True
        assert cb.is_feed_stale("brand_new", max_age_seconds=5.0) is False

        # Trip with stale reason -> auto-reset on fresh heartbeat; trip non-stale -> wait cooldown
        assert cb.trip("mt5_ticks", reason="Feed stale", cooldown_seconds=300.0) is True
        assert cb.is_tripped("mt5_ticks") is True and cb.is_tripped() is True
        cb.record_feed_heartbeat("mt5_ticks")
        assert cb.is_tripped("mt5_ticks") is False

        cb.trip("fred", reason="upstream error", cooldown_seconds=60.0)
        assert cb.get_tripped_feeds()["fred"]["reason"] == "upstream error"
        assert cb.reset("missing_feed") is False
        assert cb.reset("fred") is True
        assert cb.reset(None) is False  # nothing tripped

        cb.trip("finnhub", reason="manual")
        assert cb.reset(None) is True  # resets all tripped

        # Trip unregistered feed (151) + evaluate_all_feeds auto_trip=False (231->220) & already tripped
        assert cb.trip("unregistered_dynamic", reason="manual") is True
        cb.evaluate_all_feeds(auto_trip=False, now=_now_plus(1000.0))
        ev_res = cb.evaluate_all_feeds(auto_trip=True, now=_now_plus(1000.0))
        assert ev_res["all_healthy"] is False and ev_res["circuit_breaker_tripped"] is True
        cb.evaluate_all_feeds(auto_trip=True, now=_now_plus(1000.0))  # already tripped skip
        report = cb.get_health_report(now=_now_plus(1000.0))
        assert report["is_tripped"] is True and "mt5_ticks" in report["tripped_feeds"]

        # EventBus publish non-fatal error path
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.core.primitives.event_bus.get_event_bus", lambda: (_ for _ in ()).throw(RuntimeError("bus err"))
            )
            cb.trip("market_quotes", reason="bus test")

        # Global singleton helpers
        inst = circuit_breaker.get_data_feed_circuit_breaker()
        circuit_breaker.record_feed_heartbeat("fred")
        assert inst.is_feed_stale("fred") is False
        circuit_breaker.DataFeedCircuitBreaker.reset_instance()

        # 2. CryptoOrderbookDepth
        assert crypto_orderbook_depth.CryptoOrderbookDepth._simulate_market_order_impact([], 100.0, True) == 0.0
        assert (
            crypto_orderbook_depth.CryptoOrderbookDepth._simulate_market_order_impact(
                [(0.0, 1.0), (100.0, 1.0)], 10.0, True
            )
            == 0.0
        )
        assert (
            crypto_orderbook_depth.CryptoOrderbookDepth._simulate_market_order_impact([(100.0, 0.01)], 50000.0, True)
            == 50.0
        )
        # Non-positive price/qty skipped, partial exhaustion then break, buy vs sell bps
        buy_slip = crypto_orderbook_depth.CryptoOrderbookDepth._simulate_market_order_impact(
            [(100.0, 1.0), (0.0, 1.0), (101.0, 2.0)], 200.0, is_buy=True
        )
        sell_slip = crypto_orderbook_depth.CryptoOrderbookDepth._simulate_market_order_impact(
            [(100.0, 1.0), (99.0, 2.0)], 200.0, is_buy=False
        )
        assert buy_slip > 0.0 and sell_slip > 0.0

        class _ObClient:
            def __init__(self, seq: list[object]) -> None:
                self._seq = seq

            def __enter__(self) -> _ObClient:
                return self

            def __exit__(self, *a: object) -> None:
                return None

            def get(self, url: str, headers: dict | None = None) -> object:
                nxt = self._seq.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt

        bin_book = {
            "bids": [["90000", "2.0"], ["89990", "2.0"]],
            "asks": [["90010", "2.0"], ["90020", "2.0"]],
        }
        okx_book = {"data": [{"bids": [["3000", "10.0"]], "asks": [["3005", "10.0"]]}]}
        zero_book = {"bids": [["0", "1"]], "asks": [["0", "1"]]}

        with monkeypatch.context() as mp:
            async_seq: list[object] = [
                (200, "application/json", json.dumps(bin_book).encode("utf-8")),
                (500, "text/plain", b""),
                (200, "application/json", json.dumps(okx_book).encode("utf-8")),
                (500, "text/plain", b""),
                RuntimeError("async okx err"),
            ]
            sync_seq = [
                (500, "text/plain", b""),
                (200, "application/json", json.dumps(okx_book).encode("utf-8")),
                RuntimeError("bin net err"),
                (200, "application/json", b"{}"),
                (200, "application/json", json.dumps(zero_book).encode("utf-8")),
            ]

            async def _fake_async_fetch(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
                nxt = async_seq.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                assert isinstance(nxt, tuple)
                return nxt

            def _fake_sync_fetch(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
                nxt = sync_seq.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt

            mp.setattr(
                crypto_orderbook_depth.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(fetch_public_url=_fake_async_fetch),
            )
            mp.setattr(crypto_orderbook_depth, "fetch_public_url_sync", _fake_sync_fetch)

            snap_bin = asyncio.run(crypto_orderbook_depth.CryptoOrderbookDepth.fetch_snapshot("BTC/USD"))
            assert snap_bin is not None and snap_bin.exchange == "Binance"

            snap_okx_async = asyncio.run(crypto_orderbook_depth.CryptoOrderbookDepth.fetch_snapshot("ETHUSD"))
            assert snap_okx_async is not None and snap_okx_async.exchange == "OKX"
            assert asyncio.run(crypto_orderbook_depth.CryptoOrderbookDepth.fetch_snapshot("BTCUSD")) is None

            snap_okx = crypto_orderbook_depth.CryptoOrderbookDepth.fetch_snapshot_sync("ETHUSD")
            assert snap_okx is not None and snap_okx.exchange == "OKX"

            assert crypto_orderbook_depth.CryptoOrderbookDepth.fetch_snapshot_sync("BTCUSD") is None
            assert crypto_orderbook_depth.CryptoOrderbookDepth.fetch_snapshot_sync("BTCUSD") is None
    finally:
        circuit_breaker.DataFeedCircuitBreaker.reset_instance()
        clock.reset_to_system_time()


def _now_plus(secs: float) -> float:
    return clock.now().timestamp() + secs


@pytest.mark.asyncio
async def test_coinglass_dxy_prediction_market_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        # 1. CoinglassFundingFetcher
        cg = coinglass_funding.CoinglassFundingFetcher(db_session)
        assert coinglass_funding.CoinglasFundingFetcher is coinglass_funding.CoinglassFundingFetcher

        with monkeypatch.context() as mp:
            # _fetch_mark_price_btc: Binance ok, Binance fail -> Bybit ok, both fail -> None
            mp.setattr(coinglass_funding, "fetch_with_retry", lambda *a, **kw: _ret({"markPrice": "95000.0"}))
            assert await cg._fetch_mark_price_btc() == 95000.0

            async def _mark_bybit(url: str, **kw: object):
                if "fapi.binance" in url:
                    return {"markPrice": "0"}
                return {"result": {"list": [{"markPrice": "94000.0"}]}}

            mp.setattr(coinglass_funding, "fetch_with_retry", _mark_bybit)
            assert await cg._fetch_mark_price_btc() == 94000.0

            async def _mark_bybit_invalid(url: str, **kw: object):
                if "fapi.binance" in url:
                    raise RuntimeError("bin mark fail")
                return {"result": {"list": []}}

            mp.setattr(coinglass_funding, "fetch_with_retry", _mark_bybit_invalid)
            assert await cg._fetch_mark_price_btc() is None

            async def _mark_bybit_zero(url: str, **kw: object):
                if "fapi.binance" in url:
                    return {}
                return {"result": {"list": [{"markPrice": "0"}]}}

            mp.setattr(coinglass_funding, "fetch_with_retry", _mark_bybit_zero)
            assert await cg._fetch_mark_price_btc() is None

            mp.setattr(
                coinglass_funding, "fetch_with_retry", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("all fail"))
            )
            assert await cg._fetch_mark_price_btc() is None

            # _fetch_bybit_open_interest empty list branch (49->55)
            mp.setattr(
                coinglass_funding, "fetch_with_retry", lambda *a, **kw: _ret({"retCode": 0, "result": {"list": []}})
            )
            assert await cg._fetch_bybit_open_interest() is None

            # fetch_open_interest_btc: Binance OI -> Bybit OI -> unavailable
            async def _oi_bin(url: str, **kw: object):
                if "openInterest" in url:
                    return {"openInterest": "123.4"}
                return {"markPrice": "90000.0"}

            mp.setattr(coinglass_funding, "fetch_with_retry", _oi_bin)
            oi_b = await cg.fetch_open_interest_btc()
            assert oi_b["status"] == "success" and oi_b["open_interest_coins"] == 123.4

            async def _oi_bybit(url: str, **kw: object):
                if "fapi.binance.com/fapi/v1/openInterest" in url:
                    raise RuntimeError("bin oi down")
                if "bybit.com/v5/market/open-interest" in url:
                    return {"retCode": 0, "result": {"list": [{"openInterest": "222.5"}]}}
                return None

            mp.setattr(coinglass_funding, "fetch_with_retry", _oi_bybit)
            oi_by = await cg.fetch_open_interest_btc()
            assert oi_by["status"] == "success" and oi_by["open_interest_usd"] is None

            mp.setattr(coinglass_funding, "fetch_with_retry", lambda *a, **kw: _ret(None))
            assert (await cg.fetch_open_interest_btc())["status"] == "unavailable"
            assert (await cg.fetch())["source"] == "unavailable"

            # Multi-exchange aggregate + Binance OI ok (129, 133->137) + list Binance + Bybit + OKX + Coinglass + SystemConfig error
            async def _multi_exch(url: str, **kw: object):
                if "fapi.binance.com/fapi/v1/openInterest" in url:
                    return {"openInterest": "500.0"}
                if "fapi.binance.com/fapi/v1/premiumIndex" in url:
                    return [{"lastFundingRate": "0.0006"}]
                if "bybit.com/v5/market/tickers" in url:
                    return {"result": {"list": [{"fundingRate": "0.0008"}]}}
                if "okx.com" in url:
                    return {"code": "0", "data": [{"fundingRate": "0.0007", "nextFundingRate": "0.0007"}]}
                return None

            mp.setattr(coinglass_funding, "fetch_with_retry", _multi_exch)
            res_agg = await cg.fetch()
            assert res_agg["source"] == "multi_exchange_aggregate" and "Strongly" in res_agg["interpretation"]

            # Exercise empty/missing field branches in fetch() (147->177, 150->177, 158->177, 161->177, 166->177, 168->177, 173-174, 185->192, 196->208, 199->208, 213->241, 218->214, 225->230)
            for bin_p, by_p, okx_p, cg_p in [
                (
                    [{"lastFundingRate": None}],
                    {"result": {"list": [{"other": 1}]}},
                    {"code": "0", "data": []},
                    {"code": "0", "data": "bad"},
                ),
                (
                    {"other": 1},
                    None,
                    {"code": "0", "data": [{"other": 1}]},
                    {"code": "0", "data": [{"other": 1}, {"rate": "0.0001"}]},
                ),
                ({"fundingRate": None}, None, None, None),
            ]:

                async def _edge_seq(url: str, bp=bin_p, byp=by_p, okp=okx_p, cgp=cg_p, **kw: object):
                    if "fapi.binance.com/fapi/v1/premiumIndex" in url:
                        return bp
                    if "bybit.com/v5/market/tickers" in url:
                        return byp
                    if "okx.com" in url:
                        return okp
                    if "coinglass" in url:
                        return cgp
                    return None

                mp.setattr(coinglass_funding, "fetch_with_retry", _edge_seq)
                await cg.fetch()

            async def _bin_exc_dapi_edge(url: str, **kw: object):
                if "fapi.binance.com/fapi/v1/openInterest" in url:
                    raise RuntimeError("bin oi err")
                if "fapi.binance.com/fapi/v1/premiumIndex" in url:
                    raise RuntimeError("bin p err")
                return None

            mp.setattr(coinglass_funding, "fetch_with_retry", _bin_exc_dapi_edge)
            await cg.fetch()

            for dapi_p in (["not-dict"], [{"lastFundingRate": None}]):

                async def _dapi_edge(url: str, dp=dapi_p, **kw: object):
                    if "dapi.binance.com" in url:
                        return dp
                    return None

                mp.setattr(coinglass_funding, "fetch_with_retry", _dapi_edge)
                await cg.fetch()

            # DAPI fallback + SystemConfig.upsert failure branch
            async def _dapi_only(url: str, **kw: object):
                if "fapi.binance.com/fapi/v1/premiumIndex" in url:
                    return None
                if "dapi.binance.com" in url:
                    return [{"lastFundingRate": "0.0002"}]
                if "bybit" in url or "okx" in url:
                    raise RuntimeError("sec err")
                return None

            mp.setattr(coinglass_funding, "fetch_with_retry", _dapi_only)
            mp.setattr(
                SystemConfig,
                "upsert",
                classmethod(lambda cls, *a, **kw: (_ for _ in ()).throw(RuntimeError("upsert err"))),
            )
            res_dapi = await cg.fetch()
            assert res_dapi["source"] == "Binance" and "Moderately" in res_dapi["interpretation"]

            # Coinglass fallback (dict Binance throws -> Coinglass invalid & valid rows -> Neutral/Short)
            async def _cg_only(url: str, **kw: object):
                if "coinglass" in url:
                    return {
                        "code": "0",
                        "data": [
                            "not-dict",
                            {"rate": "bad", "exchangeName": "Bad"},
                            {"rate": "-0.0003", "predictedRate": "bad", "exchangeName": "CGEx"},
                        ],
                    }
                return None

            mp.setattr(coinglass_funding, "fetch_with_retry", _cg_only)
            cg_nodb = coinglass_funding.CoinglassFundingFetcher(None)
            res_cg = await cg_nodb.fetch()
            assert res_cg["source"] == "CGEx" and "Short-biased" in res_cg["interpretation"]

            # Coinglass exception branch + neutral dict Binance response
            async def _cg_err(url: str, **kw: object):
                if "fapi.binance.com/fapi/v1/premiumIndex" in url:
                    return {"fundingRate": "0.00001"}
                if "coinglass" in url:
                    raise RuntimeError("cg err")
                return None

            mp.setattr(coinglass_funding, "fetch_with_retry", _cg_err)
            assert "Neutral" in (await cg_nodb.fetch())["interpretation"]

            async def _all_exch_none_cg_boom(url: str, **kw: object):
                if "coinglass" in url:
                    raise RuntimeError("cg down")
                return None

            mp.setattr(coinglass_funding, "fetch_with_retry", _all_exch_none_cg_boom)
            assert (await cg_nodb.fetch())["source"] == "unavailable"

        # 2. DXYFetcher
        assert dxy_yfinance._extract_float(None) is None
        assert dxy_yfinance._extract_float(float("nan")) is None
        assert dxy_yfinance._extract_float("104.5") == 104.5
        assert dxy_yfinance._extract_float("bad") is None
        assert dxy_yfinance._extract_float(pd.Series([105.0])) == 105.0
        assert dxy_yfinance._extract_float(pd.Series([], dtype=float)) is None
        assert dxy_yfinance._extract_float(np.array([106.0])) == 106.0
        assert dxy_yfinance._extract_float(np.array([])) is None
        assert dxy_yfinance._extract_float(object()) is None

        class _NumObj:
            def __str__(self) -> str:
                return "107.25"

        assert dxy_yfinance._extract_float(_NumObj()) == 107.25

        dxy = dxy_yfinance.DXYFetcher(db_session)
        assert await dxy.get_latest() is None

        with monkeypatch.context() as mp:
            # Tier 1 edge cases: empty/non-dict -> no timestamps -> null closes -> valid -> exception -> fallback Tier 2
            seq_dxy = [
                None,
                {"chart": {"result": []}},
                {"chart": {"result": [{"timestamp": [], "indicators": {"quote": [{}]}}]}},
                {"chart": {"result": [{"timestamp": [1700000000], "indicators": {"quote": [{"close": [None]}]}}]}},
                RuntimeError("direct err"),
                {"chart": {"result": [{"timestamp": [1700000000], "indicators": {"quote": [{"close": [104.2]}]}}]}},
            ]
            mp.setattr(
                dxy_yfinance,
                "fetch_with_retry",
                lambda *a, **kw: (
                    _ret(seq_dxy.pop(0))
                    if not isinstance(seq_dxy[0], Exception)
                    else (_ for _ in ()).throw(seq_dxy.pop(0))
                ),
            )
            assert await dxy._fetch_yahoo_direct("10d") is None
            assert await dxy._fetch_yahoo_direct("10d") is None
            assert await dxy._fetch_yahoo_direct("10d") is not None

            # Tier 2 fallback when Tier 1 returns None + Tier 2 timeout + Tier 2 error + MultiIndex df save + duplicate date skip
            mp.setattr(dxy_yfinance, "fetch_with_retry", lambda *a, **kw: _ret(None))
            idx = pd.MultiIndex.from_tuples([("Close", "DX-Y.NYB")])
            df_multi = pd.DataFrame(
                [[105.5], [None]],
                index=["2026-11-19", "2026-11-20"],
                columns=idx,
            )
            mp.setattr(dxy_yfinance.yf, "download", lambda *a, **kw: df_multi)
            assert await dxy.fetch("5d") == 1
            # Duplicate save -> saved == 0
            assert await dxy.fetch("5d") == 0
            assert (await dxy.get_latest())["close"] == pytest.approx(105.5)

            # safe_commit False branch (239-240) + _save without Close col & defensive DB execute shapes
            mp.setattr("monika.infrastructure.database.safe_ops.safe_commit", lambda *a, **kw: _ret(False))
            df_new = pd.DataFrame({"Close": [106.1]}, index=[pd.Timestamp("2026-11-22", tz="UTC")])
            assert await dxy._save(df_new) == 0
            assert await dxy._save(pd.DataFrame({"Other": [1.0]})) == 0
            for d_idx, fake_res in enumerate(
                (
                    SimpleNamespace(),
                    SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: "not-list")),
                    SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [None])),
                )
            ):
                mp.setattr(db_session, "execute", lambda *a, r=fake_res, **kw: _ret(r))
                await dxy._save(
                    pd.DataFrame({"Close": [106.2]}, index=[pd.Timestamp(f"2026-11-{23 + d_idx}", tz="UTC")])
                )

            # Timeout / Exception in _fetch_yfinance
            mp.setattr(
                dxy_yfinance.asyncio,
                "wait_for",
                lambda coro, timeout=10.0: (coro.close(), (_ for _ in ()).throw(asyncio.TimeoutError()))[1],
            )
            assert await dxy.fetch("5d") == 0
            mp.setattr(
                dxy_yfinance.asyncio,
                "wait_for",
                lambda coro, timeout=10.0: (coro.close(), (_ for _ in ()).throw(RuntimeError("yf down")))[1],
            )
            assert await dxy._fetch_yfinance("5d") is None

        # 3. PredictionMarketClient
        pm = prediction_market.PredictionMarketClient(db_session)
        assert (await pm.fetch_clob_orderbook(""))["error"] == "Missing token_id"

        # Simulated clock mode: with session + without session (get_session) + corrupt JSON in FedWatchProbability
        sim_dt = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
        clock.set_simulated_now(sim_dt)
        db_session.add_all(
            [
                FedWatchProbability(
                    meeting_date="2026-12-18",
                    probabilities_json=json.dumps({"HOLD": 80.0, "CUT 25": 0.2}),
                    fetched_at=sim_dt - timedelta(hours=1),
                ),
                FedWatchProbability(
                    meeting_date="2027-01-29",
                    probabilities_json="{bad-json",
                    fetched_at=sim_dt - timedelta(hours=2),
                ),
            ]
        )
        await db_session.flush()
        sim_evs = await pm.fetch_macro_events()
        assert len(sim_evs) == 2

        @contextlib.asynccontextmanager
        async def _pm_sess():
            yield db_session

        pm_nodb = prediction_market.PredictionMarketClient(None)
        with monkeypatch.context() as mp:
            mp.setattr("monika.infrastructure.database.db.get_session", _pm_sess)
            assert len(await pm_nodb.fetch_macro_events()) == 2
        clock.reset_to_system_time()

        # Live Gamma + CLOB + ingest_and_persist
        gamma_payload = [
            "not-dict",
            {"id": "skip", "title": "Sports", "description": "Soccer"},
            {
                "id": "ev1",
                "title": "Fed Interest Rate & Tariff War & CPI Inflation",
                "description": "Macro",
                "markets": [
                    "not-dict",
                    {
                        "id": "m1",
                        "question": "Tariff > 50%?",
                        "outcomePrices": '["0.65", "0.35"]',
                        "clobTokenIds": '["tok1"]',
                    },
                    {
                        "id": "m2",
                        "question": "Fallback price",
                        "outcomePrices": [0.4],  # len < 2 -> fallback lastTradePrice
                        "lastTradePrice": "0.42",
                        "clobTokenIds": ["tok2"],
                    },
                    {
                        "id": "m3",
                        "question": "Bad json",
                        "outcomePrices": "{bad",
                        "lastTradePrice": "bad",
                        "clobTokenIds": "{bad",
                    },
                ],
            },
            {
                "id": "ev2",
                "title": "US CPI inflation path",
                "description": "CPI",
                "markets": [
                    {"id": "m4", "question": "CPI > 3%?", "outcomePrices": '["0.30", "0.70"]', "clobTokenIds": "[]"}
                ],
            },
            {
                "id": "ev3",
                "title": "Trade tariff shock",
                "description": "Tariff",
                "markets": [{"id": "m5", "question": "Tariff?", "outcomePrices": '["0.80", "0.20"]'}],
            },
        ]
        with monkeypatch.context() as mp:
            mp.setattr(prediction_market, "fetch_with_retry", lambda *a, **kw: _ret(None))
            assert await pm.fetch_macro_events() == []
            assert "error" in await pm.fetch_clob_orderbook("tok1")

            mp.setattr(
                prediction_market,
                "fetch_with_retry",
                lambda *a, **kw: _ret({"bids": [{"price": "0.60"}], "asks": [{"price": "0.62"}]}),
            )
            ob = await pm.fetch_clob_orderbook("tok1")
            assert ob["spread"] == 0.02

            mp.setattr(prediction_market, "fetch_with_retry", lambda *a, **kw: _ret(gamma_payload))
            ing1 = await pm.ingest_and_persist()
            ing2 = await pm.ingest_and_persist()  # existing SystemConfig update
            assert ing1["sentiment_bias"] == "RISK_OFF" and ing2["events_count"] == 3
            assert (await pm_nodb.ingest_and_persist())["sentiment_bias"] == "RISK_OFF"

            # Non-matching title (recession) & empty geopolitics (261->244, 267->272)
            mp.setattr(
                prediction_market,
                "fetch_with_retry",
                lambda *a, **kw: _ret(
                    [
                        {
                            "id": "ev_rec",
                            "title": "US recession risk",
                            "description": "recession",
                            "markets": [{"id": "mr", "question": "Recession?", "outcomePrices": '["0.20", "0.80"]'}],
                        }
                    ]
                ),
            )
            assert (await pm.ingest_and_persist())["sentiment_bias"] == "NEUTRAL"

            # Low-prob geopolitics (269->272)
            mp.setattr(
                prediction_market,
                "fetch_with_retry",
                lambda *a, **kw: _ret(
                    [
                        {
                            "id": "ev_lg",
                            "title": "Trade tariff mild",
                            "description": "tariff",
                            "markets": [{"id": "mlg", "question": "Tariff?", "outcomePrices": '["0.20", "0.80"]'}],
                        }
                    ]
                ),
            )
            assert (await pm.ingest_and_persist())["sentiment_bias"] == "NEUTRAL"
    finally:
        clock.reset_to_system_time()


@pytest.mark.asyncio
async def test_vix_mt5_and_vix_yfinance_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. MT5VIXFetcher
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.brokers.mt5.broker_time.BrokerTimeResolver.resolve_offset_seconds", lambda: 0)
        mp.setitem(sys.modules, "MetaTrader5", SimpleNamespace(terminal_info=lambda: SimpleNamespace(connected=False)))
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None

        fake_mt5_tick = SimpleNamespace(
            TIMEFRAME_M5=5,
            terminal_info=lambda: SimpleNamespace(connected=True),
            symbol_info=lambda s: SimpleNamespace(visible=False) if s == "VIX" else None,
            symbol_select=lambda s, flag: True,
            symbol_info_tick=lambda s: SimpleNamespace(last=18.5, time=1700000000),
            copy_rates_from_pos=lambda *a: None,
        )
        mp.setitem(sys.modules, "MetaTrader5", fake_mt5_tick)
        res_t = await vix_mt5.MT5VIXFetcher.fetch_vix()
        assert res_t is not None and res_t[0] == 18.5

        fake_mt5_bar = SimpleNamespace(
            TIMEFRAME_M5=5,
            terminal_info=lambda: SimpleNamespace(connected=True),
            symbol_info=lambda s: SimpleNamespace(visible=True) if s == "VOLX" else None,
            symbol_select=lambda s, flag: True,
            symbol_info_tick=lambda s: None,
            copy_rates_from_pos=lambda *a: [{"close": 19.2, "time": 1700000000}] if a[0] == "VOLX" else None,
        )
        mp.setitem(sys.modules, "MetaTrader5", fake_mt5_bar)
        res_b = await vix_mt5.MT5VIXFetcher.fetch_vix()
        assert res_b is not None and res_b[0] == 19.2

        fake_mt5_edge = SimpleNamespace(
            TIMEFRAME_M5=5,
            terminal_info=lambda: SimpleNamespace(connected=True),
            symbol_info=lambda s: SimpleNamespace(visible=True),
            symbol_select=lambda s, flag: True,
            symbol_info_tick=lambda s: SimpleNamespace(last=-1.0, time=0),
            copy_rates_from_pos=lambda s, tf, pos, cnt: [] if s == "VIX" else [{"close": -1.0, "time": 1700000000}],
        )
        mp.setitem(sys.modules, "MetaTrader5", fake_mt5_edge)
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None

        fake_mt5_empty = SimpleNamespace(
            TIMEFRAME_M5=5,
            terminal_info=lambda: SimpleNamespace(connected=True),
            symbol_info=lambda s: None,
        )
        mp.setitem(sys.modules, "MetaTrader5", fake_mt5_empty)
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None

        # Exception + CancelledError
        mp.setattr(vix_mt5.asyncio, "to_thread", lambda fn: (_ for _ in ()).throw(RuntimeError("mt5 boom")))
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None
        mp.setattr(vix_mt5.asyncio, "to_thread", lambda fn: (_ for _ in ()).throw(asyncio.CancelledError()))
        with pytest.raises(asyncio.CancelledError):
            await vix_mt5.MT5VIXFetcher.fetch_vix()

    # 2. VIXFetcher
    assert vix_yfinance._extract_float(None) is None
    assert vix_yfinance._extract_float(-5.0) is None
    assert vix_yfinance._extract_float(True) is None
    assert vix_yfinance._extract_float("20.5") == 20.5
    assert vix_yfinance._extract_float("bad") is None
    assert vix_yfinance._extract_float(pd.Series([15.2])) == 15.2
    assert vix_yfinance._extract_float(pd.Series([], dtype=float)) is None
    assert vix_yfinance._extract_float(np.array([16.3])) == 16.3
    assert vix_yfinance._extract_float(np.array([])) is None
    assert vix_yfinance._extract_float(object()) is None

    class _VixNum:
        def __str__(self) -> str:
            return "17.5"

    assert vix_yfinance._extract_float(_VixNum()) == 17.5

    vix = vix_yfinance.VIXFetcher(db_session, fred_api_key="fkey")
    assert await vix.get_latest() is None
    assert await vix._save_single(datetime(2026, 11, 20, tzinfo=UTC), -1.0) == 0
    assert await vix._save_single(datetime(2026, 11, 20), 18.0) == 1
    assert await vix._save_single(datetime(2026, 11, 20, tzinfo=UTC), 19.0) == 1

    # Tier 0 hit vs Tier 0 exception -> Tier 1/2/3/4
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
            lambda: _ret((21.0, datetime(2026, 11, 21, tzinfo=UTC))),
        )
        assert await vix.fetch("5d") == 1

        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
            lambda: (_ for _ in ()).throw(RuntimeError("t0 err")),
        )

        # Tier 1 edge cases -> Tier 2 CBOE CDN -> Tier 3 FRED -> Tier 4 yfinance
        cboe_csv = "\n".join(
            ["DATE,OPEN,HIGH,LOW,CLOSE"] + [f"11/{(i % 28) + 1:02d}/2026,18,19,17,{18 + (i % 3)}" for i in range(15)]
        )
        fred_json = {
            "observations": [
                {"date": "2026-11-18", "value": "."},
                {"date": "2026-11-18", "value": "bad"},
                {"date": "2026-11-17", "value": "19.5"},
            ]
        }

        mp.setattr(
            vix_yfinance, "fetch_with_retry", lambda *a, **kw: _ret(cboe_csv if "cboe.com" in str(a[0]) else None)
        )
        assert await vix.fetch("5d") > 0

        # Tier 2 edge cases: None, bad columns, exception
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: _ret("DATE,ONLY\n1,2\n"))
        assert await vix._fetch_cboe_cdn("5d") is None
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("cboe err")))
        assert await vix._fetch_cboe_cdn("5d") is None

        # Tier 1 valid + edge variants
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: _ret({"chart": {"result": []}}))
        assert await vix._fetch_yahoo_direct() is None
        mp.setattr(
            vix_yfinance,
            "fetch_with_retry",
            lambda *a, **kw: _ret({"chart": {"result": [{"timestamp": [], "indicators": {"quote": [{}]}}]}}),
        )
        assert await vix._fetch_yahoo_direct() is None
        mp.setattr(
            vix_yfinance,
            "fetch_with_retry",
            lambda *a, **kw: _ret(
                {"chart": {"result": [{"timestamp": [1700000000], "indicators": {"quote": [{"close": [None]}]}}]}}
            ),
        )
        assert await vix._fetch_yahoo_direct() is None
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("y err")))
        assert await vix._fetch_yahoo_direct() is None
        mp.setattr(
            vix_yfinance,
            "fetch_with_retry",
            lambda *a, **kw: _ret(
                {"chart": {"result": [{"timestamp": [1700000000], "indicators": {"quote": [{"close": [22.5]}]}}]}}
            ),
        )
        assert await vix._fetch_yahoo_direct() is not None

        # Tier 3 FRED missing key, non-dict, empty obs, valid obs, exception
        vix_nokey = vix_yfinance.VIXFetcher(db_session, fred_api_key="")
        assert await vix_nokey._fetch_fred() is None
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: _ret(None))
        assert await vix._fetch_fred() is None
        from monika.infrastructure.data_ingestion.sources._fred_client import FREDClientCoordinator

        FREDClientCoordinator.reset()
        mp.setattr(
            vix_yfinance,
            "fetch_with_retry",
            lambda *a, **kw: _ret({"observations": [{"date": "2026-11-18", "value": "bad"}]}),
        )
        assert await vix._fetch_fred() is None
        FREDClientCoordinator.reset()
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: _ret(fred_json))
        assert await vix._fetch_fred() is not None
        FREDClientCoordinator.reset()
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("fred err")))
        assert await vix._fetch_fred() is None

        # Tier 4 fallback all failed + MultiIndex _save + safe_commit False + fetch_market_asset
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: _ret(None))
        mp.setattr(vix_yfinance.yf, "download", lambda *a, **kw: pd.DataFrame())
        assert await vix.fetch("5d") == 0

        idx = pd.MultiIndex.from_tuples([("Close", "^VIX")])
        df_v = pd.DataFrame([[23.4], [-1.0]], index=["2026-11-23", "2026-11-24"], columns=idx)
        assert await vix._save(df_v) == 1
        assert await vix._save(df_v) == 0  # duplicate skip

        mp.setattr("monika.infrastructure.database.safe_ops.safe_commit", lambda *a, **kw: _ret(False))
        assert await vix._save(pd.DataFrame({"Close": [24.0]}, index=[pd.Timestamp("2026-11-25", tz="UTC")])) == 0
        assert await vix._save(pd.DataFrame({"Other": [1.0]})) == 0
        with monkeypatch.context() as mp_ex:
            for v_idx, fake_r in enumerate(
                (SimpleNamespace(), SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: "bad")))
            ):
                mp_ex.setattr(db_session, "execute", lambda *a, r=fake_r, **kw: _ret(r))
                await vix._save(
                    pd.DataFrame({"Close": [24.5]}, index=[pd.Timestamp(f"2026-11-{26 + v_idx}", tz="UTC")])
                )

        # fetch_market_asset direct (valid + edge misses) + fallback
        mp.setattr(
            vix_yfinance,
            "fetch_with_retry",
            lambda *a, **kw: _ret(
                {"chart": {"result": [{"timestamp": [1700000000], "indicators": {"quote": [{"close": [500.0]}]}}]}}
            ),
        )
        assert await vix.fetch_market_asset("QQQ") is not None
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: _ret(None))
        mp.setattr(vix_yfinance.yf, "download", lambda *a, **kw: pd.DataFrame({"Close": [501.0]}))
        assert await vix.fetch_market_asset("QQQ") is not None
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: _ret({"chart": {"result": []}}))
        assert await vix.fetch_market_asset("QQQ") is not None
        mp.setattr(
            vix_yfinance,
            "fetch_with_retry",
            lambda *a, **kw: _ret(
                {"chart": {"result": [{"timestamp": [1700000000], "indicators": {"quote": [{"close": [None]}]}}]}}
            ),
        )
        assert await vix.fetch_market_asset("QQQ") is not None
        mp.setattr(vix_yfinance, "fetch_with_retry", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("direct mkt")))
        assert await vix.fetch_market_asset("QQQ") is not None
        mp.setattr(vix_yfinance.yf, "download", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("yf mkt")))
        assert await vix.fetch_market_asset("QQQ") is None

        # _fetch_yfinance timeout & exception
        mp.setattr(
            vix_yfinance.asyncio,
            "wait_for",
            lambda coro, timeout=10.0: (coro.close(), (_ for _ in ()).throw(asyncio.TimeoutError()))[1],
        )
        assert await vix._fetch_yfinance() is None
        mp.setattr(
            vix_yfinance.asyncio,
            "wait_for",
            lambda coro, timeout=10.0: (coro.close(), (_ for _ in ()).throw(RuntimeError("t4 err")))[1],
        )
        assert await vix._fetch_yfinance() is None

    assert (await vix.get_latest()) is not None

    # __main__ coverage
    with monkeypatch.context() as mp:

        @contextlib.asynccontextmanager
        async def _vix_main_sess():
            yield db_session

        mp.setattr("dotenv.load_dotenv", lambda *a, **kw: True)
        mp.setattr("monika.infrastructure.database.db.init_db", lambda: _ret(None))
        mp.setattr("monika.infrastructure.database.db.get_session", _vix_main_sess)
        mp.setattr("monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix", lambda: _ret(None))
        mp.setattr("monika.infrastructure.llm.rate_limiting.http_retry.fetch_with_retry", lambda *a, **kw: _ret(None))
        mp.setattr("yfinance.download", lambda *a, **kw: pd.DataFrame())
        assert vix_yfinance.__file__ is not None
        vix_th = threading.Thread(target=lambda: runpy.run_path(vix_yfinance.__file__, run_name="__main__"))
        vix_th.start()
        vix_th.join(timeout=10.0)
        mp.setattr(sys, "platform", "linux")
        from sqlalchemy import delete as sa_del_vix

        await db_session.execute(sa_del_vix(VIXData))
        await db_session.flush()
        vix_th2 = threading.Thread(target=lambda: runpy.run_path(vix_yfinance.__file__, run_name="__main__"))
        vix_th2.start()
        vix_th2.join(timeout=10.0)


@pytest.mark.asyncio
async def test_web_reader_and_web_search_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        web_search.WebSearchService.reset()

        # 1. WebReader helpers & SSRF / IP checks
        assert web_reader.is_challenge_or_empty(403) is True
        assert web_reader.is_challenge_or_empty(200, "Just a moment...", "") is True
        assert web_reader.is_challenge_or_empty(200, "short", '<div id="root"></div>') is True
        assert web_reader.is_challenge_or_empty(200, "Long enough non challenge text " * 5, "<p>ok</p>") is False
        assert web_reader.is_prohibited_ip("127.0.0.1") is True

        with monkeypatch.context() as mp:
            mp.setattr(web_reader, "async_validate_request_url", lambda u: _ret(u))
            assert await web_reader.validate_url_ip("https://example.com") is None
            mp.setattr(
                web_reader, "async_validate_request_url", lambda u: (_ for _ in ()).throw(SSRFViolationError("private"))
            )
            assert "SSRF blocked" in (await web_reader.validate_url_ip("https://127.0.0.1") or "")
            mp.setattr(web_reader, "async_validate_request_url", lambda u: (_ for _ in ()).throw(RuntimeError("dns")))
            assert "DNS resolution failed" in (await web_reader.validate_url_ip("https://bad.invalid") or "")

        wr = web_reader.WebReader(max_chars=120, allow_wayback_fallback=True, browser_fallback=True)
        assert (await wr.read_url("ftp://example.com"))["success"] is False

        # _extract_content: deep DOM bomb, colspan clamping, h1 fallback, hidden strip, no-block fallback, truncation
        deep_html = "<div>" * 600 + "hi" + "</div>" * 600
        assert "nesting depth" in wr._extract_content("https://ex.com", deep_html)["error"]
        rich_html = (
            "<html><body><nav><svg>Nested</svg></nav><h1>Heading Title</h1><br>"
            '<span style="color: red">Visible note</span>'
            '<div style="display:none"><span style="opacity:0">Hidden prompt injection</span></div>'
            '<table><tr><td colspan="200">A</td><td colspan="2">Ok</td><td colspan="bad">B</td></tr></table>'
            "<article><p>" + ("Word " * 40) + "</p></article></body></html>"
        )
        ext = wr._extract_content("https://ex.com", rich_html)
        assert ext["title"] == "Heading Title" and ext["truncated"] is True and "Hidden" not in ext["content"]
        assert (
            "Body root"
            in wr._extract_content("https://ex.com", "<body><p>Body root text longer than twenty</p></body>")["content"]
        )
        assert wr._extract_content("https://ex.com", "\x00")["success"] is True
        plain_html = "<html><title>T</title><body>hi</body></html>"
        assert "hi" in wr._extract_content("https://ex.com", plain_html)["content"]

        # PDF extraction (blank + non-blank page -> mock pypdf PdfReader + error path)
        fake_page_blank = SimpleNamespace(extract_text=lambda: "   ")
        fake_page = SimpleNamespace(extract_text=lambda: "Page one text")
        with monkeypatch.context() as mp:
            mp.setitem(
                sys.modules,
                "pypdf",
                SimpleNamespace(PdfReader=lambda bio: SimpleNamespace(pages=[fake_page_blank, fake_page])),
            )
            pdf_res = wr._extract_pdf_content("https://ex.com/a.pdf", b"%PDF-1.4")
            assert pdf_res is not None and pdf_res["engine"] == "pypdf"
            mp.setitem(
                sys.modules,
                "pypdf",
                SimpleNamespace(PdfReader=lambda bio: (_ for _ in ()).throw(ValueError("bad pdf"))),
            )
            assert wr._extract_pdf_content("https://ex.com/a.pdf", b"bad") is None

        # _read_url_with_browser variants
        class _FakeCtrl:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            async def get_or_open_page(self, sid: str, url: str = "") -> object:
                if self.mode == "none":
                    return None
                if self.mode == "cancel":
                    raise asyncio.CancelledError()
                if self.mode == "timeout":
                    raise asyncio.TimeoutError()
                if self.mode == "unavail":
                    raise web_reader.PlaywrightUnavailableError("no pw")
                if self.mode == "err":
                    raise RuntimeError("pw err")
                if self.mode == "snap":
                    return object()
                return SimpleNamespace(
                    content=lambda: _ret(
                        ""
                        if self.mode == "empty"
                        else "<html><body><p>" + ("Browser content " * 10) + "</p></body></html>"
                    )
                )

            async def get_snapshot(self, sid: str) -> object:
                return SimpleNamespace(title="Snap", text_excerpt="Snapshot paragraph text here.")

            async def close_session(self, sid: str) -> None:
                if self.mode == "snap":
                    raise RuntimeError("close err")

        with monkeypatch.context() as mp:
            mp.setattr(web_reader, "validate_url_ip", lambda u: _ret("SSRF"))
            assert await wr._read_url_with_browser("https://127.0.0.1") is None

            mp.setattr(web_reader, "validate_url_ip", lambda u: _ret(None))
            for mode in ("none", "empty", "timeout", "unavail", "err", "snap", "ok"):
                mp.setattr(web_reader, "get_playwright_browser_controller", lambda m=mode: _FakeCtrl(m))
                b_res = await wr._read_url_with_browser("https://example.com")
                if mode in ("snap", "ok"):
                    assert b_res is not None and b_res["engine"] == "browser"
                else:
                    assert b_res is None

            mp.setattr(web_reader, "get_playwright_browser_controller", lambda: _FakeCtrl("cancel"))
            with pytest.raises(asyncio.CancelledError):
                await wr._read_url_with_browser("https://example.com")

        # _read_archive_fallback disabled, SSRF blocked, 200 ok, oversized, short, exception
        wr_no_wb = web_reader.WebReader(allow_wayback_fallback=False)
        assert await wr_no_wb._read_archive_fallback("https://example.com") is None
        with monkeypatch.context() as mp:
            mp.setattr(web_reader, "validate_url_ip", lambda u: _ret("SSRF wb"))
            assert await wr._read_archive_fallback("https://example.com") is None
            mp.setattr(web_reader, "validate_url_ip", lambda u: _ret(None))
            long_body = ("<p>" + ("Archived text " * 20) + "</p>").encode("utf-8")
            wb_sess = _FakeHttpSess(
                [
                    _FakeHttpResp(200, chunks=[long_body]),
                    _FakeHttpResp(200, chunks=[b"x" * (wr.max_body_bytes + 1)]),
                    _FakeHttpResp(200, chunks=[b"<p>tiny</p>"]),
                    _FakeHttpResp(404),
                    RuntimeError("wb err"),
                ]
            )
            mp.setattr(
                web_reader.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(wb_sess)),
            )
            arch_ok = await wr._read_archive_fallback("https://example.com")
            assert arch_ok is not None and arch_ok["engine"] == "archive_fallback"
            assert await wr._read_archive_fallback("https://example.com") is None
            assert await wr._read_archive_fallback("https://example.com") is None
            assert await wr._read_archive_fallback("https://example.com") is None
            assert await wr._read_archive_fallback("https://example.com") is None

        # Full read_url flows: SSRF block, redirects > 3, missing Location + HTTP 403 -> browser fallback, binary MIME, oversized, PDF, SPA -> browser -> wayback, timeout -> browser, generic exc
        with monkeypatch.context() as mp:
            mp.setattr(web_reader, "validate_url_ip", lambda u: _ret("SSRF err"))
            assert (await wr.read_url("https://example.com"))["error"] == "SSRF err"

            mp.setattr(web_reader, "validate_url_ip", lambda u: _ret(None))
            mp.setattr(web_reader, "get_playwright_browser_controller", lambda: _FakeCtrl("none"))
            sess_r = _FakeHttpSess(
                [
                    _FakeHttpResp(302, headers={"Location": "/r1"}),
                    _FakeHttpResp(302, headers={"Location": "/r2"}),
                    _FakeHttpResp(302, headers={"Location": "/r3"}),
                    _FakeHttpResp(302, headers={"Location": "/r4"}),
                    _FakeHttpResp(301, headers={}),  # missing Location
                    _FakeHttpResp(403, reason="Forbidden"),
                    _FakeHttpResp(404, reason="Not Found"),
                    _FakeHttpResp(200, chunks=[b"x" * (wr.max_body_bytes + 1)]),
                    _FakeHttpResp(200, chunks=[b"img"], headers={"Content-Type": "image/png; charset=binary"}),
                    _FakeHttpResp(
                        200,
                        chunks=[b"<html><body>short</body></html>"],
                        headers={"Content-Type": "text/plain"},
                        encoding="unknown-enc-xyz",
                    ),
                    asyncio.TimeoutError(),
                    RuntimeError("net boom"),
                ]
            )
            mp.setattr(
                web_reader.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_r)),
            )

            assert "Too many redirects" in (await wr.read_url("https://example.com"))["error"]
            assert (
                "Too many redirects" in (await wr.read_url("https://example.com"))["error"]
            )  # missing Location falls out of loop
            assert (await wr.read_url("https://example.com"))["status"] == 403
            assert (await wr.read_url("https://example.com"))["status"] == 404
            assert "exceeded" in (await wr.read_url("https://example.com"))["error"]
            assert "Unsupported binary" in (await wr.read_url("https://example.com"))["error"]
            assert (await wr.read_url("https://example.com"))["success"] is True
            assert (await wr.read_url("https://example.com"))["error"] == "Request timed out"
            assert "net boom" in (await wr.read_url("https://example.com"))["error"]

            # PDF fallback when pypdf fails (331->335) + browser_fallback=False timeout (389->393) + SPA with allow_wayback=False (372->376)
            wr_plain = web_reader.WebReader(browser_fallback=False, allow_wayback_fallback=False)
            wr_plain_bf = web_reader.WebReader(browser_fallback=True, allow_wayback_fallback=False)
            mp.setitem(
                sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda bio: (_ for _ in ()).throw(ValueError("bad")))
            )
            sess_edges = _FakeHttpSess(
                [
                    _FakeHttpResp(200, chunks=[b"%PDF-1.4 text"]),
                    asyncio.TimeoutError(),
                    _FakeHttpResp(200, chunks=[b'<div id="root"></div>']),
                ]
            )
            mp.setattr(
                web_reader.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_edges)),
            )
            assert (await wr_plain.read_url("https://example.com/a.pdf"))["success"] is True
            assert (await wr_plain.read_url("https://example.com"))["error"] == "Request timed out"
            assert (await wr_plain_bf.read_url("https://example.com"))["success"] is True

            # Successful PDF + browser fallback on 403/timeout/challenge + wayback fallback
            mp.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda bio: SimpleNamespace(pages=[fake_page])))
            sess_fb = _FakeHttpSess(
                [
                    _FakeHttpResp(200, chunks=[b"%PDF-1.4"]),
                    _FakeHttpResp(403, reason="WAF"),
                    _FakeHttpResp(200, chunks=[b'<div id="root"></div>']),
                    asyncio.TimeoutError(),
                ]
            )
            mp.setattr(
                web_reader.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_fb)),
            )
            mp.setattr(web_reader, "get_playwright_browser_controller", lambda: _FakeCtrl("ok"))
            assert (await wr.read_url("https://example.com/doc.pdf"))["engine"] == "pypdf"
            assert (await wr.read_url("https://example.com"))["engine"] == "browser"
            assert (await wr.read_url("https://example.com"))["engine"] == "browser"
            assert (await wr.read_url("https://example.com"))["engine"] == "browser"

            # Challenge -> browser None -> wayback success
            sess_wb = _FakeHttpSess([_FakeHttpResp(200, chunks=[b'<div id="root"></div>'])])
            mp.setattr(
                web_reader.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_wb)),
            )
            mp.setattr(web_reader, "get_playwright_browser_controller", lambda: _FakeCtrl("none"))
            mp.setattr(wr, "_read_archive_fallback", lambda u: _ret({"success": True, "engine": "archive_fallback"}))
            assert (await wr.read_url("https://example.com"))["engine"] == "archive_fallback"

            sess_wb_miss = _FakeHttpSess([_FakeHttpResp(200, chunks=[b'<div id="root"></div>'])])
            mp.setattr(
                web_reader.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_wb_miss)),
            )
            mp.setattr(wr, "_read_archive_fallback", lambda u: _ret(None))
            assert (await wr.read_url("https://example.com"))["success"] is True

        # 2. WebSearchService + SearchMemo + _read_bounded_text
        # _read_bounded_text both iter_chunked and .text() paths
        assert await web_search._read_bounded_text(_FakeHttpResp(200, chunks=[b"hello"]), 100) == "hello"
        with pytest.raises(ValueError, match="exceeded"):
            await web_search._read_bounded_text(_FakeHttpResp(200, chunks=[b"x" * 20]), 5)
        assert await web_search._read_bounded_text(_FakeHttpResp(200, text_data="txt", has_content=False), 100) == "txt"
        with pytest.raises(ValueError, match="exceeded"):
            await web_search._read_bounded_text(_FakeHttpResp(200, text_data="x" * 20, has_content=False), 5)

        # SearchMemo coalescing & exception propagation
        memo = web_search.SearchMemo()
        gate_m = asyncio.Event()

        async def _slow_search() -> dict:
            await gate_m.wait()
            return {"ok": True}

        t1 = asyncio.create_task(memo.execute_coalesced("k1", _slow_search))
        await asyncio.sleep(0)
        t2 = asyncio.create_task(memo.execute_coalesced("k1", _slow_search))
        gate_m.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1 == {"ok": True} and r2["coalesced"] is True

        async def _boom_search() -> dict:
            raise RuntimeError("memo boom")

        with pytest.raises(RuntimeError, match="memo boom"):
            await memo.execute_coalesced("k2", _boom_search)

        # Config parsing edge branches (133->131, 135->140, 138->136, 140->127), properties, LRU cache eviction
        monkeypatch.setenv("TRAVILY_API_KEYS", "tva ${BAD} tva")
        assert web_search.WebSearchService({}).tavily_keys == ["tva"]
        monkeypatch.setenv("TRAVILY_API_KEYS", "")
        monkeypatch.setenv("TAVILY_API_KEYS", "")
        monkeypatch.setenv("TAVILY_API_KEY", "${UNRESOLVED}")
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "")
        monkeypatch.setenv("BRAVE_API_KEY", "brave-k1")
        assert web_search.WebSearchService({"search": {"tavily_api_keys": 12345}}).key_count == 0
        assert web_search.WebSearchService({"search": {"tavily_api_keys": ["${BAD}", "x", "x"]}}).tavily_keys == ["x"]

        ws = web_search.WebSearchService(
            {
                "search": {
                    "tavily_api_keys": ["tv1", "tv2"],
                    "cache_ttl_minutes": "not-float",
                    "max_cache_size": 1,
                }
            }
        )
        assert ws.key_count == 2 and ws.tavily_keys == ["tv1", "tv2"]
        assert ws._get_next_tavily_key() == "tv1"
        ws.tavily_keys = []
        assert ws._get_next_tavily_key() is None
        ws.tavily_keys = ["tv1", "tv2"]
        ws._put_cache("a", (clock.now(), {"r": 1}))
        ws._put_cache("b", (clock.now(), {"r": 2}))
        assert len(ws._cache) == 1

        # Empty query
        assert (await ws.search("   "))["provider"] == "none"

        # Tavily 200 -> cache hit -> expiry -> Brave fallback -> DuckDuckGo fallback
        with monkeypatch.context() as mp:
            ddg_html = (
                '<div class="result"><a class="result__snippet">no link</a></div>'
                '<div class="result"><a class="result__a" href="https://duckduckgo.com/l/?uddg=">EmptyUddg</a></div>'
                '<div class="result"><a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fed.com">D1</a><a class="result__snippet">S1</a></div>'
                '<div class="result"><a class="result__a" href="https://direct.com">D2</a></div>'
            ).encode("utf-8")
            sess_tv = _FakeHttpSess(
                [
                    _FakeHttpResp(
                        200,
                        json_data={
                            "answer": "yes",
                            "results": [{"title": "T1", "url": "https://ex.com", "content": "C1", "score": 0.9}],
                        },
                    ),
                    _FakeHttpResp(429),
                    _FakeHttpResp(500, text_data="err"),
                    _FakeHttpResp(
                        200,
                        json_data={"web": {"results": [{"title": "B1", "url": "https://b.com", "description": "D1"}]}},
                    ),
                    _FakeHttpResp(429),
                    RuntimeError("tv boom"),
                    _FakeHttpResp(403),
                    _FakeHttpResp(200, chunks=[ddg_html]),
                ]
            )
            mp.setattr(
                web_search.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_tv)),
            )

            res_t = await ws.search("fed policy")
            assert res_t["provider"] == "tavily" and res_t["cached"] is False
            res_hit = await ws.search("fed policy")
            assert res_hit["cached"] is True

            # Force cache expire -> Brave fallback (after Tavily 429 & 500)
            ws.cache_ttl = timedelta(seconds=0)
            res_br = await ws.search("fed policy")
            assert res_br["provider"] == "brave"

            # Brave fails -> DDG fallback (with max_results=3 stopping cleanly & no-link/empty-uddg/direct-url)
            res_ddg = await ws.search("macro 2", max_results=3)
            assert res_ddg["provider"] == "duckduckgo" and res_ddg["results"][1]["url"] == "https://ed.com"
            # Add non-200 DDG check + max_results=1 break check cleanly
            ddg_sess = _FakeHttpSess([_FakeHttpResp(500), _FakeHttpResp(200, chunks=[ddg_html])])
            mp.setattr(
                web_search.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(ddg_sess)),
            )
            assert (await ws._search_duckduckgo("fail500"))["results"] == []
            assert len((await ws._search_duckduckgo("cap1", max_results=1))["results"]) == 1

            # Additional Tavily CancelledError & no-key & Brave error & DDG exception
            ws.tavily_keys = ["k1"]
            mp.setattr(
                web_search.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(_FakeHttpSess([asyncio.CancelledError()]))),
            )
            with pytest.raises(asyncio.CancelledError):
                await ws._search_tavily_with_rotation("q", "other", "other", "other", 20)

            mp.setenv("BRAVE_API_KEY", "")
            ws_nokey = web_search.WebSearchService({"search": {"tavily_api_key": "${MISSING}"}})
            assert await ws_nokey._search_tavily_with_rotation("q", "finance", "advanced", "day", 5) is None
            assert await ws_nokey._search_brave("q") is None

            mp.setattr(
                web_search.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(
                    get_public_session=lambda: _ret(_FakeHttpSess([RuntimeError("br err"), RuntimeError("ddg err")]))
                ),
            )
            assert await ws._search_brave("q") is None
            assert (await ws._search_duckduckgo("q"))["results"] == []

            # Singleton helpers (real class & callable/patched WebSearchService)
            s1 = web_search.get_web_search_service()
            assert s1 is web_search.WebSearch.get_instance()
            s2 = web_search.get_web_search_service({})
            assert isinstance(s2, web_search.WebSearchService)
            mp.setattr(
                web_search,
                "WebSearchService",
                lambda *a, **kw: ("patched_ws", kw),
            )
            assert web_search.get_web_search_service() == ("patched_ws", {})
            assert web_search.get_web_search_service({"k": 1}) == ("patched_ws", {"settings": {"k": 1}})
            mp.undo()
            web_search.WebSearchService.reset()
    finally:
        web_search.WebSearchService.reset()
        clock.reset_to_system_time()
